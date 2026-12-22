#!/usr/bin/env python3
"""PostToolUse hook: flag `docs` skill violations in `.md` writes.

Enforces the mechanical part of the conventions in dot_claude/skills/docs. When
an Edit/Write (Claude Code) or apply_patch (Codex) targets a `.md` file, these
are checked and reported on stderr with exit 2, which feeds them back to the
agent (the write itself has already landed):

- historic-state: history phrases, ISO dates and "Month YYYY" in prose. Docs
  describe the current or a labelled target state. Not applied to
  CHANGELOG.md, HISTORY.md, NEWS.md, RELEASES.md or anything under
  docs/intent/, which humans write.
- cross-repo-link: links to github.com, gitlab.com, bitbucket.org or
  codeberg.org repositories other than this one. This repository is what the
  `origin` and `upstream` remotes point at, compared by path alone
  (owner/repo, or group/subgroup/repo), case-insensitively: mirrors and ssh
  host aliases change the host but not the path. GitHub pages that are not
  repositories (settings, marketplace, orgs, ...) are skipped.
- size-budget: README.md over 120 lines, AGENTS.md/CLAUDE.md over 100 lines at
  the git root and over 40 elsewhere (non-empty lines).
- docs-index: a doc under docs/ that cannot be reached from docs/README.md
  in two links (README -> doc, or README -> doc -> doc).
- broken-link: a relative link whose target does not exist.

Text in code blocks and inline code is never scanned. Everything under
~/.claude (plans, memory, rules, CLAUDE.md) is exempt: it is Claude's own
working state, and memory needs absolute dates. The size budget does not apply
to the chezmoi source of the user-level CLAUDE.md (dot_claude): it is personal
memory, not a repository's AGENTS.md.
The masking comes from the sibling claudisms-check hook (named
claudisms-check.py once deployed, executable_claudisms-check.py in the chezmoi
source). The hook never fails a tool call: any error exits 0.

Cost is bounded by what a report can show, not by the file: findings are
collected lazily, per kind, and collection stops once it has more than
MAX_LISTED lines or MAX_COLLECTED findings. A finding keeps a window of at
most WIDTH characters of its line around the match, never the line, so a
minified file with tens of thousands of findings stays small and fast.

What a report covers:
- Write: the whole content that was written.
- Edit: findings that overlap the edited text. Line numbers are those of the
  file. If the edited text cannot be located in the file exactly once, the bare
  new text is scanned instead and the report says its lines are relative to it.
- apply_patch: findings on lines the patch added, matched by line text.
- Once a kind has more than MAX_LISTED lines the report ends with "and more
  findings": the rest is found by fixing these and writing again.
- File-level findings (budget, index) are always about the whole file. The
  budget is reported only if the edit did not shrink the file.

Known limits:
- `.md` written through Bash (heredocs, `sed -i`) is not seen.
- Advisory only: the agent can ignore the feedback.
- An Edit that only deletes text is not checked: nothing new to report.
- The index check does not notice that adding docs/README.md orphans others.
- "used to" is history only after a pronoun ("we used to", "that used to") or
  before "be"; "the key used to sign" is not flagged, and neither is a noun
  subject that does mean history. "least recently" and "most recently" are
  skipped. Other legitimate uses of the listed words are not told apart; put a
  literal use in backticks.
- Words such as "legacy" and "changelog" are not flagged: they are routine in
  prose about current behaviour. "deprecated" is, because the convention is to
  delete obsolete content, not to mark it.
- Relative links are found in inline links and reference definitions, and
  repository URLs anywhere outside code. HTML `<a href>` and `<img src>` are
  not looked at.
- A remote under another name than origin and upstream is not this repository.
"""

from __future__ import annotations

import bisect
import heapq
import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

MAX_LISTED = 20
README_BUDGET = 120
ROOT_AGENTS_BUDGET = 100
NESTED_AGENTS_BUDGET = 40
AGENTS_FILES = ("agents.md", "claude.md")
# Files that keep history by design
HISTORY_FILES = frozenset({"changelog.md", "history.md", "news.md", "releases.md"})
# Quoted line text and finding details are cut to this, in the report and in
# what is kept per finding: a minified line can hold thousands of findings
WIDTH = 200
MAX_DETAILS = 5
# Findings of one kind kept per file, however they are spread over lines
MAX_COLLECTED = 500
MAX_INDEX_READS = 100

MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?"
    r"|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
