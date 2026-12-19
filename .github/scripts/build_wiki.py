"""Build the GitHub wiki pages from docs/ and the source code.

Copies every docs/*.md page, points its relative asset links at one commit, turns
links between the pages into wiki links, and writes Code-Reference.md from the
Python docstrings and the JSDoc comments.
The wiki-sync workflow runs it; run it locally to preview the wiki:

    python .github/scripts/build_wiki.py <output-dir> [--sha SHA] [--repo OWNER/NAME]

Prints the names of the written pages, one per line.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {"__pycache__", "test", "tests", "vendor", "translations", "3rdPartySoftware"}

# Relative links from docs/ to the repository's assets/ folder.
ASSET_LINK = re.compile(r"""(?<=[("'])\.\./assets/""")
# Links between docs pages: "Page.md#part" in the repository, "Page#part" in the wiki.
PAGE_LINK = re.compile(r"(?<=\]\()([\w-]+)\.md(?=[#)])")

GOOGLE_SECTION = re.compile(
    r"^(Args|Arguments|Parameters|Params|Keyword Args|Returns|Return|Yields|Raises|"
    r"Attributes|Note|Notes|Example|Examples|Warning|Warnings|See Also|Todo):\s*$"
)
GOOGLE_ENTRY = re.compile(r"^(\*{0,2}[\w.\[\]]+)\s*(?:\(([^)]*)\))?\s*:\s*(.*)$")
REST_FIELD = re.compile(
    r"^:(param|parameter|arg|argument|key|keyword|returns?|rtype|raises?|type)"
    r"(?:\s+([^:]+?))?:\s*(.*)$"
)
LIST_SECTIONS = {
    "Args": "Parameters",
    "Arguments": "Parameters",
    "Parameters": "Parameters",
    "Params": "Parameters",
    "Keyword Args": "Keyword arguments",
    "Attributes": "Attributes",
    "Raises": "Raises",
}


def git(*args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return result.stdout.strip()


def detect_repo() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if repo:
        return repo
    url = git("remote", "get-url", "origin")
    match = re.search(r"github\.com[:/](.+?)(?:\.git)?$", url)
    return match.group(1) if match else ""


def detect_sha() -> str:
    return os.environ.get("GITHUB_SHA", "") or git("rev-parse", "HEAD")


def escape(text: str) -> str:
    """Escape angle brackets outside of code spans."""
    parts = text.split("`")
    for i in range(0, len(parts), 2):
        parts[i] = parts[i].replace("<", "&lt;").replace(">", "&gt;")
    return "`".join(parts)


def anchor(heading: str) -> str:
    """Return the anchor GitHub generates for a heading."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


# --- docs pages -------------------------------------------------------------


def copy_pages(out: Path, repo: str, sha: str) -> list[str]:
    base = f"https://raw.githubusercontent.com/{repo}/{sha}/assets/"
    written = []
    for page in sorted((ROOT / "docs").glob("*.md")):
        text = ASSET_LINK.sub(base, page.read_text(encoding="utf-8"))
        text = PAGE_LINK.sub(r"\1", text)
        (out / page.name).write_text(text, encoding="utf-8")
        written.append(page.name)
    return written


# --- Python docstrings ------------------------------------------------------


def render_list(title: str, lines: list[str]) -> list[str]:
    entries: list[list[str]] = []
    for line in lines:
        if not line.strip():
            continue
        if line[0].isspace() and entries:
            entries[-1].append(line.strip())
            continue
        match = GOOGLE_ENTRY.match(line.strip())
        if match:
            name, kind, desc = match.groups()
            head = f"`{name}`" + (f" ({escape(kind)})" if kind else "")
            entries.append([f"{head}: {escape(desc)}" if desc else head])
        else:
            entries.append([escape(line.strip())])
    out = [f"**{title}**", ""]
    out += ["- " + " ".join(entry) for entry in entries]
    return out + [""]


def render_section(name: str, block: list[str]) -> list[str]:
    lines = textwrap.dedent("\n".join(block)).strip("\n").splitlines()
    if name in LIST_SECTIONS:
        return render_list(LIST_SECTIONS[name], lines)
    if name.startswith("Example"):
        lang = "python" if any(">>>" in line for line in lines) else "text"
        return ["**Example**", "", f"```{lang}", *lines, "```", ""]
    label = {"Return": "Returns"}.get(name, name)
    para: list[str] = []
    bullets: list[str] = []
    for line in (raw.strip() for raw in lines if raw.strip()):
        if re.match(r"^[-*]\s+", line):
            bullets.append(re.sub(r"^[-*]\s+", "", line))
        elif bullets:
            bullets[-1] += " " + line
        else:
            para.append(line)
    out = [f"**{label}:** {escape(' '.join(para))}".rstrip()]
    if bullets:
        out += [""] + [f"- {escape(item)}" for item in bullets]
    return out + [""]


def render_docstring(doc: str) -> str:
    lines = doc.splitlines()
    out: list[str] = []
    fields: dict[str, list[str]] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        section = GOOGLE_SECTION.match(line.strip()) if line[:1] != " " else None
        if section:
            block = []
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i][:1].isspace()):
                block.append(lines[i])
                i += 1
            out += render_section(section.group(1), block)
            continue
        field = REST_FIELD.match(line.strip())
        if field:
            kind, name, desc = field.groups()
            i += 1
            while i < len(lines) and lines[i][:1].isspace() and lines[i].strip():
                desc += " " + lines[i].strip()
                i += 1
            if kind == "type":
                continue
            if kind.startswith("param") or kind in ("arg", "argument", "key", "keyword"):
                name = (name or "").split()[-1] if name else ""
                fields.setdefault("Parameters", []).append(f"{name}: {desc}")
            elif kind.startswith("raise"):
                fields.setdefault("Raises", []).append(f"{name or ''}: {desc}")
            elif kind.startswith("return"):
                fields.setdefault("Returns", []).append(desc)
            continue
        out.append(escape(line))
        i += 1
    for title in ("Parameters", "Raises"):
        if title in fields:
            out += [""] + render_list(title, fields[title])
    if "Returns" in fields:
        out += ["", "**Returns:** " + escape(" ".join(fields["Returns"])), ""]
    return "\n".join(out).strip()


def signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = ast.unparse(node.args)
    args = re.sub(r"^(self|cls)(, )?", "", args)
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{node.name}({args}){returns}"


def routes(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    found = []
    for dec in node.decorator_list:
        func = dec.func if isinstance(dec, ast.Call) else None
        name = getattr(func, "attr", getattr(func, "id", ""))
        if name != "route" or not dec.args:
            continue
        path = (
            ast.literal_eval(dec.args[0])
            if isinstance(dec.args[0], ast.Constant)
            else "?"
        )
        methods = ["GET"]
        for kw in dec.keywords:
            if kw.arg == "methods":
                try:
                    methods = list(ast.literal_eval(kw.value))
                except ValueError:
                    pass
        found.append(f"`{'/'.join(methods)} {path}`")
    return found


def is_public(name: str) -> bool:
    return not name.startswith("_")


def render_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    kinds = [
        ast.unparse(d)
        for d in node.decorator_list
        if ast.unparse(d) in ("staticmethod", "classmethod", "property")
    ]
    prefix = f"_{', '.join(kinds)}_ " if kinds else ""
    out = [f"{prefix}**`{signature(node)}`**", ""]
    route_list = routes(node)
    if route_list:
        out += ["Route: " + ", ".join(route_list), ""]
    doc = ast.get_docstring(node)
    out += [render_docstring(doc) if doc else "_No docstring._", ""]
    return out


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def python_files() -> list[Path]:
    files = []
    for package in sorted(ROOT.glob("octoprint_*/__init__.py")):
        for path in sorted(package.parent.rglob("*.py")):
            if not SKIP_DIRS.intersection(path.relative_to(ROOT).parts):
                files.append(path)
    return files


def render_module(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    doc = ast.get_docstring(tree)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and is_public(n.name)]
    functions = [
        n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and is_public(n.name)
    ]
    if not (doc or classes or functions):
        return []
    out = [f"### `{module_name(path)}`", ""]
    if doc:
        out += [render_docstring(doc), ""]
    for cls in classes:
        bases = ", ".join(f"`{ast.unparse(b)}`" for b in cls.bases)
        out += [f"#### class `{cls.name}`", ""]
        if bases:
            out += [f"Bases: {bases}", ""]
        cls_doc = ast.get_docstring(cls)
        if cls_doc:
            out += [render_docstring(cls_doc), ""]
        methods = [
            n
            for n in cls.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and (is_public(n.name) or (n.name == "__init__" and ast.get_docstring(n)))
        ]
        if methods:
            out += ["<details>", f"<summary>Methods ({len(methods)})</summary>", ""]
            for method in methods:
                out += render_function(method)
            out += ["</details>", ""]
    if functions:
        out += ["#### Functions", "", "<details>"]
        out += [f"<summary>Functions ({len(functions)})</summary>", ""]
        for func in functions:
            out += render_function(func)
        out += ["</details>", ""]
    return out


# --- JSDoc -------------------------------------------------------------------

JSDOC = re.compile(r"/\*\*(.*?)\*/", re.S)
JS_SYMBOLS = [
    (
        re.compile(
            r"^(?:export\s+)?(?:async\s+)?function\s*\*?\s*([\w$]+)\s*\(([^)]*)\)"
        ),
        "function",
    ),
    (re.compile(r"^class\s+([\w$]+)"), "class"),
    (
        re.compile(
            r"^(?:self|this|[\w$]+\.prototype)\.([\w$]+)\s*=\s*(?:async\s+)?"
            r"function\s*[\w$]*\s*\(([^)]*)\)"
        ),
        "member",
    ),
    (
        re.compile(
            r"^(?:self|this)\.([\w$]+)\s*=\s*(?:async\s+)?(?:\(([^)]*)\)|([\w$]+))\s*=>"
        ),
        "member",
    ),
    (re.compile(r"^(?:self|this)\.([\w$]+)\s*="), "property"),
    (
        re.compile(
            r"^([\w$]+(?:\.[\w$]+)*)\s*=\s*(?:async\s+)?function\s*[\w$]*\s*\(([^)]*)\)"
        ),
        "member",
    ),
    (
        re.compile(
            r"^([\w$]+(?:\.[\w$]+)*)\s*=\s*(?:async\s+)?(?:\(([^)]*)\)|([\w$]+))\s*=>"
        ),
        "member",
    ),
    (
        re.compile(
            r"^(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?function\s*[\w$]*\s*\(([^)]*)\)"  # noqa: E501
        ),
        "function",
    ),
    (
        re.compile(
            r"^(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?(?:\(([^)]*)\)|([\w$]+))\s*=>"  # noqa: E501
        ),
        "function",
    ),
    (re.compile(r"^(?:const|let|var)\s+([\w$]+)\s*="), "value"),
    (re.compile(r"^([\w$]+)\s*:\s*(?:async\s+)?function\s*\(([^)]*)\)"), "member"),
    (re.compile(r"^([\w$]+)\s*:\s*(?:async\s+)?(?:\(([^)]*)\)|([\w$]+))\s*=>"), "member"),
    (
        re.compile(
            r"^(?:async\s+)?(?!(?:if|for|while|switch|catch|function)\b)([\w$]+)\s*\(([^)]*)\)\s*\{"  # noqa: E501
        ),
        "member",
    ),
]
# Tags that only describe structure; the page layout already shows it.
JS_META_TAGS = {
    "alias",
    "class",
    "constructor",
    "func",
    "function",
    "global",
    "inner",
    "instance",
    "memberof",
    "method",
    "module",
    "name",
    "namespace",
    "static",
}
JS_TAG = re.compile(r"^@(\w+)\s*(?:\{([^}]*)\})?\s*(.*)$")


def js_symbol(line: str) -> tuple[str, str] | None:
    for pattern, kind in JS_SYMBOLS:
        match = pattern.match(line.strip())
        if match:
            groups = [g for g in match.groups() if g is not None]
            name = groups[0]
            if kind in ("property", "value", "class", "typedef"):
                return kind, name
            params = groups[1] if len(groups) > 1 else ""
            params = " ".join(params.split())
            return kind, f"{name}({params})"
    return None


def render_jsdoc(body: str) -> str:
    lines = [re.sub(r"^\s*\* ?", "", line).rstrip() for line in body.strip().splitlines()]
    desc: list[str] = []
    tags: list[list[str]] = []
    for line in lines:
        if line.startswith("@"):
            tags.append([line])
        elif tags:
            tags[-1].append(line)
        else:
            desc.append(line)
    params: list[str] = []
    other: list[str] = []
    examples: list[str] = []
    is_type = any(re.match(r"@(typedef|callback)\b", tag[0]) for tag in tags)
    for tag in tags:
        match = JS_TAG.match(tag[0])
        if not match:
            continue
        name, kind, rest = match.groups()
        if name in JS_META_TAGS or name in ("typedef", "callback"):
            continue
        if name == "example":
            examples.append("\n".join([rest, *tag[1:]]).strip("\n"))
            continue
        rest = " ".join(
            [rest, *(line.strip() for line in tag[1:] if line.strip())]
        ).strip()
        kind_text = f" ({escape(kind.replace('*', 'any'))})" if kind else ""
        if name in ("param", "arg", "argument", "property", "prop"):
            pname, _, pdesc = rest.partition(" ")
            pdesc = pdesc.lstrip("- ").strip()
            item = f"`{pname}`{kind_text}" + (f": {escape(pdesc)}" if pdesc else "")
            params.append(item)
        elif name in ("returns", "return"):
            other.append(f"**Returns{kind_text}:** {escape(rest.lstrip('- '))}".rstrip())
        elif name == "type":
            other.append(f"**Type:** {escape(kind or rest)}")
        else:
            other.append(f"**@{name}**{kind_text} {escape(rest)}".rstrip())
    out = [escape("\n".join(desc).strip())]
    if params:
        title = "Properties" if is_type else "Parameters"
        out += ["", f"**{title}**", ""] + [f"- {p}" for p in params]
    if other:
        out += [""] + [f"{o}  " for o in other]
    for code in examples:
        out += ["", "```js", code, "```"]
    return "\n".join(out).strip()


def js_files() -> list[Path]:
    files = []
    for package in sorted(ROOT.glob("octoprint_*/__init__.py")):
        for path in sorted((package.parent / "static").rglob("*.js")):
            rel = path.relative_to(ROOT).parts
            if "vendor" in rel or path.name.endswith(".min.js"):
                continue
            files.append(path)
    return files


def render_js_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    header = ""
    groups: list[tuple[str, str, list[str]]] = []
    for match in JSDOC.finditer(text):
        # ESLint directives between a JSDoc block and its symbol are not code.
        rest = [
            line
            for line in text[match.end() :].splitlines()
            if line.strip() and not line.strip().startswith("// eslint-")
        ]
        following = rest[0] if rest else ""
        # A parameter list spread over several lines is joined into one.
        index = 1
        while "(" in following and ")" not in following and index < len(rest):
            following += " " + rest[index].strip()
            index += 1
        symbol = js_symbol(following)
        before = re.sub(r"/\*.*?\*/|//[^\n]*", "", text[: match.start()], flags=re.S)
        if not header and not before.strip().strip("'\";").replace("use strict", ""):
            if symbol is None or following.strip().startswith(
                ("$(", "(function", "$(function")
            ):
                header = render_jsdoc(match.group(1))
                continue
        if "@ignore" in match.group(1):
            continue
        typedef = re.search(
            r"@(?:typedef|callback)\s+(?:\{[^}]*\}\s*)?([\w$.]+)", match.group(1)
        )
        if typedef:
            symbol = ("typedef", typedef.group(1))
        if symbol is None:
            continue
        kind, name = symbol
        doc = render_jsdoc(match.group(1))
        is_owner = kind in ("class", "function") and (
            re.match(r"[A-Z]", name) or re.match(r"[\w$]+ViewModel\(", name)
        )
        if is_owner or not groups:
            groups.append((name if is_owner else "", doc if is_owner else "", []))
            if is_owner:
                continue
        label = {"property": "property ", "value": "const ", "typedef": "type "}.get(
            kind, ""
        )
        groups[-1][2].extend([f"{label}**`{name}`**", "", doc or "_No description._", ""])
    if not (header or groups):
        return []
    rel = path.relative_to(ROOT).as_posix()
    out = [f"### `{rel}`", ""]
    if header:
        out += [header, ""]
    for owner, doc, members in groups:
        if owner:
            out += [f"#### `{owner}`", ""]
            if doc:
                out += [doc, ""]
        if members:
            count = len(
                [m for m in members if m.startswith(("**", "property", "const", "type "))]
            )
            out += ["<details>", f"<summary>Members ({count})</summary>", ""]
            out += members + ["</details>", ""]
    return out


# --- page assembly -----------------------------------------------------------


def code_reference(repo: str, sha: str) -> str:
    python_parts = [render_module(p) for p in python_files()]
    js_parts = [render_js_file(p) for p in js_files()]
    python_parts = [p for p in python_parts if p]
    js_parts = [p for p in js_parts if p]
    short = sha[:7] or "unknown"
    commit = (
        f"[`{short}`](https://github.com/{repo}/commit/{sha})" if sha else f"`{short}`"
    )
    out = [
        "# Code Reference",
        "",
        "> [!NOTE]",
        f"> Generated from the Python docstrings and JSDoc comments at commit {commit}",
        "> on every wiki sync. Edit the source code, not this page.",
        "",
    ]
    for title, parts in (("Python", python_parts), ("JavaScript", js_parts)):
        if parts:
            links = " · ".join(f"[{p[0][4:]}](#{anchor(p[0][4:])})" for p in parts)
            out += [f"**{title}:** {links}", ""]
    for title, parts in (("Python", python_parts), ("JavaScript", js_parts)):
        if parts:
            out += [f"## {title}", ""]
            for part in parts:
                out += part
    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="wiki checkout or preview folder")
    parser.add_argument("--sha", default=detect_sha(), help="commit the assets point at")
    parser.add_argument("--repo", default=detect_repo(), help="OWNER/NAME on GitHub")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    pages = copy_pages(args.out, args.repo, args.sha)
    (args.out / "Code-Reference.md").write_text(
        code_reference(args.repo, args.sha), encoding="utf-8"
    )
    pages.append("Code-Reference.md")
    print("\n".join(pages))


if __name__ == "__main__":
    main()
