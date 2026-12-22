"""Code-domain plan structure diagnostics used by generation repair."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from devprompt_ai.domain.retrieval.ast_structure import (
    code_without_comments,
    introduced_undefined_identifiers,
    is_annotation_only_change,
    is_comment_only_change,
    strip_line_number_prefixes,
    syntax_ok,
)

CODE_HEADINGS: tuple[str, ...] = (
    "## 一、定位文件与组件",
    "## 二、实施修改",
    "## 三、一致性检查",
    "## 四、输出要求",
)
_PLACEHOLDERS: tuple[str, ...] = ("TODO", "TBD", "XXX", "待补充", "待填写")


@dataclass(frozen=True, slots=True)
class CodeDefect:
    code: str
    message: str
    severe: bool = True


@dataclass(frozen=True, slots=True)
class CodePair:
    old: str
    new: str


_FENCE_RE = re.compile(r"```[^\n]*\n?(.*?)```", re.S)
_BACKTICK_RE = re.compile(r"`([^`]+)`", re.S)
_NUMBERED_RE = re.compile(r"^\s*\d+\s*[|｜]")
_ITEM_START_RE = re.compile(r"^\s*\d+\s*[.、]\s*")


def _section_text(body: str, headings: Sequence[str], index: int) -> str:
    start = body.find(headings[index])
    if start < 0:
        return ""
    start += len(headings[index])
    end = len(body)
    for later in headings[index + 1 :]:
        pos = body.find(later, start)
        if pos >= 0:
            end = min(end, pos)
    return body[start:end].strip()


def _shorten(text: str, limit: int = 80) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def looks_like_code(text: str) -> bool:
    """粗略判断片段是否像代码（避免把自然语言说明当代码校验）。"""
    value = strip_line_number_prefixes(text or "").strip()
    if not value or not re.search(r"[A-Za-z_$]", value):
        return False
    if any(mark in value for mark in ("()", "{}", "[]", "=", ";", "=>", "==", ":=")):
        return True
    if re.search(r"[\w)\]]\s*[:=]\s*\S", value):
        return True
    return bool(
        re.search(
            r"\b(?:return|const|let|var|if|for|while|import|export|def|class|function|new)\b",
            value,
        )
    )


def _strip_marker(text: str, marker: str) -> str:
    value = text.lstrip()
    if value.startswith(marker):
        value = value[len(marker) :]
    while True:
        stripped = re.sub(r"^\s*(?:（[^）]*）|\([^)]*\))", "", value)
        if stripped == value:
            break
        value = stripped
    value = value.lstrip()
    if value[:1] in {"：", ":"}:
        value = value[1:]
    return value.lstrip()


_LINE_LABEL_RE = re.compile(r"\s*[（(]\s*第?\s*\d+(?:\s*[-~～]\s*\d+)?\s*行\s*[）)]\s*$")


def _strip_trailing_line_label(text: str) -> str:
    return _LINE_LABEL_RE.sub("", text).strip()


def _extract_snippet(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    fences = _FENCE_RE.findall(text)
    if fences:
        blocks = [block.strip("\n") for block in fences if block.strip()]
        if blocks:
            return "\n".join(blocks).strip()
    lines = text.splitlines()
    numbered: list[str] = []
    started = False
    for line in lines:
        if _NUMBERED_RE.match(line):
            started = True
            numbered.append(line)
        elif started:
            if _ITEM_START_RE.match(line) or "新代码" in line or "原代码" in line:
                break
            if line.strip():
                numbered.append(line)
            elif numbered and numbered[-1].strip():
                break
    if numbered:
        return strip_line_number_prefixes("\n".join(numbered)).strip()
    first_line = next((line.strip() for line in lines if line.strip()), "")
    first_line = re.split(r"\s*(?:→|->)\s*", first_line, maxsplit=1)[0].strip()
    inline = _BACKTICK_RE.search(first_line)
    if inline:
        return _strip_trailing_line_label(inline.group(1)).strip("`").strip()
    return _strip_trailing_line_label(first_line).strip("`").strip()


def extract_code_pairs(body: str) -> list[CodePair]:
    """从第二段解析「原代码 → 新代码」对照（支持围栏/行内/行号块）。"""
    section = _section_text(body or "", CODE_HEADINGS, 1)
    if not section:
        return []
    starts = [match.start() for match in re.finditer("原代码", section)]
    pairs: list[CodePair] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(section)
        chunk = section[start:end]
        new_pos = chunk.find("新代码")
        if new_pos < 0:
            continue
        old_raw = _strip_marker(chunk[:new_pos], "原代码")
        old_raw = re.split(r"\s*(?:→|->)\s*", old_raw, maxsplit=1)[0]
        new_raw = _strip_marker(chunk[new_pos + len("新代码") :], "新代码")
        old_snippet = _extract_snippet(old_raw)
        new_snippet = _extract_snippet(new_raw)
        if old_snippet and new_snippet:
            pairs.append(CodePair(old=old_snippet, new=new_snippet))
    return pairs


def _norm_code_lines(text: str, path: str) -> list[str]:
    cleaned = strip_line_number_prefixes(text or "")
    code = code_without_comments(cleaned, path)
    source = code if code is not None else cleaned
    return [" ".join(line.split()) for line in source.splitlines() if line.strip()]


_TOKEN_RE = re.compile(
    r"[A-Za-z_$][A-Za-z0-9_$]*|\d+|=>|==|!=|<=|>=|[{}()\[\];.,:?+\-*/%<>!&|=]"
)


def _is_subsequence(old_tokens: Sequence[str], target_tokens: Sequence[str]) -> bool:
    iterator = iter(target_tokens)
    return all(token in iterator for token in old_tokens)


def original_lines_match_target(old_snippet: str, target_text: str, target_path: str) -> bool:
    """原代码片段须能在目标文件中找到（空白归一化 / token 子序列，容忍换行与省略行）。"""
    old_code = code_without_comments(old_snippet, target_path)
    target_code = code_without_comments(target_text, target_path)
    old_source = old_code if old_code is not None else strip_line_number_prefixes(old_snippet)
    target_source = (
        target_code if target_code is not None else strip_line_number_prefixes(target_text)
    )
    old_blob = " ".join(old_source.split())
    target_blob = " ".join(target_source.split())
    if old_blob and old_blob in target_blob:
        return True
    old_tokens = _TOKEN_RE.findall(old_source)
    if old_tokens and _is_subsequence(old_tokens, _TOKEN_RE.findall(target_source)):
        return True
    old_lines = _norm_code_lines(old_snippet, target_path)
    if not old_lines:
        return False
    target_lines = _norm_code_lines(target_text, target_path)
    meaningful = [line for line in old_lines if len(line) >= 4 or any(ch.isalnum() for ch in line)]
    if not meaningful:
        meaningful = old_lines
    hits = 0
    for line in meaningful:
        if line in {"...", "…", "// ...", "/* ... */"}:
            continue
        if line in target_lines or line in target_blob:
            hits += 1
            continue
        return False
    return hits > 0


def diagnose_code_draft(
    body: str,
    changes: Sequence[str],
    *,
    claims_count: int = 0,
    target_path: str = "",
    target_text: str = "",
    anchor_invalid: Sequence[str] = (),
    claim_issues: Sequence[str] = (),
) -> list[CodeDefect]:
    """结构化诊断：结构 + 原代码落地 + 语法 + 纯注释改动 + 未定义符号 + 锚点/claims。"""
    defects: list[CodeDefect] = [
        CodeDefect("structure", message)
        for message in diagnose_code_plan(body, changes, claims_count=claims_count)
    ]
    bad_anchors = [str(item) for item in anchor_invalid if str(item).strip()]
    if bad_anchors:
        defects.append(
            CodeDefect(
                "anchor_invalid",
                "以下锚点无效（文件不存在/行号越界/注释或docstring）："
                + "、".join(bad_anchors[:5]),
            )
        )
    for issue in claim_issues[:8]:
        if str(issue).strip():
            defects.append(CodeDefect("claim_issue", str(issue), severe=False))
    if not (target_path and target_text):
        return defects
    pairs = extract_code_pairs(body)
    valid_pairs = [
        pair for pair in pairs if looks_like_code(pair.old) and looks_like_code(pair.new)
    ]
    bad_new_pairs = [
        pair for pair in pairs if looks_like_code(pair.old) and not looks_like_code(pair.new)
    ]
    if not valid_pairs:
        defects.append(
            CodeDefect(
                "missing_pair",
                "第二段未给出可解析的「原代码 → 新代码」代码对"
                "（必须引用真实代码并给出可执行新代码）",
            )
        )
    for pair in bad_new_pairs:
        if pair not in valid_pairs:
            defects.append(
                CodeDefect("syntax_error", "新代码不是可执行代码：" + _shorten(pair.new))
            )
    for pair in valid_pairs:
        if not original_lines_match_target(pair.old, target_text, target_path):
            defects.append(
                CodeDefect(
                    "orig_not_found",
                    "原代码在目标文件中未找到（行号/内容与证据不符）：" + _shorten(pair.old),
                )
            )
        new_stripped = code_without_comments(pair.new, target_path)
        if (
            pair.old.strip() == pair.new.strip()
            or (new_stripped is not None and not new_stripped.strip())
            or is_comment_only_change(pair.old, pair.new, target_path)
        ):
            defects.append(
                CodeDefect(
                    "comment_only",
                    "改动仅涉及注释/文档字符串或与原代码相同，未修改可执行代码："
                    + _shorten(pair.old),
                )
            )
        elif is_annotation_only_change(pair.old, pair.new, target_path) is True:
            defects.append(
                CodeDefect(
                    "annotation_only",
                    "改动仅涉及类型标注，未修改运行时逻辑",
                    severe=False,
                )
            )
        if syntax_ok(pair.new, target_path) is False:
            defects.append(
                CodeDefect("syntax_error", "新代码语法错误或代码块被截断：" + _shorten(pair.new))
            )
        undefined = introduced_undefined_identifiers(
            pair.old, pair.new, target_text, target_path
        )
        if undefined:
            declared_in_body = [
                name
                for name in undefined
                if not re.search(rf"\b(?:import|from)\s+{re.escape(name)}\b", body or "")
            ]
            if declared_in_body:
                defects.append(
                    CodeDefect(
                        "undefined_symbol",
                        "新代码引入未定义符号：" + "、".join(declared_in_body[:5]),
                    )
                )
    return defects


def diagnose_code_plan(
    body: str,
    changes: Sequence[str],
    *,
    claims_count: int = 0,
) -> list[str]:
    """Return human-readable defects; empty list means structure is acceptable."""
    defects: list[str] = []
    text = body or ""
    for heading in CODE_HEADINGS:
        if heading not in text:
            defects.append(f"缺少标准小标题：{heading}")
    for index, heading in enumerate(CODE_HEADINGS):
        if heading in text and not _section_text(text, CODE_HEADINGS, index):
            defects.append(f"段落内容为空：{heading}")
    placeholders = [marker for marker in _PLACEHOLDERS if marker in text]
    if placeholders:
        defects.append("残留占位符：" + "、".join(placeholders))
    if not any(str(item).strip() for item in changes or ()):
        defects.append("changes 数组为空：必须逐条列出交付物/改动点")
    section2 = _section_text(text, CODE_HEADINGS, 1)
    if section2 and ("原代码" not in section2 or "新代码" not in section2):
        defects.append("实施修改段必须逐条给出「原代码 → 新代码」对照")
    section4 = _section_text(text, CODE_HEADINGS, 3)
    if section4:
        if "验收" not in section4:
            defects.append("输出要求段缺少验收步骤（rg 检索命令、测试命令、页面确认方式）")
        if "影响面" not in section4:
            defects.append("输出要求段缺少影响面文件清单")
        if "回滚" not in section4:
            defects.append("输出要求段缺少回滚方式")
    if claims_count <= 0:
        defects.append("claims 为空：必须逐条声明正文中实际引用的文件/符号/行号/令牌")
    return defects
