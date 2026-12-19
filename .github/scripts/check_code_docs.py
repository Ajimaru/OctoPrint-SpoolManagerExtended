"""Report code that the wiki's Code Reference would show without documentation.

Uses the file selection of build_wiki.py, so it checks exactly what the generator
renders:

- Python: every module, public class and public function or method (of a public
  class) needs a docstring.
- JavaScript: every file needs a leading JSDoc header, and every named function,
  class and method needs a JSDoc block. Anonymous callbacks passed as object
  properties (``key: function``, ajax ``success``, knockout ``read``/``write``, ...)
  are exempt.

    python .github/scripts/check_code_docs.py [FILE ...]

Without files, all files of the plugin are checked. Files the generator skips are
ignored. Exits with 1 if anything is missing.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_wiki  # noqa: E402

ROOT = build_wiki.ROOT

# Calls and keywords that the generator's member pattern also matches.
NOT_SYMBOLS = {"$", "if", "for", "while", "switch", "catch", "function", "return"}
# Option callbacks that are passed on, not looked up.
CALLBACKS = {
    "always",
    "beforeSend",
    "callback",
    "click",
    "comparator",
    "complete",
    "error",
    "fail",
    "formatter",
    "handler",
    "labelFormatter",
    "oncancel",
    "onproceed",
    "read",
    "sorter",
    "success",
    "then",
    "tickFormatter",
    "ticks",
    "value",
    "write",
}
OBJECT_PROPERTY = re.compile(r"^\s*[\w$]+\s*:")
COMMENT_OR_STRING = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


def is_public(name: str) -> bool:
    """Return whether a Python name is public (no leading underscore)."""
    return not name.startswith("_")


def check_python(path: Path) -> list[tuple[int, str]]:
    """Return the line and name of every undocumented public Python symbol."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing = []
    if not ast.get_docstring(tree):
        missing.append((1, "module"))
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in tree.body:
        if isinstance(node, functions) and is_public(node.name):
            if not ast.get_docstring(node):
                missing.append((node.lineno, f"function {node.name}"))
        if isinstance(node, ast.ClassDef) and is_public(node.name):
            if not ast.get_docstring(node):
                missing.append((node.lineno, f"class {node.name}"))
            for member in node.body:
                if (
                    isinstance(member, functions)
                    and is_public(member.name)
                    and not ast.get_docstring(member)
                ):
                    missing.append((member.lineno, f"method {node.name}.{member.name}"))
    return missing


def has_header(text: str) -> bool:
    """Return whether a JS file starts with a JSDoc block, as the generator wants."""
    match = build_wiki.JSDOC.search(text)
    if not match:
        return False
    before = COMMENT_OR_STRING.sub("", text[: match.start()])
    return not before.strip().strip("'\";").replace("use strict", "")


def has_jsdoc_above(lines: list[str], index: int) -> bool:
    """Return whether a JSDoc block ends right above line ``index``."""
    above = index - 1
    while above >= 0 and (
        not lines[above].strip() or lines[above].strip().startswith("// eslint-")
    ):
        above -= 1
    if above < 0 or not lines[above].strip().endswith("*/"):
        return False
    while above >= 0 and "/*" not in lines[above]:
        above -= 1
    return above >= 0 and "/**" in lines[above]


def check_javascript(path: Path) -> list[tuple[int, str]]:
    """Return the line and name of every undocumented JS symbol."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    missing = []
    if not has_header(text):
        missing.append((1, "file header"))
    for index, line in enumerate(lines):
        symbol = build_wiki.js_symbol(line)
        if symbol is None:
            continue
        kind, name = symbol
        if kind not in ("function", "class", "member"):
            continue
        base = name.split("(")[0]
        params = name[len(base) :]
        if base in NOT_SYMBOLS or "function" in params or "=>" in params:
            continue
        if kind == "member" and (base in CALLBACKS or OBJECT_PROPERTY.match(line)):
            continue
        if not has_jsdoc_above(lines, index):
            missing.append((index + 1, f"{kind} {base}"))
    return missing


def main(argv: list[str]) -> int:
    """Check the given files, or all rendered files, and print what is missing."""
    rendered = {p.resolve(): check_python for p in build_wiki.python_files()}
    rendered.update({p.resolve(): check_javascript for p in build_wiki.js_files()})
    if argv:
        paths = [Path(arg).resolve() for arg in argv]
        selected = [p for p in paths if p in rendered]
    else:
        selected = sorted(rendered)
    count = 0
    for path in selected:
        for line, what in rendered[path](path):
            print(f"{path.relative_to(ROOT).as_posix()}:{line}: missing doc: {what}")
            count += 1
    if count:
        print(
            f"\n{count} symbol(s) without docstring/JSDoc; the wiki's Code Reference "
            "would show them undocumented."
        )
    return 1 if count else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
