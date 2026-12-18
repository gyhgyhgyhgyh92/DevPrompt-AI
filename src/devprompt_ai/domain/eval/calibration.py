"""自动判定与人工判定的一致性校准（纯函数）：混淆矩阵、agreement、Cohen's kappa。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

MIN_CALIBRATION_SAMPLES: Final[int] = 20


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
    status = "ok" if n >= min_samples else "insufficient"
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
