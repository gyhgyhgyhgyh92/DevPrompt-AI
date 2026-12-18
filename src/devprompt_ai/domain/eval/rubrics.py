"""判定 rubric 与 Judge 提示词唯一来源（自建 Judge 与 promptfoo llm-rubric 共用）。"""

from __future__ import annotations

import hashlib
import json
from typing import Final

RUBRICS: Final[dict[str, str]] = {
    "plan_quality": (
        "评价对象是「本轮给出的方案正文」本身。判定通过需同时满足："
        "1) 紧扣用户需求，给出明确、可执行的修改内容（文件/组件/变更点），不是空泛复述；"
        "2) 引用的文件、符号、行号、令牌来自本轮证据，不编造无法核实的锚点；"
        "3) 结构完整（定位、实施、核验等关键信息齐备）。"
        "只根据给定文本评判，不得推测方案在真实仓库中执行后的效果或下游 Agent 的表现。"
    ),
    "skill_adherence": (
        "评价对象是「本轮给出的方案正文」是否遵守了注入的技能规范条目。"
        "判定通过需同时满足：1) 方案实质体现了技能中与本需求相关的关键条目；"
        "2) 没有违反技能中的禁令；3) 未把无关技能内容硬塞进方案。"
        "只根据给定文本评判，不推测执行效果。"
    ),
    "answer_quality": (
        "评价对象是「本轮纯回答正文」本身。判定通过需同时满足："
        "1) 直接回答了用户问题，结论明确；"
        "2) 与上一轮方案/上下文一致，不编造未出现的改动；"
        "3) 简洁可读。只根据给定文本评判。"
    ),
}

RUBRIC_VERSIONS: Final[dict[str, str]] = {
    "plan_quality": "v1",
    "skill_adherence": "v1",
    "answer_quality": "v1",
}

JUDGE_SYSTEM: Final[str] = (
    "你是严格的离线评测裁判。只依据给定评价标准与用户需求，判断待评输出是否通过。"
    "不要复述原文，不要调用外部工具，不要推测真实执行效果；"
    '只输出 JSON 对象：{"passed": true 或 false, "reason": "不超过 200 字的理由"}。'
)

JUDGE_USER_TEMPLATE: Final[str] = (
    "【评价标准】\n{rubric}\n\n【用户需求】\n{sentence}\n\n【待评输出】\n{output}\n"
)

PAIRWISE_USER_TEMPLATE: Final[str] = (
    "【评价标准】\n{rubric}\n\n【用户需求】\n{sentence}\n\n"
    "【候选 A】\n{left}\n\n【候选 B】\n{right}\n\n"
    "请比较哪个候选更符合评价标准；只输出 JSON 对象："
    '{"winner": "A" 或 "B" 或 "tie", "reason": "不超过 200 字的理由"}。'
)


def rubric_text(rubric_id: str) -> str:
    if rubric_id not in RUBRICS:
        raise KeyError(f"未知 rubric：{rubric_id}")
    return RUBRICS[rubric_id]


def judge_user_prompt(rubric_id: str, sentence: str, output: str) -> str:
    return JUDGE_USER_TEMPLATE.format(
        rubric=rubric_text(rubric_id), sentence=sentence, output=output
    )


def pairwise_user_prompt(rubric_id: str, sentence: str, left: str, right: str) -> str:
    return PAIRWISE_USER_TEMPLATE.format(
        rubric=rubric_text(rubric_id), sentence=sentence, left=left, right=right
    )


def judge_version(rubric_id: str, model_id: str, params: dict[str, object] | None = None) -> str:
    """Judge 版本指纹：rubric/提示词/输出 schema/模型/参数任一变化即换版本。"""
    payload = {
        "rubric_id": rubric_id,
        "rubric_version": RUBRIC_VERSIONS.get(rubric_id, "v1"),
        "rubric": rubric_text(rubric_id),
        "system": JUDGE_SYSTEM,
        "user_template": JUDGE_USER_TEMPLATE,
        "schema": "JudgeVerdict(passed:bool,reason:str)",
        "model_id": model_id,
        "params": params or {},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
