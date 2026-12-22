#!/usr/bin/env python3
"""Benchmark the docs-lint.py hook. Prints timings, asserts nothing.

Run: python3 tests/bench_docs_lint.py
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import timeit
from pathlib import Path

ROOT = Path(__file__).parent.parent
HOOK = ROOT / "dot_claude/hooks/executable_docs-lint.py"
DOC_BYTES = 100_000


def load_module():
    spec = importlib.util.spec_from_file_location("docs_lint", HOOK)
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

    with tempfile.TemporaryDirectory() as tmp:
        # An external link makes the hook ask git for `origin`, the one
        # subprocess it can spawn
        linked = {
            "tool_input": {
                "file_path": str(Path(tmp) / "x.md"),
                "content": "[a](https://github.com/o/r)\n",
            }
        }
        report("cold subprocess, one repository link", time_subprocess(linked))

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

    # Many findings: every line has a history phrase, a broken link and a link
    # to another repository, so grouping and reporting are exercised
    many = "It was previously fine. [a](missing.md) https://github.com/o/r\n" * 1500
    many_payload = {"tool_input": {"file_path": "x.md", "content": many}}
    report(
        "cold subprocess, 4500 findings (reporting)", time_subprocess(many_payload, 3)
    )
    # The same findings on one line, as in minified output
    one_line = "previously [a](missing.md) " * 4000 + "\n"
    one_line_payload = {"tool_input": {"file_path": "x.md", "content": one_line}}
    report(
        "cold subprocess, 8000 findings on one line",
        time_subprocess(one_line_payload, 3),
    )

    def locate(text):
        return module.line_index(text)

    def prose(text):
        return list(module.historic_findings(text, locate(text)))

    def links(text):
        return list(module.link_findings(text, ROOT / "x.md", locate(text), frozenset))

    def whole_check(text):
        change = module.Change(ROOT / "x.md", text, text)
        findings = module.check(change, frozenset)
        return module.format_report(change, findings)

    small = doc[:3000]
    report(
        "historic_findings, 3 KB document",
        min(timeit.repeat(lambda: prose(small), number=3, repeat=5)) / 3,
    )
    report(
        "historic_findings, 100 KB document",
        min(timeit.repeat(lambda: prose(doc), number=1, repeat=3)),
    )
    report(
        "link_findings, 100 KB document",
        min(timeit.repeat(lambda: links(doc), number=1, repeat=3)),
    )
    report(
        "mask_code_only, 100 KB document",
        min(timeit.repeat(lambda: module.mask_code_only(doc), number=1, repeat=3)),
    )
    report(
        "check + format_report, 4500 findings",
        min(timeit.repeat(lambda: whole_check(many), number=1, repeat=3)),
    )
    report(
        "check + format_report, 8000 on one line",
        min(timeit.repeat(lambda: whole_check(one_line), number=1, repeat=3)),
    )
    print(
        f"({len(doc)} chars, {len(prose(doc))} historic hits, "
        f"{len(links(doc))} link hits)"
    )


if __name__ == "__main__":
    main()
