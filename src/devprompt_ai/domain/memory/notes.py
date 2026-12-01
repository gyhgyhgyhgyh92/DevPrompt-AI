"""项目记忆的纯函数部分：key 归一化。

从 ``memory/project_note_store.py`` 迁出（2026-11-30）：SQLite 实现退场后，
这条规则仍被 service 与记忆适配器共用，放在 domain 避免实现层互相 import。
"""

from __future__ import annotations


def normalize_key(symbol: str, path: str) -> str:
    """key 归一化（决定旧检索的命中率）：符号名小写 + `@` + 路径末两段。"""
    segments = [part for part in path.replace("\\", "/").split("/") if part]
    tail = "/".join(segments[-2:]).lower() if segments else ""
    return f"{symbol.strip().lower()}@{tail}"
