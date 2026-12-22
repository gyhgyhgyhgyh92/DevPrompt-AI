"""自动判定与人工判定的一致性校准（纯函数）：混淆矩阵、agreement、Cohen's kappa。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

MIN_CALIBRATION_SAMPLES: Final[int] = 20


def aggregate_human_labels(
    annotations: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, Any]]:
    """多 annotator 标注按 case 多数票聚合（平票冲突排除并记录）。"""
    votes: dict[str, dict[str, str]] = {}
    for item in annotations:
        label = str(item.get("label") or "")
        case_id = str(item.get("case_id") or "")
        if label not in {"pass", "fail"} or not case_id:
            continue
        annotator = str(item.get("annotator") or "local")
        votes.setdefault(case_id, {})[annotator] = label
    human: dict[str, str] = {}
    conflicts: list[str] = []
    annotators: set[str] = set()
    for case_id in sorted(votes):
        by_annotator = votes[case_id]
        annotators.update(by_annotator)
        pass_count = sum(1 for value in by_annotator.values() if value == "pass")
        fail_count = len(by_annotator) - pass_count
        if pass_count == fail_count:
            conflicts.append(case_id)
            continue
        human[case_id] = "pass" if pass_count > fail_count else "fail"
    meta = {
        "annotators": sorted(annotators),
        "annotator_count": len(annotators),
        "conflicts": conflicts,
    }
    return human, meta


def fleiss_kappa(matrix: Sequence[Sequence[str | None]]) -> float | None:
    """Fleiss' kappa（仅使用完整评分行；退化/样本不足返回 None）。"""
    rows = [list(row) for row in matrix]
    if not rows:
        return None
    raters = len(rows[0])
    if raters < 2:
        return None
    complete = [row for row in rows if len(row) == raters and all(v is not None for v in row)]
    if not complete:
        return None
    categories = sorted({str(value) for row in complete for value in row if value is not None})
    if len(categories) < 2:
        return None
    n_items = len(complete)
    p_items = 0.0
    totals: dict[str, int] = {cat: 0 for cat in categories}
    for row in complete:
        counts = {cat: 0 for cat in categories}
        for value in row:
            counts[str(value)] += 1
            totals[str(value)] += 1
        p_items += (sum(c * c for c in counts.values()) - raters) / (raters * (raters - 1))
    p_bar = p_items / n_items
    total_ratings = n_items * raters
    p_e = sum((count / total_ratings) ** 2 for count in totals.values())
    if p_e >= 1.0:
        return None
    return round((p_bar - p_e) / (1.0 - p_e), 4)


def krippendorff_alpha(matrix: Sequence[Sequence[str | None]]) -> float | None:
    """Krippendorff's alpha（nominal，支持缺失值；退化/样本不足返回 None）。"""
    units: list[list[str]] = []
    for row in matrix:
        values = [str(value) for value in row if value is not None]
        if len(values) >= 2:
            units.append(values)
    if not units:
        return None
    total = sum(len(values) for values in units)
    if total < 2:
        return None
    totals: dict[str, int] = {}
    observed = 0.0
    for values in units:
        m = len(values)
        counts: dict[str, int] = {}
        for value in values:
            counts[value] = counts.get(value, 0) + 1
            totals[value] = totals.get(value, 0) + 1
        disagreements = sum(count * (m - count) for count in counts.values())
        observed += disagreements / (m - 1)
    d_o = observed / total
    expected = sum(count * (total - count) for count in totals.values())
    d_e = expected / (total * (total - 1))
    if d_e <= 0:
        return None
    return round(1.0 - d_o / d_e, 4)


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def calibrate(
    pairs: Sequence[tuple[str, str]], *, min_samples: int = MIN_CALIBRATION_SAMPLES
) -> dict[str, Any]:
    """``pairs`` 元素为 (human, auto)，取值 pass/fail；其它值由调用方过滤。"""
    tp = fp = fn = tn = 0
    for human, auto in pairs:
        human_pass = human == "pass"
        auto_pass = auto == "pass"
        if human_pass and auto_pass:
            tp += 1
        elif not human_pass and auto_pass:
            fp += 1
        elif human_pass and not auto_pass:
            fn += 1
        else:
            tn += 1
    n = tp + fp + fn + tn
    agreement = _ratio(tp + tn, n)
    kappa: float | None = None
    if n > 0:
        p_yes = ((tp + fp) / n) * ((tp + fn) / n)
        p_no = ((tn + fn) / n) * ((tn + fp) / n)
        p_e = p_yes + p_no
        if p_e < 1.0 and agreement is not None:
            kappa = round((agreement - p_e) / (1.0 - p_e), 4)
    if n < min_samples:
        status = "insufficient"
    elif kappa is None:
        status = "degenerate"
    else:
        status = "ok"
    return {
        "status": status,
        "sample_n": n,
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "agreement": agreement,
        "kappa": kappa,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "specificity": _ratio(tn, tn + fp),
        "min_samples": min_samples,
    }


def disagreements(pairs: Sequence[tuple[str, str]]) -> list[int]:
    """返回 human 与 auto 不一致的索引（用于复核队列）。"""
    return [
        index for index, (human, auto) in enumerate(pairs) if (human == "pass") != (auto == "pass")
    ]
