"""评测套件脚本纯函数测试（不跑模型、不启动 pg0）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_eval_suite.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("run_eval_suite", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load()


def test_suite_env_sets_timeouts_and_isolation(tmp_path: Path) -> None:
    env = script._suite_env(
        {"LLM_TIMEOUT": "999"},
        settings_file=tmp_path / "settings.json",
        data_dir=tmp_path / "data",
        dsn="postgresql://eval:eval@127.0.0.1:5433/devprompt",
        extra={"OPENAI_API_KEY": "ollama"},
    )
    assert env["LLM_TIMEOUT"] == "999"
    assert env["LLM_PROBE_TIMEOUT"] == "180"
    assert env["LLM_RANK_TIMEOUT"] == "180"
    assert env["LLM_GENERATE_TIMEOUT"] == "300"
    assert env["MEMORY_ENABLED"] == "0"
    assert env["DEVPROMPT_SETTINGS_FILE"] == str(tmp_path / "settings.json")
    assert env["DATA_DIR"] == str(tmp_path / "data")
    assert env["DEVPROMPT_DATABASE_URL"].startswith("postgresql://")
    assert env["OPENAI_API_KEY"] == "ollama"


def test_parse_helpers() -> None:
    stdout = (
        "run_id=abc123 (后台执行，等待完成…)\n"
        '{"run_id": "abc123", "status": "done", "summary": {"cases": 3}}\n'
    )
    assert script._parse_run_id(stdout) == "abc123"
    assert script._parse_last_json(stdout) == {
        "run_id": "abc123",
        "status": "done",
        "summary": {"cases": 3},
    }
    assert script._parse_run_id("no id here") == ""
    assert script._parse_last_json("not json") == {}


def test_skill_compare_deltas() -> None:
    runs = {
        "skill-off": {
            "run_id": "a",
            "summary": {"pass_rate": 0.0, "total_tokens": 0, "avg_latency_ms": 100.0},
        },
        "skill-v1": {
            "run_id": "b",
            "summary": {"pass_rate": 0.0, "total_tokens": 10, "avg_latency_ms": 90.0},
        },
        "skill-v2": {
            "run_id": "c",
            "summary": {"pass_rate": 1.0, "total_tokens": 200, "avg_latency_ms": 120.0},
        },
    }
    compare = script._skill_compare(runs)
    assert compare["off_vs_skill-v2"]["metrics"]["pass_rate"] == {
        "left": 0.0,
        "right": 1.0,
        "delta": 1.0,
    }
    assert compare["off_vs_skill-v2"]["metrics"]["total_tokens"]["delta"] == 200
    assert compare["off_vs_skill-v1"]["right_run_id"] == "b"
    assert script._skill_compare({}) == {}
