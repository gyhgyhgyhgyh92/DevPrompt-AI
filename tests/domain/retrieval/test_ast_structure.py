"""AST structure helper tests: docstring/comment exclusion and safe fallback."""

from __future__ import annotations

from devprompt_ai.domain.retrieval.ast_structure import (
    code_without_comments,
    introduced_undefined_identifiers,
    is_annotation_only_change,
    is_comment_only_change,
    is_doc_or_comment_line,
    parse_document,
    strip_line_number_prefixes,
    syntax_ok,
)
from devprompt_ai.domain.retrieval.locate import _pick_anchor_line


def test_python_docstring_lines_are_excluded_from_anchor() -> None:
    text = (
        "def echo(message):\n"
        '    """echo json output 不要转义中文 文档说明\n'
        "    json output docs\n"
        '    """\n'
        "    value = message.json()\n"
        "    return value\n"
    )
    doc = parse_document(text, "src/click/utils.py")
    assert doc.available is True
    assert 2 in doc.docstring_lines and 4 in doc.docstring_lines
    assert is_doc_or_comment_line(text, "src/click/utils.py", 2) is True
    assert is_doc_or_comment_line(text, "src/click/utils.py", 5) is False
    anchor = _pick_anchor_line(text, 1, "echo json output 不要转义中文", path="src/click/utils.py")
    assert anchor not in {2, 3, 4}


def test_js_comment_and_unknown_language_fallback() -> None:
    text = "/** docs about Button type */\n// comment\nfunction Button() {\n  return 1;\n}\n"
    doc = parse_document(text, "button.tsx")
    assert doc.available is True
    assert is_doc_or_comment_line(text, "button.tsx", 1) is True
    assert is_doc_or_comment_line(text, "button.tsx", 3) is False
    unknown = parse_document("hello", "README.md")
    assert unknown.available is False
    assert is_doc_or_comment_line("hello", "README.md", 1) is False


def test_comment_only_change_ignores_comments_and_docstrings() -> None:
    old = 'def f(x):\n    """old doc"""\n    return x + 1\n'
    new = 'def f(x):\n    """new doc"""\n    # comment\n    return x + 1\n'
    assert is_comment_only_change(old, new, "a.py") is True
    assert is_comment_only_change("return x + 1", "return x + 2", "a.py") is False
    assert "comment" not in (code_without_comments(new, "a.py") or "")
    js_old = "function f(x) {\n  // old\n  return x + 1;\n}"
    js_new = "function f(x) {\n  /* new */\n  return x + 1;\n}"
    assert is_comment_only_change(js_old, js_new, "a.ts") is True


def test_annotation_only_is_separate_from_comment_only() -> None:
    old = "def f(x: int) -> str:\n    return str(x)"
    new = "def f(x: str):\n    return str(x)"
    assert is_comment_only_change(old, new, "a.py") is False
    assert is_annotation_only_change(old, new, "a.py") is True
    assert is_annotation_only_change(old, old, "a.py") is True
    assert is_annotation_only_change(old, new, "a.ts") is None


def test_syntax_ok_handles_fragments_and_errors() -> None:
    assert syntax_ok("if url.lower():", "a.py") is True
    assert syntax_ok("if re.match('^' + prefix, url):", "a.py") is True
    assert syntax_ok("def f(:\n", "a.py") is False
    assert syntax_ok("set(header) { const self = this; }", "a.ts") is True
    assert syntax_ok("const x = { a: 1;", "a.ts") is False
    assert syntax_ok("if (a) {", "a.ts") is False
    assert syntax_ok(
        '<button className="btn" data-testid="x" disabled={disabled}>', "a.tsx"
    ) is True
    assert syntax_ok("hello", "README.md") is None


def test_introduced_undefined_identifiers() -> None:
    assert introduced_undefined_identifiers(
        "const x = 1;", "scrollToOption(isScrolling);", "const x = 1;", "a.ts"
    ) == ["scrollToOption", "isScrolling"]
    assert (
        introduced_undefined_identifiers(
            "const x = 1;",
            "function ok(a) { const scrollToOption = a; return scrollToOption; }",
            "const x = 1;",
            "a.ts",
        )
        == []
    )
    assert introduced_undefined_identifiers(
        "x = 1", "return missing_fn(x)", "def target(): pass", "a.py"
    ) == ["missing_fn"]
    assert introduced_undefined_identifiers("x = 1", "return x", "x = 2", "a.py") == []


def test_strip_line_number_prefixes() -> None:
    assert strip_line_number_prefixes("216|   set(a) {\n217|  b") == "  set(a) {\n b"
