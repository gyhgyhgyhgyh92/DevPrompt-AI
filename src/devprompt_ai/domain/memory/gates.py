"""晋升门禁（2026-11-30）：什么内容才配进入长期层。

对齐 OpenClaw 的三道阈值 + 两类资格：
- 三道阈值：``score`` / ``recall_count`` / ``unique_queries`` 必须**同时**通过；
- 会话类型：cron / heartbeat / 子代理运行不产出持久记忆（它们写的是任务产物，
  不是知识；生产审计里这类噪音占自动记忆的绝大多数）；
- 来源分级：``untrusted`` 一律不得晋升——网页与工具输出可被投毒，
  内容级扫描抓不住，只能靠写入时定级 + 结构性拦截。

全部是纯函数，便于单测；阈值调整只改这里，不散落在实现里。
"""

from __future__ import annotations

import re

from devprompt_ai.domain.memory.ports import MemoryCandidate, Origin, SessionKind

#: 综合分下限。低于此值的候选观感上「像记忆」，实际是闲聊残留。
MIN_SCORE = 0.55
#: 至少被召回这么多次，才算真的被用到过。
MIN_RECALL_COUNT = 2
#: 至少被这么多种不同问法命中，避免同一句话自问自答刷分。
MIN_UNIQUE_QUERIES = 2

#: 允许产出持久记忆的会话类型（白名单，新增类型默认被拒）。
ELIGIBLE_SESSION_KINDS: frozenset[SessionKind] = frozenset({SessionKind.INTERACTIVE})

#: 允许晋升的来源（白名单）。
ELIGIBLE_ORIGINS: frozenset[Origin] = frozenset({Origin.OWNER, Origin.AGENT})

#: 空白归一化：比对前压掉多余空白，避免「差一个换行」被当成两条。
_WS = re.compile(r"\s+")

#: 单条记忆的字符上限：超长的多半是把整段对话搬进来了，不是一条记忆。
MAX_TEXT_CHARS = 400


def normalize_text(text: str) -> str:
    """记忆去重与比对用的归一化形态。"""
    return _WS.sub(" ", text).strip().lower()


def rejection_reason(candidate: MemoryCandidate) -> str | None:
    """不合格就返回原因码，合格返回 None。

    原因码是稳定的短标识（进日志与指标），不是给人看的句子。
    """
    if not candidate.text.strip():
        return "empty"
    if len(candidate.text) > MAX_TEXT_CHARS:
        return "too_long"
    if candidate.session_kind not in ELIGIBLE_SESSION_KINDS:
        return f"session_kind:{candidate.session_kind.value}"
    if candidate.origin not in ELIGIBLE_ORIGINS:
        return f"origin:{candidate.origin.value}"
    if candidate.score < MIN_SCORE:
        return "low_score"
    if candidate.recall_count < MIN_RECALL_COUNT:
        return "rarely_recalled"
    if candidate.unique_queries < MIN_UNIQUE_QUERIES:
        return "low_query_diversity"
    return None


def is_promotable(candidate: MemoryCandidate) -> bool:
    """是否可以晋升到长期层（curated）。"""
    return rejection_reason(candidate) is None
