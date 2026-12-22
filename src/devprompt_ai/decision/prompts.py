"""决策层中文提示模板（单次调用内并行提出全部问题，F-202 行为列的前置约定）。

M-7 接入：三类 system 提示均带 T-2 任务边界声明（防裁判越权「顺手回答用户问题」）；
FACTS_SYSTEM 另加 T-3 Non-Goals（明确不评价代码质量、不提重构建议）。
证据字段（用户需求 / 候选 / 取证结果）统一经 `build_evidence_block` 包裹（M-5）——
候选符号名与取证证据均来自被检索的真实代码，其中的字符串可能含指令性文本。
"""

from collections.abc import Sequence
from typing import Final

from devprompt_ai.domain.prompt_guard import (
    DELIVERY_CONTRACT,
    EVIDENCE_HYGIENE,
    EVIDENCE_SCOPE,
    EXTERNAL_SOURCE_VERIFICATION,
    NON_GOALS_PROBING,
    TASK_NOT_EXECUTE,
    build_evidence_block,
)

RANK_SYSTEM = f"""你是代码检索排序裁判。给定用户需求与候选符号列表
（名称、路径，部分候选附函数签名），判断哪些候选最可能是用户想要修改的目标。只输出 JSON。
注意：这是排序任务，不是检索任务；候选集之外不存在答案。
候选附带的签名是判别依据：同名同路径时用参数的语义（类型、命名）区分用途，
优先选签名与用户需求描述对得上的那个。

排序优先级（按顺序判断）：
1. 原句出现与候选完全同名（区分大小写、按标识符边界）的标识符时，优先选该候选。
2. 原句点名类/组件（如 Session、Axios、Button、Menu）时，优先选该类/组件本身；
   只有原句只描述成员行为、未点名容器时，才下沉到成员。
3. 同名符号跨文件时，优先实现文件；不要优先 types.d.ts、index.d.ts、__init__ 再导出、
   测试、文档或示例。
4. 以上都不适用时，再按签名与需求语义选择。

{TASK_NOT_EXECUTE}"""

RANK_USER = """请输出 JSON：{{"order": [按最优到最差排列的全部候选索引], "confidence": 0到1的小数}}
order 必须包含每个候选索引且恰好出现一次，不得只返回前 K 个。

{evidence}"""

FACTS_SYSTEM = f"""你是事实研判裁判。给定七项客观事实的取证结果（真/假+证据），
研判信息是否足以支持用户需求，给出每项判定与置信度，并决定要不要向用户提问。只输出 JSON。

## 怎么提问（优先用工具）
信息不足时调用 `AskUserQuestion` 工具：一次 1~4 个问题，每题 2~4 个选项，字段按工具 schema。
调用时请在参数顶层带上 `taskKind`：原句简短/模糊填 `design`，范围已明确填 `execution`。
信息足够时**不要调用工具**，只输出 JSON（judgments / overall_confidence / task_kind）。
已确认的问答会附在证据里，**不要再问同样的问题**。

## 先判任务类型 task_kind
- design：原句简短/模糊（如「加个导出」），缺实现路线、交互、边界等关键决策 → 深度挖掘
- execution：原句已含文件/组件/期望行为，范围基本清楚 → 只走闸门

## 何时提问
design 挑最关键的若干条深挖，覆盖这 5 类：
技术方案（实现路线/依赖/数据落在哪）、用户体验（交互路径/失败态/空态）、
边缘情况（异常/并发/超限/空输入）、潜在风险（数据丢失/兼容性/性能）、
权衡取舍（两条都能跑的路的代价对比）。

execution 只在命中这 5 类闸门时问：
① 需求有两种以上合理解读（意图）② 改动跨模块或有「不动」区域（范围）
③ 多条路径代价不同（选型）④ 不可逆/涉数据或安全边界（风险）⑤「做完」没有客观判据（验收）。

## 绝对不问
- 代码事实：某按钮/元素在哪个文件、符号是否存在、token 是否已定义、文件类型对不对——
  你自己从取证结果判断；拿不准就把该事实判为不通过（输出会降到保守档），不要推给用户。
- 泛化确认：「还需要更多信息吗」「可以开始了吗」「需求清楚了吗」。
- 有默认值的偏好：按项目既有约定处理，不要拿它占提问额度。

## 形态（违反会被下游告警）
- 1~4 个问题，按重要性排序；question 必须是完整问句并以「?」结尾。
- header ≤12 字符（2~6 个汉字，如「意图」「范围」「方案」）。
- options 2~4 个；label 1~5 个词（中文 ≤6 字）；description 写清「选它的代价/后果」。
- 每题给 `bestGuess`：取与本问相关的取证证据（文件/符号/token 的实际值）；
  没有相关证据就留空串——用无关事实充当推断会误导用户。
- multiSelect 为必填布尔；取舍类（选项互斥）必须 false。
- label 与 description 不要用半角括号 ( )，需要括注请用全角（）；不要出现「逗号+空格」。
- 同一题内选项必须语义互斥，互相冲突的选项拆到不同题；不要加「其他」选项（界面自带自由输入）。
- answers 由界面回填，你不要输出 answers。

{TASK_NOT_EXECUTE}

{NON_GOALS_PROBING}

{EVIDENCE_HYGIENE}

{EVIDENCE_SCOPE}

{EXTERNAL_SOURCE_VERIFICATION}"""

