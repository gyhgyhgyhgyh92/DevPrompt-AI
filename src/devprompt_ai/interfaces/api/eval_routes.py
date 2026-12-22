"""评测模块 HTTP API（薄壳）：任务集、运行、对比、Judge、盲标、校准。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.interfaces.api.eval_common import (
    eval_modules,
    request_id_of,
    require_eval_enabled,
)
from devprompt_ai.interfaces.api.schemas import ApiResponse

router = APIRouter(prefix="/api/v1/evals", tags=["evals"])

EVAL_SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class EvalArm(BaseModel):
    model_id: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    skills: str | list[str] | None = None


class EvalRunCreateRequest(BaseModel):
    dataset_id: str = Field(min_length=1)
    mode: Literal["replay", "record"] = "replay"
    arm: EvalArm
    judge_model_id: str = ""
    strict: bool = True
    judge: bool = False


class EvalJudgeRequest(BaseModel):
    rubric_id: str = ""
    judge_model_id: str = ""


class EvalAnnotationRequest(BaseModel):
    run_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    label: Literal["pass", "fail", "skip"]
    note: str = ""
    annotator: str = "local"


class EvalCalibrationRequest(BaseModel):
    run_id: str = Field(min_length=1)


def _ok(data: Any, request: Request) -> ApiResponse[Any]:
    return ApiResponse(code=0, message="ok", data=data, request_id=request_id_of(request))


@router.get("/datasets")
async def list_datasets(request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    items = await modules.datasets.list_datasets()
    return _ok({"items": items, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.get("/datasets/{dataset_id}")
async def get_dataset(dataset_id: str, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    payload = await modules.datasets.get_dataset(dataset_id)
    return _ok(
        {
            "dataset": payload["dataset"],
            "cases": payload["cases"],
            "schema_version": EVAL_SCHEMA_VERSION,
        },
        request,
    )


@router.post("/runs", status_code=202)
async def create_run(body: EvalRunCreateRequest, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    record = await modules.runs.create_run(
        dataset_id=body.dataset_id,
        mode=body.mode,
        model_id=body.arm.model_id,
        params=body.arm.params,
        skills=body.arm.skills,
        judge_model_id=body.judge_model_id,
        strict=body.strict,
        judge=body.judge,
    )
    return _ok({"run": record, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.get("/runs")
async def list_runs(request: Request, dataset_id: str = "", limit: int = 50) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    items = await modules.runs.list_runs(dataset_id=dataset_id, limit=max(1, min(limit, 200)))
    return _ok({"items": items, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    run = await modules.runs.get_run(run_id)
    return _ok({"run": run, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.get("/runs/{run_id}/results")
async def get_run_results(run_id: str, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    await modules.runs.get_run(run_id)
    results = await modules.store.list_results(run_id)
    verdicts = await modules.store.list_verdicts(run_id)
    annotations = await modules.store.list_annotations(run_id)
    return _ok(
        {
            "items": results,
            "verdicts": verdicts,
            "annotations": annotations,
            "schema_version": EVAL_SCHEMA_VERSION,
        },
        request,
    )


@router.get("/runs/{run_id}/compare/{other_run_id}")
async def compare_runs(run_id: str, other_run_id: str, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    report = await modules.runs.compare(run_id, other_run_id)
    return _ok({**report, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.post("/runs/{run_id}/judge", status_code=202)
async def judge_run(run_id: str, body: EvalJudgeRequest, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    result = await modules.judge.schedule_judge(
        run_id, rubric_id=body.rubric_id, judge_model_id=body.judge_model_id
    )
    return _ok({**result, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.get("/annotate/next")
async def annotate_next(
    request: Request, run_id: str = "", annotator: str = "local"
) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    if not run_id:
        raise DevPromptError("缺少 run_id", code=7003, context={})
    run = await modules.runs.get_run(run_id)
    results = await modules.store.list_results(run_id)
    annotations = await modules.store.list_annotations(run_id)
    done_ids = {
        item["case_id"]
        for item in annotations
        if item.get("annotator") == annotator and item.get("label") in {"pass", "fail", "skip"}
    }
    pending = [item for item in results if item["case_id"] not in done_ids]
    if not pending:
        return _ok(
            {"done": True, "run_id": run_id, "remaining": 0, "schema_version": EVAL_SCHEMA_VERSION},
            request,
        )
    result = pending[0]
    case_id = str(result["case_id"])
    case = await modules.datasets.find_case(str(run.get("dataset_id") or ""), case_id)
    raw_output = result.get("output")
    output: dict[str, Any] = raw_output if isinstance(raw_output, dict) else {}
    return _ok(
        {
            "done": False,
            "run_id": run_id,
            "case_id": case_id,
            "sentence": str((case or {}).get("sentence") or ""),
            "output": {
                "title": str(output.get("title") or ""),
                "body": str(output.get("body") or ""),
                "changes": list(output.get("changes") or []),
                "reply_text": str(output.get("reply_text") or ""),
                "state": str(output.get("state") or ""),
            },
            "remaining": len(pending),
            "schema_version": EVAL_SCHEMA_VERSION,
        },
        request,
    )


@router.post("/annotations")
async def create_annotation(body: EvalAnnotationRequest, request: Request) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    await modules.runs.get_run(body.run_id)
    record = {
        "annotation_id": uuid.uuid4().hex,
        "run_id": body.run_id,
        "case_id": body.case_id,
        "annotator": body.annotator or "local",
        "label": body.label,
        "note": body.note[:500],
        "created_at": _now(),
    }
    await modules.store.upsert_annotation(record)
    results = await modules.store.list_results(body.run_id)
    annotations = await modules.store.list_annotations(body.run_id)
    annotator = body.annotator or "local"
    done_ids = {
        item["case_id"]
        for item in annotations
        if item.get("annotator") == annotator
        and item.get("label") in {"pass", "fail", "skip"}
    }
    remaining = sum(1 for item in results if item["case_id"] not in done_ids)
    return _ok(
        {"annotation": record, "remaining": remaining, "schema_version": EVAL_SCHEMA_VERSION},
        request,
    )


@router.get("/calibrations")
async def list_calibrations(
    request: Request, judge_version: str = "", dataset_id: str = ""
) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    items = await modules.calibrations.list(judge_version=judge_version, dataset_id=dataset_id)
    return _ok({"items": items, "schema_version": EVAL_SCHEMA_VERSION}, request)


@router.post("/calibrations")
async def create_calibration(
    body: EvalCalibrationRequest, request: Request
) -> ApiResponse[Any]:
    modules = require_eval_enabled(await eval_modules())
    items = await modules.calibrations.compute(body.run_id)
    return _ok({"items": items, "schema_version": EVAL_SCHEMA_VERSION}, request)
