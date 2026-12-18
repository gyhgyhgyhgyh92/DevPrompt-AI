"""配置指纹与 diff（纯函数）：对比两次评测 run 的模型/参数/Prompt/Skill 指纹。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def config_hash(config: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(dict(config)).encode("utf-8")).hexdigest()[:16]


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else canonical_json(value)
    return text if len(text) <= 200 else text[:197] + "..."


def diff_config(left: Mapping[str, Any], right: Mapping[str, Any]) -> list[dict[str, str]]:
    """顶层键逐项对比；值不一致即列出（缺省记空串）。"""
    diffs: list[dict[str, str]] = []
    for key in sorted(set(left) | set(right)):
        lv, rv = left.get(key, ""), right.get(key, "")
        if lv != rv:
            diffs.append({"field": str(key), "left": _short(lv), "right": _short(rv)})
    return diffs