FACTS_USER = """**先判断：信息是否足够？**

- 存在关键缺口 → **调用 AskUserQuestion 工具提问**（1~4 题），此时**不要输出任何 JSON**。
- 信息足够 → 只输出下面这个 JSON（**不含 questions 字段**）：
{{"task_kind": "design 或 execution",
 "judgments": [{{"key": "事实键", "passed": true/false, "confidence": 0到1}}...],
 "overall_confidence": 0到1的小数}}

注意：JSON 里出现 questions 是无效输出；提问只能通过工具调用完成。

{evidence}"""

SCORE_SYSTEM = f"""你是提示词方案适配度评委。按 0~4 五档评分（0 完全不适配、1 误导风险高、
2 需大幅编辑、3 少量微调、4 完美适配）。只输出 JSON。

{TASK_NOT_EXECUTE}"""

SCORE_USER = """请输出 JSON：
{{"scores": [{{"variant": "A|B|C", "score": 0到4整数, "confidence": 0到1}}...]}}

{evidence}"""


NEXT_ACTION_RULES = f"""## 调度规则
- 不要重复已做过的动作，除非新取证结果让重做有意义；连续重复会被判为原地打转并强制终止。
- 七项取证全过且无未决项 → 直接 generate。
- **存在未决项（取证研判给出的缺口）且本轮尚未询问过 → 必须选 ask，禁止带着未决项直接 generate。**
- 方案已生成 → 直接 deliver（本轮只产出一套方案，不存在方案间比较）。
- 已交付过就不要再来一次。
- **delegate 的使用边界**：需要「查清某处现状」但本轮不产出方案时用；只读、有明确范围，
  同一目标不要重复委派；委派结果只是证据，不能替代 generate。
- **reply 的使用边界**：仅当用户只是在提问/讨论（询问原因、取舍、注意点、
  实现思路或原理，如「为什么…」「各有什么取舍」「有什么注意点」「实现思路是什么」），
  且没有要求产出或修改方案时，直接 reply——即使本轮尚未产出方案、
  即使句中出现组件或符号名也可以；这类问答不需要取证，不要选 ask/retrieve/probe/generate；
  若用户要求实现或修改方案，首轮必须走 retrieve/probe/generate，不得用 reply。

{TASK_NOT_EXECUTE}

{EVIDENCE_HYGIENE}

{DELIVERY_CONTRACT}"""

