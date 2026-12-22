#!/usr/bin/env python3
"""PostToolUse hook: flag claudisms in `.md` writes so Claude rewrites them.

The phrase list is the CC0 "claudisms" banlist, vendored byte-identical next
to this hook as claudisms.json:
  source:  https://github.com/wespomeroyny/claudisms (https://claudisms.ai)
  pinned:  7cadfeaf7fb4bd34cfa01f210edca70539cd6c54
  refresh: curl -fsSL https://raw.githubusercontent.com/wespomeroyny/claudisms/<commit>/claudisms.json \
             -o dot_claude/hooks/claudisms.json
Fetch it with curl, not the Write tool: format-after-edit.py runs prettier on
.json and would reformat the file. After a refresh run tests/, whose
data-integrity tests flag renamed ids and aliases.

When an Edit/Write targets a `.md` file, the added text is scanned. Hits are
reported on stderr with exit 2, which Claude Code feeds back to Claude (the
write itself has already landed). Text in code blocks, inline code, link
targets and URLs is not scanned, since it is not prose. Everything under
~/.claude (plans, memory, rules, CLAUDE.md) is exempt: it is Claude's own
working state, not text anyone publishes. The hook never fails a tool call:
any error exits 0.

Known limits:
- `.md` written through Bash (heredocs, `sed -i`) is not seen; only the Edit
  and Write tools are.
- Advisory only: Claude can ignore the feedback.
- An Edit that only deletes text is not scanned: there is no new text to
  locate in the file, so a phrase formed across the deletion goes unseen.
- An Edit whose new text appears more than once in the file, or not at all
  (prettier reformatted it), is scanned as a bare snippet: line numbers are
  relative to it, and a snippet from the inside of a fenced block is not
  recognised as code.
"""

import json
import re
import sys
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

RULES_PATH = Path(__file__).with_name("claudisms.json")
MAX_LISTED = 20

# Matched structurally instead of as phrases: id -> (label, regex, anchor text
# every match contains).
DETECTORS = {
    "em-dashes": ("em dash", "—", "—"),
    "no-x-no-y-just-z-staccato-negation": (
        "No X. No Y. Just Z.",
        r"\bNo \w+[^.\n]*\.\s+No \w+[^.\n]*\.\s+Just\b",
        "just",
    ),
}

# Entries that cannot be matched as text, or that are deliberately not enforced.
NON_LEXICAL = frozenset(
    {
        # Not chosen
        "emojis",
        "horizontal-rules-as-section-dividers",
        # Covered by the em dash detector
        "stacked-dashes-in-a-single-sentence",
        # Descriptive: a style note, never present verbatim
        "seat-as-metaphor-generally",
        "announcing-the-structure-before-delivering-it",
        "judging-what-s-interesting-or-not",
        "hyping",
        "false-modest-asides",
        "stacked-staccato-sentences",
        "ending-with-a-one-liner-close-that-restates-t",
        "vague-stakes-gesturing",
        "visibility-framings-where-stakes-framings-are",
        "finance-bro-shorthand",
        "consultant-phrasing",
        "mckinsey-adjacent-structure",
        "negative-parallelism",
        "bold-term-explanation-sentence-list-format",
        "signposting-transitions",
        "restating-the-question-before-answering",
        "sweeping-contextual-opener",
        "cross-voice-echo",
        "sprinkled-disfluency",
        "invented-human-biography-for-a-synthetic-speaker",
        "crowned-superlatives-spoken-form",
    }
)

# Generic technical words that the upstream list bans for prose style but that
# are routine in documentation. Lowercase.
ALLOWED_ALIASES = frozenset(
    {
        "real",
        "names",
        "naming",
        "leave",
        "moves",
        "hold",
        "carry",
        "useful",
        "turns",
        "harness",
        "the whole",
        "the entire",
        "settled",
        "mature",
        "compound",
        "surface",
    }
)

# Curly quotes become ASCII one-to-one, so offsets in normalized text still
# index the original.
QUOTES = str.maketrans("’‘“”", "''\"\"")
WORDS = r"\w+(?:[\s-]+\w+){0,2}"
PLACEHOLDER = re.compile(r"\[([^\]]+)\]|(?<!\w)[XYZ](?!\w)")


@dataclass(frozen=True)
class Rule:
    term_id: str
    alias: str
    pattern: re.Pattern
    # Casefolded text that any match must contain, a cheap prefilter
    anchor: str


