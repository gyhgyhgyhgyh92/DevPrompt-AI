"""自进化效果评测：Hindsight 记忆（日常层 → dreaming → curated）与回答偏好。

三个产出，全部落 ``eval/memory/``：

- ``preflight``：召回命中率 / 晋升准率 / 偏好注入命中率（离线，几乎不耗模型额度）
- ``ab``：记忆开启臂（含预热）与关闭臂的同题对照（澄清轮次 / Token）
- ``report``：``report-<日期>.json`` + ``.md``

用法::

    uv run python scripts/measure_memory_ab.py --stage preflight
    uv run python scripts/measure_memory_ab.py --stage ab --pairs 10
    uv run python scripts/measure_memory_ab.py --stage all --pairs 10

两臂必须分进程跑：pg0 单写锁，同一进程内起第二个实例会撞锁。父进程只做编排。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import statistics
import subprocess
import sys
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "eval" / "memory"
CASES_PATH = EVAL_DIR / "cases.jsonl"
FIXTURES_PATH = EVAL_DIR / "memory_fixtures.jsonl"
PROJECT = ROOT / "eval" / "repos" / "headlessui"

USER_ID = "local"
LOCALE = "zh-CN"
MODEL = "deepseek-flash"
#: 默认 10 轮才巩固一次，评测里压到 3 轮，预热阶段才能跑出多个巩固周期。
DREAM_INTERVAL = 3
#: 单题最多自动答几轮反问（与 run_3rounds 一致，防死循环）。
MAX_ASK_ROUNDS = 3
#: 单题最多尝试次数与退避基数（秒）：上游 502 常成片出现，重试比整题作废划算。
ATTEMPTS = 3
RETRY_BACKOFF_S = 5
#: preflight 门禁：达不到就不值得烧 20 个会话。
MIN_RECALL_AT_3 = 0.70
MIN_NOISE_REJECT = 0.90


# --------------------------------------------------------------------------- 语料


def load_cases(pairs: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 (评测题, 预热题)。

    评测题按文件顺序取前 N 条（前 10 条恰好覆盖 10 个组件族）；预热题只取
    没被评测用掉的那些，避免同一问题既预热又计分。
    ``--pairs 20`` 时预热为空，两臂都从冷记忆开始（与历史实验同口径）。
    """
    rows = [
        json.loads(line) for line in CASES_PATH.read_text(encoding="utf-8").splitlines() if line
    ]
    evaluate = rows[: max(1, pairs)]
    used = {row["id"] for row in evaluate}
    learn = [row for row in rows if row["phase"] == "learn" and row["id"] not in used]
    return evaluate, learn


def load_fixtures() -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in FIXTURES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# --------------------------------------------------------------------------- 纯函数


def pct(hit: int, total: int) -> float:
    return round(hit / total, 4) if total else 0.0


def rank_of(hits: list[Any], tokens: list[str]) -> int | None:
    """期望记忆在召回结果里的位次（1 起）；未命中返回 None。

    按关键词而非原文匹配：Hindsight 会把写入文本改写成第三人称并追加派生事实，
    原文子串匹配会把「已经召回了」误判成 miss。
    """
    wanted = [token.lower() for token in tokens]
    for index, hit in enumerate(hits, 1):
        got = (hit.text or "").lower()
        if got and all(token in got for token in wanted):
            return index
    return None