HISTORIC = re.compile(
    r"\b(?:previously|formerly|historically|originally|used\s+to|no\s+longer|anymore"
    r"|(?:was|were)\s+replaced|migrated\s+from|recently|as\s+of|deprecated"
    r"|earlier\s+versions?|renamed\s+from|removed\s+in\s+v\d+|since\s+v\d+)\b"
    # Month and day are range-checked so that version-like numbers do not hit
    r"|\b(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b"
    rf"|\b{MONTHS}\.?\s+(?:19|20)\d\d\b",
    re.IGNORECASE,
)
# "used to" means history after a subject that did something ("we used to",
# "that used to") or before "be"; "the key used to sign" is a purpose
USED_TO_SUBJECT = re.compile(
    r"\b(?:i|we|you|they|he|she|it|there|this|these|those|that|which|who)\s+$",
    re.IGNORECASE,
)
USED_TO_BE = re.compile(r"\s+be\b", re.IGNORECASE)
# "least recently used" describes behaviour
LEAST_MOST = re.compile(r"\b(?:least|most)\s+$", re.IGNORECASE)

INLINE_LINK = re.compile(r"\]\(\s*(?:<([^>\n]*)>|((?:[^()\s]|\([^()\s]*\))*))")
# A label starting with ^ is a footnote, whose text follows the colon
REF_DEFINITION = re.compile(
    r"^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*(?:<([^>\n]*)>|(\S+))", re.MULTILINE
)
REPO_URL = re.compile(
    r"https?://(?:www\.)?(?P<host>github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)"
    r"/(?P<path>[^\s)>\]\"'<#?]+)",
    re.IGNORECASE,
)
# First path segments on github.com that are site pages, not owners
GITHUB_NON_REPO = frozenset(
    "settings marketplace orgs features topics sponsors about pricing apps login "
    "notifications explore site".split()
)
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
REMOTE = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/\s]+@)?[^:/\s]+(?::\d+)?"
    r"[:/]+(?P<path>\S+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
PATCH_FILE = re.compile(
    r"^[ \t]*\*\*\*[ \t]+(Add File|Update File|Delete File):[ \t]*(.+?)\s*$"
)
PATCH_MOVE = re.compile(r"^[ \t]*\*\*\*[ \t]+Move to:[ \t]*(.+?)\s*$")

HINTS = {
    "cross-repo-link": "keep only if it is a citation or the source of a claim",
    "broken-link": "target does not exist",
}
FIX = (
    "Fix these, or keep one only if it is a deliberate exception such as a "
    "citation or a labelled target state."
)


