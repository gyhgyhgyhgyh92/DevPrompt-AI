"""promptfoo Python provider 回归测试：常驻 worker 复用同一事件循环。

背景：provider 由 promptfoo 以常驻 worker 进程调用；若每次 `asyncio.run` 都会关闭
事件循环，httpx/agents 连接池在下一例就报「Event loop is closed」，用例直接 ABORTED。
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any

_PROVIDER = Path(__file__).resolve().parents[2] / "scripts" / "promptfoo_provider.py"
_JUDGE_PROVIDER = Path(__file__).resolve().parents[2] / "scripts" / "promptfoo_judge_provider.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("promptfoo_provider", _PROVIDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_judge() -> Any:
    spec = importlib.util.spec_from_file_location("promptfoo_judge_provider", _JUDGE_PROVIDER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_judge_model_resolution_priority(monkeypatch: Any) -> None:
    module = _load_judge()
    monkeypatch.setenv("EVAL_JUDGE_MODEL_ID", "m-env")
    options = {"config": {"judge_model_id": "m-config"}}
    assert module._resolve_judge_model(options, {"judge_model_id": "m-vars"}) == "m-vars"
    assert module._resolve_judge_model(options, {}) == "m-config"
    assert module._resolve_judge_model({}, {}) == "m-env"
    monkeypatch.delenv("EVAL_JUDGE_MODEL_ID")
    assert module._resolve_judge_model({}, {}) == "m-qwen"


def test_run_keeps_one_event_loop_across_calls() -> None:
    module = _load()

    async def _ping() -> str:
        return "pong"

    assert module._run(_ping()) == "pong"
    assert module._run(_ping()) == "pong"
    assert module._LOOP.is_closed() is False
    assert isinstance(module._LOOP, asyncio.AbstractEventLoop)
