"""输出校验（harness 层）：决策/生成结果的最后防线。

结构校验由 pydantic 模型承担（port.py）；此处做跨字段语义校验。
"""

from __future__ import annotations

from collections.abc import Sequence

from devprompt_ai.domain.decision.port import RankComponentsOutput
from devprompt_ai.domain.errors import GenerationError
from devprompt_ai.domain.generate.claims import ClaimReport, match_claims
from devprompt_ai.domain.generate.ports import VariantDraft
from devprompt_ai.domain.models import FactResult


def validate_ranking(out: RankComponentsOutput, candidate_count: int) -> None:
    """校验排序索引，并把缺失候选按原始顺序补齐。

    2026-12-04：模型常只返回前 K 个候选（实测 8/50、17/50）。旧实现把这种
    合法但不完整的结果判为格式非法，重试两次仍失败。现在保留模型给出的前后
    关系，把未出现的索引按 0..n-1 的原始顺序追加，既满足完整排列约束，也不
    改写模型已选出的前排顺序。
    """
    order = list(out.order)
    if not order:
        raise GenerationError("排序输出为空", code=4003)
    if any(index < 0 or index >= candidate_count for index in order):
        raise GenerationError(
            "排序输出包含越界索引",
            code=4003,
            context={"candidate_count": candidate_count, "order": order},
        )
    if len(set(order)) != len(order):
        raise GenerationError(
            "排序输出包含重复索引",
            code=4003,
            context={"candidate_count": candidate_count, "order": order},
        )
    if len(order) < candidate_count:
        seen = set(order)
        order.extend(index for index in range(candidate_count) if index not in seen)
        out.order = order


def validate_variant(draft: VariantDraft) -> None:
    """单套输出校验：标题/正文非空（MUST-17 禁空壳输出）。"""
    if not draft.title.strip() or not draft.body.strip():
        raise GenerationError(
            "生成方案标题或正文为空",
            code=4003,
            context={
                "title_len": len(draft.title),
                "body_len": len(draft.body),
                "fallback": draft.fallback,
            },
        )


def validate_claims(
    draft: VariantDraft, facts: Sequence[FactResult], evidence_text: str = ""
) -> ClaimReport:
    """方案断言对账（2026-11-04）。

    只返回报告、不抛异常：证据缺口是**披露项**而不是流程失败——降档由调用方决定，
    重新生成反而会让模型为了凑覆盖率而删掉有价值的引用。
    ``evidence_text`` 承载目标代码片段 + 设计令牌证据（2026-11-11）。
    """
    return match_claims(draft.claims, facts, evidence_text)
