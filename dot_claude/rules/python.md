---
paths:
  - "**/*.py"
  - "**/*.pyi"
  - "**/pyproject.toml"
  - "**/uv.lock"
  - "**/requirements*.txt"
---

# Python development rules

* Use `uv` for interpreters, environments and dependencies, not `pip`, `venv`, `pipx` or `poetry`
* Run code, tests and tools in the project environment: `uv run pytest`, `uv run python script.py`
* Change dependencies with `uv add` / `uv remove` (`--dev` for test and lint tools) so `uv.lock` stays in sync; commit `uv.lock`
* Run one-off tools with `uvx <tool>` instead of installing them
* A standalone script with third-party dependencies declares them inline (PEP 723, `uv add --script`) and runs with `uv run script.py`
