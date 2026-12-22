"""评测领域纯逻辑单测：断言、指纹、本地端点、rubric、校准、run 对比。"""

from __future__ import annotations

import os
from pathlib import Path

from devprompt_ai.domain.eval.assertions import evaluate_assertions, pass_score, passed_all
from devprompt_ai.domain.eval.calibration import (
    aggregate_human_labels,
    calibrate,
    disagreements,
    fleiss_kappa,
    krippendorff_alpha,
)
from devprompt_ai.domain.eval.compare import compare_runs
from devprompt_ai.domain.eval.fingerprint import config_hash, diff_config
from devprompt_ai.domain.eval.local import is_local_endpoint
from devprompt_ai.domain.eval.models import CaseOutcome
from devprompt_ai.domain.eval.rubrics import (
    PAIRWISE_USER_TEMPLATE,
    RUBRIC_VERSIONS,
    judge_user_prompt,
    judge_version,
    rubric_text,
)
from devprompt_ai.evals.fingerprint import fixture_tree_digest


def _outcome(**overrides: object) -> CaseOutcome:
    base: dict[str, object] = {
        "case_id": "c1",
        "state": "DONE",
        "status": "done",
        "target_path": "src/click/utils.py",
        "body": "## 一、定位\n文件：`src/click/utils.py`\n修改 echo 输出",
        "changes": ("echo: 关闭 ensure_ascii",),
        "delivery_gate_status": "GREEN",
        "delivery_gate_tone": "ok",
        "claim_coverage": 0.9,
        "anchor_invalid": 0,
        "stop_reason": "natural-finish",
        "clarify_count": 0,
        "latency_ms": 1200,
        "tokens": 300,
        "first_target_path": "src/click/utils.py",
        "last_target_path": "src/click/utils.py",
        "anchor_reuse": 0.5,
    }
    base.update(overrides)
    return CaseOutcome(**base)  # type: ignore[arg-type]


def test_local_endpoint_accepts_only_loopback() -> None:
    assert is_local_endpoint("http://127.0.0.1:11434/v1")
    assert is_local_endpoint("http://localhost:11434/v1")
    assert is_local_endpoint("http://[::1]:11434/v1")
    assert not is_local_endpoint("https://api.deepseek.com")
    assert not is_local_endpoint("ftp://127.0.0.1/v1")
    assert not is_local_endpoint("")
    assert not is_local_endpoint("http://127.0.0.1.evil.com/v1")


def test_assertions_core_types_pass_and_fail() -> None:
    outcome = _outcome()
    specs = [
        {"type": "target_path", "params": {"path": "src\\click\\utils.py"}},
        {"type": "state", "params": {"in": ["DONE", "ASKING"]}},
        {"type": "delivery_gate", "params": {"status_in": ["GREEN", "YELLOW"], "tone_in": ["ok"]}},
        {"type": "must_contain", "params": {"texts": ["echo", "ensure_ascii"]}},
        {"type": "must_not_contain", "params": {"texts": ["绝不出现"]}},
        {"type": "claim_coverage_min", "params": {"min": 0.8}},
        {"type": "anchor_valid"},
        {"type": "stop_reason", "params": {"in": ["natural-finish"]}},
        {"type": "clarify_count", "params": {"max": 1}},
        {"type": "max_latency_ms", "params": {"max": 5000}},
        {"type": "max_tokens", "params": {"max": 1000}},
        {"type": "multiturn_target_same"},
        {"type": "anchor_reuse_min", "params": {"min": 0.4}},
    ]
    results = evaluate_assertions(outcome, specs)
    assert passed_all(results)
    assert pass_score(results) == 1.0

    bad = evaluate_assertions(
        outcome,
        [
            {"type": "target_path", "params": {"path": "src/other.py"}},
            {"type": "claim_coverage_min", "params": {"min": 0.95}},
            {"type": "unknown_assertion"},
            "not-a-mapping",
        ],
    )
    assert [item["pass"] for item in bad] == [False, False, False, False]
    assert pass_score(bad) == 0.0

    undeclared = evaluate_assertions(
        _outcome(claims_undeclared=True, claim_coverage=None),
        [{"type": "claim_coverage_min", "params": {"min": 0.1}}],
    )
    assert undeclared[0]["pass"] is False


def test_config_hash_and_diff() -> None:
    left = {"model_id": "qwen", "prompt_digest": "p1", "params": {"temperature": 0}}
    right = {"model_id": "qwen", "prompt_digest": "p2", "params": {"temperature": 0}}
    assert config_hash(left) == config_hash(dict(left))
    assert config_hash(left) != config_hash(right)
    diffs = diff_config(left, right)
    assert [item["field"] for item in diffs] == ["prompt_digest"]
    assert diff_config(left, dict(left)) == []


def test_calibrate_metrics_kappa_and_insufficient() -> None:
    pairs = [("pass", "pass")] * 12 + [("fail", "fail")] * 8
    report = calibrate(pairs)
    assert report["status"] == "ok"
    assert report["sample_n"] == 20
    assert report["agreement"] == 1.0
    assert report["kappa"] == 1.0
    assert report["precision"] == 1.0
    assert report["recall"] == 1.0
    assert report["specificity"] == 1.0
    assert disagreements(pairs) == []

    mixed = [("pass", "pass"), ("pass", "fail"), ("fail", "pass"), ("fail", "fail")]
    small = calibrate(mixed)
    assert small["status"] == "insufficient"
    assert small["confusion"] == {"tp": 1, "fp": 1, "fn": 1, "tn": 1}
    assert disagreements(mixed) == [1, 2]

    # 全部 PASS 时随机一致率 = 1 → kappa 不可定义记 None（不虚报 1.0）
    all_pass = calibrate([("pass", "pass")] * 20)
    assert all_pass["kappa"] is None
    assert all_pass["status"] == "degenerate"


