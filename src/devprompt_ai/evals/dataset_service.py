"""评测任务集服务：从 ``eval/datasets/<id>/dataset.jsonl`` 读取、校验并登记到 PG。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from devprompt_ai.domain.errors import DevPromptError

VALID_KINDS: frozenset[str] = frozenset({"agent", "skill", "metric", "reply", "multiturn"})
DATASET_SCHEMA_VERSION = 1
_REPO_ROOT = Path(__file__).resolve().parents[3]


class DatasetService:
    def __init__(self, store: Any, datasets_dir: Path | str | None = None) -> None:
        self._store = store
        self.repo_root = _REPO_ROOT
        self._dir = (
            Path(datasets_dir) if datasets_dir is not None else _REPO_ROOT / "eval" / "datasets"
        )

    def dataset_path(self, dataset_id: str) -> Path:
        return self._dir / dataset_id / "dataset.jsonl"

    def _check_id(self, dataset_id: str) -> str:
        if not dataset_id or "/" in dataset_id or "\\" in dataset_id or ".." in dataset_id:
            raise DevPromptError("评测数据集不存在", code=7002, context={"dataset_id": dataset_id})
        return dataset_id

    def _load_cases(self, dataset_id: str) -> list[dict[str, Any]]:
        path = self.dataset_path(self._check_id(dataset_id))
        if not path.is_file():
            raise DevPromptError("评测数据集不存在", code=7002, context={"dataset_id": dataset_id})
        cases: list[dict[str, Any]] = []
        seen: set[str] = set()
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            try:
                raw = json.loads(text)
            except json.JSONDecodeError as exc:
                raise DevPromptError(
                    f"评测数据集第 {line_no} 行 JSON 非法：{exc}",
                    code=7003,
                    context={"dataset_id": dataset_id, "line": line_no},
                ) from exc
            self._validate_case(raw, dataset_id, line_no)
            case = dict(raw)
            case_id = str(case["case_id"])
            if case_id in seen:
                raise DevPromptError(
                    f"评测数据集 case_id 重复：{case_id}",
                    code=7003,
                    context={"dataset_id": dataset_id},
                )
            seen.add(case_id)
            cases.append(case)
        if not cases:
            raise DevPromptError("评测数据集为空", code=7003, context={"dataset_id": dataset_id})
        return cases

    @staticmethod
    def _validate_case(raw: Any, dataset_id: str, line_no: int) -> None:
        def bad(reason: str) -> DevPromptError:
            return DevPromptError(
                f"评测数据集第 {line_no} 行非法：{reason}",
                code=7003,
                context={"dataset_id": dataset_id, "line": line_no},
            )

        if not isinstance(raw, dict):
            raise bad("case 不是对象")
        if not str(raw.get("case_id") or "").strip():
            raise bad("缺少 case_id")
        kind = str(raw.get("kind") or "")
        if kind not in VALID_KINDS:
            raise bad(f"kind 非法（{kind}）")
        assertions = raw.get("assertions")
        if assertions is not None and not isinstance(assertions, list):
            raise bad("assertions 必须是数组")
        if kind != "metric":
            turns = raw.get("turns")
            if not str(raw.get("sentence") or "").strip() and not turns:
                raise bad("缺少 sentence 或 turns")
            if turns is not None and not isinstance(turns, list):
                raise bad("turns 必须是数组")
            if kind in {"agent", "skill"} and not str(raw.get("fixture_root") or "").strip():
                raise bad("缺少 fixture_root")

    def _read_meta(self, dataset_id: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
        info_path = self._dir / dataset_id / "dataset.json"
        info: dict[str, Any] = {}
        if info_path.is_file():
            try:
                parsed = json.loads(info_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    info = parsed
            except (OSError, json.JSONDecodeError):
                info = {}
        kinds = sorted({str(case.get("kind") or "") for case in cases})
        return {
            "dataset_id": dataset_id,
            "kind": kinds[0] if len(kinds) == 1 else "mixed",
            "version": int(info.get("version", 1) or 1),
            "schema_version": DATASET_SCHEMA_VERSION,
            "description": str(info.get("description", "")),
            "kinds": kinds,
            "case_count": len(cases),
        }

    def _dataset_ids(self) -> list[str]:
        if not self._dir.is_dir():
            return []
        return sorted(
            child.name
            for child in self._dir.iterdir()
            if child.is_dir() and (child / "dataset.jsonl").is_file()
        )

    def read_local(self, dataset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """只读磁盘（不触库）：CLI / provider 等无数据库场景使用。"""
        self._check_id(dataset_id)
        cases = self._load_cases(dataset_id)
        return self._read_meta(dataset_id, cases), cases

    async def list_datasets(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for dataset_id in self._dataset_ids():
            cases = self._load_cases(dataset_id)
            meta = self._read_meta(dataset_id, cases)
            await self._store.upsert_dataset(
                dataset_id=dataset_id,
                kind=meta["kind"],
                version=meta["version"],
                schema_version=meta["schema_version"],
                meta={
                    "case_count": meta["case_count"],
                    "kinds": meta["kinds"],
                    "description": meta["description"],
                },
            )
            items.append(meta)
        return items

    async def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        self._check_id(dataset_id)
        if dataset_id not in self._dataset_ids():
            raise DevPromptError("评测数据集不存在", code=7002, context={"dataset_id": dataset_id})
        cases = self._load_cases(dataset_id)
        meta = self._read_meta(dataset_id, cases)
        await self._store.upsert_dataset(
            dataset_id=dataset_id,
            kind=meta["kind"],
            version=meta["version"],
            schema_version=meta["schema_version"],
            meta={
                "case_count": meta["case_count"],
                "kinds": meta["kinds"],
                "description": meta["description"],
            },
        )
        return {"dataset": meta, "cases": cases}

    async def find_case(self, dataset_id: str, case_id: str) -> dict[str, Any] | None:
        try:
            payload = await self.get_dataset(dataset_id)
        except DevPromptError:
            return None
        for case in payload["cases"]:
            if str(case.get("case_id")) == case_id:
                return cast(dict[str, Any], case)
        return None
