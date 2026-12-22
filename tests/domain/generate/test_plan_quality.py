"""Code plan diagnostics tests."""

from __future__ import annotations

from devprompt_ai.domain.generate.plan_quality import (
    diagnose_code_draft,
    diagnose_code_plan,
    extract_code_pairs,
    looks_like_code,
    original_lines_match_target,
)

GOOD = """## 一、定位文件与组件
`src/click/utils.py` 的 echo 函数。
## 二、实施修改
原代码：`return x` → 新代码：`return y`。
## 三、一致性检查
未取证到项目令牌定义。
## 四、输出要求
验收步骤：rg echo src/click/utils.py；测试命令：pytest tests/test_utils.py；页面确认：无。
影响面文件清单：src/click/utils.py。
回滚方式：git checkout -- src/click/utils.py。
"""


def test_good_code_plan_passes() -> None:
    assert diagnose_code_plan(GOOD, ["修改 echo"], claims_count=2) == []


def test_missing_sections_and_claims_are_reported() -> None:
    defects = diagnose_code_plan("## 一、定位文件与组件\nTODO", [], claims_count=0)
    text = "\n".join(defects)
    assert "实施修改" in text and "输出要求" in text
    assert "占位符" in text and "changes" in text and "claims" in text


_TARGET_TS = (
    "export function f() {\n"
    "  const x = 1;\n"
    "  machine.send({\n"
    "    type: ActionTypes.UpdateVirtualConfiguration,\n"
    "    options: virtual.options,\n"
    "  })\n"
    "}\n"
)


def _draft(section2: str) -> str:
    return (
        "## 一、定位文件与组件\n`src/a.ts` 的 f。\n"
        f"## 二、实施修改\n{section2}\n"
        "## 三、一致性检查\n未取证到项目令牌定义。\n"
        "## 四、输出要求\n验收步骤：rg f src/a.ts；测试：pnpm test；页面确认：无。\n"
        "影响面文件清单：src/a.ts。\n回滚方式：git checkout -- src/a.ts。\n"
    )


def test_extract_code_pairs_supports_inline_backtick_and_numbered_blocks() -> None:
    inline = _draft(
        "原代码：`const x = 1;` → 新代码：`const x = compute();`\n"
        "第二项：原代码（第4行）：`type: ActionTypes.UpdateVirtualConfiguration` "
        "→ 新代码：`type: ActionTypes.Other`"
    )
    pairs = extract_code_pairs(inline)
    assert len(pairs) == 2
    assert pairs[0].old == "const x = 1;" and pairs[0].new == "const x = compute();"
    assert pairs[1].old == "type: ActionTypes.UpdateVirtualConfiguration"
    numbered = _draft(
        "1. 原代码：\n   2|   const x = 1;\n新代码：\n   2|   const x = compute();\n"
    )
    pairs = extract_code_pairs(numbered)
    assert pairs and pairs[0].old == "const x = 1;" and pairs[0].new == "const x = compute();"
    assert looks_like_code("const x = 1;") is True
    assert looks_like_code("增加使用该参数处理逻辑") is False


def test_original_lines_match_target_tolerates_wrapping_and_omitted_lines() -> None:
    old = "machine.send({ type: ActionTypes.UpdateVirtualConfiguration, options: virtual.options })"
    assert original_lines_match_target(old, _TARGET_TS, "src/a.ts") is True
    bogus = "machine.send({ bogusToken: nope() })"
    assert original_lines_match_target(bogus, _TARGET_TS, "src/a.ts") is False


def test_diagnose_code_draft_flags_known_defect_categories() -> None:
    good_s2 = (
        "原代码：`const x = 1;` → 新代码：`const x = 2;`\n"
    )
    good = diagnose_code_draft(
        _draft(good_s2),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
    )
    assert [item for item in good if item.severe] == []

    comment_only = diagnose_code_draft(
        _draft("原代码：`const x = 1;` → 新代码：`// const x = 1;`\n"),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
    )
    assert "comment_only" in {item.code for item in comment_only if item.severe}

    bad_syntax = diagnose_code_draft(
        _draft("原代码：`const x = 1;` → 新代码：`const x = compute(;`\n"),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
    )
    assert "syntax_error" in {item.code for item in bad_syntax if item.severe}

    undefined = diagnose_code_draft(
        _draft("原代码：`const x = 1;` → 新代码：`const x = scrollToOption(isScrolling);`\n"),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
    )
    assert "undefined_symbol" in {item.code for item in undefined if item.severe}

    orig_missing = diagnose_code_draft(
        _draft("原代码：`const totallyFake = 999;` → 新代码：`const x = compute();`\n"),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
    )
    assert "orig_not_found" in {item.code for item in orig_missing if item.severe}


def test_diagnose_code_draft_annotation_only_is_soft_and_import_declared_ok() -> None:
    target_py = "def echo(message):\n    value = message.json()\n    return value\n"
    body = _draft(
        "原代码：`def echo(message: object):` → 新代码：`def echo(message: str):`\n"
    )
    defects = diagnose_code_draft(
        body,
        ["修改类型"],
        claims_count=2,
        target_path="src/utils.py",
        target_text=target_py,
    )
    annotation = [item for item in defects if item.code == "annotation_only"]
    assert annotation and annotation[0].severe is False
    import_body = _draft(
        "原代码：`value = message.json()` → "
        "新代码：`value = re.sub(r'\\s+', ' ', message.json())`\n"
        "需确保文件头部存在 `import re`。\n"
    )
    import_defects = diagnose_code_draft(
        import_body,
        ["修改 echo"],
        claims_count=2,
        target_path="src/utils.py",
        target_text=target_py,
    )
    assert "undefined_symbol" not in {item.code for item in import_defects if item.severe}


def test_diagnose_code_draft_passes_through_anchor_and_claim_issues() -> None:
    defects = diagnose_code_draft(
        _draft("原代码：`const x = 1;` → 新代码：`const x = compute();`\n"),
        ["修改 x"],
        claims_count=2,
        target_path="src/a.ts",
        target_text=_TARGET_TS,
        anchor_invalid=["src/a.ts:999"],
        claim_issues=["行号越界：src/a.ts:999"],
    )
    codes = {item.code for item in defects if item.severe}
    all_codes = {item.code for item in defects}
    assert "anchor_invalid" in codes
    assert "claim_issue" in all_codes
    assert all(item.severe is False for item in defects if item.code == "claim_issue")