@dataclass(frozen=True)
class Hit:
    rule: Rule
    start: int
    end: int
    line: int
    # The text as written (whitespace collapsed) and the line that holds it
    matched: str
    line_text: str


def literal(text):
    # Any run of whitespace matches, so a phrase wrapped across lines still hits
    return r"\s+".join(re.escape(part) for part in re.split(r"\s+", text))


def alias_regex(alias):
    text = alias.translate(QUOTES).replace("…", "").strip()
    out, pos = [], 0
    for m in PLACEHOLDER.finditer(text):
        out.append(literal(text[pos : m.start()]))
        options = m.group(1)
        if options is None or options == "verb":
            out.append(WORDS)
        else:
            choices = "|".join(literal(o.strip()) for o in options.split("/"))
            out.append(f"(?:{choices})")
        pos = m.end()
    out.append(literal(text[pos:]))
    # A hyphen joins words, so "real" must not match inside "real-time"
    return r"(?<![\w-])" + "".join(out) + r"(?![\w-])"


def alias_anchor(alias):
    # Longest word of the alias: placeholders match arbitrary words, so only
    # the literal parts of the alias are guaranteed to be present
    literal_parts = PLACEHOLDER.sub(" ", alias.translate(QUOTES))
    return max(re.findall(r"\w+", literal_parts), key=len).casefold()


def load_rules(path):
    terms = json.loads(Path(path).read_text())["terms"]
    rules = []
    for term in terms:
        term_id = term["id"]
        if term_id in DETECTORS:
            label, regex, anchor = DETECTORS[term_id]
            rules.append(Rule(term_id, label, re.compile(regex, re.IGNORECASE), anchor))
        elif term_id not in NON_LEXICAL:
            for alias in term["aliases"]:
                if alias.lower() in ALLOWED_ALIASES:
                    continue
                pattern = re.compile(alias_regex(alias), re.IGNORECASE)
                rules.append(Rule(term_id, alias, pattern, alias_anchor(alias)))
    return tuple(rules)


# Neither whitespace nor a word character: with spaces, a phrase pattern's \s+
# would bridge the masked text and match words that are not adjacent in prose
MASKED = "￼"


def blank(match):
    return re.sub(r"[^\n]", MASKED, match.group())


MASKS = (
    # Fenced blocks, also inside block quotes and list items; an unclosed fence
    # runs to the end, as in Markdown
    # The closing run repeats the opening character, and \r is tolerated for CRLF
    re.compile(
        r"^[ \t>]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(?P<fence>(?P<ch>[`~])(?P=ch){2,})[^\n]*\n"
        r".*?(?:^[ \t>]*(?P=fence)(?P=ch)*[ \t\r]*$|\Z)",
        re.DOTALL | re.MULTILINE,
    ),
    # Inline code; a span cannot cross a blank line, and an escaped backtick
    # does not open one
    re.compile(r"(?<![`\\])(`+)(?!`)(?:(?!\n[ \t\r]*\n).)+?(?<!`)\1(?!`)", re.DOTALL),
    # Link destination; one level of nested parentheses is balanced
    re.compile(r"(?<=\])\((?:[^()\n]|\([^()\n]*\))*\)"),
    # Reference definition, which renders nothing
    re.compile(r"^ {0,3}\[[^\]\n]+\]:[^\n]*$", re.MULTILINE),
    re.compile(r"<[a-z][a-z0-9+.-]*:[^>\s]*>", re.IGNORECASE),
    re.compile(r"\bhttps?://\S+", re.IGNORECASE),
)


def mask_code(text):
    """Blank out code and links with spaces so offsets and lines stay valid."""
    for mask in MASKS:
        text = mask.sub(blank, text)
    return text


def find(text, rules):
    """Every non-overlapping hit; of nested matches the longest span wins."""
    masked = mask_code(text).translate(QUOTES)
    # The patterns open with a lookbehind, which defeats the regex engine's own
    # literal skipping, so most rules are ruled out here by a substring test
    folded = masked.casefold()
    candidates = [
        (m.start(), m.end(), rule)
        for rule in rules
        if rule.anchor in folded
        for m in rule.pattern.finditer(masked)
    ]
    candidates.sort(key=lambda c: (c[0], c[0] - c[1]))
    newlines = [i for i, ch in enumerate(masked) if ch == "\n"]
    hits, kept_end = [], -1
    for start, end, rule in candidates:
        # Sorted by start, so any kept span begins at or before this one
        if end <= kept_end:
            continue
        kept_end = end
        row = bisect_right(newlines, start - 1)
        line_start = newlines[row - 1] + 1 if row else 0
        line_end = newlines[row] if row < len(newlines) else len(text)
        matched = " ".join(text[start:end].split())
        hits.append(
            Hit(rule, start, end, row + 1, matched, text[line_start:line_end].strip())
        )
    return hits


