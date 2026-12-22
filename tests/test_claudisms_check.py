#!/usr/bin/env python3
"""Tests for the claudisms-check.py PostToolUse hook."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOOK_DIR = Path(__file__).parent.parent / "dot_claude/hooks"
HOOK = HOOK_DIR / "executable_claudisms-check.py"
RULES_JSON = HOOK_DIR / "claudisms.json"

_spec = importlib.util.spec_from_file_location("claudisms_check", HOOK)
claudisms_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(claudisms_check)

RULES = claudisms_check.load_rules(RULES_JSON)
TERMS = json.loads(RULES_JSON.read_text())["terms"]


def run_hook(
    payload, hook: Path = HOOK, stdin: str | None = None, home: Path | None = None
):
    # The hook resolves ~/.claude from the home directory
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home)) if home else None
    result = subprocess.run(
        [sys.executable, str(hook)],
        input=stdin if stdin is not None else json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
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


def aliases_found(text):
    return [h.rule.alias for h in claudisms_check.find(text, RULES)]


# --- end to end ------------------------------------------------------------


def test_non_md_path_is_ignored(tmp_path):
    rc, out, err = run_hook(write_payload(tmp_path / "a.py", "We delve into it"))
    assert (rc, out, err) == (0, "", "")


def test_clean_md_write_passes(tmp_path):
    rc, out, err = run_hook(
        write_payload(tmp_path / "a.md", "# Title\n\nPlain text.\n")
    )
    assert (rc, out, err) == (0, "", "")


def test_write_with_claudism_exits_2_and_reports(tmp_path):
    content = "# Title\n\nSome intro.\nWe delve into it.\n"
    rc, _, err = run_hook(write_payload(tmp_path / "a.md", content))

    assert rc == 2
    assert 'L4: "We delve into it." contains "delve"' in err


def test_report_has_only_location_and_instruction(tmp_path):
    rc, _, err = run_hook(write_payload(tmp_path / "a.md", "We delve into it.\n"))
    assert rc == 2
    assert err.splitlines() == [
        f"Claudisms found in {tmp_path / 'a.md'}:",
        'L1: "We delve into it." contains "delve"',
        "Rewrite these lines. Keep a flagged word only if it is used in its "
        "literal sense, not as a rhetorical device.",
    ]


def test_report_quotes_matched_text_as_written(tmp_path):
    content = "A — B. It’s  worth noting that DELVE\nand paradigm\nshift.\n"
    rc, _, err = run_hook(write_payload(tmp_path / "a.md", content))
    assert rc == 2
    assert 'L1: "A — B. It’s  worth noting that DELVE" contains "—", ' in err
    assert '"It’s worth noting that", "DELVE"' in err
    assert 'L2: "and paradigm" contains "paradigm shift"' in err


def test_phrases_on_one_line_are_reported_together_once(tmp_path):
    rc, _, err = run_hook(
        write_payload(tmp_path / "a.md", "delve delve load-bearing\n")
    )
    assert rc == 2
    assert 'L1: "delve delve load-bearing" contains "delve", "load-bearing"' in err


def test_missing_md_extension_case(tmp_path):
    rc, _, _ = run_hook(write_payload(tmp_path / "A.MD", "We delve"))
    assert rc == 2


def test_plan_file_write_is_exempt(tmp_path):
    plan = tmp_path / ".claude" / "plans" / "sunny-mango.md"
    rc, out, err = run_hook(write_payload(plan, "We delve into it.\n"), home=tmp_path)
    assert (rc, out, err) == (0, "", "")


def test_plan_file_edit_is_exempt(tmp_path):
    plan = tmp_path / ".claude" / "plans" / "sunny-mango.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("We delve into it.\n")
    rc, out, err = run_hook(
        edit_payload(plan, "Plan.", "We delve into it."), home=tmp_path
    )
    assert (rc, out, err) == (0, "", "")


def test_md_anywhere_in_claude_dir_is_exempt(tmp_path):
    for name in (
        "CLAUDE.md",
        "rules/style.md",
        "plans-archive/old.md",
        "projects/x/memory/MEMORY.md",
    ):
        path = tmp_path / ".claude" / name
        rc, out, err = run_hook(
            write_payload(path, "We delve into it.\n"), home=tmp_path
        )
        assert (rc, out, err) == (0, "", ""), name


def test_lookalike_sibling_of_claude_dir_is_still_checked(tmp_path):
    path = tmp_path / ".claude-backup" / "CLAUDE.md"
    rc, _, _ = run_hook(write_payload(path, "We delve into it.\n"), home=tmp_path)
    assert rc == 2


def test_claude_directory_of_another_home_is_still_checked(tmp_path):
    home, other = tmp_path / "home", tmp_path / "other"
    path = other / ".claude" / "CLAUDE.md"
    rc, _, _ = run_hook(write_payload(path, "We delve into it.\n"), home=home)
    assert rc == 2


def test_dotdot_out_of_claude_dir_is_still_checked(tmp_path):
    escaped = tmp_path / ".claude" / ".." / "notes.md"
    rc, _, _ = run_hook(write_payload(escaped, "We delve into it.\n"), home=tmp_path)
    assert rc == 2


def test_symlink_out_of_claude_dir_is_still_checked(tmp_path):
    outside = tmp_path / "docs"
    outside.mkdir()
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "link.md").symlink_to(outside / "real.md")
    rc, _, _ = run_hook(
        write_payload(claude / "link.md", "We delve into it.\n"), home=tmp_path
    )
    assert rc == 2


def test_malformed_stdin_exits_0():
    assert run_hook(None, stdin="not json")[0] == 0
    assert run_hook(None, stdin="")[0] == 0
    assert run_hook(None, stdin="[]")[0] == 0
    assert run_hook({"tool_input": None})[0] == 0
    assert run_hook({"tool_input": {"file_path": "x.md", "content": 5}})[0] == 0


def test_missing_target_file_on_edit_exits_0_without_hits(tmp_path):
    rc, _, _ = run_hook(edit_payload(tmp_path / "gone.md", "a", "b"))
    assert rc == 0


def test_missing_rules_file_exits_0(tmp_path):
    lone_hook = tmp_path / "hook.py"
    shutil.copy(HOOK, lone_hook)
    rc, out, err = run_hook(write_payload(tmp_path / "a.md", "We delve"), lone_hook)
    assert (rc, out, err) == (0, "", "")


def test_edit_unchanged_claudism_not_flagged(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("We delve into it. Also bar.\n")
    rc, _, _ = run_hook(
        edit_payload(
            target, "We delve into it. Also foo.", "We delve into it. Also bar."
        )
    )
    assert rc == 0


def test_edit_new_claudism_flagged_with_file_line_numbers(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("one\ntwo\nthree\nWe delve into it\n")
    rc, _, err = run_hook(edit_payload(target, "four", "We delve into it"))
    assert rc == 2
    assert 'L4: "We delve into it" contains "delve"' in err


def test_edit_second_occurrence_flagged(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("delve once. delve twice.\n")
    rc, _, err = run_hook(
        edit_payload(target, "delve once.", "delve once. delve twice.")
    )
    assert rc == 2


def test_edit_snippet_fallback_when_new_string_not_in_file(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("reformatted by prettier\n")
    rc, _, err = run_hook(edit_payload(target, "x", "a\nWe delve"))
    assert rc == 2
    assert 'L2: "We delve" contains "delve"' in err
    assert "snippet" in err


def test_edit_that_duplicates_earlier_text_falls_back_to_snippet(tmp_path):
    # The edited occurrence cannot be told from the earlier one, so a file line
    # number would be a guess
    target = tmp_path / "a.md"
    target.write_text("We delve.\n" + "filler\n" * 18 + "We delve.\n")
    rc, _, err = run_hook(edit_payload(target, "x", "We delve."))
    assert rc == 2
    assert 'L1: "We delve." contains "delve"' in err
    assert "snippet" in err


def test_edit_reports_only_hits_in_the_edited_region(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("We delve here.\nfiller\nWe delve there.\n")
    rc, _, err = run_hook(edit_payload(target, "We look there.", "We delve there."))
    assert rc == 2
    assert 'L3: "We delve there." contains "delve"' in err
    assert "We delve here." not in err


def test_edit_forming_a_phrase_across_its_boundary_is_flagged(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("It's worth noting that x.\n")
    rc, _, err = run_hook(edit_payload(target, "BAD", "noting that"))
    assert rc == 2
    assert 'L1: "It\'s worth noting that x." contains "It\'s worth noting that"' in err


def test_edit_keeping_an_old_hit_reports_only_the_added_one(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("delve old\nplain\ndelve new\n")
    rc, _, err = run_hook(
        edit_payload(target, "delve old\nplain", "delve old\nplain\ndelve new")
    )
    assert rc == 2
    assert 'L3: "delve new" contains "delve"' in err
    assert "delve old" not in err


def test_edit_inside_fenced_block_is_ignored(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("```\nwe delve\n```\n")
    rc, _, _ = run_hook(edit_payload(target, "we x", "we delve"))
    assert rc == 0


def test_findings_are_capped(tmp_path):
    content = "\n".join(f"x — {i}" for i in range(50))
    rc, _, err = run_hook(write_payload(tmp_path / "a.md", content))
    assert rc == 2
    listed = [ln for ln in err.splitlines() if ln.startswith("L")]
    assert len(listed) == claudisms_check.MAX_LISTED
    assert f"... and {50 - claudisms_check.MAX_LISTED} more lines" in err


# --- masking ---------------------------------------------------------------


def test_fenced_code_is_ignored():
    assert aliases_found("```\nwe delve\n```\n") == []
    assert aliases_found("~~~sh\nwe delve\n~~~\n") == []
    assert aliases_found("````\n```\ndelve\n```\n````\n") == []


def test_unclosed_fence_masks_to_end():
    assert aliases_found("```\nwe delve\n") == []


def test_text_after_fence_is_scanned():
    assert aliases_found("```\nx\n```\nwe delve\n") == ["delve"]


def test_inline_code_is_ignored():
    assert aliases_found("the word `delve` is literal") == []
    assert aliases_found("the word ``de`lve delve`` is literal") == []


def test_link_targets_and_urls_are_ignored():
    assert aliases_found("[docs](https://x.test/delve)") == []
    assert aliases_found("see <https://x.test/delve>") == []
    assert aliases_found("see https://x.test/delve now") == []
    # link text is prose and still scanned
    assert aliases_found("[delve](https://x.test)") == ["delve"]


def test_link_destination_with_balanced_parens_is_ignored():
    assert aliases_found("[docs](https://example.test/foo(bar)/delve)") == []
    assert aliases_found("[docs](./foo(bar).md) and delve") == ["delve"]


def test_masked_text_does_not_join_the_words_around_it():
    assert aliases_found("paradigm `unrelated` shift") == []
    assert aliases_found("paradigm\n```\nx\n```\nshift") == []
    assert aliases_found("paradigm https://example.test shift") == []


def test_fence_inside_blockquote_or_list_item_is_ignored():
    assert aliases_found("> ~~~\n> delve\n> ~~~\n") == []
    assert aliases_found("- ~~~\n  delve\n  ~~~\n") == []
    assert aliases_found("1. ~~~sh\n   delve\n   ~~~\n") == []
    assert aliases_found("> ~~~\n> x\n> ~~~\n> delve\n") == ["delve"]


def test_reference_definition_is_ignored():
    assert aliases_found("[docs]: /foo/delve\n") == []
    assert aliases_found('[docs]: /foo "a title"\ndelve\n') == ["delve"]


def test_closing_fence_must_repeat_the_opening_character():
    assert aliases_found("~~~\nx\n~~~`\ndelve\n~~~\n") == []
    assert aliases_found("~~~\nx\n~~~\ndelve\n") == ["delve"]


def test_crlf_line_endings():
    assert aliases_found("```\r\nx\r\n```\r\ndelve\r\n") == ["delve"]
    # a blank line ends an inline code span, also when it is CRLF
    assert aliases_found("x `a\r\n\r\ndelve `b` y") == ["delve"]


def test_escaped_backticks_do_not_open_inline_code():
    assert aliases_found("\\`delve\\`") == ["delve"]


def test_mask_preserves_length_and_newlines():
    text = "a `b` c\n```\nd\n```\n[l](http://u) e\n"
    masked = claudisms_check.mask_code(text)
    assert len(masked) == len(text)
    assert [i for i, c in enumerate(masked) if c == "\n"] == [
        i for i, c in enumerate(text) if c == "\n"
    ]


# --- matching --------------------------------------------------------------


def test_allowlisted_aliases_not_flagged():
    assert aliases_found("The names are real.") == []
    assert aliases_found("Leave it to the harness.") == []


def test_hyphen_counts_as_part_of_word():
    assert aliases_found("a real-time system") == []
    assert aliases_found("a load-bearing wall") == ["load-bearing"]


def test_case_insensitive_and_curly_quotes():
    assert aliases_found("DELVE") == ["delve"]
    assert aliases_found("It’s worth noting that x") == ["It's worth noting that"]


def test_phrase_wrapped_across_lines():
    assert aliases_found("a paradigm\nshift here") == ["paradigm shift"]


def test_placeholder_words_expand():
    assert "the only X that [verb]" in {r.alias for r in RULES}
    assert aliases_found("the only test that failed") == ["the only X that [verb]"]
    assert aliases_found("this one is yours to decide") == [
        "yours to [keep/own/decide]"
    ]
    assert aliases_found("yours to give") == []


def test_overlap_longest_span_wins():
    hits = claudisms_check.find("the thing I keep coming back to is", RULES)
    assert [h.rule.alias for h in hits] == ["I keep coming back to"]


def test_duplicate_upstream_entries_reported_once():
    # sit-with and sit-with-2 both carry "sit with"
    assert aliases_found("we sit with it") == ["sit with"]


def test_hit_line_numbers():
    hits = claudisms_check.find("a\nb delve\n\nc delve\n", RULES)
    assert [h.line for h in hits] == [2, 4]


def test_em_dash_flagged_en_dash_not():
    assert len(claudisms_check.find("a — b", RULES)) == 1
    assert claudisms_check.find("pages 35–36", RULES) == []


def test_em_dash_in_code_ignored():
    assert claudisms_check.find("`a — b`", RULES) == []


def test_staccato_negation():
    hits = claudisms_check.find("No bugs. No flakes. Just green.", RULES)
    assert [h.rule.term_id for h in hits] == ["no-x-no-y-just-z-staccato-negation"]
    assert claudisms_check.find("No bugs. Some flakes. Just green.", RULES) == []
    for text in ("no bugs. no flakes. just green.", "NO BUGS. NO FLAKES. JUST GREEN."):
        hits = claudisms_check.find(text, RULES)
        assert [h.rule.term_id for h in hits] == ["no-x-no-y-just-z-staccato-negation"]


def test_added_counts_per_rule():
    same = claudisms_check.added("delve", "delve and more", RULES)
    assert same == []
    # Only the occurrence that was added, not the one that was already there
    more = claudisms_check.added("delve", "delve and delve", RULES)
    assert [h.start for h in more] == [10]
    assert claudisms_check.added("", "delve", RULES) != []


def test_added_limits_hits_to_the_changed_span():
    text = "delve a. delve b."
    hits = claudisms_check.added("delve a.", text, RULES, within=(9, len(text)))
    assert [h.start for h in hits] == [9]


# --- data integrity (catches upstream drift on re-vendor) ------------------


def test_ids_referenced_by_hook_exist_upstream():
    ids = {t["id"] for t in TERMS}
    assert claudisms_check.NON_LEXICAL <= ids
    assert set(claudisms_check.DETECTORS) <= ids
    assert not claudisms_check.NON_LEXICAL & set(claudisms_check.DETECTORS)


def test_allowed_aliases_exist_upstream():
    aliases = {a.lower() for t in TERMS for a in t["aliases"]}
    assert claudisms_check.ALLOWED_ALIASES <= aliases
    assert all(a == a.lower() for a in claudisms_check.ALLOWED_ALIASES)


def test_every_lexical_alias_becomes_a_clean_rule():
    skipped = claudisms_check.NON_LEXICAL | set(claudisms_check.DETECTORS)
    expected = sum(
        1
        for t in TERMS
        if t["id"] not in skipped
        for a in t["aliases"]
        if a.lower() not in claudisms_check.ALLOWED_ALIASES
    )
    lexical = [r for r in RULES if r.term_id not in claudisms_check.DETECTORS]
    assert len(lexical) == expected
    for rule in lexical:
        source = rule.pattern.pattern
        # re.escape turns literal brackets into "\[", so these are leftovers
        assert '"' not in source and "…" not in source, rule.alias
        assert "\\[" not in source and "\\]" not in source, rule.alias


def sample_text(alias):
    """Concrete text that the alias is meant to match."""
    text = alias.translate(claudisms_check.QUOTES).replace("…", "")

    def fill(m):
        options = m.group(1)
        if options is None or options == "verb":
            return "foo"
        return options.split("/")[0].strip()

    return claudisms_check.PLACEHOLDER.sub(fill, text).strip()


def test_every_lexical_alias_matches_its_own_text():
    # Also guards the anchor prefilter: a wrong anchor silently drops a rule
    for rule in RULES:
        if rule.term_id in claudisms_check.DETECTORS:
            continue
        text = sample_text(rule.alias)
        spans = {(h.start, h.end) for h in claudisms_check.find(text, RULES)}
        assert (0, len(text)) in spans, f"{rule.alias!r} does not match {text!r}"


def test_anchor_is_found_in_every_sample():
    for rule in RULES:
        if rule.term_id in claudisms_check.DETECTORS:
            continue
        assert rule.anchor and rule.anchor in sample_text(rule.alias).casefold()
