"""AST-backed code structure facts via tree-sitter-language-pack.

This is an optional enhancer: unsupported languages or parse failures return an
empty ``AstDocument`` so callers fall back to the legacy regex/ctags behaviour.
"""

from __future__ import annotations

import ast
import builtins
import keyword
import re
import textwrap
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

_EXT_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
}

_FEATURES = ("structure", "comments", "docstrings")
_LINE_PREFIX_RE = re.compile(r"^\s*\d+\s*[|｜]\s?")
_COMMENT_STARTS = ("//", "/*", "*", "*/", "#")
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_PY_IGNORE: frozenset[str] = frozenset(dir(builtins)) | frozenset(keyword.kwlist)
_JS_IGNORE: frozenset[str] = frozenset(
    {
        "console",
        "window",
        "document",
        "globalThis",
        "process",
        "require",
        "module",
        "exports",
        "Promise",
        "Object",
        "Array",
        "String",
        "Number",
        "Boolean",
        "Math",
        "JSON",
        "Date",
        "Error",
        "TypeError",
        "Map",
        "Set",
        "WeakMap",
        "WeakSet",
        "Symbol",
        "setTimeout",
        "setInterval",
        "clearTimeout",
        "clearInterval",
        "fetch",
        "URL",
        "URLSearchParams",
        "RegExp",
        "React",
        "HTMLElement",
        "Event",
        "CustomEvent",
        "Node",
        "undefined",
        "NaN",
        "Infinity",
        "this",
        "super",
        "true",
        "false",
        "null",
        "async",
        "await",
        "return",
        "function",
        "class",
        "const",
        "let",
        "var",
        "new",
        "typeof",
        "instanceof",
        "export",
        "import",
        "from",
        "default",
        "interface",
        "type",
        "extends",
        "implements",
        "keyof",
    }
)


@dataclass(frozen=True, slots=True)
class SymbolSpan:
    name: str
    start_line: int
    end_line: int
    body_start_line: int
    body_end_line: int


@dataclass(frozen=True, slots=True)
class AstDocument:
    available: bool = False
    language: str = ""
    docstring_lines: frozenset[int] = frozenset()
    comment_lines: frozenset[int] = frozenset()
    symbols: tuple[SymbolSpan, ...] = ()

    def span_for(self, name: str) -> SymbolSpan | None:
        wanted = (name or "").strip()
        if not wanted:
            return None
        for span in self.symbols:
            if span.name == wanted:
                return span
        lowered = wanted.casefold()
        for span in self.symbols:
            if span.name.casefold() == lowered:
                return span
        return None


def language_for_path(path: str) -> str:
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.casefold()
    return _EXT_LANG.get(suffix, "")


def parse_document(text: str, path: str) -> AstDocument:
    if not text or not path:
        return AstDocument()
    language = language_for_path(path)
    if not language:
        return AstDocument()
    try:
        return _parse_cached(language, text)
    except Exception:  # noqa: BLE001 - AST is an enhancer; never break callers
        return AstDocument()


@lru_cache(maxsize=128)
def _parse_cached(language: str, text: str) -> AstDocument:
    from tree_sitter_language_pack import ProcessConfig, process

    result = process(
        text,
        ProcessConfig(language=language, features=list(_FEATURES), max_source_bytes=2_000_000),
    )
    doc_lines: set[int] = set()
    for doc in result.docstrings:
        if doc.span is not None:
            doc_lines.update(range(doc.span.start_line + 1, doc.span.end_line + 2))
    comment_lines: set[int] = set()
    for comment in result.comments:
        if comment.span is not None:
            comment_lines.update(range(comment.span.start_line + 1, comment.span.end_line + 2))
    spans: list[SymbolSpan] = []

    def _collect(items: Any) -> None:
        for item in items or ():
            name = str(getattr(item, "name", "") or "").strip()
            span = getattr(item, "span", None)
            if name and span is not None:
                body = getattr(item, "body_span", None)
                body_start = (body.start_line + 1) if body is not None else (span.start_line + 1)
                body_end = (body.end_line + 1) if body is not None else (span.end_line + 1)
                spans.append(
                    SymbolSpan(
                        name=name,
                        start_line=span.start_line + 1,
                        end_line=span.end_line + 1,
                        body_start_line=body_start,
                        body_end_line=body_end,
                    )
                )
            _collect(getattr(item, "children", ()))

    _collect(result.structure)
    return AstDocument(
        available=True,
        language=language,
        docstring_lines=frozenset(doc_lines),
        comment_lines=frozenset(comment_lines),
        symbols=tuple(spans),
    )


def skip_lines_for_anchor(lines: list[str], document: AstDocument) -> frozenset[int]:
    """1-based lines that should not be used as an anchor candidate."""
    if not document.available:
        return frozenset()
    skipped = set(document.docstring_lines)
    for number in document.comment_lines:
        if 1 <= number <= len(lines):
            stripped = lines[number - 1].strip()
            if not stripped or stripped.startswith(("//", "/*", "*", "*/", "#")):
                skipped.add(number)
    return frozenset(skipped)


