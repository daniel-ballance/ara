#!/usr/bin/env python3
"""Check Ara's source boundaries and size budgets without importing project code."""

from __future__ import annotations

import argparse
import ast
import json
import posixpath
import re
import sys
import tempfile
import tomllib
from collections import Counter
from importlib.util import resolve_name
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RATCHET = ROOT / "scripts/hygiene-ratchet.json"
PYTHON_PROJECTS = ("ara-core", "ara-tui", "ara-mcp")
JS_PROJECTS = ("ara-ui", "ara-web", "ara-app")
WEB = ROOT / "ara-web"
CLI = "ara-core/src/ara/cli/app.py"
SETTINGS = "ara-core/src/ara/settings.py"
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
BLOCKS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.TryStar, ast.Match)
BLOCKING_IMPORTS = (
    "argparse", "httpx", "requests", "aiohttp", "urllib.request",
    "pydantic_settings.CliApp", "dataclasses.asdict",
)
EAGER_IMPORTS = (
    "pydantic_ai", "pydantic_ai_harness", "textual", "ag_ui", "a2ui", "starlette", "uvicorn", "httpx2",
    "opentelemetry", "claude_agent_sdk", "acp", "fastmcp", "fastmcp_tasks", "fastmcp_events", "ara.core",
)
NON_LEAF_TOP_LEVEL = frozenset({"__init__", "main", "agent_spec"})
STATIC_LEAF_MODULES = {
    "ara.cli", "ara.telemetry", "ara.mcp", "ara._shims", "ara._shims.mcp", "ara.providers",
    "ara.providers._common",
}
CORE_BANNED_DEPS = frozenset({
    "textual", "pytest", "hypothesis", "ruff", "keyring", "openai",
    "claude-agent-sdk", "agent-client-protocol", "fastmcp",
})
MCP_BANNED_DEPS = frozenset({"ara-core", "ara-tui", "textual"})
JS_TEST_ONLY_DEPS = frozenset({"fast-check", "vitest", "happy-dom"})
TLA_VIEW_ALLOWED_EXPORTS = frozenset({"state", "step", "group", "colors", "title"})
DEP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
STATIC_JS_IMPORT_RE = re.compile(
    r"^\s*import\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?['\"]([^'\"]+)['\"]",
    re.MULTILINE,
)
TLA_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:async\s+)?(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
TLA_EXPORT_BRACE_RE = re.compile(r"^\s*export\s*\{([^}]*)\}", re.MULTILINE)


def discover_leaf_modules() -> set[str]:
    top_dir = ROOT / "ara-core" / "src" / "ara"
    discovered = {
        f"ara.{p.stem}"
        for p in top_dir.glob("*.py")
        if p.stem not in NON_LEAF_TOP_LEVEL
    }
    return STATIC_LEAF_MODULES | discovered


LEAF_MODULES = discover_leaf_modules()
BOOTSTRAP_ENV = {
    # The package overlay must decide whether to activate before loading settings.
    ("ara-core/src/ara/packages.py", "ARA_NO_OVERLAY"),
}
FILE_CAPS = {".py": 650, ".ts": 650, ".tsx": 650, ".mts": 650, ".cts": 650, ".svelte": 700}
SHIM_SUFFIXES = {".css", ".cjs", ".js", ".jsx", ".mjs", ".tcss", ".toml", ".yaml", ".yml"}
WEB_CODE = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}
CAPS = {"function_loc": 120, "nesting": 6, "private_imports": 0}
SHIM = re.compile(r"\bSHIM\([\w.-]+\)")
REMOVAL = re.compile(r"\bRemove when:\s*\S")
TCSS_BUILTINS = {".code_inline"}  # Added by Textual's Markdown renderer.
TCSS_DYNAMIC = {".notice-error", ".notice-warning"}  # NoticeBlock builds notice-{item.level}.
TCSS_CLASS_METHODS = {"add_class", "remove_class", "set_class", "toggle_class", "has_class"}
SELECTOR = re.compile(r"[.#]-?[a-zA-Z_][\w-]*")
STYLE_WORD = re.compile(r"-?[a-zA-Z_][\w-]*")
WEB_TEST = re.compile(r"\.(?:test|spec|bench)\.[cm]?[jt]sx?$")
SOURCE_PATH = re.compile(r"(?:^|/|[\s'\"])(?:ara-core|ara-tui|ara-mcp|ara-web|ara-ui|ara-app)/src(?:/|$)")
TS_STRING = r"""'(?:\\.|[^'\\\r\n])*'|"(?:\\.|[^"\\\r\n])*"|\x60(?:\\.|[^\x60\\])*\x60"""
TS_TOKENS = re.compile(
    rf"//[^\n]*|/\*[\s\S]*?\*/|{TS_STRING}|[A-Za-z_$][\w$]*"
    r"|-?(?:0[xX][a-fA-F0-9_]+|0[bB][01_]+|0[oO][0-7_]+|[0-9][0-9_]*)|[^\s]"
)


