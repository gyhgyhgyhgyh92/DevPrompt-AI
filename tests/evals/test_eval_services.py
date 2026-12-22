"""评测应用服务单测：本地模型守卫、数据集校验、证据回放、运行编排、校准、摄入与 promptfoo。"""

from __future__ import annotations

import json
import random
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


def test_arm_cfg_defaults_deterministic_sampling(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_registry(monkeypatch, [_local_entry(), _cloud_entry()])
    cfg, info = arm_mod.arm_cfg(_base_cfg(), "m-local")
    assert cfg.llm_temperature is None
    assert cfg.llm_params.get("seed") == 42
    assert info["params"]["llm_params"]["seed"] == 42
    assert cfg.extra_body_params().get("seed") == 42
    assert "seed" not in cfg.effective_llm_params()
    overridden, over_info = arm_mod.arm_cfg(
        _base_cfg(), "m-local", params={"temperature": 0.3, "seed": 7}
    )
    assert overridden.llm_temperature == 0.3
    assert overridden.llm_params.get("seed") == 7
    assert over_info["params"]["llm_params"]["seed"] == 7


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
    grader = config["defaultTest"]["options"]["provider"]
    assert grader["id"].endswith("scripts/promptfoo_judge_provider.py")
    assert grader["config"]["judge_model_id"] == "qwen2.5:14b"
    explicit_paths = export_promptfoo(
        dataset,
        cases,
        tmp_path / "export-explicit",
        repo_root=tmp_path,
        model_id="qwen2.5:14b",
        judge_model_id="m-judge",
    )
    explicit = json.loads(_read_text(Path(explicit_paths["config"])))
    explicit_grader = explicit["defaultTest"]["options"]["provider"]
    assert explicit_grader["label"] == "devprompt-judge:m-judge"
    assert explicit_grader["config"]["judge_model_id"] == "m-judge"
    assert {"type": "contains", "value": "btn"} in test0["assert"]
    target_asserts = [
        item
        for item in test0["assert"]
        if item["type"] == "python" and "target_path" in item["value"]
    ]
    assert target_asserts and "src/a.tsx" in target_asserts[0]["value"]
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


def test_promptfoo_export_maps_metadata_assertions() -> None:
    from devprompt_ai.evals.promptfoo_io import _assertions_for

    asserts = _assertions_for(
        {
            "assertions": [
                {"type": "target_path", "params": {"path": r".\src\a.ts"}},
                {"type": "state", "params": {"in": ["DONE", "ASKING"]}},
                {"type": "stop_reason", "params": {"in": ["NO_ANSWER"]}},
                {"type": "delivery_gate", "params": {"status_in": ["GREEN", "YELLOW"]}},
                {"type": "claim_coverage_min", "params": {"min": 0.8}},
                {"type": "anchor_valid"},
            ]
        }
    )
    assert all(item["type"] == "python" for item in asserts)
    values = [item["value"] for item in asserts]
    assert any("target_path" in value and "src/a.ts" in value for value in values)
    assert any('"state"' in value and "DONE" in value for value in values)
    assert any("stop_reason" in value and "NO_ANSWER" in value for value in values)
    assert any("delivery_gate" in value and "GREEN" in value for value in values)
    assert any("claim_coverage" in value and "0.8" in value for value in values)
    assert any("anchor_invalid" in value for value in values)


def test_promptfoo_export_gives_llm_rubric_explicit_json_contract() -> None:
    """llm-rubric 必须带 rubricPrompt 契约：本地思考模型默认会改写成非 JSON。"""
    from devprompt_ai.evals.promptfoo_io import _assertions_for

    asserts = _assertions_for(
        {
            "judge": {"rubric_id": "plan_quality", "enabled": True},
        }
    )
    rubric = [item for item in asserts if item["type"] == "llm-rubric"]
    assert len(rubric) == 1
    prompt = rubric[0]["rubricPrompt"]
    assert isinstance(prompt, str)
    messages = json.loads(prompt)
    assert messages[0]["role"] == "system"
    assert '"pass"' in messages[0]["content"]
    assert '"score"' in messages[0]["content"]
    assert '"reason"' in messages[0]["content"]
    assert "{{output}}" in messages[1]["content"]
    assert "{{rubric}}" in messages[1]["content"]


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


def test_case_task_first_switch_disables_reply_only() -> None:
    from devprompt_ai.evals.replay_env import _case_task_first

    assert _case_task_first({"kind": "reply"}, True) is False
    assert _case_task_first({"kind": "agent"}, True) is True
    assert _case_task_first({"kind": "skill"}, True) is True
    assert _case_task_first({"kind": "multiturn"}, True) is True
    assert _case_task_first({"kind": "agent", "task_first_code_enabled": False}, True) is False
    assert _case_task_first({"kind": "reply", "task_first_code_enabled": True}, True) is True


def test_judge_evidence_uses_window_around_target_and_anchor() -> None:
    from devprompt_ai.evals.replay_env import _judge_evidence

    lines = [f"line {index} filler text" for index in range(1, 2001)]
    lines[1500] = "const targetAnchor = computeSomething();"
    data = {
        "target": {"name": "fn", "path": "src/a.ts", "line": 10},
        "target_file_evidence": "\n".join(lines),
        "variant": {"body": "见 src/a.ts:1501 的代码"},
        "target_excerpt": "1| " + "x" * 6000,
    }
    evidence = _judge_evidence(data)
    assert "targetAnchor" in evidence
    assert "1501|" in evidence
    assert len(evidence) <= 16000


def test_auto_answer_picks_options_randomly() -> None:
    from devprompt_ai.domain.decision.followup import UnknownItem, UnknownOption
    from devprompt_ai.evals.replay_env import _auto_answers_for_questions, _pick_auto_answer

    single = UnknownItem(
        key="是否新增测试?",
        reason="",
        best_guess="",
        ask="是否新增测试?",
        options=(UnknownOption("新增"), UnknownOption("不新增")),
    )
    assert _pick_auto_answer(single, random.Random(1)) in {"新增", "不新增"}

    multi = UnknownItem(
        key="选哪些?",
        reason="",
        best_guess="",
        ask="选哪些?",
        options=(UnknownOption("A"), UnknownOption("B"), UnknownOption("C")),
        multi_select=True,
    )
    parts = _pick_auto_answer(multi, random.Random(0)).split(", ")
    assert 1 <= len(parts) <= 3
    assert len(parts) == len(set(parts))
    assert set(parts) <= {"A", "B", "C"}

    free = UnknownItem(key="确认范围?", reason="", best_guess="按默认范围", ask="确认范围?")
    assert _pick_auto_answer(free, random.Random(0)) == "按默认范围"
    empty = UnknownItem(key="q?", reason="", best_guess="", ask="q?")
    assert _pick_auto_answer(empty, random.Random(0)) is None

    answers, unanswered = _auto_answers_for_questions(
        [single, empty, UnknownItem(key="", reason="", best_guess="", ask="")],
        random.Random(0),
    )
    assert set(answers) == {"是否新增测试?"}
    assert unanswered == ["q?"]


async def test_auto_answer_asking_continues_until_done_and_caps_rounds() -> None:
    from types import SimpleNamespace

    from devprompt_ai.domain.decision.followup import UnknownItem, UnknownOption
    from devprompt_ai.evals.replay_env import _auto_answer_asking

    def _question(key: str, *labels: str) -> UnknownItem:
        return UnknownItem(
            key=key,
            reason="",
            best_guess="",
            ask=key,
            options=tuple(UnknownOption(label) for label in labels),
        )

    class FakeService:
        def __init__(self, snaps: list[Any], escape_result: Any = None) -> None:
            self.snaps = snaps
            self.escape_result = escape_result
            self.calls: list[dict[str, str]] = []
            self.escapes: list[str] = []

        async def ask_followup(
            self, user_id: str, session_id: str, answers: dict[str, str], *, request_id: str
        ) -> Any:
            assert user_id == "eval" and session_id == "s1"
            self.calls.append(dict(answers))
            return self.snaps.pop(0)

        async def escape(self, user_id: str, session_id: str, *, request_id: str) -> Any:
            assert user_id == "eval"
            self.escapes.append(session_id)
            return self.escape_result

    q1 = _question("问题1?", "是", "否")
    q2 = _question("问题2?", "甲", "乙")
    asking1 = SimpleNamespace(state="ASKING", questions=[q1])
    asking2 = SimpleNamespace(state="ASKING", questions=[q2])
    done = SimpleNamespace(state="DONE", questions=[])

    svc = FakeService([asking2, done])
    final, log, escaped, unanswered = await _auto_answer_asking(
        svc, "s1", asking1, rng=random.Random(7), max_rounds=5
    )
    assert final.state == "DONE" and escaped is False and svc.escapes == []
    assert unanswered == []
    assert len(log) == 2 and svc.calls == log
    assert set(log[0]) == {"问题1?"} and set(log[1]) == {"问题2?"}

    always = [SimpleNamespace(state="ASKING", questions=[q1]) for _ in range(5)]
    svc2 = FakeService(always)
    final2, log2, escaped2, unanswered2 = await _auto_answer_asking(
        svc2, "s1", always[0], rng=random.Random(0), max_rounds=2, escape_on_limit=False
    )
    assert final2.state == "ASKING" and escaped2 is False and unanswered2 == []
    assert len(log2) == 2 and len(svc2.calls) == 2

    svc_escape = FakeService([asking2, asking2], escape_result=done)
    final4, log4, escaped4, unanswered4 = await _auto_answer_asking(
        svc_escape, "s1", asking1, rng=random.Random(0), max_rounds=2
    )
    assert final4.state == "DONE" and escaped4 is True and unanswered4 == []
    assert len(log4) == 2 and svc_escape.escapes == ["s1"]

    svc3 = FakeService([])
    final3, log3, escaped3, unanswered3 = await _auto_answer_asking(
        svc3,
        "s1",
        SimpleNamespace(state="ASKING", questions=[]),
        rng=random.Random(0),
        max_rounds=5,
        escape_on_limit=False,
    )
    assert final3.state == "ASKING" and log3 == [] and svc3.calls == []
    assert escaped3 is False and unanswered3 == []

    no_answer = UnknownItem(key="目标组件?", reason="", best_guess="", ask="目标组件?")
    asking_no_answer = SimpleNamespace(state="ASKING", questions=[no_answer])
    svc4 = FakeService([], escape_result=done)
    final5, log5, escaped5, unanswered5 = await _auto_answer_asking(
        svc4, "s1", asking_no_answer, rng=random.Random(0), max_rounds=5
    )
    assert final5.state == "DONE" and escaped5 is True and log5 == []
    assert unanswered5 == ["目标组件?"] and svc4.calls == [] and svc4.escapes == ["s1"]
