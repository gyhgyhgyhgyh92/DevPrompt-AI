"""评测持久化（PostgreSQL）：任务集、运行、结果、Judge 判定、人工标注、校准记录。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import asyncpg

from devprompt_ai.memory.pg.schema import init_schema


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _loads(raw: object, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(str(raw or ""))
    except json.JSONDecodeError:
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


_RUN_FIELDS = (
    "run_id",
    "dataset_id",
    "dataset_version",
    "mode",
    "status",
    "config_hash",
    "config_json",
    "parent_run_id",
    "external_ref",
    "summary_json",
    "error_json",
    "started_at",
    "ended_at",
)


class PgEvalStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def init_schema(self) -> None:
        await init_schema(self._pool)

    # ---- datasets ----
    async def upsert_dataset(
        self,
        *,
        dataset_id: str,
        kind: str,
        version: int,
        schema_version: int,
        meta: dict[str, Any],
    ) -> None:
        await self._pool.execute(
            "INSERT INTO eval_datasets (dataset_id, kind, version, schema_version,"
            " meta_json, created_at) VALUES ($1,$2,$3,$4,$5,$6)"
            " ON CONFLICT (dataset_id) DO UPDATE SET kind = EXCLUDED.kind,"
            " version = EXCLUDED.version, schema_version = EXCLUDED.schema_version,"
            " meta_json = EXCLUDED.meta_json",
            dataset_id,
            kind,
            version,
            schema_version,
            _dumps(meta),
            now_iso(),
        )

    @staticmethod
    def _dataset_row(row: Any) -> dict[str, Any]:
        return {
            "dataset_id": str(row["dataset_id"]),
            "kind": str(row["kind"]),
            "version": int(row["version"]),
            "schema_version": int(row["schema_version"]),
            "meta": _loads(row["meta_json"], {}),
            "created_at": str(row["created_at"]),
        }

    async def list_datasets(self) -> list[dict[str, Any]]:
        rows = await self._pool.fetch("SELECT * FROM eval_datasets ORDER BY dataset_id")
        return [self._dataset_row(row) for row in rows]

    async def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM eval_datasets WHERE dataset_id = $1", dataset_id
        )
        return self._dataset_row(row) if row is not None else None

    # ---- runs ----
    @staticmethod
    def _run_row(row: Any) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "dataset_id": str(row["dataset_id"]),
            "dataset_version": int(row["dataset_version"]),
            "mode": str(row["mode"]),
            "status": str(row["status"]),
            "config_hash": str(row["config_hash"]),
            "config": _loads(row["config_json"], {}),
            "parent_run_id": str(row["parent_run_id"]),
            "external_ref": str(row["external_ref"]),
            "summary": _loads(row["summary_json"], {}),
            "error": _loads(row["error_json"], {}),
            "started_at": str(row["started_at"]),
            "ended_at": str(row["ended_at"]),
        }

    async def create_run(self, record: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO eval_runs (run_id, dataset_id, dataset_version, mode, status,"
            " config_hash, config_json, parent_run_id, external_ref, summary_json,"
            " error_json, started_at, ended_at) VALUES"
            " ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
            record["run_id"],
            record["dataset_id"],
            int(record.get("dataset_version", 1)),
            str(record.get("mode", "replay")),
            str(record.get("status", "running")),
            str(record.get("config_hash", "")),
            _dumps(record.get("config") or {}),
            str(record.get("parent_run_id", "")),
            str(record.get("external_ref", "")),
            _dumps(record.get("summary") or {}),
            _dumps(record.get("error") or {}),
            str(record.get("started_at") or now_iso()),
            str(record.get("ended_at", "")),
        )

    async def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        summary: dict[str, Any],
        error: dict[str, Any] | None = None,
    ) -> None:
        await self._pool.execute(
            "UPDATE eval_runs SET status = $1, summary_json = $2, error_json = $3,"
            " ended_at = $4 WHERE run_id = $5",
            status,
            _dumps(summary),
            _dumps(error or {}),
            now_iso(),
            run_id,
        )

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = await self._pool.fetchrow("SELECT * FROM eval_runs WHERE run_id = $1", run_id)
        return self._run_row(row) if row is not None else None

    async def list_runs(self, *, dataset_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        if dataset_id:
            rows = await self._pool.fetch(
                "SELECT * FROM eval_runs WHERE dataset_id = $1 ORDER BY started_at DESC LIMIT $2",
                dataset_id,
                limit,
            )
        else:
            rows = await self._pool.fetch(
                "SELECT * FROM eval_runs ORDER BY started_at DESC LIMIT $1", limit
            )
        return [self._run_row(row) for row in rows]

    # ---- results ----
    @staticmethod
    def _result_row(row: Any) -> dict[str, Any]:
        return {
            "run_id": str(row["run_id"]),
            "case_id": str(row["case_id"]),
            "status": str(row["status"]),
            "passed": bool(row["passed"]),
            "score": float(row["score"]),
            "assertions": _loads(row["assertions_json"], []),
            "output": _loads(row["output_json"], {}),
            "trace_id": str(row["trace_id"]),
            "latency_ms": int(row["latency_ms"]),
            "tokens": _loads(row["tokens_json"], {}),
        }

    async def save_result(self, run_id: str, result: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO eval_results (run_id, case_id, status, passed, score,"
            " assertions_json, output_json, trace_id, latency_ms, tokens_json)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)"
            " ON CONFLICT (run_id, case_id) DO UPDATE SET status = EXCLUDED.status,"
            " passed = EXCLUDED.passed, score = EXCLUDED.score,"
            " assertions_json = EXCLUDED.assertions_json, output_json = EXCLUDED.output_json,"
            " trace_id = EXCLUDED.trace_id, latency_ms = EXCLUDED.latency_ms,"
            " tokens_json = EXCLUDED.tokens_json",
            run_id,
            str(result["case_id"]),
            str(result.get("status", "ok")),
            bool(result.get("passed", False)),
            float(result.get("score", 0.0)),
            _dumps(result.get("assertions") or []),
            _dumps(result.get("output") or {}),
            str(result.get("trace_id", "")),
            int(result.get("latency_ms", 0)),
            _dumps(result.get("tokens") or {}),
        )

    async def list_results(self, run_id: str) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT * FROM eval_results WHERE run_id = $1 ORDER BY case_id", run_id
        )
        return [self._result_row(row) for row in rows]

    async def get_result(self, run_id: str, case_id: str) -> dict[str, Any] | None:
        row = await self._pool.fetchrow(
            "SELECT * FROM eval_results WHERE run_id = $1 AND case_id = $2", run_id, case_id
        )
        return self._result_row(row) if row is not None else None

    # ---- judge verdicts ----
    @staticmethod
    def _verdict_row(row: Any) -> dict[str, Any]:
        return {
            "verdict_id": str(row["verdict_id"]),
            "run_id": str(row["run_id"]),
            "case_id": str(row["case_id"]),
            "judge_version": str(row["judge_version"]),
            "rubric_version": str(row["rubric_version"]),
            "model": str(row["model"]),
            "swap_order": int(row["swap_order"]),
            "verdict": str(row["verdict"]),
            "consistent": bool(row["consistent"]),
            "reason": str(row["reason"]),
            "raw_hash": str(row["raw_hash"]),
            "created_at": str(row["created_at"]),
        }

    async def save_verdict(self, record: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO eval_judge_verdicts (verdict_id, run_id, case_id, judge_version,"
            " rubric_version, model, swap_order, verdict, consistent, reason, raw_hash,"
            " created_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
            record["verdict_id"],
            record["run_id"],
            record["case_id"],
            record["judge_version"],
            str(record.get("rubric_version", "")),
            str(record.get("model", "")),
            int(record.get("swap_order", 0)),
            str(record.get("verdict", "")),
            bool(record.get("consistent", True)),
            str(record.get("reason", "")),
            str(record.get("raw_hash", "")),
            str(record.get("created_at") or now_iso()),
        )

    async def list_verdicts(self, run_id: str, *, judge_version: str = "") -> list[dict[str, Any]]:
        if judge_version:
            rows = await self._pool.fetch(
                "SELECT * FROM eval_judge_verdicts WHERE run_id = $1 AND judge_version = $2"
                " ORDER BY created_at, verdict_id",
                run_id,
                judge_version,
            )
        else:
            rows = await self._pool.fetch(
                "SELECT * FROM eval_judge_verdicts WHERE run_id = $1"
                " ORDER BY created_at, verdict_id",
                run_id,
            )
        return [self._verdict_row(row) for row in rows]

    # ---- annotations ----
    @staticmethod
    def _annotation_row(row: Any) -> dict[str, Any]:
        return {
            "annotation_id": str(row["annotation_id"]),
            "run_id": str(row["run_id"]),
            "case_id": str(row["case_id"]),
            "annotator": str(row["annotator"]),
            "label": str(row["label"]),
            "note": str(row["note"]),
            "created_at": str(row["created_at"]),
        }

    async def upsert_annotation(self, record: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO eval_annotations (annotation_id, run_id, case_id, annotator,"
            " label, note, created_at) VALUES ($1,$2,$3,$4,$5,$6,$7)"
            " ON CONFLICT (run_id, case_id, annotator) DO UPDATE SET"
            " label = EXCLUDED.label, note = EXCLUDED.note, created_at = EXCLUDED.created_at",
            record["annotation_id"],
            record["run_id"],
            record["case_id"],
            str(record.get("annotator", "local")),
            record["label"],
            str(record.get("note", "")),
            str(record.get("created_at") or now_iso()),
        )

    async def list_annotations(self, run_id: str) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT * FROM eval_annotations WHERE run_id = $1 ORDER BY case_id, annotator",
            run_id,
        )
        return [self._annotation_row(row) for row in rows]

    # ---- calibrations ----
    @staticmethod
    def _calibration_row(row: Any) -> dict[str, Any]:
        return {
            "calibration_id": str(row["calibration_id"]),
            "judge_version": str(row["judge_version"]),
            "dataset_id": str(row["dataset_id"]),
            "run_id": str(row["run_id"]),
            "sample_n": int(row["sample_n"]),
            "metrics": _loads(row["metrics_json"], {}),
            "created_at": str(row["created_at"]),
        }

    async def save_calibration(self, record: dict[str, Any]) -> None:
        await self._pool.execute(
            "INSERT INTO eval_calibrations (calibration_id, judge_version, dataset_id,"
            " run_id, sample_n, metrics_json, created_at) VALUES ($1,$2,$3,$4,$5,$6,$7)",
            record["calibration_id"],
            record["judge_version"],
            str(record.get("dataset_id", "")),
            str(record.get("run_id", "")),
            int(record.get("sample_n", 0)),
            _dumps(record.get("metrics") or {}),
            str(record.get("created_at") or now_iso()),
        )

    async def list_calibrations(
        self, *, judge_version: str = "", dataset_id: str = "", limit: int = 50
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if judge_version:
            args.append(judge_version)
            clauses.append(f"judge_version = ${len(args)}")
        if dataset_id:
            args.append(dataset_id)
            clauses.append(f"dataset_id = ${len(args)}")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(limit)
        rows = await self._pool.fetch(
            f"SELECT * FROM eval_calibrations{where} ORDER BY created_at DESC LIMIT ${len(args)}",
            *args,
        )
        return [self._calibration_row(row) for row in rows]


__all__ = ["PgEvalStore", "now_iso"]
