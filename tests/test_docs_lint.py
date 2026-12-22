#!/usr/bin/env python3
"""Tests for the docs-lint.py PostToolUse hook."""

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK_DIR = Path(__file__).parent.parent / "dot_claude/hooks"
HOOK = HOOK_DIR / "executable_docs-lint.py"
CLAUDISMS_HOOK = HOOK_DIR / "executable_claudisms-check.py"

_spec = importlib.util.spec_from_file_location("docs_lint", HOOK)
docs_lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(docs_lint)

ORIGIN = "git@github.com:acme/widgets.git"


# Address space a hook run may use in the memory tests. A small file needs under
# 60 MB; keeping the whole line for each finding of an 80 KB line would need 500.
MEMORY_LIMIT = 300_000_000
needs_rlimit = pytest.mark.skipif(sys.platform != "linux", reason="needs RLIMIT_AS")


def limit_memory():
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


def run_hook(
    payload,
    hook: Path = HOOK,
    stdin: str | None = None,
    home: Path | None = None,
    memory: bool = False,
):
    # The hook resolves ~/.claude from the home directory
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home)) if home else None
    result = subprocess.run(
        [sys.executable, str(hook)],
        input=stdin if stdin is not None else json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        preexec_fn=limit_memory if memory else None,
    )
    return result.returncode, result.stdout, result.stderr


def write_payload(path, content):
    return {
        "tool_name": "Write",
        "tool_input": {"file_path": str(path), "content": content},
    }


def edit_payload(path, old, new):
    return {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(path), "old_string": old, "new_string": new},
    }


def patch_payload(cwd, patch):
    return {
        "tool_name": "apply_patch",
        "cwd": str(cwd),
        "tool_input": {"command": patch},
    }


def init_repo(path, origin=ORIGIN):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if origin:
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", origin], check=True
        )
    return path


def lint(tmp_path, name, content, **kwargs):
    """Write `content` to tmp_path/name (on disk, then via the hook) and run."""
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return run_hook(write_payload(path, content), home=tmp_path / "home", **kwargs)


def kinds(err):
    return [
        line.split("[", 1)[1].split("]", 1)[0]
        for line in err.splitlines()
        if "[" in line
    ]


def lines_of(count):
    return "".join(f"line {i}\n" for i in range(count))


# --- end to end ------------------------------------------------------------


def test_non_md_path_is_ignored(tmp_path):
    rc, out, err = run_hook(write_payload(tmp_path / "a.py", "previously"))
    assert (rc, out, err) == (0, "", "")


def test_clean_md_write_passes(tmp_path):
    assert lint(tmp_path, "a.md", "# Title\n\nPlain text.\n") == (0, "", "")


def test_uppercase_extension_is_checked(tmp_path):
    rc, _, _ = lint(tmp_path, "A.MD", "It was previously X.\n")
    assert rc == 2


def test_report_format(tmp_path):
    rc, _, err = lint(tmp_path, "a.md", "# T\n\nIt was previously X and no longer Y.\n")
    assert rc == 2
    assert err.splitlines() == [
        f"Docs conventions violated in {tmp_path / 'a.md'}:",
        'L3 [historic-state] "It was previously X and no longer Y." contains "previously", "no longer"',
        "Fix these, or keep one only if it is a deliberate exception such as a "
        "citation or a labelled target state.",
    ]


def test_malformed_stdin_exits_0():
    assert run_hook(None, stdin="not json")[0] == 0
    assert run_hook(None, stdin="")[0] == 0
    assert run_hook(None, stdin="[]")[0] == 0
    assert run_hook({"tool_input": None})[0] == 0
    assert run_hook({"tool_input": {"file_path": "x.md", "content": 5}})[0] == 0
    assert run_hook({"tool_input": {"file_path": 5}})[0] == 0


def test_missing_sibling_hook_exits_0(tmp_path):
    lone = tmp_path / "docs-lint.py"
    shutil.copy(HOOK, lone)
    rc, out, err = run_hook(
        write_payload(tmp_path / "a.md", "It was previously X."), lone
    )
    assert (rc, out, err) == (0, "", "")


def test_works_under_the_deployed_file_names(tmp_path):
    # chezmoi drops the executable_ prefix, which changes where the sibling is
    deployed = tmp_path / "hooks"
    deployed.mkdir()
    shutil.copy(HOOK, deployed / "docs-lint.py")
    shutil.copy(CLAUDISMS_HOOK, deployed / "claudisms-check.py")
    rc, _, err = run_hook(
        write_payload(tmp_path / "a.md", "It was previously X.\n"),
        deployed / "docs-lint.py",
    )
    assert rc == 2
    assert "[historic-state]" in err


def test_plan_file_is_exempt(tmp_path):
    plan = tmp_path / ".claude" / "plans" / "sunny-mango.md"
    rc, out, err = run_hook(
        write_payload(plan, "It was previously X.\n"), home=tmp_path
    )
    assert (rc, out, err) == (0, "", "")


def test_findings_are_capped(tmp_path):
    content = "\n".join(f"Line {i} was recently changed." for i in range(50))
    rc, _, err = lint(tmp_path, "a.md", content)
    assert rc == 2
    listed = [ln for ln in err.splitlines() if ln.startswith("L")]
    assert len(listed) == docs_lint.MAX_LISTED
    # How many more is unknown: collection stops once a report is full
    assert "... and more findings" in err


