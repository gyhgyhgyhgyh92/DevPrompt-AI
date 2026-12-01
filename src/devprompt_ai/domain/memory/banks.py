"""记忆库命名（2026-11-30）：项目作用域 → Hindsight bank_id。

纯函数，进程内可安全共享；项目根用 sha1 前 12 位摘要，避免路径里的盘符/空格/
中文进入 bank_id（bank_id 会出现在 HTTP 路径与日志里）。
"""

from __future__ import annotations

import hashlib

#: 跨项目共享的长期记忆桶（用户偏好、通用工程约定）。
GLOBAL_BANK = "devprompt-global"

#: 项目桶前缀：与旧 agentmemory 的 ``<prefix>-proj-<hash>`` 保持同一形状，便于对照。
_PROJECT_PREFIX = "devprompt-proj-"


def project_bank(project_root: str) -> str:
    """项目根 → 稳定 bank_id；空项目根落到全局桶。"""
    root = project_root.strip()
    if not root:
        return GLOBAL_BANK
    digest = hashlib.sha1(root.encode("utf-8")).hexdigest()[:12]
    return f"{_PROJECT_PREFIX}{digest}"
