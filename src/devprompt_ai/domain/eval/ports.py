"""评测领域端口：JudgePort 协议（纯抽象，实现由应用服务层注入）。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from devprompt_ai.domain.eval.models import JudgeVerdict


@runtime_checkable
class JudgePort(Protocol):
    async def judge(self, *, rubric_id: str, sentence: str, output: str) -> JudgeVerdict: ...