def test_several_findings_get_one_final_instruction(tmp_path):
    rc, _, err = lint(
        tmp_path,
        "README.md",
        "recently\n" + lines_of(130) + "[x](missing.md)\n",
    )
    assert rc == 2
    assert kinds(err) == ["size-budget", "historic-state", "broken-link"]
    assert err.splitlines()[-1].startswith("Fix these")
    assert sum(ln.startswith("Fix these") for ln in err.splitlines()) == 1


# --- historic state --------------------------------------------------------


def found(text):
    return [
        f.detail for f in docs_lint.historic_findings(text, docs_lint.line_index(text))
    ]


def test_every_listed_phrase_is_found():
    phrases = [
        "previously", "formerly", "historically", "originally", "no longer",
        "anymore", "was replaced", "were replaced", "migrated from", "recently",
        "as of", "deprecated", "earlier versions", "earlier version",
        "renamed from", "removed in v3", "since v2", "since v10",
    ]  # fmt: skip
    for phrase in phrases:
        assert found(f"The thing {phrase} the other.") == [phrase], phrase
    assert found("We used to run the other.") == ["used to"]


def test_phrases_are_case_insensitive_and_word_bounded():
    assert found("RECENTLY, Deprecated code") == ["RECENTLY", "Deprecated"]
    assert (
        found("Originality, recentlyish, deprecatedx, preused tool, anymoreover") == []
    )


def test_phrase_wrapped_across_lines_is_found():
    assert found("It does no\nlonger work") == ["no longer"]


def test_dates_in_prose_are_found():
    assert found("Done on 2024-03-09.") == ["2024-03-09"]
    assert found("Since March 2024 and Sept 2023, Dec. 2020") == [
        "March 2024", "Sept 2023", "Dec. 2020",
    ]  # fmt: skip


def test_version_like_numbers_are_not_dates():
    assert found("build 1234-56-78 and 2024-13-01 and 2024-01-32") == []
    assert found("The year 2024 and March") == []


def test_passive_used_to_is_not_history():
    assert found("The flag is used to enable it.") == []
    assert found("It can also be used to parse X, and was commonly used to log.") == []
    assert found("The tool is only used to build.") == []
    assert found("We used to run it by hand.") == ["used to"]
    assert found("This used to work.") == ["used to"]


def test_code_links_and_urls_are_not_prose():
    assert found("the word `previously` is literal") == []
    assert found("```\npreviously\n```\n") == []
    assert found("[docs](https://x.test/recently/2024-01-01)") == []
    assert found("see https://x.test/legacy") == []
    # link text is prose
    assert found("[previously](https://x.test)") == ["previously"]


def test_changelog_file_is_exempt(tmp_path):
    assert lint(tmp_path, "CHANGELOG.md", "Previously X. 2024-01-02\n") == (0, "", "")
    assert lint(tmp_path, "sub/changelog.md", "Previously X.\n") == (0, "", "")


def test_docs_intent_is_exempt(tmp_path):
    assert lint(tmp_path, "docs/intent/vision.md", "We used to think. Recently.\n") == (
        0,
        "",
        "",
    )
    assert lint(tmp_path, "a/docs/intent/deep/x.md", "Formerly X.\n") == (0, "", "")


def test_docs_intent_exemption_follows_symlinks(tmp_path):
    (tmp_path / "docs" / "intent").mkdir(parents=True)
    (tmp_path / "notes").symlink_to(tmp_path / "docs" / "intent")
    assert lint(tmp_path, "notes/x.md", "Formerly X.\n") == (0, "", "")


def test_similarly_named_directories_are_not_exempt(tmp_path):
    rc, _, _ = lint(tmp_path, "docs/intents/x.md", "Formerly X.\n")
    assert rc == 2
    rc, _, _ = lint(tmp_path, "docs-intent/x.md", "Formerly X.\n")
    assert rc == 2


# --- cross-repository links ------------------------------------------------


def test_same_repo_link_is_ok(tmp_path):
    init_repo(tmp_path)
    text = "See https://github.com/acme/widgets/issues/3 and [x](https://github.com/Acme/Widgets)\n"
    assert lint(tmp_path, "a.md", text) == (0, "", "")


def test_other_repo_link_is_flagged(tmp_path):
    init_repo(tmp_path)
    rc, _, err = lint(tmp_path, "a.md", "\nUses [lib](https://github.com/other/lib).\n")
    assert rc == 2
    assert (
        "L2 [cross-repo-link] https://github.com/other/lib "
        "(keep only if it is a citation or the source of a claim)"
    ) in err


def test_all_four_hosts_are_checked(tmp_path):
    init_repo(tmp_path)
    for host in ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org"):
        rc, _, err = lint(tmp_path, "a.md", f"https://{host}/o/r\n")
        assert rc == 2 and "[cross-repo-link]" in err, host
    assert (
        lint(tmp_path, "a.md", "https://example.com/o/r https://gist.github.com/o/r\n")[
            0
        ]
        == 0
    )


def test_same_path_on_another_host_is_the_same_repository(tmp_path):
    # Mirrors and ssh host aliases make the host an unreliable part of identity
    init_repo(tmp_path)
    assert lint(tmp_path, "a.md", "https://gitlab.com/acme/widgets\n")[0] == 0


def test_origin_spelled_as_https_or_ssh_url_matches(tmp_path):
    for origin in (
        "https://github.com/acme/widgets",
        "https://github.com/acme/widgets.git",
        "ssh://git@github.com:22/acme/widgets.git",
        "git@github.com:acme/widgets",
    ):
        repo = init_repo(tmp_path / origin.replace("/", "_").replace(":", "_"), origin)
        assert (
            lint(repo, "a.md", "https://github.com/acme/widgets/pull/1\n")[0] == 0
        ), origin