def under(name: str, prefixes) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)


def is_test(path: str) -> bool:
    return "/tests/" in path or "/bench/" in path or bool(WEB_TEST.search(path))


def file_cap(path: str) -> int:
    return 750 if is_test(path) else FILE_CAPS[Path(path).suffix]


def source_files(skip_tests: bool):
    js_roots = tuple(ROOT / name for name in JS_PROJECTS if (ROOT / name).is_dir())
    for project in (*(ROOT / name for name in PYTHON_PROJECTS), *js_roots):
        folders = ["src"]
        if not skip_tests:
            folders += ["tests", "bench"] if project in js_roots else ["tests"]
        for folder in folders:
            base = project / folder
            if not base.is_dir():
                continue
            for path in base.rglob("*"):
                if path.suffix not in FILE_CAPS and path.suffix not in SHIM_SUFFIXES:
                    continue
                if path.is_file() and not (skip_tests and is_test(path.relative_to(ROOT).as_posix())):
                    yield path


def dotted(expr: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(expr, ast.Name):
        return aliases.get(expr.id, expr.id)
    if isinstance(expr, ast.Attribute):
        return f"{dotted(expr.value, aliases)}.{expr.attr}"
    return ""


def string_value(expr: ast.AST) -> str:
    return expr.value if isinstance(expr, ast.Constant) and isinstance(expr.value, str) else ""


def imports(node: ast.Import | ast.ImportFrom, package: str) -> list[tuple[str, ast.alias]]:
    if isinstance(node, ast.Import):
        return [("", alias) for alias in node.names]
    module = node.module or ""
    if node.level and package:
        module = resolve_name("." * node.level + module, package)
    return [(module, alias) for alias in node.names]


def qualified_import(module: str, alias: ast.alias) -> str:
    return f"{module}.{alias.name}" if module else alias.name


def typing_only(node: ast.AST, parents: dict, aliases: dict[str, str]) -> bool:
    while (parent := parents.get(node)) is not None:
        if isinstance(parent, ast.If) and node in parent.body:
            test = parent.test
            conditions = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) else (test,)
            if any(dotted(condition, aliases) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}
                   for condition in conditions):
                return True
        node = parent
    return False


def nesting_depth(node: ast.AST, depth: int = 0) -> int:
    depths = [depth]
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (*FUNCTIONS, ast.ClassDef)):
            continue
        # Python represents elif as an If in orelse at the same indentation.
        elif_branch = isinstance(node, ast.If) and isinstance(child, ast.If) and child in node.orelse
        increment = isinstance(child, BLOCKS) and not (elif_branch and child.col_offset == node.col_offset)
        depths.append(nesting_depth(child, depth + increment))
    return max(depths)


def assignment_targets(node: ast.Assign | ast.AnnAssign) -> list[ast.expr]:
    return node.targets if isinstance(node, ast.Assign) else [node.target]


def test_path(expr: ast.AST, bindings: dict[str, str]) -> str:
    """Resolve common static Path / string joins used by Python tests."""
    if isinstance(expr, ast.Name):
        return bindings.get(expr.id, "")
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Div, ast.Add)):
        separator = "/" if isinstance(expr.op, ast.Div) else ""
        return test_path(expr.left, bindings) + separator + test_path(expr.right, bindings)
    if isinstance(expr, ast.Call):
        name = dotted(expr.func, {}).split(".")[-1]
        if name in {"Path", "join", "joinpath", "str"}:
            parts = [test_path(arg, bindings) for arg in expr.args]
            if isinstance(expr.func, ast.Attribute) and name == "joinpath":
                parts.insert(0, test_path(expr.func.value, bindings))
            return "/".join(parts)
        if isinstance(expr.func, ast.Attribute) and name in {"resolve", "absolute"}:
            return test_path(expr.func.value, bindings)
    return string_value(expr)


def python_test_paths(tree: ast.Module) -> dict[str, str]:
    bindings: dict[str, str] = {}
    for node in sorted(ast.walk(tree), key=lambda item: getattr(item, "lineno", 0)):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            value = test_path(node.value, bindings)
            for target in assignment_targets(node):
                if isinstance(target, ast.Name) and value:
                    bindings[target.id] = value
    return bindings