def load_claudisms():
    # chezmoi strips the executable_ prefix on deploy, so either name is right
    here = Path(__file__).resolve().parent
    for name in ("claudisms-check.py", "executable_claudisms-check.py"):
        if (here / name).is_file():
            spec = importlib.util.spec_from_file_location(
                "claudisms_check", here / name
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise FileNotFoundError("claudisms-check.py next to the hook")


try:
    CLAUDISMS = load_claudisms()
except Exception:
    # Raised at import time, outside the guard below; without the sibling there
    # is nothing to mask code with, and a hook must not fail the tool call
    if __name__ == "__main__":
        sys.exit(0)
    raise


@dataclass(frozen=True)
class Finding:
    kind: str
    # None for findings about the file as a whole
    line: int | None
    start: int
    end: int
    detail: str
    # At most WIDTH characters of the line around the match, not the line
    line_text: str = ""


@dataclass(frozen=True)
class Change:
    path: Path
    # The text that is scanned, and the whole file when that is a different thing
    text: str
    whole: str | None
    # Span of `text` that was edited; only findings overlapping it are reported
    within: tuple[int, int] | None = None
    # Stripped texts of the lines a patch added; only findings on them are reported
    added_lines: frozenset[str] | None = None
    snippet: bool = False
    # False if the edit removed more than it added, which cannot worsen a budget
    grew: bool = True


# --- paths -----------------------------------------------------------------


def has_intent_components(path):
    parts = [p.casefold() for p in Path(path).parts]
    return any(a == "docs" and b == "intent" for a, b in zip(parts, parts[1:]))


def in_intent_dir(path):
    # Both spellings, so a symlink into docs/intent and a symlink out of it
    # are each caught
    return has_intent_components(os.path.normpath(path)) or has_intent_components(
        Path(path).resolve()
    )


def is_user_memory(path):
    # The chezmoi source of ~/.claude/CLAUDE.md is not a repository doc; the
    # deployed copy never gets here, since all of ~/.claude is skipped
    return path.parent.name == "dot_claude"


def git_root(directory):
    for candidate in (directory, *directory.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def nearest_existing(directory):
    while not directory.exists() and directory != directory.parent:
        directory = directory.parent
    return directory


def parse_remote(url):
    """The lowercase owner/repo (or group/subgroup/repo) path of a remote URL."""
    match = REMOTE.match(url.strip())
    if not match:
        return None
    path = match["path"].lower()
    return path if "/" in path and all(path.split("/")) else None


def remote_paths(directory):
    """Paths of the origin and upstream remotes; empty without a git repo."""
    try:
        result = subprocess.run(
            ["git", "-C", str(nearest_existing(directory)), "remote", "-v"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    if result.returncode != 0:
        return frozenset()
    paths = set()
    for line in result.stdout.splitlines():
        name, _, rest = line.partition("\t")
        if name in ("origin", "upstream"):
            path = parse_remote(rest.rsplit(" (", 1)[0])
            if path:
                paths.add(path)
    return frozenset(paths)


# --- scanning --------------------------------------------------------------


def mask_code_only(text):
    # The first two claudisms masks are fenced blocks and inline code. Link
    # destinations and URLs are what the link checks look at, so they stay.
    for mask in CLAUDISMS.MASKS[:2]:
        text = mask.sub(CLAUDISMS.blank, text)
    return text


def clip(text, width=WIDTH):
    return text if len(text) <= width else text[: width - 3] + "..."


class Lines:
    """Line numbers of offsets in a text, and bounded views of those lines."""

    def __init__(self, text):
        self.text = text
        self.newlines = [m.start() for m in re.finditer("\n", text)]
        # Per line, so that a long line with many findings is trimmed and
        # compared once, not once per finding
        self.spans = {}
        self.added = {}

    def row(self, offset):
        return bisect.bisect_right(self.newlines, offset - 1) + 1

    def span(self, row):
        """Start and end of a line without its surrounding whitespace."""
        if row not in self.spans:
            text = self.text
            start = self.newlines[row - 2] + 1 if row > 1 else 0
            end = self.newlines[row - 1] if row <= len(self.newlines) else len(text)
            while start < end and text[start].isspace():
                start += 1
            while end > start and text[end - 1].isspace():
                end -= 1
            self.spans[row] = (start, end)
        return self.spans[row]

    def __call__(self, offset):
        """(line number, at most WIDTH characters of the line around offset)."""
        row = self.row(offset)
        start, end = self.span(row)
        if end - start <= WIDTH:
            return row, self.text[start:end]
        low = min(max(start, offset - WIDTH // 2), end - WIDTH)
        high = low + WIDTH
        return row, (
            ("..." if low > start else "")
            + self.text[low:high]
            + ("..." if high < end else "")
        )

    def is_added(self, row, added_lines):
        if row not in self.added:
            start, end = self.span(row)
            self.added[row] = self.text[start:end] in added_lines
        return self.added[row]


def line_index(text):
    return Lines(text)


def is_history(masked, match):
    first = match[0].split(None, 1)[0].lower()
    before = masked[max(0, match.start() - 20) : match.start()]
    if first == "recently":
        return not LEAST_MOST.search(before)
    if first == "used":
        return bool(
            USED_TO_SUBJECT.search(before) or USED_TO_BE.match(masked, match.end())
        )
    return True


def historic_findings(text, locate):
    masked = CLAUDISMS.mask_code(text)
    for m in HISTORIC.finditer(masked):
        if not is_history(masked, m):
            continue
        line, line_text = locate(m.start())
        yield Finding(
            "historic-state",
            line,
            m.start(),
            m.end(),
            " ".join(m[0].split()),
            line_text,
        )


def link_targets(masked):
    """(start, end, destination) of every Markdown link in code-masked text."""

    def found(pattern):
        for m in pattern.finditer(masked):
            dest = m[1] if m[1] is not None else m[2]
            if dest:
                yield m.start(), m.end(), dest.strip()

    # Each pattern finds its links in order; merging keeps them in file order
    return heapq.merge(found(INLINE_LINK), found(REF_DEFINITION))


def local_target(dest):
    """The file a relative link points at, or None for any other kind of link."""
    if not dest or dest.startswith(("#", "/", "\\")) or SCHEME.match(dest):
        return None
    return unquote(re.split(r"[#?]", dest, maxsplit=1)[0]) or None


def repo_path(match):
    """owner/repo (or group/subgroup/repo) of a repository link, else None."""
    path = match["path"].rstrip(".,;:!/").removesuffix(".git").lower()
    segments = path.split("/")
    if len(segments) < 2 or not segments[0] or not segments[1]:
        return None
    if match["host"].lower() == "github.com" and segments[0] in GITHUB_NON_REPO:
        return None
    return path


def repo_link_findings(masked, locate, origin):
    owned = None
    for m in REPO_URL.finditer(masked):
        repo = repo_path(m)
        if repo is None:
            continue
        if owned is None:
            owned = origin()
        # A longer path under this repository (issues, blobs) is still it, a
        # longer name (widgets-extra) is not
        if not any(repo == o or repo.startswith(o + "/") for o in owned):
            line, line_text = locate(m.start())
            yield Finding(
                "cross-repo-link",
                line,
                m.start(),
                m.end(),
                m[0].rstrip(".,;:!"),
                line_text,
            )


def broken_link_findings(masked, path, locate):
    exists = {}
    for start, end, dest in link_targets(masked):
        target = local_target(dest)
        if not target:
            continue
        if target not in exists:
            exists[target] = os.path.exists(path.parent / target)
        if not exists[target]:
            line, line_text = locate(start)
            yield Finding("broken-link", line, start, end, dest, line_text)


def link_findings(text, path, locate, origin):
    masked = mask_code_only(text)
    yield from repo_link_findings(masked, locate, origin)
    yield from broken_link_findings(masked, path, locate)


def non_empty(text):
    return sum(1 for line in text.splitlines() if line.strip())


def budget_of(path):
    name = path.name.lower()
    if name == "readme.md":
        return README_BUDGET
    if name in AGENTS_FILES:
        if is_user_memory(path):
            return None
        root = git_root(path.parent.resolve())
        return (
            ROOT_AGENTS_BUDGET
            if root == path.parent.resolve()
            else NESTED_AGENTS_BUDGET
        )
    return None


def budget_findings(change):
    budget = budget_of(change.path)
    if budget is None or change.whole is None or not change.grew:
        return
    count = non_empty(change.whole)
    if count > budget:
        yield Finding(
            "size-budget",
            None,
            0,
            0,
            f"{change.path.name} has {count} non-empty lines, budget {budget}",
        )


def md_links(path):
    """The files a Markdown file links to, resolved."""
    text = read_text(path)
    if text is None:
        return set()
    found = set()
    for _, _, dest in link_targets(mask_code_only(text)):
        target = local_target(dest)
        if target:
            found.add((path.parent / target).resolve())
    return found


def index_findings(path):
    docs = next(
        (p for p in path.parents if p.name == "docs" and (p / "README.md").is_file()),
        None,
    )
    if docs is None:
        return
    relative = path.relative_to(docs)
    if relative == Path("README.md") or relative.parts[0].casefold() == "intent":
        return
    index = (docs / "README.md").resolve()
    first = md_links(index)
    reachable = set(first)
    # Two hops: the index, a doc it links to, a doc that one links to
    for linked in sorted(first)[:MAX_INDEX_READS]:
        if linked != index and linked.suffix.lower() == ".md" and linked.is_file():
            reachable |= md_links(linked)
    if path.resolve() not in reachable:
        yield Finding(
            "docs-index",
            None,
            0,
            0,
            f"{relative.as_posix()} is not linked from docs/README.md or a doc it links to",
        )


def reportable(finding, change, lines):
    if change.within and not (
        finding.start < change.within[1] and finding.end > change.within[0]
    ):
        return False
    return change.added_lines is None or lines.is_added(
        finding.line, change.added_lines
    )


def collect(stream, keep):
    """The reportable findings of one kind, in order, up to what a report can use.

    The filter runs before the count, so findings outside an edit or a patch
    never use up the room. Stopping at the first finding past MAX_LISTED lines
    (or at MAX_COLLECTED findings) leaves the rest of the file unscanned.
    """
    kept, lines = [], set()
    for finding in stream:
        if keep(finding):
            kept.append(finding)
            lines.add(finding.line)
            if len(lines) > MAX_LISTED or len(kept) >= MAX_COLLECTED:
                break
    return kept


def check(change, origin):
    path, text = change.path, change.text
    findings = list(index_findings(path)) + list(budget_findings(change))
    lines = line_index(text)
    masked = mask_code_only(text)
    streams = [
        repo_link_findings(masked, lines, origin),
        broken_link_findings(masked, path, lines),
    ]
    if path.name.lower() not in HISTORY_FILES and not in_intent_dir(path):
        streams.append(historic_findings(text, lines))
    for stream in streams:
        findings += collect(stream, lambda f: reportable(f, change, lines))
    return sorted(findings, key=lambda f: (f.line is not None, f.line or 0, f.start))


# --- reporting -------------------------------------------------------------


def format_report(change, findings):
    rows = {}
    for f in findings:
        # A dict keeps the first-seen order and dedupes in constant time
        rows.setdefault((f.line, f.kind), (f.line_text, {}))[1][f.detail] = None
    where = (
        "the edited snippet (line numbers are relative to it)"
        if change.snippet
        else str(change.path)
    )
    out = [f"Docs conventions violated in {where}:"]
    for (line, kind), (line_text, found) in list(rows.items())[:MAX_LISTED]:
        details = [clip(d) for d in list(found)[:MAX_DETAILS]]
        more = (
            f" and {len(found) - MAX_DETAILS} more" if len(found) > MAX_DETAILS else ""
        )
        prefix = f"L{line} " if line else ""
        if kind == "historic-state":
            quoted = ", ".join(f'"{d}"' for d in details)
            out.append(f'{prefix}[{kind}] "{line_text}" contains {quoted}{more}')
        elif kind in HINTS:
            out.append(f"{prefix}[{kind}] {', '.join(details)}{more} ({HINTS[kind]})")
        else:
            out.append(f"{prefix}[{kind}] {details[0]}")
    if len(rows) > MAX_LISTED:
        out.append("... and more findings")
    return "\n".join(out)


# --- payloads --------------------------------------------------------------


def read_text(path):
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return None


def skipped(path):
    return (
        not str(path).lower().endswith(".md")
        or CLAUDISMS.is_claude_dir_file(path)
    )


def edit_change(path, tool_input):
    if isinstance(tool_input.get("content"), str):
        content = tool_input["content"]
        return Change(path, content, content)
    old, new = tool_input.get("old_string") or "", tool_input.get("new_string")
    # A deletion has no new text to report on
    if not isinstance(new, str) or not new:
        return None
    grew = non_empty(new) > non_empty(old)
    located = CLAUDISMS.edit_in_file(str(path), old, new)
    if located:
        _, after, within = located
        return Change(path, after, after, within, grew=grew)
    return Change(path, new, read_text(path), snippet=True, grew=grew)


def patch_files(command):
    """path -> (added lines, removed lines) for each file a patch leaves behind."""
    files, current, last = {}, None, None
    for line in command.splitlines():
        if m := PATCH_FILE.match(line):
            kind, last = m.groups()
            current = (
                None if kind == "Delete File" else files.setdefault(last, ([], []))
            )
        elif (m := PATCH_MOVE.match(line)) and current is not None:
            files[m[1]] = files.pop(last)
            last = m[1]
        elif current is not None and line[:1] in ("+", "-"):
            current[line[0] == "-"].append(line[1:])
    return files


def patch_changes(data):
    command = (data.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return []
    cwd = Path(data.get("cwd") or os.getcwd())
    changes = []
    for name, (added, removed) in patch_files(command).items():
        path = Path(os.path.abspath(cwd / name))
        text = None if skipped(path) else read_text(path)
        if text is not None:
            changes.append(
                Change(
                    path,
                    text,
                    text,
                    added_lines=frozenset(a.strip() for a in added),
                    grew=non_empty("\n".join(added)) > non_empty("\n".join(removed)),
                )
            )
    return changes


def changes_of(data):
    if data.get("tool_name") == "apply_patch":
        return patch_changes(data)
    tool_input = data.get("tool_input") or {}
    path = tool_input.get("file_path")
    if not isinstance(path, str):
        return []
    path = Path(os.path.abspath(path))
    if skipped(path):
        return []
    change = edit_change(path, tool_input)
    return [change] if change else []


def main():
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        return 0
    reports, origins = [], {}
    for change in changes_of(data):
        # Per change, so a patch touching two repositories asks git for each
        def origin(directory=change.path.parent):
            if directory not in origins:
                origins[directory] = remote_paths(directory)
            return origins[directory]

        findings = check(change, origin)
        if findings:
            reports.append(format_report(change, findings))
    if not reports:
        return 0
    print("\n".join(reports + [FIX]), file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