def test_link_trailing_punctuation_and_git_suffix_are_ignored(tmp_path):
    init_repo(tmp_path)
    assert (
        lint(
            tmp_path,
            "a.md",
            "See https://github.com/acme/widgets.git, or (https://github.com/acme/widgets).\n",
        )[0]
        == 0
    )


def test_no_origin_flags_every_link(tmp_path):
    init_repo(tmp_path, origin=None)
    assert lint(tmp_path, "a.md", "https://github.com/acme/widgets\n")[0] == 2


def test_no_git_repo_flags_every_link(tmp_path):
    assert lint(tmp_path, "a.md", "https://github.com/acme/widgets\n")[0] == 2


def test_origin_is_found_from_a_subdirectory(tmp_path):
    init_repo(tmp_path)
    rc, _, err = lint(tmp_path, "deep/er/a.md", "https://github.com/acme/widgets\n")
    assert (rc, err) == (0, "")


def test_links_in_code_are_not_links(tmp_path):
    assert (
        lint(
            tmp_path,
            "a.md",
            "`https://github.com/o/r` and\n```\nhttps://github.com/o/r\n```\n",
        )[0]
        == 0
    )


def test_cross_repo_link_not_checked_in_changelog_is_still_checked(tmp_path):
    # The CHANGELOG exemption is for history phrases only
    assert lint(tmp_path, "CHANGELOG.md", "https://github.com/o/r\n")[0] == 2


# --- size budgets ----------------------------------------------------------


def over(err):
    return "[size-budget]" in err


def test_readme_budget(tmp_path):
    assert lint(tmp_path, "README.md", lines_of(120))[0] == 0
    rc, _, err = lint(tmp_path, "README.md", lines_of(121))
    assert rc == 2
    assert "[size-budget] README.md has 121 non-empty lines, budget 120" in err


def test_blank_lines_are_not_counted(tmp_path):
    assert lint(tmp_path, "README.md", "x\n\n" * 120)[0] == 0
    assert lint(tmp_path, "README.md", "x\n \n\t\n" * 120)[0] == 0


def test_readme_budget_applies_to_nested_readmes(tmp_path):
    assert over(lint(tmp_path, "sub/README.md", lines_of(121))[2])


def test_root_agents_budget(tmp_path):
    init_repo(tmp_path)
    for name in ("AGENTS.md", "CLAUDE.md"):
        assert lint(tmp_path, name, lines_of(100))[0] == 0
        assert over(lint(tmp_path, name, lines_of(101))[2])


def test_nested_agents_budget(tmp_path):
    init_repo(tmp_path)
    for name in ("sub/AGENTS.md", "a/b/CLAUDE.md"):
        assert lint(tmp_path, name, lines_of(40))[0] == 0
        rc, _, err = lint(tmp_path, name, lines_of(41))
        assert rc == 2
        assert f"{Path(name).name} has 41 non-empty lines, budget 40" in err


def test_agents_outside_a_git_repo_use_the_nested_budget(tmp_path):
    assert over(lint(tmp_path, "AGENTS.md", lines_of(41))[2])


def test_user_level_claude_md_has_no_budget(tmp_path):
    home = tmp_path / "home"
    memory = home / ".claude" / "CLAUDE.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(lines_of(200))
    assert run_hook(write_payload(memory, lines_of(200)), home=home) == (0, "", "")
    assert lint(tmp_path, "dot_claude/CLAUDE.md", lines_of(200))[0] == 0


def test_other_files_have_no_budget(tmp_path):
    for name in ("docs/guides/big.md", "notes.md", "SKILL.md"):
        assert lint(tmp_path, name, lines_of(500))[0] == 0, name


def test_edit_that_shrinks_an_oversized_file_is_not_reported(tmp_path):
    target = tmp_path / "README.md"
    target.write_text(lines_of(130) + "short\n")
    rc, _, _ = run_hook(edit_payload(target, "long line\nanother\n", "short"))
    assert rc == 0


def test_edit_that_grows_an_oversized_file_is_reported(tmp_path):
    target = tmp_path / "README.md"
    target.write_text(lines_of(130) + "more\nextra\n")
    rc, _, err = run_hook(edit_payload(target, "x", "more\nextra"))
    assert rc == 2 and over(err)


# --- docs index ------------------------------------------------------------


def docs_repo(tmp_path, index):
    docs = tmp_path / "docs"
    (docs / "guides").mkdir(parents=True, exist_ok=True)
    (docs / "README.md").write_text(index)
    return docs


def test_doc_missing_from_the_index_is_flagged(tmp_path):
    docs_repo(tmp_path, "# Docs\n\n- [other](guides/other.md)\n")
    rc, _, err = lint(tmp_path, "docs/guides/setup.md", "# setup\n")
    assert rc == 2
    assert (
        "[docs-index] guides/setup.md is not linked from docs/README.md "
        "or a doc it links to"
    ) in err


def test_doc_in_the_index_passes(tmp_path):
    docs_repo(tmp_path, "- [Setup](guides/setup.md)\n")
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n") == (0, "", "")


def test_index_link_spellings_that_resolve_to_the_file(tmp_path):
    for link in (
        "./guides/setup.md",
        "guides/setup.md#install",
        "guides//setup.md",
        "<guides/setup.md>",
        "guides/../guides/setup.md",
        'guides/setup.md "Setup"',
    ):
        docs_repo(tmp_path, f"- [Setup]({link})\n")
        assert lint(tmp_path, "docs/guides/setup.md", "# setup\n")[0] == 0, link
    docs_repo(tmp_path, "[Setup]: guides/setup.md\n")
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n")[0] == 0