def is_source_path(test_file: str, target: str) -> bool:
    target = target.replace("\\", "/")
    if SOURCE_PATH.search(target):
        return True
    if target.startswith(("src/", "./src/")):
        return True
    if target.startswith(("./", "../")):
        relative = posixpath.normpath(posixpath.join(posixpath.dirname(test_file), target))
        return bool(SOURCE_PATH.search(relative))
    return False


def tui_selector_refs(node: ast.AST) -> set[str]:
    """Collect literal IDs, class assignments, and explicit selector references."""
    if isinstance(node, ast.Constant):
        return set(SELECTOR.findall(string_value(node)))
    if isinstance(node, ast.keyword) and node.arg in {"id", "classes"}:
        prefix = "#" if node.arg == "id" else "."
        return {prefix + name for child in ast.walk(node.value) for name in STYLE_WORD.findall(string_value(child))}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in TCSS_CLASS_METHODS:
        args = node.args[1:] if node.func.attr == "set_class" else node.args
        return {"." + name for arg in args for name in STYLE_WORD.findall(string_value(arg))}
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
        isinstance(target, ast.Name) and (target.id == "DEFAULT_CLASSES" or target.id.endswith("_classes"))
        for target in assignment_targets(node)
    ):
        return {"." + name for name in STYLE_WORD.findall(string_value(node.value))}
    return set()


