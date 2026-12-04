"""W3 排序报告的 top-k 统计口径（2026-12-04）。

`top3/top5` 必须按模型排序取；旧实现取候选原序 `cands[:5]`，会让报告看起来
比真实情况更差/更好。这里只测纯函数 `_rank_view`，不触发 LLM 与真实仓库。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from devprompt_ai.domain.models import Candidate

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_ranking.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("measure_ranking", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclass 解析 ``__module__`` 时需要模块已在 sys.modules 中
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load()


def _cand(name: str, path: str) -> Candidate:
    return Candidate(name=name, path=path, line=1, score=1.0, source="symbol")


def test_rank_view_uses_model_order_not_candidate_order() -> None:
    cands = [_cand("A", "a.py"), _cand("B", "b.py"), _cand("C", "c.py")]
    order0, position, top3, top5, top3_hit, top5_hit = script._rank_view(
        cands, [2, 0, 1], "C", "c.py"
    )

    assert order0 == "C@c.py"
    assert position == 1
    assert top3 == ["C@c.py", "A@a.py", "B@b.py"]
    assert top5 == top3
    assert top3_hit is True
    assert top5_hit is True


def test_rank_view_position_boundaries() -> None:
    cands = [_cand(f"S{i}", f"f{i}.py") for i in range(6)]

    _, position, _, _, top3_hit, top5_hit = script._rank_view(
        cands, [2, 1, 0, 3, 4, 5], "S0", "f0.py"
    )
    assert position == 3
    assert top3_hit is True
    assert top5_hit is True

    _, position, _, _, top3_hit, top5_hit = script._rank_view(
        cands, [4, 3, 2, 1, 0, 5], "S0", "f0.py"
    )
    assert position == 5
    assert top3_hit is False
    assert top5_hit is True

    _, position, _, _, top3_hit, top5_hit = script._rank_view(
        cands, [5, 4, 3, 2, 1, 0], "S0", "f0.py"
    )
    assert position == 6
    assert top3_hit is False
    assert top5_hit is False


def test_rank_view_missing_expected() -> None:
    cands = [_cand("A", "a.py"), _cand("B", "b.py")]

    order0, position, top3, top5, top3_hit, top5_hit = script._rank_view(cands, [0, 1], "Z", "z.py")

    assert order0 == "A@a.py"
    assert position is None
    assert top3 == ["A@a.py", "B@b.py"]
    assert top5 == top3
    assert top3_hit is False
    assert top5_hit is False


def test_rank_view_rejects_out_of_range() -> None:
    cands = [_cand("A", "a.py")]

    with pytest.raises(ValueError):
        script._rank_view(cands, [0, 1], "A", "a.py")