def test_index_check_needs_a_docs_readme(tmp_path):
    (tmp_path / "docs" / "guides").mkdir(parents=True)
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n") == (0, "", "")


def test_index_itself_and_intent_are_not_checked(tmp_path):
    docs_repo(tmp_path, "# Docs\n")
    assert lint(tmp_path, "docs/README.md", "# Docs\n") == (0, "", "")
    assert lint(tmp_path, "docs/intent/vision.md", "# Vision\n") == (0, "", "")


def test_link_in_a_code_block_does_not_count_as_indexed(tmp_path):
    docs_repo(tmp_path, "```\n[Setup](guides/setup.md)\n```\n")
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n")[0] == 2


def test_external_and_directory_links_do_not_index_a_file(tmp_path):
    docs_repo(
        tmp_path,
        "[a](https://x.test/guides/setup.md) [b](guides/) [c](/guides/setup.md)\n",
    )
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n")[0] == 2


def test_files_outside_docs_are_not_index_checked(tmp_path):
    docs_repo(tmp_path, "# Docs\n")
    assert lint(tmp_path, "notes/setup.md", "# setup\n")[0] == 0


# --- broken links ----------------------------------------------------------


def test_broken_relative_link_is_flagged(tmp_path):
    rc, _, err = lint(tmp_path, "a.md", "x\n[gone](missing.md)\n")
    assert rc == 2
    assert "L2 [broken-link] missing.md (target does not exist)" in err


def test_valid_relative_links_pass(tmp_path):
    (tmp_path / "b.md").write_text("b")
    (tmp_path / "dir").mkdir()
    (tmp_path / "my file.md").write_text("b")
    text = (
        "[a](b.md) [b](./b.md#sec) [c](dir/) [d](b.md?plain=1) [e](my%20file.md)\n"
        '[f](<my file.md>) [g](b.md "title") ![i](b.md)\n[r]: b.md\n'
    )
    assert lint(tmp_path, "a.md", text) == (0, "", "")


def test_relative_to_the_file_not_the_cwd(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "b.md").write_text("b")
    assert lint(tmp_path, "docs/a.md", "[b](b.md)\n")[0] == 0
    assert lint(tmp_path, "a.md", "[b](b.md)\n")[0] == 2


def test_non_relative_targets_are_skipped(tmp_path):
    text = (
        "[a](https://x.test/nope) [b](mailto:a@b.test) [c](#anchor) [d](/abs/nope.md)\n"
        "[e](//x.test/nope) [f](tel:123) [g]()\n"
    )
    assert lint(tmp_path, "a.md", text) == (0, "", "")


def test_broken_image_and_reference_definition_are_flagged(tmp_path):
    rc, _, err = lint(tmp_path, "a.md", "![img](nope.png)\n\n[ref]: nope.md\n")
    assert rc == 2
    assert "L1 [broken-link] nope.png" in err
    assert "L3 [broken-link] nope.md" in err


def test_links_with_balanced_parentheses(tmp_path):
    (tmp_path / "f(1).md").write_text("x")
    assert lint(tmp_path, "a.md", "[a](f(1).md)\n")[0] == 0


def test_broken_link_in_code_is_ignored(tmp_path):
    assert lint(tmp_path, "a.md", "`[a](nope.md)`\n```\n[a](nope.md)\n```\n")[0] == 0


# --- edits and patches -----------------------------------------------------


