"""评测脱敏工具：绝对路径 ↔ ``$ROOT`` 占位、短哈希（MUST-19：日志/导出不落绝对路径）。"""

from __future__ import annotations

import hashlib
from typing import Any


def short_hash(value: str, length: int = 12) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _root_variants(root: str) -> set[str]:
    if not root:
        return set()
    return {root, root.replace("\\", "/"), root.replace("/", "\\")}


def relativize_text(text: str, root: str) -> str:
    out = text
    for variant in _root_variants(root):
        out = out.replace(variant, "$ROOT")
    return out


def relativize(obj: Any, root: str) -> Any:
    if isinstance(obj, str):
        return relativize_text(obj, root)
    if isinstance(obj, (list, tuple)):
        return [relativize(item, root) for item in obj]
    if isinstance(obj, dict):
        return {str(key): relativize(value, root) for key, value in obj.items()}
    return obj


def expand_root(obj: Any, root: str) -> Any:
    if isinstance(obj, str):
        return obj.replace("$ROOT", root)
    if isinstance(obj, (list, tuple)):
        return [expand_root(item, root) for item in obj]
    if isinstance(obj, dict):
        return {str(key): expand_root(value, root) for key, value in obj.items()}
    return obj
