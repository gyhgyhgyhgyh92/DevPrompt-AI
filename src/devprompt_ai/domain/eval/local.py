"""本地端点判定（纯函数）：评测只允许回环地址的模型端点。"""

from __future__ import annotations

from urllib.parse import urlparse

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def is_local_endpoint(base_url: str) -> bool:
    """``base_url`` 是否为 http/https 且主机为回环地址；空串/畸形/其他主机均 False。"""
    raw = (base_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in LOOPBACK_HOSTS
