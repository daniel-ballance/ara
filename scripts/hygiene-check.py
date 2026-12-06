#!/usr/bin/env python3
"""Check Ara's source boundaries and size budgets without importing project code."""

from __future__ import annotations

import argparse  # noqa: TID251 - This standalone checker uses only the standard library.
import ast
import json
import posixpath
import re
import sys
import tempfile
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
BLOCKING_IMPORTS = ("argparse", "httpx", "requests", "aiohttp", "urllib.request")
EAGER_IMPORTS = (
    "pydantic_ai", "pydantic_ai_harness", "textual", "ag_ui", "a2ui", "starlette", "uvicorn", "httpx2",
    "opentelemetry", "claude_agent_sdk", "acp", "fastmcp", "fastmcp_tasks", "fastmcp_events", "ara.core",
)
LEAF_MODULES = {
    "ara.cli", "ara.telemetry", "ara.settings", "ara.perf", "ara.perf_summary", "ara.client_perf",
    "ara.trust", "ara.plugin_config", "ara.packages", "ara.themes", "ara.fs_utils", "ara.git_utils",
    "ara.state_paths", "ara.mcp", "ara._shims", "ara._shims.mcp", "ara.providers", "ara.providers._common",
}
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
                    path == CLI and scope == ["_start_tui"] and target == "ara.tui.app.launch_tui"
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


def python_constants(tree: ast.Module) -> dict:
    constants = {}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        public = [name.id for name in assignment_targets(node)
                  if isinstance(name, ast.Name) and not name.id.startswith("_")]
        for name in public:
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                if name.isupper():
                    raise ValueError(f"{name} must use a literal wire value") from None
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
        if file.suffix == ".py":
            scan.check_python(path, text)
        elif web_test:
            scan.check_web_test(path, text)
    check_protocol(scan)
    check_tcss(scan)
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
