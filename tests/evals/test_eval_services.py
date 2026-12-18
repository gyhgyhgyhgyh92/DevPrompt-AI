"""评测应用服务单测：本地模型守卫、数据集校验、证据回放、运行编排、校准、摄入与 promptfoo。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.models import CaseOutcome
from devprompt_ai.evals import arm_config as arm_mod
from devprompt_ai.evals.calibration_service import CalibrationService
from devprompt_ai.evals.dataset_service import DatasetService
from devprompt_ai.evals.ingest_metrics import ingest_report
from devprompt_ai.evals.judge_service import JudgeService, output_text
from devprompt_ai.evals.promptfoo_io import export_promptfoo, import_promptfoo
from devprompt_ai.evals.replay_env import EvalReplayEnv, export_evidence, load_playback
from devprompt_ai.evals.run_service import EvalRunService
from devprompt_ai.harness.obs.recorded_ports import RecordedReader, RecordedRunner
from devprompt_ai.harness.obs.trace_collector import NullTraceCollector
from devprompt_ai.memory.pg.eval_store import PgEvalStore


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _install_registry(monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, Any]]) -> None:
    monkeypatch.setattr(
        "devprompt_ai.memory.settings_store.read_model_registry",
        lambda: {"providers": [], "models": entries, "active_model_id": ""},
    )


def _local_entry(model_id: str = "qwen2.5:14b") -> dict[str, Any]:
    return {
        "id": "m-local",
        "model_id": model_id,
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "",
    }


def _cloud_entry() -> dict[str, Any]:
    return {
        "id": "m-cloud",
        "model_id": "deepseek-flash",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-x",
    }


def _base_cfg() -> AppConfig:
    return AppConfig(
        llm_model="base",
        llm_base_url="http://127.0.0.1:11434/v1",
        llm_api_key="k",
        multi_model_routing=True,
    )


def test_arm_cfg_local_guard_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_registry(monkeypatch, [_local_entry(), _cloud_entry()])
    cfg, info = arm_mod.arm_cfg(
        _base_cfg(),
        "m-local",
        params={"temperature": 0.1, "reasoning_effort": "low"},
        skill_roots=["eval/fixtures/skills/v1"],
    )
    assert cfg.multi_model_routing is False
    assert cfg.rag_enabled is False and cfg.memory_enabled is False
    assert cfg.obs_trace_enabled is False and cfg.telemetry is False
    assert cfg.llm_temperature == 0.1
    assert cfg.llm_params.get("reasoning_effort") == "low"
    assert cfg.skills_dirs == "eval/fixtures/skills/v1"
    assert cfg.llm_base_url == "http://127.0.0.1:11434/v1"
    assert info["model_id"] == "qwen2.5:14b"

    with pytest.raises(DevPromptError) as cloud_exc:
        arm_mod.arm_cfg(_base_cfg(), "m-cloud")
    assert cloud_exc.value.code == 7009
    with pytest.raises(DevPromptError) as missing_exc:
        arm_mod.arm_cfg(_base_cfg(), "not-exists")
    assert missing_exc.value.code == 7010
    with pytest.raises(DevPromptError) as empty_exc:
        arm_mod.arm_cfg(_base_cfg(), "")
    assert empty_exc.value.code == 7010

    _jcfg, jinfo = arm_mod.judge_cfg(_base_cfg(), judge_model_id="", arm_model_id="m-local")
    assert jinfo["model_id"] == "qwen2.5:14b"  # 缺省与被测模型相同
    with pytest.raises(DevPromptError) as judge_exc:
        arm_mod.judge_cfg(_base_cfg(), judge_model_id="m-cloud", arm_model_id="m-local")
    assert judge_exc.value.code == 7009


async def test_dataset_service_validation_and_listing(pg_pool: Any, tmp_path: Path) -> None:
    store = PgEvalStore(pg_pool)
    ds_dir = tmp_path / "datasets" / "demo_v1"
    ds_dir.mkdir(parents=True)
    (ds_dir / "dataset.json").write_text(
        json.dumps({"version": 3, "description": "演示"}), encoding="utf-8"
    )
    valid = {
        "case_id": "c1",
        "kind": "agent",
        "sentence": "把提交按钮改成主色",
        "fixture_root": "eval/repos/mock-react-admin",
        "assertions": [{"type": "state", "params": {"in": ["DONE", "ASKING"]}}],
    }
    (ds_dir / "dataset.jsonl").write_text(
        "\n".join([json.dumps(valid, ensure_ascii=False), "# comment", ""]), encoding="utf-8"
    )
    service = DatasetService(store, tmp_path / "datasets")
    items = await service.list_datasets()
    assert len(items) == 1
    assert items[0]["dataset_id"] == "demo_v1"
    assert items[0]["version"] == 3 and items[0]["case_count"] == 1
    payload = await service.get_dataset("demo_v1")
    assert payload["cases"][0]["case_id"] == "c1"
    assert (await service.find_case("demo_v1", "c1"))["sentence"] == "把提交按钮改成主色"
    assert await service.find_case("demo_v1", "nope") is None
    with pytest.raises(DevPromptError) as exc:
        await service.get_dataset("../etc")
    assert exc.value.code == 7002
    with pytest.raises(DevPromptError) as exc2:
        await service.get_dataset("missing")
    assert exc2.value.code == 7002

    bad_dir = tmp_path / "datasets" / "bad_v1"
    bad_dir.mkdir(parents=True)
    (bad_dir / "dataset.jsonl").write_text(
        json.dumps({"case_id": "x", "kind": "bogus", "sentence": "s"}), encoding="utf-8"
    )
    with pytest.raises(DevPromptError) as bad_exc:
        await DatasetService(store, tmp_path / "datasets").get_dataset("bad_v1")
    assert bad_exc.value.code == 7003


async def test_evidence_roundtrip_and_rekey(tmp_path: Path) -> None:
    root_a = tmp_path / "machineA" / "repo"
    root_b = tmp_path / "machineB" / "repo"
    root_a.mkdir(parents=True)
    root_b.mkdir(parents=True)
    file_rel = "src/app.py"
    records = [
        {
            "kind": "tool.result",
            "name": "command",
            "input": {"args": ["rg", "-n", "foo", "."], "cwd": str(root_a)},
            "output": {"stdout": f"{root_a / file_rel}:1:foo"},
        },
        {
            "kind": "file.read",
            "name": "read",
            "input": {"path": str(root_a / file_rel)},
            "output": {"content": "foo = 1\n"},
        },
        {
            "kind": "file.read",
            "name": "exists",
            "input": {"path": str(root_a / file_rel)},
            "output": {"exists": True},
        },
    ]
    fixture = tmp_path / "evidence.jsonl"
    assert export_evidence(records, str(root_a), fixture) == 3
    raw = fixture.read_text(encoding="utf-8")
    assert str(root_a) not in raw and "$ROOT" in raw

    playback = load_playback(fixture, str(root_b))
    collector = NullTraceCollector()
    runner = RecordedRunner(playback, collector)
    reader = RecordedReader(playback, collector)
    out = await runner.run(["rg", "-n", "foo", ".", "--route-key=obs:x"], cwd=str(root_b))
    assert str(root_b) in out  # $ROOT 已展开为当前机器路径
    assert await reader.read(str(root_b / file_rel)) == "foo = 1\n"
    assert await reader.exists(str(root_b / file_rel)) is True


async def test_calibration_service_flow(pg_pool: Any) -> None:
    store = PgEvalStore(pg_pool)
    await store.create_run(
        {"run_id": "r1", "dataset_id": "ds", "mode": "replay", "config": {"model_id": "m"}}
    )
    for index, auto in enumerate(["pass"] * 6 + ["fail"] * 4):
        case_id = f"c{index}"
        await store.save_result("r1", {"case_id": case_id, "passed": auto == "pass", "score": 1.0})
        await store.save_verdict(
            {
                "verdict_id": f"v{index}",
                "run_id": "r1",
                "case_id": case_id,
                "judge_version": "jv1",
                "verdict": auto,
            }
        )
        human = auto if index < 8 else ("fail" if auto == "pass" else "pass")
        await store.upsert_annotation(
            {
                "annotation_id": f"a{index}",
                "run_id": "r1",
                "case_id": case_id,
                "label": human,
            }
        )
    service = CalibrationService(store)
    saved = await service.compute("r1", min_samples=5)
    assert len(saved) == 1
    metrics = saved[0]["metrics"]
    assert metrics["status"] == "ok"
    assert metrics["sample_n"] == 10
    assert metrics["confusion"]["tp"] == 6 and metrics["confusion"]["tn"] == 2
    assert metrics["confusion"]["fp"] == 0 and metrics["confusion"]["fn"] == 2
    assert metrics["disagreements"] == ["c8", "c9"]
    listed = await service.list(judge_version="jv1")
    assert len(listed) == 1
    with pytest.raises(DevPromptError):
        await service.compute("missing")


def test_output_text_prefers_body() -> None:
    assert output_text({"title": "T", "body": "B", "changes": ["c1"]}) == "T\n\nB\n\nc1"
    assert output_text({"reply_text": "答"}) == "答"
    assert output_text({}) == ""


async def test_judge_service_rejects_cloud_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_registry(monkeypatch, [_local_entry(), _cloud_entry()])

    class _Store:
        async def get_run(self, run_id: str) -> dict[str, Any]:
            return {"run_id": run_id, "dataset_id": "ds", "config": {"model_id": "m-local"}}

    service = JudgeService(_Store(), None, _base_cfg())
    _cfg, version, model = service._resolve(
        run={"config": {"model_id": "m-local"}}, rubric_id="plan_quality", judge_model_id=""
    )
    assert model == "qwen2.5:14b" and len(version) == 16
    with pytest.raises(DevPromptError) as exc:
        service._resolve(
            run={"config": {"model_id": "m-local"}},
            rubric_id="plan_quality",
            judge_model_id="m-cloud",
        )
    assert exc.value.code == 7009


async def test_run_service_with_stub_env(
    pg_pool: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_registry(monkeypatch, [_local_entry(), _cloud_entry()])
    store = PgEvalStore(pg_pool)
    ds_dir = tmp_path / "datasets" / "demo"
    ds_dir.mkdir(parents=True)
    cases = [
        {
            "case_id": "c1",
            "kind": "agent",
            "sentence": "改按钮",
            "fixture_root": ".",
            "assertions": [
                {"type": "state", "params": {"in": ["DONE"]}},
                {"type": "target_path", "params": {"path": "src/a.py"}},
            ],
        },
        {
            "case_id": "c2",
            "kind": "agent",
            "sentence": "失败用例",
            "fixture_root": ".",
            "assertions": [{"type": "state", "params": {"in": ["DONE"]}}],
        },
        {
            "case_id": "c3",
            "kind": "multiturn",
            "sentence": "第一轮",
            "fixture_root": ".",
            "turns": [
                {"sentence": "第一轮"},
                {"sentence": "第二轮", "assertions": [{"type": "multiturn_target_same"}]},
            ],
        },
    ]
    (ds_dir / "dataset.jsonl").write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases), encoding="utf-8"
    )

    class _StubEnv:
        async def run_case(self, base_cfg: Any, case: dict[str, Any], **kwargs: Any) -> Any:
            case_id = case["case_id"]
            if case_id == "c1":
                outcome = CaseOutcome(
                    case_id="c1",
                    state="DONE",
                    status="done",
                    target_path="src/a.py",
                    tokens=30,
                    latency_ms=120,
                )
                return outcome, {"body": "ok"}, [outcome], "digest1"
            if case_id == "c2":
                outcome = CaseOutcome(
                    case_id="c2", state="ASKING", status="ask", tokens=10, latency_ms=80
                )
                return outcome, {"body": ""}, [outcome], ""
            first = CaseOutcome(case_id="c3", state="DONE", status="done", target_path="src/x.py")
            second = CaseOutcome(
                case_id="c3",
                state="DONE",
                status="done",
                target_path="src/x.py",
                first_target_path="src/x.py",
                last_target_path="src/x.py",
                anchor_reuse=0.5,
            )
            return second, {"body": "multi"}, [first, second], ""

    class _StubJudge:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def judge_run(self, run_id: str, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(run_id)
            return {"judged": 0}

    datasets = DatasetService(store, tmp_path / "datasets")
    judge = _StubJudge()
    runs = EvalRunService(
        store=store,
        datasets=datasets,
        env=_StubEnv(),
        judge=judge,
        cfg=_base_cfg(),
        repo_root=tmp_path,
    )
    record = await runs.create_run(dataset_id="demo", mode="replay", model_id="m-local", judge=True)
    assert record["config"]["model_id"] == "qwen2.5:14b"
    assert len(record["config_hash"]) == 16
    await runs.wait_pending()
    run = await runs.get_run(record["run_id"])
    assert run["status"] == "done"
    assert run["summary"]["cases"] == 3
    assert run["summary"]["passed"] == 2 and run["summary"]["failed"] == 1
    results = {item["case_id"]: item for item in await runs.results(record["run_id"])}
    assert results["c1"]["passed"] is True and results["c1"]["tokens"] == {"llm_tokens": 30}
    assert results["c2"]["passed"] is False
    assert results["c3"]["passed"] is True
    assert judge.calls == [record["run_id"]]

    second = await runs.create_run(dataset_id="demo", mode="replay", model_id="m-local")
    await runs.wait_pending()
    comparison = await runs.compare(record["run_id"], second["run_id"])
    assert comparison["metrics"]["pass_rate"]["delta"] == 0.0
    assert comparison["summary"]["same"] == 3
    assert comparison["config_diff"] == []

    with pytest.raises(DevPromptError) as cloud_exc:
        await runs.create_run(dataset_id="demo", mode="replay", model_id="m-cloud")
    assert cloud_exc.value.code == 7009
    with pytest.raises(DevPromptError) as ds_exc:
        await runs.create_run(dataset_id="missing", mode="replay", model_id="m-local")
    assert ds_exc.value.code == 7002


async def test_ingest_report_and_promptfoo_bridge(pg_pool: Any, tmp_path: Path) -> None:
    store = PgEvalStore(pg_pool)
    report = tmp_path / "report-2026-11-12.json"
    _write_text(
        report,
        json.dumps({"date": "2026-11-12", "recall": 0.95, "passed": True, "repos": []}),
    )
    run_id = await ingest_report(store, report, repo_root=tmp_path)
    run = await store.get_run(run_id)
    assert run is not None and run["mode"] == "ingest"
    assert run["summary"]["metric"] == "recall"
    results = await store.list_results(run_id)
    assert results[0]["score"] == 0.95 and results[0]["passed"] is True

    out_dir = tmp_path / "export"
    dataset = {"dataset_id": "demo_v1", "version": 1}
    cases = [
        {
            "case_id": "c1",
            "kind": "agent",
            "sentence": "改按钮",
            "fixture_root": "eval/repos/mock-react-admin",
            "assertions": [
                {"type": "must_contain", "params": {"texts": ["btn"]}},
                {"type": "target_path", "params": {"path": "src/a.tsx"}},
            ],
            "judge": {"rubric_id": "plan_quality", "enabled": True},
        }
    ]
    paths = export_promptfoo(dataset, cases, out_dir, repo_root=tmp_path, model_id="qwen2.5:14b")
    config_text = _read_text(Path(paths["config"]))
    config = json.loads(config_text)
    test0 = config["tests"][0]
    assert {"type": "contains", "value": "btn"} in test0["assert"]
    assert any(item["type"] == "llm-rubric" for item in test0["assert"])
    assert config["providers"][0]["id"].endswith("scripts/promptfoo_provider.py")
    assert str(tmp_path) not in _read_text(Path(paths["tests"]))

    pf_payload = {
        "evalId": "eval-abc",
        "results": {
            "results": [
                {
                    "vars": {"case_id": "c1"},
                    "success": True,
                    "score": 1.0,
                    "latencyMs": 50,
                    "response": {"output": "方案正文"},
                    "tokenUsage": {"prompt": 3, "completion": 4, "total": 7},
                },
                {
                    "vars": {"case_id": "c2"},
                    "success": False,
                    "score": 0.0,
                    "response": {"output": ""},
                },
            ]
        },
    }
    imported = await import_promptfoo(store, pf_payload, source="test")
    imported_run = await store.get_run(imported)
    assert imported_run is not None and imported_run["external_ref"] == "eval-abc"
    assert imported_run["summary"]["pass_rate"] == 0.5
    imported_results = await store.list_results(imported)
    assert imported_results[0]["tokens"]["llm_tokens"] == 7

    with pytest.raises(DevPromptError) as bad_exc:
        await import_promptfoo(store, {"results": []})
    assert bad_exc.value.code == 7008


def test_skill_roots_string_override(tmp_path: Path) -> None:
    from devprompt_ai.evals.replay_env import _resolve_case_skills

    case = {"skill_roots": ["eval/fixtures/skills/v1"]}
    service = EvalRunService(
        store=None,
        datasets=None,
        env=None,
        judge=None,
        cfg=_base_cfg(),
        repo_root=tmp_path,
    )
    v2 = [str((tmp_path / "eval/fixtures/skills/v2").resolve())]
    assert service._case_skill_roots(case, "off") == []
    assert service._case_skill_roots(case, "eval/fixtures/skills/v2") == v2
    assert service._case_skill_roots(case, ["eval/a", "eval/b"]) == [
        str((tmp_path / "eval/a").resolve()),
        str((tmp_path / "eval/b").resolve()),
    ]
    assert service._case_skill_roots(case, None) == [
        str((tmp_path / "eval/fixtures/skills/v1").resolve())
    ]
    assert _resolve_case_skills(tmp_path, case, "eval/fixtures/skills/v2") == v2
    assert _resolve_case_skills(tmp_path, case, "off") == []


def test_replay_env_importable() -> None:
    assert EvalReplayEnv is not None
