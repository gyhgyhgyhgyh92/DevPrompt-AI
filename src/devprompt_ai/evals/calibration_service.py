"""校准服务：人工标注为金标准，按 judge_version 计算 agreement / kappa 并落库。"""

from __future__ import annotations

import uuid
from typing import Any, cast

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.calibration import (
    MIN_CALIBRATION_SAMPLES,
    aggregate_human_labels,
    calibrate,
    fleiss_kappa,
    krippendorff_alpha,
)
from devprompt_ai.memory.pg.eval_store import now_iso


class CalibrationService:
    def __init__(self, store: Any) -> None:
        self._store = store

    async def compute(
        self, run_id: str, *, min_samples: int = MIN_CALIBRATION_SAMPLES
    ) -> list[dict[str, Any]]:
        run = await self._store.get_run(run_id)
        if run is None:
            raise DevPromptError("评测运行不存在", code=7004, context={"run_id": run_id})
        annotations = await self._store.list_annotations(run_id)
        human, annotation_meta = aggregate_human_labels(annotations)
        annotators: list[str] = list(annotation_meta["annotators"])
        labels_by_case: dict[str, dict[str, str]] = {}
        for item in annotations:
            label = str(item.get("label") or "")
            case_id = str(item.get("case_id") or "")
            if label in {"pass", "fail"} and case_id:
                labels_by_case.setdefault(case_id, {})[
                    str(item.get("annotator") or "local")
                ] = label
        matrix = [
            [labels_by_case.get(case_id, {}).get(annotator) for annotator in annotators]
            for case_id in sorted(labels_by_case)
        ]
        inter_annotator = {
            "fleiss_kappa": fleiss_kappa(matrix),
            "krippendorff_alpha": krippendorff_alpha(matrix),
            "n_raters": len(annotators),
        }
        verdicts = await self._store.list_verdicts(run_id)
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        order: list[str] = []
        for verdict in verdicts:
            jv = verdict["judge_version"]
            if jv not in order:
                order.append(jv)
            key = (jv, verdict["case_id"])
            if verdict["verdict"] in {"pass", "fail"}:
                latest[key] = verdict
        saved: list[dict[str, Any]] = []
        for jv in order:
            pairs: list[tuple[str, str]] = []
            case_ids: list[str] = []
            for (version, case_id), verdict in sorted(latest.items()):
                if version != jv or case_id not in human:
                    continue
                pairs.append((human[case_id], str(verdict["verdict"])))
                case_ids.append(case_id)
            if not pairs:
                continue
            report = calibrate(pairs, min_samples=min_samples)
            disagreements = [
                case_ids[index]
                for index, (h, a) in enumerate(pairs)
                if (h == "pass") != (a == "pass")
            ]
            record = {
                "calibration_id": uuid.uuid4().hex,
                "judge_version": jv,
                "dataset_id": str(run.get("dataset_id") or ""),
                "run_id": run_id,
                "sample_n": report["sample_n"],
                "metrics": {
                    **report,
                    "judge_version": jv,
                    "disagreements": disagreements,
                    "annotators": annotators,
                    "annotator_count": len(annotators),
                    "conflicts": list(annotation_meta["conflicts"]),
                    "inter_annotator": inter_annotator,
                },
                "created_at": now_iso(),
            }
            await self._store.save_calibration(record)
            saved.append(record)
        return saved

    async def list(self, *, judge_version: str = "", dataset_id: str = "") -> list[dict[str, Any]]:
        return cast(
            list[dict[str, Any]],
            await self._store.list_calibrations(judge_version=judge_version, dataset_id=dataset_id),
        )