def test_compare_runs_metrics_and_flips() -> None:
    left = {
        "run_id": "a",
        "config": {"model_id": "m1", "prompt_digest": "p1"},
        "results": [
            {
                "case_id": "c1",
                "passed": True,
                "score": 1.0,
                "latency_ms": 100,
                "tokens": {"llm_tokens": 10},
            },
            {
                "case_id": "c2",
                "passed": True,
                "score": 1.0,
                "latency_ms": 200,
                "tokens": {"llm_tokens": 20},
            },
        ],
    }
    right = {
        "run_id": "b",
        "config": {"model_id": "m2", "prompt_digest": "p1"},
        "results": [
            {
                "case_id": "c1",
                "passed": False,
                "score": 0.0,
                "latency_ms": 150,
                "tokens": {"llm_tokens": 12},
            },
            {
                "case_id": "c2",
                "passed": True,
                "score": 1.0,
                "latency_ms": 250,
                "tokens": {"llm_tokens": 22},
            },
            {
                "case_id": "c3",
                "passed": True,
                "score": 1.0,
                "latency_ms": 50,
                "tokens": {"llm_tokens": 5},
            },
        ],
    }
    report = compare_runs(left, right)
    assert report["config_diff"] == [{"field": "model_id", "left": "m1", "right": "m2"}]
    assert report["metrics"]["pass_rate"] == {"left": 1.0, "right": 0.6667, "delta": -0.3333}
    assert report["metrics"]["total_tokens"]["delta"] == 9.0
    assert report["summary"] == {
        "improved": 0,
        "regressed": 1,
        "same": 1,
        "only_left": 0,
        "only_right": 1,
    }
    by_case = {item["case_id"]: item for item in report["cases"]}
    assert by_case["c1"]["change"] == "regressed"
    assert by_case["c3"]["change"] == "only_right"


def test_rubric_and_judge_version() -> None:
    assert "方案正文" in rubric_text("plan_quality")
    prompt = judge_user_prompt("plan_quality", "改按钮颜色", "## 方案正文")
    assert "改按钮颜色" in prompt and "## 方案正文" in prompt
    assert "{left}" in PAIRWISE_USER_TEMPLATE
    v1 = judge_version("plan_quality", "qwen2.5:14b")
    assert v1 == judge_version("plan_quality", "qwen2.5:14b")
    assert v1 != judge_version("plan_quality", "qwen2.5:7b")
    assert v1 != judge_version("answer_quality", "qwen2.5:14b")
    assert v1 != judge_version("plan_quality", "qwen2.5:14b", {"temperature": 0.2})


def test_skill_adherence_rubric_v2() -> None:
    text = rubric_text("skill_adherence")
    assert RUBRIC_VERSIONS["skill_adherence"] == "v2"
    assert "[skills]" in text
    assert "不得以「未遵守技能」判 fail" in text
    assert "不因代码风格" in text


def test_fixture_tree_digest_changes_when_content_changes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "a.py"
    target.write_text("print(1)", encoding="utf-8")
    before = fixture_tree_digest([str(root)])
    stat = target.stat()
    target.write_text("print(2)", encoding="utf-8")
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    after = fixture_tree_digest([str(root)])
    assert before and after and before != after


def test_aggregate_human_labels_majority_and_conflict() -> None:
    annotations = [
        {"case_id": "c1", "annotator": "a", "label": "pass"},
        {"case_id": "c1", "annotator": "b", "label": "fail"},
        {"case_id": "c2", "annotator": "a", "label": "pass"},
        {"case_id": "c2", "annotator": "b", "label": "pass"},
        {"case_id": "c2", "annotator": "c", "label": "fail"},
        {"case_id": "c3", "annotator": "a", "label": "fail"},
        {"case_id": "c4", "annotator": "a", "label": "skip"},
    ]
    human, meta = aggregate_human_labels(annotations)
    assert human == {"c2": "pass", "c3": "fail"}
    assert meta["conflicts"] == ["c1"]
    assert meta["annotators"] == ["a", "b", "c"]
    assert meta["annotator_count"] == 3


def test_fleiss_kappa_and_krippendorff_alpha_hand_derived() -> None:
    matrix = [
        ["pass", "pass", "pass"],
        ["pass", "pass", "fail"],
        ["fail", "fail", "fail"],
        ["pass", "fail", "pass"],
        ["pass", "pass", "pass"],
    ]
    assert fleiss_kappa(matrix) == 0.4
    alpha_matrix = [["A", "A"], ["A", "B"], ["B", "B"]]
    assert krippendorff_alpha(alpha_matrix) == 0.4444
    assert krippendorff_alpha([["A", None, "A"], [None, "B", "B"]]) is not None
    assert fleiss_kappa([["pass", "pass"], ["pass", "pass"]]) is None
    assert krippendorff_alpha([["A", "A"], ["A", "A"]]) is None
    assert fleiss_kappa([["pass"], ["fail"]]) is None
    assert krippendorff_alpha([]) is None