def is_doc_or_comment_line(text: str, path: str, line: int) -> bool:
    """Whether 1-based ``line`` is a docstring or pure comment line.

    Returns False when AST parsing is unavailable so legacy behaviour stays intact.
    """
    if line <= 0:
        return False
    document = parse_document(text, path)
    if not document.available:
        return False
    lines = text.splitlines()
    if line > len(lines):
        return False
    if line in document.docstring_lines:
        return True
    if line in document.comment_lines:
        stripped = lines[line - 1].strip()
        return not stripped or stripped.startswith(("//", "/*", "*", "*/", "#"))
    return False


def strip_line_number_prefixes(text: str) -> str:
    """去掉 ``123| code`` 这类证据行号前缀。"""
    return "\n".join(_LINE_PREFIX_RE.sub("", line) for line in (text or "").splitlines())


def code_without_comments(text: str, path: str) -> str | None:
    """归一化代码：去注释/docstring/行号前缀/空白；语言不支持时返回 None。"""
    cleaned = strip_line_number_prefixes(text or "")
    if not cleaned.strip():
        return ""
    document = parse_document(cleaned, path)
    if not document.available:
        return None
    lines = cleaned.splitlines()
    kept: list[str] = []
    for index, line in enumerate(lines, start=1):
        stripped = line.strip()
        if index in document.docstring_lines:
            continue
        if index in document.comment_lines and (
            not stripped or stripped.startswith(_COMMENT_STARTS)
        ):
            continue
        normalized = " ".join(line.split())
        if normalized:
            kept.append(normalized)
    return "\n".join(kept)


def is_comment_only_change(old_text: str, new_text: str, path: str) -> bool:
    """新旧代码仅在注释/docstring/空白上有差异（类型标注不算注释）。"""
    if (old_text or "").strip() == (new_text or "").strip():
        return False
    old_code = code_without_comments(old_text, path)
    new_code = code_without_comments(new_text, path)
    if old_code is None or new_code is None:
        return False
    return old_code == new_code


class _StripAnnotations(ast.NodeTransformer):
    """移除 Python 类型标注（用于识别 type-only 改动）。"""

    def visit_arg(self, node: ast.arg) -> ast.AST:
        node.annotation = None
        return self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.returns = None
        return self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        node.returns = None
        return self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | None:
        if node.value is None:
            return None
        return ast.copy_location(ast.Assign(targets=[node.target], value=node.value), node)


def is_annotation_only_change(old_text: str, new_text: str, path: str) -> bool | None:
    """Python 下判断是否仅类型标注变化；TS/TSX 暂不判断（返回 None）。"""
    if language_for_path(path) != "python":
        return None
    old_tree = _python_parse(old_text or "")
    new_tree = _python_parse(new_text or "")
    if old_tree is None or new_tree is None:
        return None
    old_stripped = _StripAnnotations().visit(old_tree)
    new_stripped = _StripAnnotations().visit(new_tree)
    return ast.dump(old_stripped, include_attributes=False) == ast.dump(
        new_stripped, include_attributes=False
    )


def _python_parse(code: str) -> ast.Module | None:
    if not code.strip():
        return None
    dedented = textwrap.dedent(code)
    stripped = dedented.strip()
    candidates = [
        code,
        dedented,
        "if True:\n" + textwrap.indent(dedented, "    "),
        "def __dp__():\n" + textwrap.indent(dedented, "    "),
        "class __DP__:\n" + textwrap.indent(dedented, "    "),
    ]
    # 方案常引用单行控制语句头部（如 `if cond:`），补 pass 体以判断语法本身有效。
    if "\n" not in stripped and stripped.endswith(":"):
        candidates.insert(0, stripped + "\n    pass")
    for candidate in candidates:
        try:
            tree = ast.parse(candidate)
        except SyntaxError:
            continue
        return tree
    return None


@lru_cache(maxsize=8)
def _language_cached(language: str) -> Any:
    from tree_sitter_language_pack import get_language

    return get_language(language)


_JS_WRAPPERS: tuple[str, ...] = (
    "{code}",
    "function __dp__() {{\n{code}\n}}",
    "class __DP__ {{\n{code}\n}}",
)
_TSX_WRAPPERS: tuple[str, ...] = (
    "{code}",
    "function __dp__() {{\n{code}\n}}",
    "class __DP__ {{\n{code}\n}}",
    "const __dp__ = (<>{code}</>);",
)
# 保留常量供旧引用；实际候选在 _ts_tree_if_clean 中按片段形态动态构造。