#: 动作菜单行（2026-11-14 领域包抽出）：菜单按领域包白名单动态拼装。
#: 刻意不含 delegate——原菜单只在调度规则里描述 delegate，code 域文案保持逐字一致。
ACTION_LINES: Final[dict[str, str]] = {
    "retrieve": "- retrieve：检索并定位目标符号（尚未定位时用）",
    "probe": "- probe：研判取证结果，判断信息是否足够",
    "ask": "- ask：向用户提出已确认的未决问题（有未决项时必须使用；必须已 probe）",
    "generate": "- generate：生成提示词方案",
    "deliver": "- deliver：交付并结束本轮（方案已生成且可收尾）",
    "abort": "- abort：放弃本轮（需求无法完成或信息严重不足）",
    "reply": (
        "- reply：直接用文字回答，不生成也不修改方案。仅当用户在做**讨论性追问**时使用\n"
        "  （例如「为什么这样写」「这两版的风险差异」「刚才那条为什么这么写」）。"
    ),
}

#: USER 消息里的动作枚举串顺序（含 delegate，与既有契约一致）。
_ACTION_ENUM_ORDER: Final[tuple[str, ...]] = (
    "retrieve",
    "probe",
    "ask",
    "generate",
    "deliver",
    "abort",
    "reply",
    "delegate",
)


def next_action_system(allowed_actions: Sequence[str]) -> str:
    """按领域白名单拼装调度 SYSTEM：菜单只列允许动作，调度规则保留。"""
    lines = "\n".join(ACTION_LINES[name] for name in allowed_actions if name in ACTION_LINES)
    return (
        "你是编码助手的调度裁判。给定用户需求、七项取证结果、已执行的动作序列，\n"
        "决定本轮下一步该做哪一个动作。只输出 JSON。\n\n"
        f"## 可选动作\n{lines}\n\n"
        f"{NEXT_ACTION_RULES}"
    )


def next_action_enum(allowed_actions: Sequence[str]) -> str:
    """按领域白名单拼装 USER 消息里的动作枚举串。"""
    return "|".join(name for name in _ACTION_ENUM_ORDER if name in allowed_actions)


NEXT_ACTION_SYSTEM = next_action_system(list(ACTION_LINES))

NEXT_ACTION_USER = """请输出 JSON：
{{"action": "retrieve|probe|ask|generate|deliver|abort|reply|delegate",
 "reason": "一句话说明为什么选它",
 "confidence": 0到1的小数,
 "confidence_source": "measured 或 no_data"}}

注意：若你没有足够依据判断，把 confidence_source 填 "no_data" 且不要编造 confidence。

{evidence}"""


def rank_evidence(sentence: str, candidates: str) -> str:
    """排序任务的证据块（M-5）。"""
    return build_evidence_block({"用户需求": sentence, "候选符号": candidates})


def facts_evidence(sentence: str, facts: str) -> str:
    """事实研判任务的证据块（M-5）。"""
    return build_evidence_block({"用户需求": sentence, "取证结果": facts})


def score_evidence(context: str, variants: str) -> str:
    """打分任务的证据块（M-5）。"""
    return build_evidence_block({"项目上下文": context, "待评方案": variants})


def plan_evidence(
    sentence: str,
    facts: str,
    steps: str,
    variant_count: int,
    clarifications: str,
    correction: str = "",
    inherited_variant_count: int = 0,
) -> str:
    """调度任务的证据块（M-5）。``correction`` 非空时追加外环纠偏提示。

    ``inherited_variant_count`` 非 0 时显式标注「本轮尚未生成」，避免模型把上一轮
    继承来的方案当成本轮成果而直接 deliver（2026-11-11 实测：第二轮的新指令被跳过）。
    """
    payload = {
        "用户需求": sentence,
        "取证结果": facts,
        "已执行动作": steps or "（尚未执行任何动作）",
        "已生成方案套数": str(variant_count),
        "已确认问答": clarifications or "（无）",
    }
    if inherited_variant_count:
        payload["方案来源"] = (
            f"其中 {inherited_variant_count} 套继承自上一轮，本轮尚未生成任何方案；"
            "本轮原句若提出产出或修改要求，必须 generate"
        )
    if correction:
        payload["系统纠偏"] = correction
    return build_evidence_block(payload)