class Scan:
    def __init__(self) -> None:
        self.issues: list[str] = []
        self.metrics: dict[str, dict[str, int]] = {
            "file_loc": {}, "function_loc": {}, "nesting": {}, "private_imports": Counter(),
        }
        self.tui_selectors: set[str] = set()
        self.protocol: ast.Module | None = None

    def issue(self, path: str, line: int, message: str) -> None:
        self.issues.append(f"{path}:{line}: {message}")

    def check_import(self, path, node, module, package, parents, aliases) -> None:
        project = path.split("/")[0]
        for source, alias in imports(node, package):
            target = qualified_import(source, alias)
            if project == "ara-core" and under(target, ("ara.tui", "textual")):
                scope = enclosing_scopes(node, parents)
                cli_dispatch = (
                    path == CLI and scope == ["start_tui"] and target == "ara.tui.app.launch_tui"
                )
                if not cli_dispatch:
                    self.issue(path, node.lineno, f"core must stay UI-free ({target})")
            if project == "ara-mcp" and under(target, ("ara.core", "ara.tui", "ara._shims")):
                self.issue(path, node.lineno, f"MCP reference servers must stay standalone ({target})")
            if is_test(path):
                sibling_import = isinstance(node, ast.ImportFrom) and (node.level > 0 and not node.module)
                if any(part.startswith("test_") for part in (source or alias.name).split(".")) or (
                    (sibling_import or source.split(".")[-1] == "tests") and alias.name.startswith("test_")
                ):
                    self.issue(path, node.lineno, f"cross-test import ({target})")
                continue
            if under(target, BLOCKING_IMPORTS):
                self.issue(path, node.lineno, f"banned library ({target})")
            leaf = module in LEAF_MODULES or under(module, ("ara.cli", "ara.telemetry"))
            if leaf and under(target, EAGER_IMPORTS) and not node.is_lazy:
                scopes = enclosing_scopes(node, parents, FUNCTIONS)
                if not scopes and not typing_only(node, parents, aliases):
                    self.issue(path, node.lineno, f"eager import in leaf module ({target})")
            if (source and under(source, ("ara",)) and source != module
                and alias.name.startswith("_") and not alias.name.startswith("__")):
                self.metrics["private_imports"][f"{path} -> {target}"] += 1

    def check_python(self, path: str, text: str) -> None:
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as exc:
            self.issue(path, exc.lineno or 1, str(exc.msg))
            return

        testing = is_test(path)
        source_parts = Path(path).with_suffix("").parts[2:]
        module = ".".join(part for part in source_parts if part != "__init__")
        package = module if source_parts[-1] == "__init__" else module.rpartition(".")[0]
        nodes = list(ast.walk(tree))
        parents = {child: node for node in nodes for child in ast.iter_child_nodes(node)}
        aliases = {
            alias.asname or (alias.name if source else alias.name.split(".")[0]):
                qualified_import(source, alias) if source or alias.asname else alias.name.split(".")[0]
            for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom))
            for source, alias in imports(node, package)
        }
        lines = text.splitlines()
        test_paths = python_test_paths(tree) if testing else {}
        tui = path.startswith("ara-tui/src/")
        names: Counter[str] = Counter()
        for node in nodes:
            if isinstance(node, FUNCTIONS):
                name = ".".join(enclosing_scopes(node, parents) + [node.name])
                names[name] += 1
                if names[name] > 1:
                    name += f"#{names[name]}"
                key = f"{path}::{name}"
                start = min([node.lineno, *(dec.lineno for dec in node.decorator_list)])
                self.metrics["function_loc"][key] = node.end_lineno - start + 1
                self.metrics["nesting"][key] = nesting_depth(node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self.check_import(path, node, module, package, parents, aliases)
            elif isinstance(node, ast.Call):
                self.check_call(path, node, aliases, lines, test_paths)
            elif isinstance(node, ast.Subscript) and not testing and dotted(node.value, aliases) == "os.environ":
                self.check_env(path, node.lineno, string_value(node.slice))
            if tui:
                self.tui_selectors.update(tui_selector_refs(node))

        if path == "ara-core/src/ara/core/protocol.py":
            self.protocol = tree

    def check_env(self, path: str, line: int, key: str) -> None:
        if key.startswith("ARA_") and path != SETTINGS and (path, key) not in BOOTSTRAP_ENV:
            self.issue(path, line, f"read {key} through ara.settings")

    def check_shims(self, path: str, lines: list[str]) -> None:
        for i, line in enumerate(lines):
            if not SHIM.search(line):
                continue
            if path.startswith("ara-mcp/src/"):
                self.issue(path, i + 1, "ara-mcp reference servers must stay 100% shim-free")
                continue
            following = [line]
            for candidate in lines[i + 1:i + 6]:
                if SHIM.search(candidate):
                    break
                following.append(candidate)
            if not any(REMOVAL.search(value) for value in following):
                self.issue(path, i + 1, "SHIM tag needs a Remove when: note within five lines")

    def check_call(self, path, node, aliases, lines, test_paths) -> None:
        name = dotted(node.func, aliases)
        if is_test(path):
            if name == "inspect.getsource":
                self.issue(path, node.lineno, "tests must exercise behavior instead of using inspect.getsource")
            if isinstance(node.func, ast.Attribute) and node.func.attr == "read_text":
                target = test_path(node.func.value, test_paths)
                if is_source_path(path, target):
                    self.issue(path, node.lineno, f"tests must not scrape source files ({target})")
            return
        if name in {"object.__setattr__", "builtins.object.__setattr__"}:
            preceding = []
            for line in reversed(lines[:node.lineno - 1]):
                if line.strip() and not line.lstrip().startswith("#"):
                    break
                preceding.append(line)
            nearby = [*preceding, *lines[node.lineno - 1:node.end_lineno]]
            if not any(SHIM.search(line.partition("#")[2]) for line in nearby if "#" in line):
                self.issue(path, node.lineno, "object.__setattr__ requires an adjacent # SHIM(...) tag")
        if name in {"os.getenv", "os.environ.get", "os.environ.setdefault", "os.environ.pop"}:
            key = node.args[0] if node.args else next(
                (kw.value for kw in node.keywords if kw.arg == "key"), None,
            )
            self.check_env(path, node.lineno, string_value(key))

    def check_web_test(self, path: str, text: str) -> None:
        matches = typescript_tokens(text)
        tokens = [match[0] for match in matches]
        bindings: dict[str, str] = {}
        readers = {"readFileSync"}
        for i, token in enumerate(tokens):
            if token == "readFileSync" and tokens[i + 1:i + 2] == ["as"]:
                readers.update(tokens[i + 2:i + 3])
            if token in {"let", "const"} and tokens[i + 2:i + 3] == ["="]:
                bindings[tokens[i + 1]] = ts_test_path(expression_tokens(tokens, i + 3), bindings)

        for i, token in enumerate(tokens):
            line = text.count("\n", 0, matches[i].start()) + 1
            import_context = i and tokens[i - 1] in {"from", "import"} or (
                i >= 2 and tokens[i - 2:i] in (["import", "("], ["require", "("])
            )
            if import_context and token[0] in "\"'\x60":
                value = token[1:-1]
                if re.search(r"\.(?:svelte|css)\?(?:[^#]*&)?raw(?:$|&)", value):
                    self.issue(path, line, "tests must not import raw Svelte/CSS")
                if WEB_TEST.search(value) or re.search(r"\.(test|spec)$", value):
                    self.issue(path, line, f"cross-test import ({value})")
            if token in readers and tokens[i + 1:i + 2] == ["("]:
                target = ts_test_path(expression_tokens(tokens, i + 2), bindings)
                if is_source_path(path, target):
                    self.issue(path, line, f"tests must not scrape source files ({target})")
            if token == "glob" and i >= 4 and tokens[i - 4:i] == ["import", ".", "meta", "."]:
                snippet = " ".join(tokens[i + 1:i + 24])
                if "?raw" in snippet or "'raw'" in snippet or '"raw"' in snippet:
                    self.issue(path, line, "tests must not import raw source via import.meta.glob")


def enclosing_scopes(node: ast.AST, parents: dict, kinds=(*FUNCTIONS, ast.ClassDef)) -> list[str]:
    scopes = []
    while (node := parents.get(node)) is not None:
        if isinstance(node, kinds):
            scopes.append(node.name)
    return scopes[::-1]


def _literal_string_args(node: ast.expr) -> list[str] | None:
    if not isinstance(node, ast.Subscript):
        return None
    base = node.value
    is_literal = (isinstance(base, ast.Name) and base.id == "Literal") or (
        isinstance(base, ast.Attribute) and base.attr == "Literal"
    )
    if not is_literal:
        return None
    raw = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
    values = []
    for item in raw:
        if isinstance(item, ast.Constant) and type(item.value) is str:
            values.append(item.value)
        else:
            return None
    return values


def python_literal_aliases(tree: ast.Module) -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        values = _literal_string_args(node.value)
        if values is None:
            continue
        for target in assignment_targets(node):
            if isinstance(target, ast.Name) and not target.id.startswith("_"):
                aliases[target.id] = values
    return aliases


def _resolve_get_args(node: ast.expr, aliases: dict[str, list[str]]) -> list[str] | None:
    if not isinstance(node, ast.Call) or len(node.args) != 1 or node.keywords:
        return None
    fn = node.func
    is_get_args = (isinstance(fn, ast.Name) and fn.id == "get_args") or (
        isinstance(fn, ast.Attribute) and fn.attr == "get_args"
    )
    arg = node.args[0]
    if is_get_args and isinstance(arg, ast.Name) and arg.id in aliases:
        return list(aliases[arg.id])
    return None


def python_constants(tree: ast.Module) -> dict:
    aliases = python_literal_aliases(tree)
    constants = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        public = [name.id for name in assignment_targets(node)
                  if isinstance(name, ast.Name) and not name.id.startswith("_")]
        for name in public:
            resolved = _resolve_get_args(node.value, aliases)
            if resolved is not None:
                constants[name] = resolved
                continue
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                if name.isupper():
                    raise ValueError(f"{name} must use a literal wire value or get_args(LiteralAlias)") from None
                continue  # Type aliases, e.g. ThreadStatus.
            constants[name] = wire_value(value)
    return constants


def wire_value(value):
    if type(value) in (str, int):
        return value
    if isinstance(value, (tuple, list)):
        return [wire_value(item) for item in value]
    raise ValueError(f"unsupported wire constant value {value!r}")


def typescript_tokens(text: str) -> list[re.Match[str]]:
    return [match for match in TS_TOKENS.finditer(text) if not match[0].startswith(("//", "/*"))]


def expression_tokens(tokens: list[str], start: int):
    """Yield tokens through a call's first argument or an assignment's initializer."""
    depth = 0
    for token in tokens[start:]:
        if depth == 0 and token in {",", ";", ")", "}", "const", "let"}:
            break
        if token in {"(", "[", "{"}:
            depth += 1
        elif token in {")", "]", "}"}:
            depth -= 1
        yield token


def ts_test_path(tokens, bindings: dict[str, str]) -> str:
    parts = [
        token[1:-1] if token[0] in "\"'\x60" else bindings.get(token, "")
        for token in tokens
    ]
    return "/".join(part.strip("/") for part in parts if part)


def ts_constants(text: str) -> dict:
    """Read literal export declarations in the canonical TS protocol module."""
    tokens = [match[0] for match in typescript_tokens(text)]
    exports = [i for i, token in enumerate(tokens) if token == "export"]
    constants = {}
    for start, end in pairwise([*exports, len(tokens)]):
        cursor = iter(tokens[start + 1:end])
        kind = next(cursor, "")
        if kind in {"type", "interface", "function"}:
            continue
        if kind != "const":
            raise ValueError("wire constants must use inline export const declarations")
        name, equals = next(cursor, ""), next(cursor, "")
        if equals == ":":
            equals = next((tok for tok in cursor if tok in {"=", ";"}), "")
        if equals != "=" or name in constants:
            raise ValueError(f"invalid or duplicate export const {name}")

        # The protocol uses one declaration per statement. Preserve array order and primitive types.
        declaration = []
        for token in cursor:
            if token == ";":
                break
            declaration.append(token)
        if declaration[-2:] == ["as", "const"]:
            del declaration[-2:]
        try:
            constants[name] = wire_value(ast.literal_eval(" ".join(declaration)))
        except (SyntaxError, ValueError) as exc:
            raise ValueError(f"{name} must use a literal wire value") from exc
    return constants


def check_protocol(scan: Scan) -> None:
    path = "ara-ui/src/protocol.ts"
    if scan.protocol is None:
        scan.issue("ara-core/src/ara/core/protocol.py", 1, "missing or invalid Python wire protocol module")
        return
    try:
        python = python_constants(scan.protocol)
        typescript = ts_constants((ROOT / path).read_text(encoding="utf-8"))
    except ValueError as exc:
        scan.issue(path, 1, str(exc))
        return
    for key in sorted(python.keys() | typescript.keys()):
        if key not in typescript:
            scan.issue(path, 1, f"missing wire constant {key} (Python has {python[key]!r})")
        elif key not in python:
            scan.issue(path, 1, f"missing Python wire constant {key} (TypeScript has {typescript[key]!r})")
        elif python[key] != typescript[key]:
            scan.issue(path, 1, f"wire constant {key} differs: Python {python[key]!r}, TypeScript {typescript[key]!r}")
    for alias, alias_values in sorted(python_literal_aliases(scan.protocol).items()):
        upper = re.sub(r"(?<!^)([A-Z])", r"_\1", alias).upper()
        for candidate in (f"{upper}S", upper):
            if candidate in python and isinstance(python[candidate], list) and python[candidate] != alias_values:
                scan.issue(
                    "ara-core/src/ara/core/protocol.py",
                    1,
                    f"Literal alias {alias} ({alias_values!r}) drifts from wire constant {candidate} ({python[candidate]!r}); derive via get_args({alias})",
                )


def check_tcss(scan: Scan) -> None:
    path = "ara-tui/src/ara/tui/theme.tcss"
    text = (ROOT / path).read_text(encoding="utf-8")
    text = re.sub(r"/\*[\s\S]*?\*/", lambda match: "\n" * match[0].count("\n"), text)
    for block in re.finditer(r"([^{};]+)\{", text):
        for match in SELECTOR.finditer(block[1]):
            selector = match[0]
            if selector in TCSS_BUILTINS or selector in TCSS_DYNAMIC:
                continue
            if selector not in scan.tui_selectors:
                line = text.count("\n", 0, block.start(1) + match.start()) + 1
                scan.issue(path, line, f"TCSS selector {selector} has no reference in ara-tui/src")


def ratchet(scan: Scan, baseline: dict, update: bool, skip_tests: bool) -> dict:
    tightened = {category: ceilings.copy() for category, ceilings in baseline.items()}
    for category, metrics in scan.metrics.items():
        ceilings = baseline[category]
        for key in sorted(metrics.keys() | ceilings.keys()):
            if skip_tests and is_test(key.split("::")[0]):
                continue
            cap = file_cap(key) if category == "file_loc" else CAPS[category]
            actual = metrics.get(key, 0)
            ceiling = ceilings.get(key, cap)
            if actual > ceiling:
                scan.issues.append(f"{key}: {category} {actual} exceeds ceiling {ceiling}")
            elif key in ceilings:
                if update and actual <= cap:
                    del tightened[category][key]
                elif update:
                    tightened[category][key] = actual
                elif ceiling - actual > (50 if category in {"file_loc", "function_loc"} else 0):
                    scan.issues.append(f"{key}: {category} fell from {ceiling} to {actual}; run --update-ratchet")
    return tightened


def load_ratchet(path: Path) -> dict:
    baseline = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(baseline, dict) or baseline.keys() != {"file_loc", *CAPS}:
        raise ValueError("ratchet must contain file_loc, function_loc, nesting and private_imports")
    for category, ceilings in baseline.items():
        if not isinstance(ceilings, dict):
            raise ValueError(f"{category} must map paths to ceilings")
        for key, ceiling in ceilings.items():
            cap = file_cap(key) if category == "file_loc" else CAPS[category]
            if type(ceiling) is not int or ceiling <= cap:
                raise ValueError(f"{category}: invalid legacy ceiling for {key}")
    return baseline


def check_previous_ratchet(scan: Scan, baseline: dict, previous: dict) -> None:
    for category, ceilings in baseline.items():
        for key, ceiling in ceilings.items():
            cap = file_cap(key) if category == "file_loc" else CAPS[category]
            old_ceiling = previous[category].get(key, cap)
            if ceiling > old_ceiling:
                scan.issues.append(f"{key}: {category} ceiling increased from {old_ceiling} to {ceiling}")


def write_ratchet(baseline: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=RATCHET.parent,
                                     prefix=".hygiene-ratchet-", delete_on_close=False) as temp:
        path = Path(temp.name)
        temp.write(json.dumps(baseline, indent=2, sort_keys=True) + "\n")
        temp.close()
        path.chmod(RATCHET.stat().st_mode & 0o777)
        path.replace(RATCHET)


def _dep_name(spec: str) -> str:
    match = DEP_NAME_RE.match(spec.strip())
    return match.group(0).lower().replace("_", "-") if match else ""


def check_manifests(scan: Scan) -> None:
    core_path = ROOT / "ara-core/pyproject.toml"
    core = tomllib.loads(core_path.read_text(encoding="utf-8")).get("project", {})
    for dep in core.get("dependencies", []):
        name = _dep_name(dep)
        if name in CORE_BANNED_DEPS or name.startswith("opentelemetry-"):
            scan.issue("ara-core/pyproject.toml", 1, f"forbidden core dependency ({dep}); keep UI/optional/dev deps out of ara-core core dependencies")
    opt = core.get("optional-dependencies", {})
    for extra, deps in opt.items():
        for dep in deps:
            if _dep_name(dep) == "textual":
                scan.issue("ara-core/pyproject.toml", 1, f"ara-core optional extra {extra!r} must not depend on textual")
    if "all" in opt:
        all_spec = " ".join(opt["all"])
        for extra in sorted(opt):
            if extra != "all" and extra not in all_spec:
                scan.issue("ara-core/pyproject.toml", 1, f"optional extra {extra!r} is missing from [project.optional-dependencies].all")

    mcp_path = ROOT / "ara-mcp/pyproject.toml"
    mcp = tomllib.loads(mcp_path.read_text(encoding="utf-8")).get("project", {})
    for dep in mcp.get("dependencies", []):
        if _dep_name(dep) in MCP_BANNED_DEPS:
            scan.issue("ara-mcp/pyproject.toml", 1, f"ara-mcp must stay standalone (forbidden dependency {dep})")

    for pkg_name in JS_PROJECTS:
        pkg_file = ROOT / pkg_name / "package.json"
        if not pkg_file.is_file():
            continue
        pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
        for dep in pkg.get("dependencies", {}):
            if dep in JS_TEST_ONLY_DEPS:
                scan.issue(f"{pkg_name}/package.json", 1, f"test-only package {dep!r} must stay in devDependencies")


def check_js_boundaries(scan: Scan, path: str, text: str) -> None:
    if path.startswith("ara-web/src/") and path.endswith(".svelte"):
        for match in re.finditer(r"\{\s*\.\.\.\s*\{\s*closedby\s*:", text):
            line = text.count("\n", 0, match.start()) + 1
            scan.issue(path, line, 'use closedby="any" directly on <dialog> instead of a Record spread cast')
    for match in STATIC_JS_IMPORT_RE.finditer(text):
        target = match.group(1)
        line = text.count("\n", 0, match.start()) + 1
        if path.startswith("ara-ui/src/") and ("ara-web" in target or "ara-app" in target):
            scan.issue(path, line, f"ara-ui must not import app/web package ({target})")
        elif path.startswith("ara-app/src/") and "ara-web" in target:
            scan.issue(path, line, f"ara-app must not import ara-web ({target})")
        elif path.startswith("ara-web/src/") and target.startswith("@ara/ui/operational/"):
            scan.issue(path, line, f"ara-web must lazy-load operational components instead of statically importing {target}")


def _pydantic_response_wire_keys(tree: ast.Module) -> dict[str, set[str]]:
    """Extract canonical JSON wire keys (alias or field name) for each response model."""
    models: dict[str, set[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        keys: set[str] = set()
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            field_name = stmt.target.id
            if field_name.startswith("_") or field_name == "model_config":
                continue
            wire = field_name
            if isinstance(stmt.value, ast.Call):
                for kw in stmt.value.keywords:
                    if kw.arg == "alias" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        wire = kw.value.value
            keys.add(wire)
        if keys:
            models[node.name] = keys
    return models


def _ts_interface_keys(text: str) -> dict[str, set[str]]:
    """Extract top-level property keys from exported TypeScript interfaces."""
    interfaces: dict[str, set[str]] = {}
    for match in re.finditer(r"export\s+interface\s+([A-Za-z_]\w*)\s*\{([^}]*)\}", text):
        name, body = match.group(1), match.group(2)
        keys = set(re.findall(r"^\s*([A-Za-z_]\w*)\??\s*:", body, re.MULTILINE))
        interfaces[name] = keys
    return interfaces


def check_response_contracts(scan: Scan) -> None:
    py_path = "ara-core/src/ara/core/http/responses.py"
    ts_path = "ara-ui/src/protocol/canvas.ts"
    py_file, ts_file = ROOT / py_path, ROOT / ts_path
    if not py_file.is_file() or not ts_file.is_file():
        return
    py_models = _pydantic_response_wire_keys(ast.parse(py_file.read_text(encoding="utf-8"), filename=py_path))
    ts_interfaces = _ts_interface_keys(ts_file.read_text(encoding="utf-8"))
    pairs = (
        ("ThreadSurfacesProjectionResponse", "ThreadSurfacesProjection"),
        ("ModuleSurfacesResponse", "ModuleSurfacesResponse"),
        ("MountModuleResponse", "MountModuleResponse"),
    )
    for py_name, ts_name in pairs:
        py_keys = py_models.get(py_name)
        ts_keys = ts_interfaces.get(ts_name)
        if py_keys is None:
            scan.issue(py_path, 1, f"missing response contract model {py_name}")
            continue
        if ts_keys is None:
            scan.issue(ts_path, 1, f"missing TypeScript response interface {ts_name}")
            continue
        if py_keys != ts_keys:
            scan.issue(
                ts_path,
                1,
                f"response contract drift between {py_name} ({sorted(py_keys)}) and {ts_name} ({sorted(ts_keys)})",
            )


def check_tla_views(scan: Scan) -> None:
    tla_root = ROOT / "verification" / "tla"
    if not tla_root.is_dir():
        return
    for view in sorted(tla_root.glob("*/view.mjs")):
        rel = view.relative_to(ROOT).as_posix()
        text = view.read_text(encoding="utf-8")
        if "export default" in text:
            scan.issue(rel, 1, "TLA+ view.mjs must not use export default")
        exports = set(TLA_EXPORT_RE.findall(text))
        for group in TLA_EXPORT_BRACE_RE.findall(text):
            for part in group.split(","):
                item = part.strip()
                if item:
                    exports.add(item.split(" as ")[-1].strip())
        illegal = sorted(exports - TLA_VIEW_ALLOWED_EXPORTS)
        if illegal:
            scan.issue(rel, 1, f"TLA+ view.mjs has disallowed /statechart exports: {', '.join(illegal)}")


def scan_sources(skip_tests: bool) -> Scan:
    scan = Scan()
    for file in sorted(source_files(skip_tests)):
        path = file.relative_to(ROOT).as_posix()
        text = file.read_text(encoding="utf-8")
        lines = text.splitlines()
        testing = is_test(path)
        web_test = testing and path.startswith(("ara-web/", "ara-ui/", "ara-app/")) and file.suffix in WEB_CODE
        if file.suffix in FILE_CAPS or web_test:
            scan.metrics["file_loc"][path] = len(lines)
        if not testing:
            scan.check_shims(path, lines)
            if path.startswith(("ara-ui/src/", "ara-web/src/", "ara-app/src/")) and file.suffix in (WEB_CODE | {".svelte"}):
                check_js_boundaries(scan, path, text)
        if file.suffix == ".py":
            scan.check_python(path, text)
        elif web_test:
            scan.check_web_test(path, text)
    check_protocol(scan)
    check_response_contracts(scan)
    check_tcss(scan)
    check_manifests(scan)
    check_tla_views(scan)
    return scan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.version_info < (3, 15):  # noqa: UP036 - Direct callers may use a system Python.
        parser.exit(2, "hygiene requires Python 3.15 for PEP 810 lazy imports\n")
    parser.add_argument("--skip-tests", action="store_true", help="check production source only")
    parser.add_argument("--update-ratchet", action="store_true", help="tighten existing ceilings and retire exceptions")
    parser.add_argument("--previous-ratchet", type=Path, help="reject any ceilings raised since this baseline")
    parser.add_argument("--json", action="store_true", help="emit machine-readable diagnostics")
    args = parser.parse_args()
    try:
        baseline = load_ratchet(RATCHET)
        scan = scan_sources(args.skip_tests)
        tightened = ratchet(scan, baseline, args.update_ratchet, args.skip_tests)
        if args.previous_ratchet:
            check_previous_ratchet(scan, tightened, load_ratchet(args.previous_ratchet))
        if args.update_ratchet and not scan.issues and tightened != baseline:
            write_ratchet(tightened)
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(2, f"hygiene configuration error: {exc}\n")
    if args.json:
        print(json.dumps({"issues": scan.issues, "ok": not scan.issues}, indent=2))
    elif scan.issues:
        print(*scan.issues, sep="\n")
    else:
        print("Ara hygiene checks passed.")
    return int(bool(scan.issues))


if __name__ == "__main__":
    raise SystemExit(main())
