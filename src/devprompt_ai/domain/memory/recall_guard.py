"""召回环防护（2026-11-30）：召回出来的内容不得再被当成新记忆写回去。

不这样做会出现自我强化：某条记忆被召回 → 模型在回复里复述 → 抽取器把它当新证据
入库并加分 → 下次更容易被召回。跑久了长期层会被少数几句反复刷屏的话占满。

做法不做隐式字符标记（会污染 prompt 文本），而是**记指纹**：注入过上下文的
片段先登记归一化哈希，写入时命中即丢弃。进程内有效，重启后从零开始——
误放行一次的代价远小于给每句话塞不可见字符。
"""

from __future__ import annotations

import hashlib

from devprompt_ai.domain.memory.gates import normalize_text

#: 指纹长度（十六进制字符）。8 字节足够避免本地记忆量级下的碰撞。
_DIGEST_CHARS = 16


def fingerprint(text: str) -> str:
    """归一化后的短哈希，用作「这段内容注入过」的标识。"""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:_DIGEST_CHARS]


class RecallGuard:
    """登记已注入片段，并在写入前判定是否属于「回声」。

    容量有界：只保留最近 ``capacity`` 条指纹，避免长会话无限增长。
    """

    def __init__(self, *, capacity: int = 512) -> None:
        self._capacity = max(1, capacity)
        self._seen: dict[str, None] = {}

    def remember_injected(self, texts: list[str] | tuple[str, ...]) -> None:
        """登记本次注入上下文的片段（按注入顺序，超出容量淘汰最旧的）。"""
        for text in texts:
            if not text.strip():
                continue
            self._seen[fingerprint(text)] = None
            if len(self._seen) > self._capacity:
                # dict 保序：弹出最早插入的那个
                self._seen.pop(next(iter(self._seen)))

    def is_echo(self, text: str) -> bool:
        """这段内容是否只是把召回结果复述了一遍。"""
        return fingerprint(text) in self._seen

    def __len__(self) -> int:
        return len(self._seen)
