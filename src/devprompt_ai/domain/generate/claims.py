"""断言级证据账本（2026-11-04，纯函数零 I/O，MUST-06）。

方案的「完整路径 + 行号 + token 出处」承诺需要机器校验，但生成后校验若只查标题/正文
非空——证据链在「七项事实通过」与「方案正文」之间就是断的。这里补上对账环节：

模型在生成同一次调用里逐条声明引用（``VariantDraft.claims``），本模块把每条断言映射到
负责核对的 ``FactResult``，覆盖不足时由调用方降档——不重新生成，只标注与留痕。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from devprompt_ai.common.i18n import DEFAULT_LOCALE, Locale, tr
from devprompt_ai.domain.generate.ports import Claim
from devprompt_ai.domain.models import FactResult
from devprompt_ai.domain.retrieval.ast_structure import is_doc_or_comment_line

_CLAIM_REF_RE: Final = re.compile(
    r"^(?P<path>[^:\n]+?):(?P<start>\d+)(?:-(?P<end>\d+))?(?::\s*(?P<rest>.+))?$"
)
_IDENT_RE: Final = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_CODEISH_RE: Final = re.compile(r"[(){};=\[\]]|:=|=>|==")

#: 可交付的最低断言覆盖率。低于它说明正文引用大面积无取证支撑（MUST-08：唯一判定位置）。
CLAIM_COVERAGE_MIN: Final[float] = 0.8

#: claim.kind → 负责核对该断言的事实键。
#: ``test`` 只出现在 ``absence.negates`` 里（2026-11-11）：核测试文件是否存在。
_KIND_FACT: Final[dict[str, str]] = {
    "file": "target_file_exists",
    "symbol": "symbol_in_file",
    "line": "symbol_in_file",
    "token": "token_defined",
    "test": "test_file_exists",
}


@dataclass(frozen=True, slots=True)
class ClaimReport:
    """一次对账结果。

    ``undeclared=True``（2026-11-05）：模型一条引用都没声明。此前 coverage 记 1.0，
    等于「不声明 = 完全覆盖」，是断言对账唯一可被绕过的口子；现在记 0 并显式标记。
    """

    total: int
    covered: int
    uncovered: tuple[str, ...]
    coverage: float
    undeclared: bool = False
    #: 其中「如实报告某引用不存在」且取证实为失败（kind=absence）的条数（2026-11-06）。
    absent_ok: int = 0

    def render(self, locale: Locale = DEFAULT_LOCALE) -> str:
        """快照用的一句摘要（前端直接展示，不含判定）。"""
        if self.undeclared:
            return tr("claims.render.undeclared", locale)
        if self.total == 0:
            return ""
        missing = len(self.uncovered)
        text = tr(
            "claims.render.summary",
            locale,
            covered=self.covered,
            total=self.total,
            missing=missing,
        )
        if self.absent_ok:
            text += tr("claims.render.absent", locale, count=self.absent_ok)
        return text


def _normalize(text: str) -> str:
    return text.replace("\\", "/").strip().lower()


def _line_hit(target: str, haystack: str) -> bool:
    """line 断言的证据形态是片段里的「行号|内容」标记，而非「路径:行号」整串。"""
    path, sep, line = target.rpartition(":")
    number = line.strip()
    if not sep or not number:
        return False
    if "-" in number:
        start, _dash, _end = number.partition("-")
        number = start.strip()
    if not number.isdigit():
        return False
    if f"{number}|" not in haystack:
        return False
    path_needle = _normalize(path)
    return not path_needle or path_needle in haystack


def _target_variants(target: str) -> tuple[str, ...]:
    raw = _normalize(target)
    if not raw:
        return ()
    variants: list[str] = [raw]
    if ":" in raw:
        tail = raw.rsplit(":", 1)[-1]
        if not (tail.isdigit() or "-" in tail):
            # e.g. "path/file.py:262:getUri(config)" -> "geturi(config)"
            last = tail
            if last:
                variants.append(last)
            parts = raw.split(":")
            if len(parts) >= 2 and parts[0].endswith((".js", ".ts", ".tsx", ".jsx", ".py")):
                variants.append(":".join(parts[:2]))
    if "@" in raw:
        before, _, after = raw.partition("@")
        if before:
            variants.append(before)
        if after:
            variants.append(after)
    return tuple(dict.fromkeys(v for v in variants if v))


def match_claims(
    claims: Sequence[Claim], facts: Sequence[FactResult], evidence_text: str = ""
) -> ClaimReport:
    """逐条核对断言是否被取证支撑。

    ``evidence_text``（2026-11-11）承载「目标代码片段 + 设计令牌证据 + 目标文件路径」，
    是 symbol / file / line / token 四类断言的**首选**证据源：命中即算覆盖。此前只核
    ``FactResult.evidence``，导致引用 JSX 组件、跨文件路径、行号、AntD 类 token 的断言
    恒判未覆盖（账本失真）。

    匹配不到时回退旧判据：对应事实 ``passed`` 且该事实证据文本含 ``target``。
    匹配一律大小写不敏感，路径反斜杠归一为正斜杠。

    空 claims 按「未声明」处理，coverage 记 0，不视为完全覆盖。
    """
    if not claims:
        return ClaimReport(total=0, covered=0, uncovered=(), coverage=0.0, undeclared=True)

    index: dict[str, FactResult] = {f.key: f for f in facts}
    haystack = _normalize(evidence_text)
    uncovered: list[str] = []
    covered = 0
    absent_ok = 0
    for claim in claims:
        if claim.kind == "absence":
            # 「未找到 X」这类**如实的否定结论**（2026-11-06）：判据与正向声明相反——
            # 该类别取证**失败**才算覆盖（东西确实不存在）；取证通过说明东西其实存在，
            # 这条否定声明本身就是错的，记 uncovered。
            # 上限：失败时证据文本恒为「未找到」、不含 target，故无法核到具体名字。
            fact_key = _KIND_FACT.get(claim.negates or "")
            fact = index.get(fact_key) if fact_key is not None else None
            if fact is not None and not fact.passed:
                absent_ok += 1
                covered += 1
            else:
                uncovered.append(claim.target)
            continue
        variants = _target_variants(claim.target)
        if any(needle in haystack for needle in variants) or (
            claim.kind == "line" and _line_hit(claim.target, haystack)
        ):
            covered += 1
            continue
        needle = variants[0] if variants else ""
        fact_key = _KIND_FACT.get(claim.kind)
        fact = index.get(fact_key) if fact_key is not None else None
        if fact is None or not fact.passed:
            uncovered.append(claim.target)
            continue
        if needle and needle in _normalize(fact.evidence):
            covered += 1
        else:
            uncovered.append(claim.target)

    total = len(claims)
    return ClaimReport(
        total=total,
        covered=covered,
        uncovered=tuple(uncovered),
        coverage=covered / total,
        absent_ok=absent_ok,
    )


def _normalize_claim_path(path: str) -> str:
    value = (path or "").strip().strip("`").replace("\\", "/")
    value = re.sub(r"/{2,}", "/", value)
    while value.startswith("./"):
        value = value[2:]
    return value.lstrip("/")


def _split_symbol_prefix(target: str) -> tuple[str, str]:
    """兼容 ``symbol@path:line`` 与 ``path:line:content`` 两种 Claim 形态。"""
    raw = (target or "").strip().strip("`")
    if "@" in raw:
        symbol, rest = raw.split("@", 1)
        if (
            _IDENT_RE.match(symbol.strip())
            and _CLAIM_REF_RE.match(rest.strip())
        ):
            return symbol.strip().strip("`"), rest.strip().strip("`")
    return "", raw


def _parse_ref(target: str) -> tuple[str, int, int | None, str] | None:
    """解析 ``path:line`` / ``path:line-range`` / ``path:line:rest`` 形态。"""
    _, core = _split_symbol_prefix(target)
    match = _CLAIM_REF_RE.match(core)
    if match is None:
        return None
    path = _normalize_claim_path(match.group("path"))
    if not path:
        return None
    start = int(match.group("start"))
    end_raw = match.group("end")
    end = int(end_raw) if end_raw else None
    rest = (match.group("rest") or "").strip()
    return path, start, end, rest


def _strip_line_suffix(path: str) -> str:
    match = _CLAIM_REF_RE.match((path or "").strip().strip("`"))
    return match.group("path") if match is not None else path


def _claim_path(claim: Claim) -> str:
    target = (claim.target or "").strip()
    if claim.kind == "file":
        return _normalize_claim_path(_strip_line_suffix(target))
    if claim.kind in {"line", "symbol", "token"}:
        ref = _parse_ref(target)
        if ref is not None:
            return ref[0]
    return ""


def extract_claim_paths(claims: Sequence[Claim], *, limit: int = 8) -> list[str]:
    """提取 claims 中引用的文件路径（去重保序，供调用方读取文件核对）。"""
    paths: list[str] = []
    for claim in claims:
        path = _claim_path(claim)
        if path and path not in paths:
            paths.append(path)
        if len(paths) >= limit:
            break
    return paths


def _line_window(lines: list[str], start: int, end: int | None) -> str:
    last = end if end is not None and end >= start else start
    lo = max(0, start - 1)
    hi = min(len(lines), last)
    return " ".join(" ".join(line.split()) for line in lines[lo:hi])


def verify_claim_targets(
    claims: Sequence[Claim],
    *,
    target_path: str = "",
    target_text: str = "",
    file_texts: Mapping[str, str] | None = None,
    missing_paths: Sequence[str] = (),
) -> list[str]:
    """claims 与真实文件落地核对（兼容现有 Claim 形态）。

    无法判定（文件未读取/解析失败）的事项保守跳过，不制造假阳性。
    """
    files: dict[str, str] = {}
    for path, text in (file_texts or {}).items():
        normalized = _normalize_claim_path(path)
        if normalized and text is not None:
            files[normalized] = text
    normalized_target = _normalize_claim_path(target_path)
    if normalized_target and target_text and normalized_target not in files:
        files[normalized_target] = target_text
    missing = {_normalize_claim_path(path) for path in missing_paths if path}
    blob = "\n".join(files.values())
    issues: list[str] = []
    for claim in claims:
        kind = claim.kind
        target = (claim.target or "").strip().strip("`")
        if kind == "file":
            path = _claim_path(claim)
            if path and path in missing:
                issues.append(f"file 断言的文件不存在：{target}")
            continue
        if kind == "line":
            ref = _parse_ref(target)
            if ref is None:
                continue
            path, start, end, rest = ref
            if path in missing:
                issues.append(f"line 断言的文件不存在：{target}")
                continue
            file_text = files.get(path)
            if file_text is None:
                continue
            lines = file_text.splitlines()
            if start < 1 or start > len(lines) or (
                end is not None and (end < start or end > len(lines))
            ):
                issues.append(f"行号越界：{target}（文件共 {len(lines)} 行）")
                continue
            if is_doc_or_comment_line(file_text, path, start):
                issues.append(f"行断言指向注释/文档字符串：{target}")
                continue
            content = re.split(r"\s*(?:→|->)\s*", rest, maxsplit=1)[0].strip()
            if (
                content
                and _CODEISH_RE.search(content)
                and not re.search(r"[\u4e00-\u9fff]", content)
            ):
                wanted = " ".join(content.split())
                if wanted not in _line_window(lines, start, end) and wanted not in " ".join(
                    " ".join(line.split()) for line in lines
                ):
                    issues.append(f"行内容与目标文件不符：{target}")
            continue
        if kind == "symbol":
            symbol_prefix, _ = _split_symbol_prefix(target)
            ref = _parse_ref(target)
            if ref is not None:
                path, start, end, rest = ref
                if path in missing:
                    issues.append(f"symbol 断言的文件不存在：{target}")
                    continue
                file_text = files.get(path)
                if file_text is None:
                    continue
                lines = file_text.splitlines()
                if start < 1 or start > len(lines) or (
                    end is not None and (end < start or end > len(lines))
                ):
                    issues.append(f"符号行号越界：{target}")
                    continue
                name = (symbol_prefix or rest).split("(")[0].strip()
                if _IDENT_RE.match(name) and name not in file_text:
                    issues.append(f"符号不在目标文件中：{target}")
                continue
            name = target.split("(")[0].strip()
            if _IDENT_RE.match(name) and blob and not re.search(
                rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])", blob
            ):
                issues.append(f"symbol 断言引用的符号在已核对文件中不存在：{target}")
            continue
        if kind == "absence":
            negates = str(claim.negates or "")
            name = target.split("(")[0].strip()
            if (
                negates in {"symbol", "file"}
                and _IDENT_RE.match(name)
                and blob
                and re.search(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])", blob)
            ):
                issues.append(f"absence 断言与已核对文件矛盾（文件中已出现 {name}）：{target}")
            continue
    return issues
