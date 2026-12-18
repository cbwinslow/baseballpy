"""Every `import` line in the README's Python examples must work, so the docs cannot drift from the code."""

from __future__ import annotations

import importlib
import importlib.util
import re
from pathlib import Path

import pytest

README = Path(__file__).resolve().parents[1] / "README.md"
IMPORT_LINE = re.compile(
    r"^(?:from\s+(?P<mod>[\w.]+)\s+import\s+(?P<names>.+)|import\s+(?P<plain>[\w.]+))"
)


def _readme_imports() -> list[str]:
    text = README.read_text(encoding="utf-8")
    lines: list[str] = []
    for block in re.findall(r"```python\n(.*?)```", text, flags=re.DOTALL):
        for raw in block.splitlines():
            line = raw.strip()
            if line.startswith(("from baseballpy", "import baseballpy")):
                lines.append(line)
    return sorted(set(lines))


@pytest.mark.parametrize("line", _readme_imports())
def test_readme_import_works(line: str) -> None:
    match = IMPORT_LINE.match(line)
    assert match is not None, line
    if match["plain"]:
        importlib.import_module(match["plain"].split(" as ")[0])
        return
    module = importlib.import_module(match["mod"])
    for item in match["names"].split(","):
        name = item.strip().split(" as ")[0].strip()
        assert hasattr(module, name) or importlib.util.find_spec(f"{match['mod']}.{name}"), line
