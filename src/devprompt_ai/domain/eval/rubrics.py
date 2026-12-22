"""判定 rubric 与 Judge 提示词唯一来源（自建 Judge 与 promptfoo llm-rubric 共用）。"""

from __future__ import annotations

import hashlib
import json
from typing import Final

RUBRICS: Final[dict[str, str]] = {
    "plan_quality": (
        "评价对象是「本轮给出的方案正文」本身。依据 Google Engineering Practices 代码审查标准，"
        "判定通过必须同时满足以下四项（任一项不满足即 fail）：\n"
        "A. 功能实现（Functionality/Correctness）：必须针对用户需求给出真实、可执行的代码修改，"
        "新代码实现需求行为；以下任一情形 fail：只改注释、docstring、类型标注或格式；只给伪代码、"
        "「假设实现」、签名说明或「拟新增」而不给实际代码；改动与需求无关；只新增属性/字段却未修改"
        "使用位置；新代码语法错误、代码块截断或引用未定义符号。\n"
        "B. 事实依据（Groundedness）：引用的文件、符号、行号与「原代码」"
        "必须能在【本轮证据】中核实；"
        "以下任一情形 fail：声称「原无此方法/属性/不存在」但证据中已存在；原代码或行号与证据不符；"
        "引用不存在的文件/符号/无效锚点。只核对方案对既有代码与证据的引用；"
        "不得因为证据不能证明拟新增代码的执行效果或未提供新 API 文档而判 fail。\n"
        "C. 完整性（Completeness）：四段式齐全且有实质内容；第二段逐条给出「原代码→新代码」"
        "（行内或代码块均可）并展示实际代码改动；"
        "第四段含验收步骤、影响面文件清单与回滚方式；claims 与正文引用一致。\n"
        "D. 一致性（Consistency）：正文、changes、claims 与证据互不矛盾。\n"
        "不因代码风格、命名偏好或非最优工程实践判 fail（Google 原则）；"
        "只根据给定文本与证据评判，不得推测真实执行效果。"
    ),
    "skill_adherence": (
        "评价对象是「本轮给出的方案正文」对技能规范的遵循情况。"
        "先查看【本轮证据】中是否包含 [skills] 技能内容：\n"
        "A. 证据含 [skills] 时，判定通过必须同时满足：1) 方案实质体现了 [skills] 中与本需求相关的"
        "关键条目（不能只提技能名或复述要求）；2) 没有违反 [skills] 中的禁令；"
        "3) 没有把与需求无关的技能内容硬塞进方案。\n"
        "B. 证据不含 [skills]（未注入技能）时，不得以「未遵守技能」判 fail；"
        "改按方案是否实质满足用户需求、给出可执行改动且不违反通用工程规范判定。\n"
        "C. 只根据给定文本与证据评判，不推测执行效果；"
        "不因代码风格、命名偏好或非最优工程实践判 fail。\n"
        "任一项不满足即 fail；reason 指出违反的具体项与原文依据。"
    ),
    "answer_quality": (
        "评价对象是「本轮纯回答正文」本身。判定通过需同时满足："
        "1) 直接回答了用户问题，结论明确；"
        "2) 与上一轮方案/上下文一致，不编造未出现的改动；"
        "3) 简洁可读。只根据给定文本评判。"
    ),
}

RUBRIC_VERSIONS: Final[dict[str, str]] = {
    "plan_quality": "v2",
    "skill_adherence": "v2",
    "answer_quality": "v1",
}

JUDGE_SYSTEM: Final[str] = (
    "你是严格的离线评测裁判。只依据给定评价标准、用户需求、本轮证据与待评输出，逐项核对评价标准中的"
    "必要条件；不要复述原文，不要调用外部工具，不要推测真实执行效果；"
    "不要因为方案不是最优工程实践、风格或命名偏好就判 fail；"
    "reason 必须指出违反的具体标准项（如 A/B/C/D）及对应的证据位置或原文依据；"
    '只输出 JSON 对象：{"passed": true 或 false, "reason": "不超过 200 字的理由"}。'
)

JUDGE_USER_TEMPLATE: Final[str] = (
    "【评价标准】\n{rubric}\n\n【用户需求】\n{sentence}\n\n"
    "【本轮证据（仅用于核对锚点/引用，不预测执行效果）】\n{evidence}\n\n"
    "【待评输出】\n{output}\n"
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


def judge_user_prompt(
    rubric_id: str, sentence: str, output: str, evidence: str = ""
) -> str:
    return JUDGE_USER_TEMPLATE.format(
        rubric=rubric_text(rubric_id),
        sentence=sentence,
        output=output,
        evidence=(evidence or "（未提供）"),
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