def summarize_recall(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    at1 = sum(1 for row in rows if row["rank"] == 1)
    at3 = sum(1 for row in rows if row["rank"] is not None and row["rank"] <= 3)
    mrr = sum(1 / row["rank"] for row in rows if row["rank"]) / total if total else 0.0
    misrecall = sum(1 for row in rows if row["rank"] is None and row["top1_distractor"])
    return {
        "queries": total,
        "recall_at_1": pct(at1, total),
        "recall_at_3": pct(at3, total),
        "mrr": round(mrr, 4),
        "miss": total - at3,
        "top1_distractor": misrecall,
    }


def summarize_promotion(batches: list[dict[str, Any]]) -> dict[str, Any]:
    """信号晋升率 + 噪音拒升率。"""
    signal = next((b for b in batches if b["kind"] == "signal"), {"promoted": 0, "total": 0})
    noise = [b for b in batches if b["kind"] == "noise"]
    noise_total = sum(b["total"] for b in noise)
    noise_rejected = sum(b["rejected"] for b in noise)
    reasons: Counter[str] = Counter()
    for batch in noise:
        reasons.update(batch["reasons"])
    return {
        "signal_promoted": signal["promoted"],
        "signal_total": signal["total"],
        "promotion_rate": pct(signal["promoted"], signal["total"]),
        "noise_rejected": noise_rejected,
        "noise_total": noise_total,
        "noise_reject_rate": pct(noise_rejected, noise_total),
        "reasons": dict(reasons),
    }


def summarize_preference(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    injected = sum(1 for row in rows if row["project_hit"])
    leaked = sum(1 for row in rows if row["global_leak"])
    return {
        "cases": total,
        "injected": injected,
        "injection_rate": pct(injected, total),
        "global_leak": leaked,
    }


def aggregate_pairs(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    """配对差：开启臂 − 关闭臂。负数表示记忆让轮次/Token 更少。

    任一侧失败的题直接剔除（失败通常是 LLM 输出不可解析，与记忆无关），
    失败数单独报出来，不混进均值。
    """
    valid = [p for p in pairs if p["on_rounds"] is not None and p["off_rounds"] is not None]
    failed = len(pairs) - len(valid)
    if not valid:
        return {"pairs": 0, "failed": failed}
    diffs = [p["on_rounds"] - p["off_rounds"] for p in valid]
    token_diffs = [p["on_tokens"] - p["off_tokens"] for p in valid]
    on_total = sum(p["on_rounds"] for p in valid)
    off_total = sum(p["off_rounds"] for p in valid)
    return {
        "pairs": len(valid),
        "failed": failed,
        "rounds_on": on_total,
        "rounds_off": off_total,
        "rounds_delta": on_total - off_total,
        "rounds_delta_pct": round((on_total - off_total) / off_total * 100, 2)
        if off_total
        else None,
        "round_diff_median": statistics.median(diffs),
        "round_diff_mean": round(statistics.fmean(diffs), 3),
        "wins": sum(1 for d in diffs if d < 0),
        "ties": sum(1 for d in diffs if d == 0),
        "losses": sum(1 for d in diffs if d > 0),
        "tokens_on": sum(p["on_tokens"] for p in valid),
        "tokens_off": sum(p["off_tokens"] for p in valid),
        "token_diff_median": statistics.median(token_diffs),
        "no_clarify_on": sum(1 for p in valid if p["on_rounds"] == 0),
        "no_clarify_off": sum(1 for p in valid if p["off_rounds"] == 0),
    }


def gate_verdict(preflight: dict[str, Any]) -> dict[str, Any]:
    recall = preflight["recall"]["recall_at_3"]
    reject = preflight["promotion"]["noise_reject_rate"]
    failures = []
    if recall < MIN_RECALL_AT_3:
        failures.append(f"Recall@3 {recall:.0%} < {MIN_RECALL_AT_3:.0%}")
    if reject < MIN_NOISE_REJECT:
        failures.append(f"噪音拒升率 {reject:.0%} < {MIN_NOISE_REJECT:.0%}")
    return {"passed": not failures, "failures": failures}


# --------------------------------------------------------------------------- 服务装配


def build_cfg(data_dir: Path, *, memory_enabled: bool) -> Any:
    """读真实 settings.json 拿密钥，再覆盖数据目录与记忆开关。

    init 优先级最高（config.py 的 sources 顺序），所以不碰 .env，也不改用户全局配置。
    """
    from devprompt_ai.config import AppConfig

    base = AppConfig()
    cfg = base.model_copy(
        update={
            "data_dir": str(data_dir),
            "memory_enabled": memory_enabled,
            "memory_dream_interval": DREAM_INTERVAL,
            "llm_model": MODEL,
            "multi_model_routing": False,
            "llm_temperature": 0.0,
        }
    )
    cfg.validate()
    return cfg


async def shutdown(svc: Any) -> None:
    """关连接池并停内嵌进程；atexit 也会兜一次，stop 可重复调用。"""
    from devprompt_ai.service import _stop_processes

    with contextlib.suppress(Exception):
        await svc.pool.close()
    with contextlib.suppress(Exception):
        _stop_processes(getattr(svc, "_hindsight_process", None), getattr(svc, "_db_process", None))


async def wait_index(memory: Any, bank: str, expected: int, *, timeout: float = 120.0) -> bool:
    """Hindsight 异步建索引：轮询到期望条数都可见为止。

    只等第一条能召回是不够的——其余文档可能还没建完，会把「尚未索引」算成 miss。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(await memory.alist(bank, limit=200)) >= expected:
            return True
        await asyncio.sleep(1.5)
    return False


# --------------------------------------------------------------------------- preflight


async def run_preflight(cfg: Any) -> dict[str, Any]:
    from devprompt_ai.domain.memory.banks import project_bank
    from devprompt_ai.domain.memory.ports import MemoryCandidate, Origin, SessionKind
    from devprompt_ai.service import build_default

    fixtures = load_fixtures()
    conventions = [f for f in fixtures if f["kind"] == "convention"]
    distractors = [f for f in fixtures if f["kind"] == "distractor"]

    svc = await build_default(cfg)
    try:
        memory = svc.memory
        if memory is None:
            raise RuntimeError("memory_disabled：Hindsight 未启动，preflight 无法进行")
        bank = project_bank(str(PROJECT))

        for item in conventions + distractors:
            await memory.aretain(
                bank,
                MemoryCandidate(
                    text=item["text"],
                    origin=Origin.AGENT,
                    session_kind=SessionKind.INTERACTIVE,
                    tags=("preflight", item["kind"]),
                ),
            )
        if not await wait_index(memory, bank, len(conventions) + len(distractors)):
            raise RuntimeError("索引等待超时：写入后 120s 内没有全部可见")

        distractor_tokens = [d["match"] for d in distractors]
        rows: list[dict[str, Any]] = []
        for item in conventions:
            for query in item["queries"]:
                hits = await memory.arecall(bank, query, max_tokens=1200)
                rank = rank_of(hits, item["match"])
                top1 = (hits[0].text if hits else "").lower()
                rows.append(
                    {
                        "id": item["id"],
                        "query": query,
                        "rank": rank,
                        "top1_distractor": bool(top1)
                        and any(
                            all(token.lower() in top1 for token in tokens)
                            for tokens in distractor_tokens
                        ),
                    }
                )
        recall = summarize_recall(rows)

        batches = run_promotion_check(fixtures)

        preference = run_preference_check()
        preflight = {
            "recall": recall,
            "promotion": summarize_promotion(batches),
            "preference": preference,
            "recall_detail": rows,
        }
        preflight["gate"] = gate_verdict(preflight)
        return preflight
    finally:
        await shutdown(svc)


def run_promotion_check(fixtures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """晋升门禁的纯函数版：不写库、不调 LLM。

    走真实链路（`bucket_candidates` → `rejection_reason`）会顺带触发 ``areflect``，
    那次 LLM 调用失败会把后续写入短路 60 秒，把「门禁判错」和「网络抖动」混在一起。
    这里只判定，不落库；curated 是否可召回由端到端报告单独覆盖。
    """
    from devprompt_ai.domain.memory.dreaming import bucket_candidates
    from devprompt_ai.domain.memory.gates import rejection_reason
    from devprompt_ai.domain.memory.ports import Origin, SessionKind

    sessions = ("s1", "s2", "s3")
    signals = [f["text"] for f in fixtures if f["kind"] == "daily_signal"]
    noise = [f for f in fixtures if f["kind"] == "daily_noise"]

    batches: list[dict[str, Any]] = []
    candidates = bucket_candidates(
        [text for text in signals for _ in range(3)],
        origin=Origin.AGENT,
        session_kind=SessionKind.INTERACTIVE,
        session_ids=sessions,
    )
    batches.append(
        {
            "kind": "signal",
            "promoted": sum(1 for item in candidates if rejection_reason(item) is None),
            "total": len(signals),
        }
    )

    for label, reject_code, origin, session_kind in (
        ("untrusted", "origin:untrusted", Origin.UNTRUSTED, SessionKind.INTERACTIVE),
        ("cron", "session_kind:cron", Origin.AGENT, SessionKind.CRON),
        ("too_long", "too_long", Origin.AGENT, SessionKind.INTERACTIVE),
    ):
        group = [item["text"] for item in noise if item["reject"] == reject_code]
        if not group:
            continue
        judged = bucket_candidates(
            [text for text in group for _ in range(3)],
            origin=origin,
            session_kind=session_kind,
            session_ids=sessions,
        )
        reasons = Counter(
            reason for item in judged if (reason := rejection_reason(item)) is not None
        )
        batches.append(
            {
                "kind": "noise",
                "label": label,
                "rejected": sum(reasons.values()),
                "total": len(group),
                "reasons": dict(reasons),
            }
        )
    return batches


def run_preference_check() -> dict[str, Any]:
    """构造「最近 5 次里 3 次选同一项」的信号，验证项目桶命中且全局桶不泄漏。"""
    from devprompt_ai.domain.clarify.preferences import classify_answer, summarize_preferences

    rows: list[dict[str, Any]] = []
    labels = ["选项甲", "选项乙", "选项丙"]
    for index in range(1, 13):
        header = f"变更范围{index}"
        option = f"选项{index}"
        signals = [
            classify_answer(
                key=f"k{index}",
                header=header,
                best_guess=labels[-1],
                option_labels=[option, "其它选项"],
                multi_select=False,
                answer=option if turn < 3 else "其它选项",
                round_index=turn,
            )
            for turn in range(5)
        ]
        summary = summarize_preferences(signals)
        project_hit = any(option in bit for bit in summary.project_bits)
        global_leak = any(option in bit for bit in summary.global_bits)
        rows.append({"header": header, "project_hit": project_hit, "global_leak": global_leak})
    return summarize_preference(rows)


# --------------------------------------------------------------------------- A/B


async def _run_once(svc: Any, case: dict[str, Any]) -> dict[str, Any]:
    start = time.perf_counter()
    snap = await svc.optimize(
        USER_ID,
        str(PROJECT),
        case["sentence"],
        request_id=f"{case['id']}-{uuid4().hex[:8]}",
        locale=LOCALE,
    )
    tokens = int(snap.cost.total_tokens) if snap.cost else 0
    rounds = 0
    while snap.status == "ask" and rounds < MAX_ASK_ROUNDS:
        answers = {item.key: (item.best_guess or "按你的建议") for item in snap.questions}
        rounds += 1
        snap = await svc.ask_followup(
            USER_ID,
            snap.session_id,
            answers,
            request_id=f"{case['id']}-ans{rounds}-{uuid4().hex[:8]}",
        )
        tokens += int(snap.cost.total_tokens) if snap.cost else 0
    if snap.status == "guardrail":
        snap = await svc.guardrail_confirm(
            USER_ID, snap.session_id, True, request_id=f"{case['id']}-guard-{uuid4().hex[:8]}"
        )
        tokens += int(snap.cost.total_tokens) if snap.cost else 0
    return {
        "id": case["id"],
        "sentence": case["sentence"],
        "rounds": rounds,
        "tokens": tokens,
        "status": snap.status,
        "elapsed_s": round(time.perf_counter() - start, 2),
        "historical_rounds": case.get("historical_rounds"),
    }


async def run_case(svc: Any, case: dict[str, Any]) -> dict[str, Any]:
    """单题最多试 3 次（间隔 5s / 15s）；仍失败标 failed，不进配对统计。

    上游偶发 502 与 TLS 握手超时成片出现，一次抖动不该让整题作废；
    重试只影响失败的题，成功的题不重复调用。
    """
    errors: list[str] = []
    for attempt in range(ATTEMPTS):
        if attempt:
            await asyncio.sleep(RETRY_BACKOFF_S * attempt)
        try:
            result = await _run_once(svc, case)
            if attempt:
                result["retried"] = attempt
            return result
        except Exception as exc:  # noqa: BLE001 - 失败必须显式记录，不能污染汇总
            errors.append(f"{type(exc).__name__}: {exc}"[:200])
    return {
        "id": case["id"],
        "sentence": case["sentence"],
        "rounds": None,
        "tokens": 0,
        "status": "failed",
        "error": errors[-1],
        "first_error": errors[0][:80],
        "historical_rounds": case.get("historical_rounds"),
    }


async def run_arm(
    cfg: Any, cases: list[dict[str, Any]], warmup: list[dict[str, Any]], reps: int = 1
) -> dict[str, Any]:
    from devprompt_ai.domain.memory.banks import project_bank
    from devprompt_ai.service import build_default

    svc = await build_default(cfg)
    try:
        started = time.perf_counter()
        learn_rows: list[dict[str, Any]] = []
        for case in warmup:
            if cfg.memory_enabled:
                learn_rows.append(await run_case(svc, case))

        eval_rows: list[dict[str, Any]] = []
        for case in cases:
            runs = [await run_case(svc, case) for _ in range(max(1, reps))]
            ok = [row for row in runs if row["rounds"] is not None]
            eval_rows.append(
                {
                    "id": case["id"],
                    "sentence": case["sentence"],
                    "rounds": round(statistics.fmean([r["rounds"] for r in ok]), 2) if ok else None,
                    "tokens": round(statistics.fmean([r["tokens"] for r in ok]), 2) if ok else 0,
                    "status": "done" if len(ok) == len(runs) else "partial",
                    "reps": len(runs),
                    "ok_reps": len(ok),
                    "raw": [{"rounds": r["rounds"], "tokens": r["tokens"]} for r in runs],
                    "historical_rounds": case.get("historical_rounds"),
                }
            )

        stats: dict[str, Any] = {"memory_enabled": bool(cfg.memory_enabled)}
        if cfg.memory_enabled and svc.memory is not None:
            hits = await svc.memory.alist(project_bank(str(PROJECT)), limit=200)
            stats["curated"] = sum(1 for hit in hits if "curated" in hit.tags)
            stats["memories"] = len(hits)
        stats["learn_cases"] = len(learn_rows)
        stats["elapsed_s"] = round(time.perf_counter() - started, 1)
        return {"stats": stats, "learn": learn_rows, "cases": eval_rows, "data_dir": cfg.data_dir}
    finally:
        await shutdown(svc)


# --------------------------------------------------------------------------- 报告


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# 自进化效果评测 · {report['date']}",
        "",
        f"- 模型：`{report['model']}`　温度：0　仓库：`eval/repos/headlessui`",
        f"- 数据目录：开启臂 `{report['arms']['on']}` / 关闭臂 `{report['arms']['off']}`",
        "",
    ]
    preflight = report.get("preflight")
    if preflight:
        recall = preflight["recall"]
        promotion = preflight["promotion"]
        preference = preflight["preference"]
        gate = preflight["gate"]
        lines += [
            "## Preflight（离线质量校验）",
            "",
            "| 指标 | 数值 |",
            "|---|---|",
            f"| 召回 Recall@1 | {recall['recall_at_1']:.1%}（{recall['queries']} 问） |",
            f"| 召回 Recall@3 | {recall['recall_at_3']:.1%} |",
            f"| MRR | {recall['mrr']:.3f} |",
            f"| Top1 命中干扰项 | {recall['top1_distractor']} 次 |",
            f"| 信号晋升率 | {promotion['signal_promoted']}/{promotion['signal_total']}"
            f" = {promotion['promotion_rate']:.1%} |",
            f"| 噪音拒升率 | {promotion['noise_rejected']}/{promotion['noise_total']}"
            f" = {promotion['noise_reject_rate']:.1%} |",
            f"| 偏好注入命中率 | {preference['injected']}/{preference['cases']}"
            f" = {preference['injection_rate']:.1%} |",
            f"| 偏好全局桶泄漏 | {preference['global_leak']} 次 |",
            "",
            f"**门禁：{'通过' if gate['passed'] else '不通过'}**"
            + ("" if gate["passed"] else f"　原因：{'；'.join(gate['failures'])}"),
            "",
            "> 口径：召回与晋升两项在本阶段用独立 bank 与 3 个会话 id 构造，验证的是门禁判定本身；",
            "> 端到端效果（含长期层写入后的表现）见下方 A/B 段。",
            "",
        ]

    ab = report.get("ab")
    if ab and ab.get("pairs") and not ab["summary"].get("pairs"):
        # 全部题目失败时 summary 只有计数键，继续渲染会 KeyError
        summary = ab["summary"]
        lines += [
            f"## A/B（{len(ab['pairs'])} 对同题）",
            "",
            f"> {summary.get('failed', 0)} 对全部失败（LLM 上游不可用），未产出可用差值。",
            "",
        ]
        ab = None
    if ab and ab.get("pairs"):
        summary = ab["summary"]
        on_stats = ab.get("on_stats") or {}
        delta_pct = summary["rounds_delta_pct"]
        pct_text = "—" if delta_pct is None else f"{delta_pct:+.1f}%"
        warm = int(on_stats.get("learn_cases") or 0)
        warm_note = f"，开启臂含 {warm} 轮预热" if warm else ""
        lines += [
            f"## A/B（{summary['pairs']} 对同题{warm_note}）",
            "",
            "| 指标 | 开启臂 | 关闭臂 | 差值 |",
            "|---|---|---|---|",
            f"| 澄清轮次合计 | {summary['rounds_on']:g} | {summary['rounds_off']:g} |"
            f" {summary['rounds_delta']:+g}（{pct_text}） |",
            f"| Token 合计 | {summary['tokens_on']:.0f} | {summary['tokens_off']:.0f} |"
            f" {summary['tokens_on'] - summary['tokens_off']:+.0f} |",
            f"| 免澄清题数 | {summary['no_clarify_on']} | {summary['no_clarify_off']} | — |",
            "",
            f"配对差中位数 {summary['round_diff_median']:+.1f} 轮、均值"
            f" {summary['round_diff_mean']:+.2f} 轮；下降 {summary['wins']} 题 /"
            f" 持平 {summary['ties']} 题 / 上升 {summary['losses']} 题。",
            "",
        ]
        if on_stats:
            lines.append(
                f"开启臂记忆：写入 {on_stats.get('memories', 0)} 条，"
                f"其中 curated 长期层 {on_stats.get('curated', 0)} 条。"
            )
            if on_stats.get("curated", 0) == 0:
                lines.append(
                    "> 该次运行未晋升任何长期层条目：素材需要跨会话逐字重复才过门禁，"
                    "不同问题之间通常不满足；此时 A/B 测的是日常层写入与召回的效果。"
                )
            lines.append("")
        lines += [
            "| 题号 | 原句 | 开启 | 关闭 | Token 开/关 |",
            "|---|---|---|---|---|",
        ]
        for pair in ab["pairs"]:
            on_rounds = "失败" if pair["on_rounds"] is None else pair["on_rounds"]
            off_rounds = "失败" if pair["off_rounds"] is None else pair["off_rounds"]
            lines.append(
                f"| {pair['id']} | {pair['sentence']} | {on_rounds} |"
                f" {off_rounds} | {pair['on_tokens']}/{pair['off_tokens']} |"
            )
        if summary.get("failed"):
            lines.append("")
            lines.append(
                f"> 有 {summary['failed']} 对因 LLM 输出不可解析被判失败，已从汇总中剔除。"
            )
        lines.append("")

    historical = report.get("historical")
    if historical:
        lines += [
            "## 与历史方案对照",
            "",
            f"> 历史 `-13.9%`（{historical['rounds_on']}/{historical['rounds_off']}）来自已删除的"
            " agentmemory 旁路，代码与脚本均不在仓库内，**不可直接比较**，仅作参照。",
            "",
        ]
    return "\n".join(lines)


def write_report(stage_dir: Path, report: dict[str, Any]) -> tuple[Path, Path]:
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    json_path = EVAL_DIR / f"report-{report['date']}.json"
    md_path = EVAL_DIR / f"report-{report['date']}.md"
    json_path.write_text(payload, encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    (stage_dir / "report.json").write_text(payload, encoding="utf-8")
    return json_path, md_path


# --------------------------------------------------------------------------- 编排


def child(stage_args: list[str], run_dir: Path) -> None:
    cmd = [sys.executable, str(Path(__file__).resolve()), "--run-dir", str(run_dir), *stage_args]
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def orchestrate(
    stage: str,
    pairs: int,
    run_dir: Path,
    skip_preflight: bool,
    reps: int = 1,
    no_warmup: bool = False,
) -> int:
    run_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "date": date.today().isoformat(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "model": MODEL,
        "arms": {"on": str(run_dir / "arm-on"), "off": str(run_dir / "arm-off")},
        "historical": {"rounds_on": 31, "rounds_off": 36, "delta_pct": -13.9},
    }

    if stage in ("preflight", "all") and not skip_preflight:
        child(["--stage", "preflight"], run_dir)
        report["preflight"] = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))
        if not report["preflight"]["gate"]["passed"]:
            json_path, md_path = write_report(run_dir, report)
            print(f"门禁不通过，已停止 A/B：{json_path}\n{md_path}")
            return 0

    if stage in ("ab", "all"):
        extra = ["--no-warmup"] if no_warmup else []
        child(["--arm", "on", "--pairs", str(pairs), "--reps", str(reps), *extra], run_dir)
        child(["--arm", "off", "--pairs", str(pairs), "--reps", str(reps), *extra], run_dir)

    # report 阶段（以及 ab/all 跑完之后）只做装配：两臂结果必须已经在盘上。
    on_path = run_dir / "arm-on.json"
    off_path = run_dir / "arm-off.json"
    if on_path.exists() and off_path.exists():
        on = json.loads(on_path.read_text(encoding="utf-8"))
        off = json.loads(off_path.read_text(encoding="utf-8"))
        pairs_rows = [
            {
                "id": a["id"],
                "sentence": a["sentence"],
                "on_rounds": a["rounds"],
                "off_rounds": b["rounds"],
                "on_tokens": a["tokens"],
                "off_tokens": b["tokens"],
            }
            for a, b in zip(on["cases"], off["cases"], strict=False)
        ]
        report["arms"] = {"on": on["data_dir"], "off": off["data_dir"]}
        report["ab"] = {
            "pairs": pairs_rows,
            "summary": aggregate_pairs(pairs_rows),
            "on_stats": on["stats"],
            "off_stats": off["stats"],
        }
    if "preflight" not in report and (run_dir / "preflight.json").exists():
        report["preflight"] = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))

    json_path, md_path = write_report(run_dir, report)
    print(f"报告：{json_path}\n      {md_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="自进化效果评测")
    parser.add_argument("--stage", choices=("preflight", "ab", "report", "all"), default="all")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--run-dir", default=str(ROOT / ".tmp" / "mem-ab" / "run"))
    parser.add_argument("--arm", choices=("on", "off"), help=argparse.SUPPRESS)
    parser.add_argument("--skip-preflight", action="store_true")
    parser.add_argument("--no-warmup", action="store_true", help="跳过预热（冒烟用）")
    parser.add_argument("--reps", type=int, default=1, help="每题重复次数，取均值")
    args = parser.parse_args(argv)

    run_dir = Path(args.run_dir)
    if args.arm:
        run_dir.mkdir(parents=True, exist_ok=True)
        cases, warmup = load_cases(args.pairs)
        data_dir = run_dir / f"arm-{args.arm}"
        cfg = build_cfg(data_dir, memory_enabled=args.arm == "on")
        warmup_cases = warmup if (args.arm == "on" and not args.no_warmup) else []
        payload = asyncio.run(run_arm(cfg, cases, warmup_cases, reps=args.reps))
        (run_dir / f"arm-{args.arm}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"arm-{args.arm} 完成：{payload['stats']}")
        return 0

    if args.stage == "preflight":
        run_dir.mkdir(parents=True, exist_ok=True)
        cfg = build_cfg(run_dir / "preflight", memory_enabled=True)
        preflight = asyncio.run(run_preflight(cfg))
        (run_dir / "preflight.json").write_text(
            json.dumps(preflight, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {k: v for k, v in preflight.items() if k != "recall_detail"},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if preflight["gate"]["passed"] else 1

    return orchestrate(
        args.stage, args.pairs, run_dir, args.skip_preflight, args.reps, args.no_warmup
    )


if __name__ == "__main__":
    raise SystemExit(main())