def added(before, after, rules, within=None):
    """The hits that `after` has beyond those in `before`.

    A rule that matches more often in `after` contributes as many hits as the
    increase, taken from the ones whose line did not already hold that rule in
    `before`, latest first: the report must not ask for a rewrite of a hit that
    the edit left alone.

    `within` is the (start, end) span of `after` that was edited. A phrase that
    the edit completes can start before it, so hits need only overlap the span;
    this keeps the old hits elsewhere in a whole file out of the report.
    """
    old_hits = find(before, rules) if before else []
    old = Counter(h.rule for h in old_hits)
    seen = Counter((h.rule, h.line_text) for h in old_hits)
    new = find(after, rules)
    quota = Counter(h.rule for h in new)
    quota.subtract(old)

    fresh = []
    for h in new:
        if within is not None and not (h.start < within[1] and h.end > within[0]):
            continue
        if seen[h.rule, h.line_text] > 0:
            seen[h.rule, h.line_text] -= 1
        else:
            fresh.append(h)

    kept = []
    for h in reversed(fresh):
        if quota[h.rule] > 0:
            quota[h.rule] -= 1
            kept.append(h)
    return kept[::-1]


def is_claude_dir_file(path):
    # Resolved on both sides so neither `..` nor a symlink can smuggle a file
    # from outside ~/.claude into the exemption
    claude_dir = (Path.home() / ".claude").resolve()
    return claude_dir in Path(path).resolve().parents


def format_report(path, hits, snippet=False):
    by_line = {}
    for hit in hits:
        _, phrases = by_line.setdefault(hit.line, (hit.line_text, []))
        if hit.matched not in phrases:
            phrases.append(hit.matched)
    where = "the edited snippet (line numbers are relative to it)" if snippet else path
    lines = [f"Claudisms found in {where}:"]
    for number, (text, phrases) in list(by_line.items())[:MAX_LISTED]:
        quoted = ", ".join(f'"{p}"' for p in phrases)
        lines.append(f'L{number}: "{text}" contains {quoted}')
    if len(by_line) > MAX_LISTED:
        lines.append(f"... and {len(by_line) - MAX_LISTED} more lines")
    lines.append(
        "Rewrite these lines. Keep a flagged word only if it is used in its "
        "literal sense, not as a rhetorical device."
    )
    return "\n".join(lines)


def edit_in_file(path, old, new):
    """The file before and after an Edit, and the edited span of the latter.

    None when `new` is not in the file on disk exactly once: with a second copy
    there is no telling which one was edited, so the caller falls back to the
    bare snippet. Reading the whole file lets a phrase completed across the
    edit boundary, or text that sits inside a fenced block, be judged correctly.
    """
    try:
        after = Path(path).read_text()
    except OSError:
        return None
    # A deletion-only edit (empty `new`) is out of scope: with no new text there
    # is nothing to locate, so a phrase formed across the deletion goes unseen
    if not new or after.count(new) != 1:
        return None
    start = after.index(new)
    return after.replace(new, old, 1), after, (start, start + len(new))


def main():
    tool_input = json.load(sys.stdin).get("tool_input") or {}
    path = tool_input.get("file_path")
    if not isinstance(path, str) or not path.lower().endswith(".md"):
        return 0
    if is_claude_dir_file(path):
        return 0

    within, snippet = None, False
    if isinstance(tool_input.get("content"), str):
        before, after = "", tool_input["content"]
    elif isinstance(tool_input.get("new_string"), str):
        old, new = tool_input.get("old_string") or "", tool_input["new_string"]
        located = edit_in_file(path, old, new)
        snippet = located is None
        before, after, within = (old, new, None) if snippet else located
    else:
        return 0

    hits = added(before, after, load_rules(RULES_PATH), within)
    if not hits:
        return 0
    print(format_report(path, hits, snippet), file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
