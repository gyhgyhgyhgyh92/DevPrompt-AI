"""评测路由薄壳测试：信封、模块开关、盲标不泄露自动判定。"""

from __future__ import annotations

import builtins
from typing import Any

from fastapi.testclient import TestClient

from devprompt_ai.interfaces.api import eval_routes
from devprompt_ai.interfaces.api.app import app


class _Datasets:
    async def list_datasets(self) -> list[dict[str, Any]]:
        return [{"dataset_id": "agent_v1", "kind": "agent", "case_count": 2, "version": 1}]

    async def find_case(self, dataset_id: str, case_id: str) -> dict[str, Any]:
        return {"case_id": case_id, "sentence": "把按钮改成主色"}


class _Runs:
    async def get_run(self, run_id: str) -> dict[str, Any]:
        return {"run_id": run_id, "dataset_id": "agent_v1", "status": "done"}


class _Store:
    def __init__(self) -> None:
        self.annotations: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = [
            {
                "case_id": "c1",
                "passed": True,
                "assertions": [{"type": "state", "pass": True, "detail": "auto"}],
                "output": {
                    "title": "T",
                    "body": "方案正文",
                    "changes": ["改按钮"],
                    "state": "DONE",
                },
            }
        ]

    async def list_results(self, run_id: str) -> list[dict[str, Any]]:
        return self.results

    async def list_annotations(self, run_id: str) -> list[dict[str, Any]]:
        return self.annotations

    async def list_verdicts(self, run_id: str) -> list[dict[str, Any]]:
        return []

    async def upsert_annotation(self, record: dict[str, Any]) -> None:
        self.annotations = [
            item for item in self.annotations if item["case_id"] != record["case_id"]
        ]
        self.annotations.append(record)


class _Modules:
    def __init__(self) -> None:
        self.enabled = True
        self.datasets = _Datasets()
        self.runs = _Runs()
        self.store = _Store()
        self.calibrations = _Calibrations()


class _Calibrations:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def list(
        self, *, judge_version: str = "", dataset_id: str = ""
    ) -> builtins.list[dict[str, Any]]:
        return [{"calibration_id": "cal1", "judge_version": "jv1", "metrics": {}}]

    async def compute(self, run_id: str) -> builtins.list[dict[str, Any]]:
        self.calls.append(run_id)
        return [{"calibration_id": "cal2", "judge_version": "jv2", "metrics": {}}]


def _install(monkeypatch: Any, modules: _Modules | None) -> None:
    async def _fake() -> Any:
        return modules

    monkeypatch.setattr(eval_routes, "eval_modules", _fake)


def test_list_datasets_envelope_and_disabled(monkeypatch: Any) -> None:
    client = TestClient(app)
    _install(monkeypatch, _Modules())
    response = client.get("/api/v1/evals/datasets")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0 and body["data"]["items"][0]["dataset_id"] == "agent_v1"
    assert body["data"]["schema_version"] == 1

    disabled = _Modules()
    disabled.enabled = False
    _install(monkeypatch, disabled)
    response = client.get("/api/v1/evals/datasets")
    assert response.json()["code"] == 7001
    assert response.status_code == 409


def test_blind_annotation_flow(monkeypatch: Any) -> None:
    client = TestClient(app)
    modules = _Modules()
    _install(monkeypatch, modules)
    next_resp = client.get("/api/v1/evals/annotate/next", params={"run_id": "r1"})
    payload = next_resp.json()["data"]
    assert payload["done"] is False and payload["sentence"] == "把按钮改成主色"
    assert "passed" not in payload["output"] and "assertions" not in payload["output"]
    assert payload["remaining"] == 1

    submit = client.post(
        "/api/v1/evals/annotations",
        json={"run_id": "r1", "case_id": "c1", "label": "fail", "note": "证据不足"},
    )
    body = submit.json()
    assert body["code"] == 0 and body["data"]["remaining"] == 0
    assert modules.store.annotations[0]["label"] == "fail"

    done_resp = client.get("/api/v1/evals/annotate/next", params={"run_id": "r1"})
    assert done_resp.json()["data"]["done"] is True


def test_create_calibration_route(monkeypatch: Any) -> None:
    client = TestClient(app)
    modules = _Modules()
    _install(monkeypatch, modules)
    listed = client.get("/api/v1/evals/calibrations")
    assert listed.json()["data"]["items"][0]["calibration_id"] == "cal1"
    created = client.post("/api/v1/evals/calibrations", json={"run_id": "r1"})
    body = created.json()
    assert body["code"] == 0
    assert body["data"]["items"][0]["calibration_id"] == "cal2"
    assert modules.calibrations.calls == ["r1"]
    invalid = client.post("/api/v1/evals/calibrations", json={"run_id": ""})
    assert invalid.status_code == 422
