#!/usr/bin/env python3
"""Benchmark the claudisms-check.py hook. Prints timings, asserts nothing.

Run: python3 tests/bench_claudisms_check.py
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import timeit
from pathlib import Path

ROOT = Path(__file__).parent.parent
HOOK_DIR = ROOT / "dot_claude/hooks"
HOOK = HOOK_DIR / "executable_claudisms-check.py"
RULES_JSON = HOOK_DIR / "claudisms.json"
DOC_BYTES = 100_000


def load_module():
    spec = importlib.util.spec_from_file_location("claudisms_check", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_document():
    parts = [
        path.read_text()
        for path in sorted(ROOT.rglob("*.md"))
        if ".git" not in path.parts
    ]
    doc = "\n".join(parts)
    while len(doc) < DOC_BYTES:
        doc += "\n" + doc
    return doc[:DOC_BYTES]


def time_subprocess(payload, repeat=5):
    def run():
        subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
        )

    return min(timeit.repeat(run, number=1, repeat=repeat))


def report(label, seconds):
    print(f"{label:<48}{seconds * 1000:9.2f} ms")


def main():
    module = load_module()
    doc = build_document()

    report(
        "cold subprocess, non-.md path (every Edit/Write)",
        time_subprocess({"tool_input": {"file_path": "x.py", "content": "x"}}),
    )
    report(
        "cold subprocess, small clean .md",
        time_subprocess({"tool_input": {"file_path": "x.md", "content": "# Hi\n"}}),
    )
    report(
        "cold subprocess, 100 KB .md",
        time_subprocess({"tool_input": {"file_path": "x.md", "content": doc}}, 3),
    )

    # An Edit scans the whole file on disk twice (before and after the edit)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "big.md"
        target.write_text(doc + "\nThe edited sentence.\n")
        edit = {
            "tool_input": {
                "file_path": str(target),
                "old_string": "The original sentence.",
                "new_string": "The edited sentence.",
            }
        }
        report("cold subprocess, Edit in a 100 KB .md", time_subprocess(edit, 3))

    report(
        "load_rules (parse + compile)",
        min(timeit.repeat(lambda: module.load_rules(RULES_JSON), number=1, repeat=5)),
    )

    rules = module.load_rules(RULES_JSON)
    small = doc[:3000]
    report("find, 3 KB document", min(timeit.repeat(lambda: module.find(small, rules), number=3, repeat=5)) / 3)
    report("find, 100 KB document", min(timeit.repeat(lambda: module.find(doc, rules), number=1, repeat=3)))
    report("mask_code, 100 KB document", min(timeit.repeat(lambda: module.mask_code(doc), number=1, repeat=3)))
    print(f"({len(doc)} chars, {len(rules)} rules, {len(module.find(doc, rules))} hits)")


if __name__ == "__main__":
    main()