def test_edit_reports_only_the_edited_region_with_file_line_numbers(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("It was previously X.\nfiller\nIt was recently Y.\n")
    rc, _, err = run_hook(edit_payload(target, "It was Y.", "It was recently Y."))
    assert rc == 2
    assert 'L3 [historic-state] "It was recently Y." contains "recently"' in err
    assert "previously" not in err


def test_edit_that_leaves_an_old_finding_alone_passes(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("It was previously X. Also bar.\n")
    rc, _, _ = run_hook(edit_payload(target, "Also foo.", "Also bar."))
    assert rc == 0


def test_edit_adding_a_broken_link_reports_it_not_the_old_one(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("[old](gone.md)\nfiller\n[new](nope.md)\n")
    rc, _, err = run_hook(edit_payload(target, "filler", "filler\n[new](nope.md)"))
    assert rc == 2
    assert "nope.md" in err
    assert "gone.md" not in err


def test_edit_snippet_fallback(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("reformatted\n")
    rc, _, err = run_hook(edit_payload(target, "x", "a\nIt was previously Y."))
    assert rc == 2
    assert "snippet" in err
    assert 'L2 [historic-state] "It was previously Y."' in err


def test_edit_on_a_missing_file_falls_back_to_the_snippet(tmp_path):
    rc, _, err = run_hook(
        edit_payload(tmp_path / "gone.md", "x", "It was previously Y.")
    )
    assert rc == 2 and "snippet" in err


def test_deletion_only_edit_exits_0(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("recently\n")
    assert run_hook(edit_payload(target, "x", ""))[0] == 0


def test_file_level_findings_still_apply_to_an_edit(tmp_path):
    docs_repo(tmp_path, "# Docs\n")
    target = tmp_path / "docs" / "guides" / "setup.md"
    target.write_text("# setup\nmore\n")
    rc, _, err = run_hook(edit_payload(target, "x", "more"))
    assert rc == 2 and "[docs-index]" in err


PATCH = """*** Begin Patch
*** Update File: a.md
@@
 context
-old line
+It was previously X.
+
+Fine line.
*** Add File: sub/new.md
+# New
+Formerly Y.
*** Delete File: gone.md
*** Update File: code.py
+previously
*** End Patch
"""


def test_apply_patch_reports_added_lines_per_file(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.md").write_text(
        "context\nIt was recently Z.\nIt was previously X.\n\nFine line.\n"
    )
    (tmp_path / "sub" / "new.md").write_text("# New\nFormerly Y.\n")
    (tmp_path / "code.py").write_text("previously\n")
    rc, _, err = run_hook(patch_payload(tmp_path, PATCH))
    assert rc == 2
    assert f"violated in {tmp_path / 'a.md'}" in err
    assert f"violated in {tmp_path / 'sub' / 'new.md'}" in err
    assert '"It was previously X." contains "previously"' in err
    assert '"Formerly Y." contains "Formerly"' in err
    assert "recently" not in err
    assert "code.py" not in err and "gone.md" not in err
    assert sum(ln.startswith("Fix these") for ln in err.splitlines()) == 1


def test_apply_patch_with_move_checks_the_destination(tmp_path):
    (tmp_path / "new.md").write_text("It was previously X.\n")
    patch = "*** Begin Patch\n*** Update File: old.md\n*** Move to: new.md\n@@\n+It was previously X.\n*** End Patch\n"
    rc, _, err = run_hook(patch_payload(tmp_path, patch))
    assert rc == 2 and str(tmp_path / "new.md") in err


def test_apply_patch_edge_cases_exit_0(tmp_path):
    assert run_hook(patch_payload(tmp_path, "*** Begin Patch\n*** End Patch\n"))[0] == 0
    assert run_hook({"tool_name": "apply_patch", "tool_input": {"command": 5}})[0] == 0
    patch = (
        "*** Begin Patch\n*** Update File: missing.md\n@@\n+recently\n*** End Patch\n"
    )
    assert run_hook(patch_payload(tmp_path, patch))[0] == 0
    # blank lines inside a hunk are context, not a crash
    (tmp_path / "a.md").write_text("fine\n")
    patch = "*** Begin Patch\n*** Update File: a.md\n@@\n\n+fine\n*** End Patch\n"
    assert run_hook(patch_payload(tmp_path, patch))[0] == 0


def test_bash_payloads_are_ignored(tmp_path):
    payload = {"tool_name": "Bash", "tool_input": {"command": "echo previously > a.md"}}
    assert run_hook(payload) == (0, "", "")


# --- helpers ---------------------------------------------------------------


def test_parse_remote_forms():
    assert docs_lint.parse_remote("git@github.com:Acme/Widgets.git\n") == "acme/widgets"
    assert (
        docs_lint.parse_remote("https://www.github.com/acme/widgets/") == "acme/widgets"
    )
    assert (
        docs_lint.parse_remote("ssh://git@github.com:22/acme/widgets.git")
        == "acme/widgets"
    )
    assert docs_lint.parse_remote("git@github-work:acme/widgets.git") == "acme/widgets"
    assert (
        docs_lint.parse_remote("git@gitlab.com:Group/Sub/widgets.git")
        == "group/sub/widgets"
    )
    assert (
        docs_lint.parse_remote("https://gitlab.com/group/sub/widgets")
        == "group/sub/widgets"
    )
    assert docs_lint.parse_remote("/srv/git/widgets.git") is None
    assert docs_lint.parse_remote("https://example.test/widgets") is None
    assert docs_lint.parse_remote("") is None


def test_code_only_mask_keeps_link_destinations():
    # The link checks rely on the first two claudisms masks being code masks
    masked = docs_lint.mask_code_only("`a` [t](u.md)\n```\nb\n```\n")
    assert "[t](u.md)" in masked
    assert "a" not in masked.split("[")[0] and "b" not in masked.split("\n", 1)[1]
    assert len(masked) == len("`a` [t](u.md)\n```\nb\n```\n")


# --- history phrases: current-behaviour prose --------------------------------


CURRENT_PROSE = [
    "The least recently used entry is evicted first.",
    "Shows the most recently opened files.",
    "The key used to sign the release is rotated yearly.",
    "A script used to generate the table lives here.",
    "Tokens are used to authenticate requests.",
    "It is also commonly used to parse input.",
    "Supports legacy clients over TLS 1.0.",
    "See the changelog for release notes.",
    "Errors in the past hour are shown first.",
    "Jobs from the past 24 hours are kept.",
    "The flag is used to enable verbose output.",
    "Retries use exponential backoff.",
    "Version 2024 of the schema adds a field.",
]


def test_current_behaviour_prose_is_not_flagged():
    for sentence in CURRENT_PROSE:
        assert found(sentence) == [], sentence


def test_used_to_is_history_only_after_a_pronoun_or_before_be():
    for sentence in (
        "We used to run it by hand.",
        "I used to think so.",
        "It used to be slow.",
        "This used to work.",
        "They used to ship it.",
        "There used to be a flag.",
        "The flag that used to enable it.",
        "The API used to be synchronous.",
    ):
        assert found(sentence) == ["used to"], sentence


def test_least_and_most_recently_do_not_hide_a_plain_recently():
    assert found("The most recently used entry was recently added.") == ["recently"]


def test_new_history_phrases_are_found_in_a_write(tmp_path):
    for text in (
        "It does not work anymore.",
        "Behaviour of earlier versions differs.",
        "The flag was renamed from --x.",
        "The flag was removed in v3.",
        "Available since v2.",
    ):
        assert lint(tmp_path, "a.md", text + "\n")[0] == 2, text


# --- files that may keep history ---------------------------------------------


def test_history_files_are_exempt(tmp_path):
    for name in ("HISTORY.md", "NEWS.md", "RELEASES.md", "news.md", "docs/History.md"):
        assert lint(tmp_path, name, "Previously X. 2024-01-02\n") == (0, "", ""), name


def test_claude_memory_files_are_exempt(tmp_path):
    projects = tmp_path / ".claude" / "projects" / "-home-dw-proj" / "memory"
    for rel in ("MEMORY.md", "user_role.md", "sub/deep.md"):
        path = projects / rel
        rc, out, err = run_hook(
            write_payload(path, "Decided on 2026-03-01.\n"), home=tmp_path
        )
        assert (rc, out, err) == (0, "", ""), rel


def test_md_anywhere_in_claude_dir_is_exempt(tmp_path):
    claude = tmp_path / ".claude"
    for path in (
        claude / "CLAUDE.md",
        claude / "rules" / "style.md",
        claude / "projects" / "-home-dw-proj" / "notes.md",
        claude / "memory" / "x.md",
    ):
        rc, out, err = run_hook(
            write_payload(path, "Decided on 2026-03-01.\n"), home=tmp_path
        )
        assert (rc, out, err) == (0, "", ""), path


def test_md_outside_claude_dir_is_still_checked(tmp_path):
    home, other = tmp_path / "home", tmp_path / "other"
    for path in (
        home / ".claude-backup" / "x.md",
        home / "work" / "memory" / "x.md",
        home / ".claude" / ".." / "x.md",
        other / ".claude" / "x.md",
    ):
        rc, _, _ = run_hook(
            write_payload(path, "Decided on 2026-03-01.\n"), home=home
        )
        assert rc == 2, path


def test_symlink_out_of_claude_dir_is_still_checked(tmp_path):
    outside = tmp_path / "docs"
    outside.mkdir()
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "link.md").symlink_to(outside / "real.md")
    rc, _, _ = run_hook(
        write_payload(claude / "link.md", "Decided on 2026-03-01.\n"), home=tmp_path
    )
    assert rc == 2


# --- the index: two hops -----------------------------------------------------


def test_doc_linked_from_a_linked_subfolder_readme_is_indexed(tmp_path):
    docs = docs_repo(tmp_path, "- [Guides](guides/README.md)\n")
    (docs / "guides" / "README.md").write_text("- [Setup](setup.md)\n")
    assert lint(tmp_path, "docs/guides/setup.md", "# setup\n") == (0, "", "")


def test_doc_linked_from_any_linked_doc_is_indexed(tmp_path):
    docs = docs_repo(tmp_path, "- [Overview](architecture/overview.md)\n")
    (docs / "architecture").mkdir()
    (docs / "architecture" / "overview.md").write_text(
        "See [storage](../guides/storage.md).\n"
    )
    assert lint(tmp_path, "docs/guides/storage.md", "# storage\n") == (0, "", "")


def test_three_hops_is_not_indexed(tmp_path):
    docs = docs_repo(tmp_path, "- [A](guides/a.md)\n")
    (docs / "guides" / "a.md").write_text("[B](b.md)\n")
    (docs / "guides" / "b.md").write_text("[C](c.md)\n")
    (docs / "guides" / "c.md").write_text("# c\n")
    assert lint(tmp_path, "docs/guides/b.md", "[C](c.md)\n")[0] == 0
    rc, _, err = lint(tmp_path, "docs/guides/c.md", "# c\n")
    assert rc == 2 and "[docs-index] guides/c.md" in err


def test_links_in_code_do_not_make_a_second_hop(tmp_path):
    docs = docs_repo(tmp_path, "- [A](guides/a.md)\n")
    (docs / "guides" / "a.md").write_text("```\n[B](b.md)\n```\n`[B](b.md)`\n")
    assert lint(tmp_path, "docs/guides/b.md", "# b\n")[0] == 2


def test_index_with_cycles_and_dead_links_terminates(tmp_path):
    docs = docs_repo(
        tmp_path,
        "- [A](guides/a.md) [gone](guides/gone.md) [dir](guides/) [x](x.png)\n",
    )
    (docs / "guides" / "a.md").write_text(
        "[Index](../README.md) [self](a.md) [B](b.md)\n"
    )
    assert lint(tmp_path, "docs/guides/b.md", "# b\n")[0] == 0
    assert lint(tmp_path, "docs/guides/c.md", "# c\n")[0] == 2


# --- footnotes ---------------------------------------------------------------


def test_footnote_definitions_are_not_links(tmp_path):
    assert lint(
        tmp_path,
        "a.md",
        "Text[^1] and more[^note].\n\n[^1]: A note.\n[^note]: See x.\n",
    ) == (0, "", "")


def test_reference_definitions_are_still_checked(tmp_path):
    rc, _, err = lint(tmp_path, "a.md", "[^1]: A note.\n[ref]: nope.md\n")
    assert rc == 2
    assert "L2 [broken-link] nope.md" in err and "L1" not in err


# --- which repository is this one --------------------------------------------


def add_remote(path, name, url):
    subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)


def flagged(tmp_path, *links):
    return [link for link in links if lint(tmp_path, "a.md", link + "\n")[0] == 2]


def test_gitlab_subgroup_origin(tmp_path):
    init_repo(tmp_path, "git@gitlab.com:Group/Sub/widgets.git")
    assert not flagged(
        tmp_path,
        "https://gitlab.com/group/sub/widgets",
        "https://gitlab.com/group/sub/widgets.git",
        "https://gitlab.com/Group/Sub/Widgets/-/issues/3",
        "[w](https://gitlab.com/group/sub/widgets/-/blob/main/x.md)",
    )
    other = (
        "https://gitlab.com/group/sub/other",
        "https://gitlab.com/group/widgets",
        "https://gitlab.com/other/sub/widgets",
        "https://gitlab.com/group/sub/widgets-extra",
    )
    assert flagged(tmp_path, *other) == list(other)


def test_gitlab_subgroup_origin_spelled_as_a_url(tmp_path):
    init_repo(tmp_path, "https://gitlab.com/group/sub/widgets.git")
    assert not flagged(
        tmp_path, "https://gitlab.com/group/sub/widgets/-/merge_requests/2"
    )
    assert flagged(tmp_path, "https://gitlab.com/group/sub/lib")


def test_upstream_remote_counts_as_this_repository(tmp_path):
    init_repo(tmp_path)
    add_remote(tmp_path, "upstream", "https://github.com/orig/widgets.git")
    assert not flagged(
        tmp_path,
        "https://github.com/orig/widgets/pull/7",
        "https://github.com/acme/widgets",
    )
    assert flagged(tmp_path, "https://github.com/other/lib")


def test_upstream_alone_is_enough(tmp_path):
    init_repo(tmp_path, origin=None)
    add_remote(tmp_path, "upstream", "git@github.com:orig/widgets.git")
    assert not flagged(tmp_path, "https://github.com/orig/widgets")


def test_other_remote_names_do_not_count(tmp_path):
    init_repo(tmp_path)
    add_remote(tmp_path, "fork", "https://github.com/me/widgets.git")
    assert flagged(tmp_path, "https://github.com/me/widgets")


def test_ssh_host_alias_in_origin_does_not_matter(tmp_path):
    init_repo(tmp_path, "git@github-work:acme/widgets.git")
    assert not flagged(tmp_path, "https://github.com/acme/widgets")


def test_deep_links_into_this_repository_are_fine_but_a_longer_name_is_not(tmp_path):
    init_repo(tmp_path)
    assert not flagged(
        tmp_path,
        "https://github.com/acme/widgets/blob/main/docs/x.md#L3",
        "https://github.com/acme/widgets/actions/workflows/ci.yml/badge.svg",
        "https://github.com/acme/widgets?tab=readme",
        "(see https://github.com/acme/widgets).",
    )
    assert flagged(
        tmp_path,
        "https://github.com/acme/widgets-extra",
        "https://github.com/acme/widget",
    )


def test_github_pages_that_are_not_repositories_are_skipped(tmp_path):
    init_repo(tmp_path)
    assert not flagged(
        tmp_path,
        "https://github.com/settings/profile",
        "https://github.com/marketplace/actions/checkout",
        "https://github.com/orgs/acme/people",
        "https://github.com/features/actions",
        "https://github.com/topics/python",
        "https://github.com/sponsors/someone",
        "https://github.com/pricing/plans",
        "https://github.com/apps/dependabot",
        "https://github.com/login/oauth",
        "https://github.com/explore/all",
        "https://github.com/site/terms",
        "https://github.com/about/careers",
        "https://github.com/notifications/subscriptions",
        "https://github.com/Settings/profile",
    )
    assert flagged(
        tmp_path,
        "https://github.com/settingsx/tool",
        "https://gitlab.com/settings/tool",
    )


def test_a_link_to_an_owner_alone_is_not_a_repository(tmp_path):
    init_repo(tmp_path)
    assert not flagged(tmp_path, "https://github.com/acme", "https://github.com/acme/")


# --- report size -------------------------------------------------------------


def test_long_lines_are_clipped_in_the_report(tmp_path):
    line = "It was previously " + "x" * 5000 + "."
    rc, _, err = lint(tmp_path, "a.md", line + "\n")
    assert rc == 2
    row = next(ln for ln in err.splitlines() if ln.startswith("L1"))
    assert row.startswith('L1 [historic-state] "It was previously ')
    assert '..." contains "previously"' in row
    assert len(row) < 300


def test_long_link_destinations_are_clipped_in_the_report(tmp_path):
    rc, _, err = lint(tmp_path, "a.md", "[a](" + "p" * 3000 + ".md)\n")
    assert rc == 2
    assert max(len(ln) for ln in err.splitlines()) < 400


def test_many_findings_on_one_line_are_summarised(tmp_path):
    rc, _, err = lint(
        tmp_path, "a.md", " ".join(f"[l](m{i}.md)" for i in range(30)) + "\n"
    )
    assert rc == 2
    [row] = [ln for ln in err.splitlines() if ln.startswith("L1")]
    assert "m0.md, m1.md, m2.md, m3.md, m4.md and 25 more" in row


@needs_rlimit
def test_one_long_line_with_thousands_of_findings_stays_within_memory(tmp_path):
    # 6000 findings on an 80 KB line: a finding that kept its line would hold
    # 480 MB between them
    text = "previously [a](missing.md) " * 3000
    started = time.monotonic()
    rc, _, err = lint(tmp_path, "a.md", text + "\n", memory=True)
    assert rc == 2, err
    assert time.monotonic() - started < 10
    assert len(err) < 3000


@needs_rlimit
def test_thousands_of_lines_with_findings_stop_at_a_full_report(tmp_path):
    text = "It was previously fine. [a](missing.md) https://github.com/o/r\n" * 4000
    started = time.monotonic()
    rc, _, err = lint(tmp_path, "a.md", text, memory=True)
    assert rc == 2, err
    assert time.monotonic() - started < 10
    assert len(err.splitlines()) <= docs_lint.MAX_LISTED + 3
    assert "... and more findings" in err


@needs_rlimit
def test_a_large_file_without_findings_stays_within_memory(tmp_path):
    rc, out, err = lint(tmp_path, "a.md", "Plain current text.\n" * 20000, memory=True)
    assert (rc, out, err) == (0, "", "")


def test_collection_stops_at_the_first_finding_past_a_full_report():
    consumed = []

    def stream():
        for i in range(10_000):
            consumed.append(i)
            yield docs_lint.Finding("historic-state", i + 1, 0, 0, "x")

    kept = docs_lint.collect(stream(), lambda f: True)
    assert len(kept) == len(consumed) == docs_lint.MAX_LISTED + 1


def test_collection_stops_at_a_limit_for_findings_on_one_line():
    consumed = []

    def stream():
        for i in range(10_000):
            consumed.append(i)
            yield docs_lint.Finding("historic-state", 1, i, i + 1, f"d{i}")

    kept = docs_lint.collect(stream(), lambda f: True)
    assert len(kept) == len(consumed) == docs_lint.MAX_COLLECTED


def test_findings_that_are_filtered_out_do_not_use_up_the_collection():
    stream = (
        docs_lint.Finding("historic-state", i + 1, 0, 0, "x") for i in range(1000)
    )
    kept = docs_lint.collect(stream, lambda f: f.line > 900)
    assert [f.line for f in kept][:2] == [901, 902]
    assert len(kept) == docs_lint.MAX_LISTED + 1


def test_old_findings_do_not_hide_the_one_an_edit_added(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("It was previously X.\n" * 100 + "It was recently Y.\n")
    rc, _, err = run_hook(edit_payload(target, "It was Y.", "It was recently Y."))
    assert rc == 2
    assert 'L101 [historic-state] "It was recently Y." contains "recently"' in err
    assert "previously" not in err


def test_old_findings_do_not_hide_the_one_a_patch_added(tmp_path):
    (tmp_path / "a.md").write_text(
        "It was previously X.\n" * 100 + "It was recently Y.\n"
    )
    patch = "*** Begin Patch\n*** Update File: a.md\n@@\n+It was recently Y.\n*** End Patch\n"
    rc, _, err = run_hook(patch_payload(tmp_path, patch))
    assert rc == 2
    assert "L101 [historic-state]" in err and "previously" not in err


def test_each_kind_is_collected_on_its_own(tmp_path):
    lines = [f"It was previously X. [a](m{i}.md)" for i in range(30)]
    rc, _, err = lint(tmp_path, "a.md", "\n".join(lines) + "\n")
    assert rc == 2
    assert "[historic-state]" in err and "[broken-link]" in err


def test_the_report_shows_the_text_around_the_match(tmp_path):
    line = "x " * 500 + "It was previously done. " + "y " * 500
    rc, _, err = lint(tmp_path, "a.md", line + "\n")
    assert rc == 2
    [row] = [ln for ln in err.splitlines() if ln.startswith("L1")]
    assert row.startswith('L1 [historic-state] "...')
    assert "It was previously done." in row
    assert row.endswith('..." contains "previously"')
    assert len(row) < 300


def test_lines_are_trimmed_and_windowed_without_copying_them():
    text = "  first  \n\n\t" + "a" * 500 + "\nlast"
    lines = docs_lint.line_index(text)
    assert lines(2) == (1, "first")
    assert lines(513) == (4, "last")
    # In the middle of a long line the window has both ends cut
    row, window = lines(262)
    assert row == 3
    assert window == "..." + "a" * docs_lint.WIDTH + "..."
    # Near an end only the other side is cut
    assert lines(12)[1] == "a" * docs_lint.WIDTH + "..."
    assert lines(511)[1] == "..." + "a" * docs_lint.WIDTH


def test_patch_lines_longer_than_the_clip_still_match(tmp_path):
    (tmp_path / "a.md").write_text("old\n" + "It was previously " + "x" * 500 + "\n")
    patch = (
        "*** Begin Patch\n*** Update File: a.md\n@@\n+It was previously "
        + "x" * 500
        + "\n*** End Patch\n"
    )
    rc, _, err = run_hook(patch_payload(tmp_path, patch))
    assert rc == 2 and "[historic-state]" in err


# --- patch headers -----------------------------------------------------------


def test_apply_patch_headers_may_be_indented(tmp_path):
    (tmp_path / "a.md").write_text("It was previously X.\n")
    (tmp_path / "b.md").write_text("Formerly Y.\n")
    patch = (
        "*** Begin Patch\n  *** Update File: a.md\n@@\n+It was previously X.\n"
        "\t*** Add File: b.md\n+Formerly Y.\n*** End Patch\n"
    )
    rc, _, err = run_hook(patch_payload(tmp_path, patch))
    assert rc == 2
    assert str(tmp_path / "a.md") in err and str(tmp_path / "b.md") in err


def test_annotations_are_not_evaluated_at_import():
    # `X | None` annotations raise at import on an old Python without this, and
    # an import error exits 1 where a hook must exit 0
    body = [
        n
        for n in ast.parse(HOOK.read_text()).body
        if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
    ]
    assert isinstance(body[0], ast.ImportFrom)
    assert body[0].module == "__future__"
    assert [a.name for a in body[0].names] == ["annotations"]
