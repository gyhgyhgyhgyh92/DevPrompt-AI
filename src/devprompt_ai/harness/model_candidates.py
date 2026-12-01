"""路由候选解析（G2）：settings 注册表 → 候选链。

候选 = 设置中心里 model_id 与 base_url 均非空的条目，顺序即注册顺序（主备序）。
每次调用现读 settings.json（小文件，读一次 <1ms）：缓存的键必须含配置 hash
（MUST-14），现读天然无 staleness。

路由统计的读取已随 SQLite 退场一并删除（2026-11-30）：唯一调用方不存在，
统计只写不读；需要 bandit 排序时按 ``PgRoutingStats.load_all`` 重新接入。
"""

from __future__ import annotations

from typing import Any

from devprompt_ai.memory.settings_store import read_model_registry


def load_candidates() -> list[dict[str, Any]]:
    """有效候选条目（保持注册顺序）；写侧已校验过 model_id/base_url，这里再防脏数据。"""
    registry = read_model_registry()
    models = registry.get("models") if isinstance(registry, dict) else None
    if not isinstance(models, list):
        return []
    return [
        dict(entry)
        for entry in models
        if isinstance(entry, dict)
        and str(entry.get("model_id") or "").strip()
        and str(entry.get("base_url") or "").strip()
    ]
