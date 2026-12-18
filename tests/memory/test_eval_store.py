"""评测存储（PostgreSQL）：六张表的往返、upsert 与幂等建表。"""

from __future__ import annotations

from typing import Any

from devprompt_ai.memory.pg.eval_store import PgEvalStore


async def test_eval_store_roundtrip(pg_pool: Any) -> None:
    store = PgEvalStore(pg_pool)
    await store.upsert_dataset(
        dataset_id="agent_v1",
        kind="agent",
        version=1,
        schema_version=1,
        meta={"cases": 3},
    )
    await store.upsert_dataset(
        dataset_id="agent_v1",
        kind="agent",
        version=2,
        schema_version=1,
        meta={"cases": 4},
    )
    datasets = await store.list_datasets()
    assert len(datasets) == 1
    assert datasets[0]["version"] == 2 and datasets[0]["meta"] == {"cases": 4}
    assert (await store.get_dataset("agent_v1"))["kind"] == "agent"
    assert await store.get_dataset("missing") is None

    await store.create_run(
        {
            "run_id": "r1",
            "dataset_id": "agent_v1",
            "dataset_version": 2,
            "mode": "replay",
            "config_hash": "h1",
            "config": {"model_id": "qwen2.5:14b", "prompt_digest": "p1"},
        }
    )
    run = await store.get_run("r1")
    assert run is not None
    assert run["status"] == "running"
    assert run["config"]["model_id"] == "qwen2.5:14b"

    await store.save_result(
        "r1",
        {
            "case_id": "c1",
            "status": "ok",
            "passed": True,
            "score": 1.0,
            "assertions": [{"type": "state", "pass": True, "detail": "ok"}],
            "output": {"body": "方案"},
            "latency_ms": 321,
            "tokens": {"llm_tokens": 55},
        },
    )
    await store.save_result(
        "r1",
        {
            "case_id": "c1",
            "status": "ok",
            "passed": False,
            "score": 0.5,
            "assertions": [],
            "output": {"body": "方案 v2"},
            "latency_ms": 400,
            "tokens": {"llm_tokens": 60},
        },
    )
    results = await store.list_results("r1")
    assert len(results) == 1
    assert results[0]["passed"] is False and results[0]["score"] == 0.5
    assert results[0]["tokens"] == {"llm_tokens": 60}
    assert (await store.get_result("r1", "c1"))["latency_ms"] == 400

    await store.finish_run(
        "r1",
        status="done",
        summary={"cases": 1, "passed": 0, "pass_rate": 0.0},
    )
    done = await store.list_runs(dataset_id="agent_v1")
    assert len(done) == 1 and done[0]["status"] == "done"
    assert done[0]["ended_at"]

    await store.save_verdict(
        {
            "verdict_id": "v1",
            "run_id": "r1",
            "case_id": "c1",
            "judge_version": "jv1",
            "rubric_version": "v1",
            "model": "qwen2.5:14b",
            "verdict": "pass",
            "reason": "ok",
            "raw_hash": "abc",
        }
    )
    verdicts = await store.list_verdicts("r1")
    assert len(verdicts) == 1 and verdicts[0]["verdict"] == "pass"
    assert (await store.list_verdicts("r1", judge_version="other")) == []

    await store.upsert_annotation(
        {
            "annotation_id": "a1",
            "run_id": "r1",
            "case_id": "c1",
            "annotator": "local",
            "label": "fail",
            "note": "证据不足",
        }
    )
    await store.upsert_annotation(
        {
            "annotation_id": "a1",
            "run_id": "r1",
            "case_id": "c1",
            "annotator": "local",
            "label": "pass",
            "note": "复核后改判",
        }
    )
    annotations = await store.list_annotations("r1")
    assert len(annotations) == 1
    assert annotations[0]["label"] == "pass" and annotations[0]["note"] == "复核后改判"

    await store.save_calibration(
        {
            "calibration_id": "cal1",
            "judge_version": "jv1",
            "dataset_id": "agent_v1",
            "run_id": "r1",
            "sample_n": 1,
            "metrics": {"status": "insufficient", "kappa": None},
        }
    )
    cals = await store.list_calibrations(judge_version="jv1", dataset_id="agent_v1")
    assert len(cals) == 1
    assert cals[0]["metrics"]["status"] == "insufficient"
    assert await store.list_calibrations(judge_version="other") == []