def _ts_tree_if_clean(code: str, language: str) -> Any | None:
    """返回无语法错误的语法树；语法错误返回 None；语法不可用向上抛异常。"""
    from tree_sitter import Parser

    parser = Parser(_language_cached(language))
    if language == "tsx":
        candidates = [
            code,
            f"function __dp__() {{\n{code}\n}}",
            f"class __DP__ {{\n{code}\n}}",
            f"const __dp__ = (<>{code}</>);",
        ]
        # 方案常引用单行 JSX 起始标签片段（如 `<button ...>`），补闭合后判定语法有效。
        match = re.match(r"^<([A-Za-z][\w.-]*)\b", code.strip())
        if (
            match
            and code.rstrip().endswith(">")
            and not code.rstrip().endswith("/>")
            and "</" not in code
        ):
            candidates.append(f"const __dp__ = ({code}</{match.group(1)}>);")
    else:
        candidates = [
            code,
            f"function __dp__() {{\n{code}\n}}",
            f"class __DP__ {{\n{code}\n}}",
        ]
    for candidate in candidates:
        try:
            tree = parser.parse(candidate.encode("utf-8"))
        except Exception:
            return None
        if not tree.root_node.has_error:
            return tree
    return None


def syntax_ok(snippet: str, path: str) -> bool | None:
    """判断代码片段是否语法可解析；语言不支持/语法不可用时返回 None。"""
    code = strip_line_number_prefixes(snippet or "").strip()
    if not code:
        return False
    language = language_for_path(path)
    if not language:
        return None
    if language == "python":
        return _python_parse(code) is not None
    try:
        return _ts_tree_if_clean(code, language) is not None
    except Exception:  # noqa: BLE001 - grammar missing/load failure -> unknown
        return None


def _python_identifiers(code: str) -> tuple[list[str], set[str]] | None:
    tree = _python_parse(code)
    if tree is None:
        return None
    used: list[str] = []
    defined: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                used.append(node.id)
            else:
                defined.add(node.id)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or (
            isinstance(node, ast.ExceptHandler) and node.name
        ):
            defined.add(str(node.name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])
    return used, defined


_JS_ID_TYPES: frozenset[str] = frozenset({"identifier", "type_identifier"})
_JS_DEF_PARENTS: frozenset[str] = frozenset(
    {
        "function_declaration",
        "function_expression",
        "function",
        "generator_function_declaration",
        "class_declaration",
        "class",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
        "variable_declarator",
        "required_parameter",
        "optional_parameter",
        "catch_clause",
    }
)
_JS_PATTERN_CONTAINERS: frozenset[str] = frozenset(
    {"object_pattern", "array_pattern", "rest_pattern", "assignment_pattern"}
)
_JS_IMPORT_NODES: frozenset[str] = frozenset(
    {"import_statement", "import_clause", "named_imports", "import_specifier", "namespace_import"}
)


def _ts_identifiers(code: str, language: str) -> tuple[list[str], set[str]] | None:
    try:
        tree = _ts_tree_if_clean(code, language)
    except Exception:  # noqa: BLE001
        return None
    if tree is None:
        return None
    used: list[str] = []
    defined: set[str] = set()

    def walk(
        node: Any,
        *,
        def_ctx: bool,
        import_ctx: bool,
        type_param_ctx: bool,
        skip: bool,
    ) -> None:
        for index in range(node.child_count):
            child = node.child(index)
            if child is None:
                continue
            field = node.field_name_for_child(index)
            child_type = child.type
            if child_type == "comment":
                continue
            child_skip = skip or (
                node.type == "pair" and field == "key" and not def_ctx
            ) or (node.type in {"property_signature", "method_signature"} and field == "name")
            child_import = import_ctx or node.type in _JS_IMPORT_NODES
            child_type_param = type_param_ctx or node.type == "type_parameters"
            child_def = (
                (def_ctx and node.type in _JS_PATTERN_CONTAINERS)
                or (node.type in _JS_DEF_PARENTS and field in {"name", "pattern", "alias"})
                or (node.type == "formal_parameters" and child_type == "identifier")
            )
            if child_type in _JS_ID_TYPES:
                if child_skip:
                    continue
                name = child.text.decode("utf-8", "ignore")
                if child_def or child_import or child_type_param:
                    defined.add(name)
                else:
                    used.append(name)
            else:
                walk(
                    child,
                    def_ctx=child_def,
                    import_ctx=child_import,
                    type_param_ctx=child_type_param,
                    skip=child_skip,
                )

    walk(tree.root_node, def_ctx=False, import_ctx=False, type_param_ctx=False, skip=False)
    return used, defined


def introduced_undefined_identifiers(
    old_text: str, new_text: str, target_text: str, path: str
) -> list[str]:
    """新代码里新出现、但旧代码/目标文件/本片段都未定义的标识符（保守启发式）。"""
    language = language_for_path(path)
    if not language or not (new_text or "").strip():
        return []
    code = strip_line_number_prefixes(new_text)
    if language == "python":
        parsed = _python_identifiers(code)
        ignore = _PY_IGNORE
    else:
        parsed = _ts_identifiers(code, language)
        ignore = _JS_IGNORE
    if parsed is None:
        return []
    used, defined = parsed
    known = set(_IDENT_RE.findall(old_text or "")) | set(_IDENT_RE.findall(target_text or ""))
    result: list[str] = []
    for name in used:
        if name in defined or name in known or name in ignore or len(name) < 2:
            continue
        if name not in result:
            result.append(name)
    return result[:8]
