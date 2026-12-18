"""评测领域模型：归一化结果、Judge 输出结构。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field


@dataclass(slots=True)
class CaseOutcome:
    """单个评测 case 执行后用于断言求值的归一化结果（纯数据，不含 I/O）。"""

    case_id: str
    state: str = ""
    status: str = ""
    target_path: str = ""
    body: str = ""
    changes: tuple[str, ...] = ()
    reply_text: str = ""
    delivery_gate_status: str = ""
    delivery_gate_tone: str = ""
    claim_coverage: float | None = None
    claims_undeclared: bool = False
    anchor_invalid: int = 0
    stop_reason: str = ""
    clarify_count: int = 0
    latency_ms: int = 0
    tokens: int = 0
    first_target_path: str = ""
    last_target_path: str = ""
    anchor_reuse: float = 0.0
    error: str = ""

    def text_blob(self) -> str:
        return "\n".join(part for part in (self.body, *self.changes, self.reply_text) if part)


class JudgeVerdict(BaseModel):
    """单边 Judge 判定（结构化输出）。"""

    passed: bool
    reason: str = Field(default="", max_length=300)


class PairwiseVerdict(BaseModel):
    """Pairwise Judge 判定（A/B 位置交换后各判一次）。"""

    winner: Literal["A", "B", "tie"]
    reason: str = Field(default="", max_length=300)
