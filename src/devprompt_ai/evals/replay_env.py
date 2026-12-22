"""评测回放环境：固定上游证据与工具输出，放开决策与生成（本地模型）。

证据 fixture 只保存 ``tool.result`` / ``file.read`` / ``symbols.scan`` 三类录制，
路径以 ``$ROOT`` 占位存储；加载时展开为当前 fixture 根并重算 ``call_key``，
避免跨机器绝对路径不同导致回放命中失败。
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.domain.eval.models import CaseOutcome
from devprompt_ai.domain.obs.contract.trace import TraceEvent, hash_key
from devprompt_ai.domain.obs.replay.playback import Playback
from devprompt_ai.evals.arm_config import arm_cfg
from devprompt_ai.evals.fingerprint import render_skill_digest
from devprompt_ai.evals.redact import expand_root, relativize
from devprompt_ai.harness.obs.recorded_ports import (
    MissingRecordError,
    RecordedReader,
    RecordedRunner,
    RecordedSymbolProvider,
)
from devprompt_ai.harness.obs.trace_collector import NullTraceCollector
from devprompt_ai.obs.memory_stores import MemorySessionStore, MemoryTurnStore

_BACKTICK_RE = re.compile(r"`([^`\n]{2,120})`")
_EVIDENCE_KINDS = ("tool.result", "file.read", "symbols.scan")

#: 自动回答反问的默认轮次上限：防止模型反复追问拖死评测。
_DEFAULT_MAX_AUTO_ANSWER_ROUNDS = 3
_MULTI_SELECT_SEP = ", "


def _pick_auto_answer(question: Any, rng: random.Random) -> str | None:
    """评测自动应答：有选项随机选（多选随机取 1..N 个），无选项用 best_guess；都没有返回 None。"""
    options = list(getattr(question, "options", ()) or ())
    labels = [str(getattr(option, "label", "") or "").strip() for option in options]
    labels = [label for label in labels if label]
    if labels:
        if bool(getattr(question, "multi_select", False)):
            count = rng.randint(1, len(labels))
            return _MULTI_SELECT_SEP.join(rng.sample(labels, count))
        return rng.choice(labels)
    guess = str(getattr(question, "best_guess", "") or "").strip()
    return guess or None


def _auto_answers_for_questions(
    questions: Sequence[Any], rng: random.Random
) -> tuple[dict[str, str], list[str]]:
    answers: dict[str, str] = {}
    unanswered: list[str] = []
    for question in questions:
        key = str(getattr(question, "key", "") or getattr(question, "ask", "") or "").strip()
        if not key:
            continue
        picked = _pick_auto_answer(question, rng)
        if picked is None:
            unanswered.append(key)
        else:
            answers[key] = picked
    return answers, unanswered


async def _auto_answer_asking(
    service: Any,
    session_id: str,
    snap: Any,
    *,
    rng: random.Random,
    max_rounds: int,
    escape_on_limit: bool = True,
) -> tuple[Any, list[dict[str, str]], bool, list[str]]:
    """评测回放遇到 ASKING 时自动随机回答；无可答答案或达到上限仍 ASKING 则走现有逃生兜底。"""
    answers_log: list[dict[str, str]] = []
    unanswered_log: list[str] = []
    rounds = 0
    while str(getattr(snap, "state", "")) == "ASKING" and rounds < max_rounds:
        questions = list(getattr(snap, "questions", ()) or ())
        answers, unanswered = _auto_answers_for_questions(questions, rng)
        for key in unanswered:
            if key not in unanswered_log:
                unanswered_log.append(key)
        if not answers:
            break
        answers_log.append(dict(answers))
        snap = await service.ask_followup(
            "eval",
            session_id,
            answers,
            request_id=f"eval-answer-{uuid.uuid4().hex[:8]}",
        )
        rounds += 1
    escaped = False
    if escape_on_limit and session_id and str(getattr(snap, "state", "")) == "ASKING":
        snap = await service.escape(
            "eval", session_id, request_id=f"eval-escape-{uuid.uuid4().hex[:8]}"
        )
        escaped = True
    return snap, answers_log, escaped, unanswered_log


def _strip_route_keys(args: Sequence[str]) -> list[str]:
    return [arg for arg in args if not str(arg).startswith("--route-key=")]


def _call_key_for(kind: str, name: str, inp: Mapping[str, Any]) -> str:
    if kind == "tool.result":
        clean = _strip_route_keys([str(item) for item in (inp.get("args") or [])])
        return hash_key("tool", clean, str(inp.get("cwd") or ""))
    if kind == "file.read":
        domain = "file.exists" if name == "exists" else "file"
        return hash_key(domain, str(inp.get("path") or ""))
    if kind == "symbols.scan":
        return hash_key("symbols", str(inp.get("root") or ""))
    return ""


def load_playback(evidence_path: Path, project_root: str) -> Playback:
    """读取证据 fixture → Playback（按当前 project_root 展开并重算 call_key）。"""
    events: list[TraceEvent] = []
    if not evidence_path.is_file():
        return Playback.from_events(events)
    for index, line in enumerate(evidence_path.read_text(encoding="utf-8").splitlines()):
        text = line.strip()
        if not text:
            continue
        raw = json.loads(text)
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "")
        name = str(raw.get("name") or "")
        if kind not in _EVIDENCE_KINDS:
            continue
        inp_raw = raw.get("input")
        outp_raw = raw.get("output")
        inp = expand_root(inp_raw if isinstance(inp_raw, dict) else {}, project_root)
        output = expand_root(outp_raw if isinstance(outp_raw, dict) else {}, project_root)
        call_key = _call_key_for(kind, name, inp)
        if not call_key:
            continue
        events.append(
            TraceEvent(
                event_id=f"fixture-{index}",
                trace_id="eval-fixture",
                session_id="",
                turn_id="",
                turn_index=0,
                run_id="",
                seq=index,
                parent_id="",
                kind=kind,
                name=name,
                status="ok",
                started_at="",
                ended_at="",
                duration_ms=0,
                input=inp,
                output=output,
                error={},
                attributes={"call_key": call_key},
            )
        )
    return Playback.from_events(events)


def export_evidence(records: Sequence[Mapping[str, Any]], project_root: str, out_path: Path) -> int:
    """把录制记录归一化为证据 fixture（路径相对 $ROOT）；返回写入条数。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    lines: list[str] = []
    for record in records:
        kind = str(record.get("kind") or "")
        if kind not in _EVIDENCE_KINDS:
            continue
        normalised = {
            "kind": kind,
            "name": str(record.get("name") or ""),
            "input": relativize(record.get("input") or {}, project_root),
            "output": relativize(record.get("output") or {}, project_root),
        }
        lines.append(json.dumps(normalised, ensure_ascii=False))
        count += 1
    out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return count


class _Recorder:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []


class RecordingRunner(_Recorder):
    def __init__(self, local: Any) -> None:
        super().__init__()
        self._local = local

    async def run(
        self,
        args: list[str],
        *,
        timeout: float = 10.0,
        allowed_exit_codes: frozenset[int] = frozenset({0}),
        cwd: str | None = None,
    ) -> str:
        out = str(
            await self._local.run(
                args, timeout=timeout, allowed_exit_codes=allowed_exit_codes, cwd=cwd
            )
        )
        self.records.append(
            {
                "kind": "tool.result",
                "name": "command",
                "input": {"args": _strip_route_keys(args), "cwd": cwd or ""},
                "output": {"stdout": out},
            }
        )
        return out


class RecordingReader(_Recorder):
    def __init__(self, local: Any) -> None:
        super().__init__()
        self._local = local

    async def read(self, path: str) -> str:
        content = str(await self._local.read(path))
        self.records.append(
            {
                "kind": "file.read",
                "name": "read",
                "input": {"path": path},
                "output": {"content": content},
            }
        )
        return content

    async def exists(self, path: str) -> bool:
        exists = bool(await self._local.exists(path))
        self.records.append(
            {
                "kind": "file.read",
                "name": "exists",
                "input": {"path": path},
                "output": {"exists": bool(exists)},
            }
        )
        return exists


class RecordingSymbolProvider(_Recorder):
    def __init__(self, local: Any) -> None:
        super().__init__()
        self._local = local

    async def get(self, root: str) -> Any:
        result = await self._local.get(root)
        self.records.append(
            {
                "kind": "symbols.scan",
                "name": "symbol_table",
                "input": {"root": root},
                "output": {
                    "symbols": [asdict(item) for item in result.symbols],
                    "cache_hit": result.cache_hit,
                    "cache_key": result.cache_key,
                },
            }
        )
        return result


class FallbackRunner:
    def __init__(self, recorded: RecordedRunner, local: Any) -> None:
        self._recorded = recorded
        self._local = local

    async def run(
        self,
        args: list[str],
        *,
        timeout: float = 10.0,
        allowed_exit_codes: frozenset[int] = frozenset({0}),
        cwd: str | None = None,
    ) -> str:
        try:
            return await self._recorded.run(
                args, timeout=timeout, allowed_exit_codes=allowed_exit_codes, cwd=cwd
            )
        except MissingRecordError:
            return str(
                await self._local.run(
                    args, timeout=timeout, allowed_exit_codes=allowed_exit_codes, cwd=cwd
                )
            )


class FallbackReader:
    def __init__(self, recorded: RecordedReader, local: Any) -> None:
        self._recorded = recorded
        self._local = local

    async def read(self, path: str) -> str:
        try:
            return await self._recorded.read(path)
        except MissingRecordError:
            return str(await self._local.read(path))

    async def exists(self, path: str) -> bool:
        try:
            return await self._recorded.exists(path)
        except MissingRecordError:
            return bool(await self._local.exists(path))


class FallbackSymbolProvider:
    def __init__(self, recorded: RecordedSymbolProvider, local: Any) -> None:
        self._recorded = recorded
        self._local = local

    async def get(self, root: str) -> Any:
        try:
            return await self._recorded.get(root)
        except MissingRecordError:
            return await self._local.get(root)


def _resolve_case_skills(repo_root: Path, case: Mapping[str, Any], skills: Any) -> list[str]:
    if isinstance(skills, str):
        value = skills.strip()
        if value == "off":
            return []
        raw: list[Any] = (
            [part.strip() for part in value.split(",") if part.strip()]
            if value
            else (case.get("skill_roots") or [])
        )
    elif isinstance(skills, (list, tuple)):
        raw = list(skills)
    else:
        raw = case.get("skill_roots") or []
    roots: list[str] = []
    for item in raw:
        path = Path(str(item))
        roots.append(str(path if path.is_absolute() else (repo_root / path).resolve()))
    return roots


def _anchors_of(body: str) -> set[str]:
    return set(_BACKTICK_RE.findall(body or ""))


def _outcome_from_snapshot(
    snap: Any, data: Mapping[str, Any], *, case_id: str, latency_ms: int
) -> CaseOutcome:
    target = snap.target
    variant = snap.variant
    gate = snap.delivery_gate
    raw_claim = data.get("claim_report")
    claim_report: Mapping[str, Any] = raw_claim if isinstance(raw_claim, Mapping) else {}
    raw_anchor = data.get("anchor_report")
    anchor_report: Mapping[str, Any] = raw_anchor if isinstance(raw_anchor, Mapping) else {}
    raw_coverage = claim_report.get("coverage")
    coverage = float(raw_coverage) if isinstance(raw_coverage, (int, float)) else None
    invalid = anchor_report.get("invalid")
    unknowns = data.get("unknowns")
    cost = snap.cost
    return CaseOutcome(
        case_id=case_id,
        state=str(snap.state),
        status=str(snap.status),
        target_path=str(target.path) if target is not None else "",
        body=str(variant.body) if variant is not None else "",
        changes=tuple(str(item) for item in (variant.changes if variant is not None else ())),
        reply_text=str(snap.reply_text),
        delivery_gate_status=str(gate.status) if gate is not None else "",
        delivery_gate_tone=str(gate.tone) if gate is not None else "",
        claim_coverage=coverage,
        claims_undeclared=bool(claim_report.get("undeclared", False)),
        anchor_invalid=len(invalid) if isinstance(invalid, list) else 0,
        stop_reason=str(snap.stop_reason),
        clarify_count=len(unknowns) if isinstance(unknowns, list) else 0,
        latency_ms=latency_ms,
        tokens=int(cost.llm_tokens) if cost is not None else 0,
    )


def _target_file_window(data: Mapping[str, Any], *, limit: int = 8000) -> str:
    """目标文件证据的有界行窗口：围绕 target.line 与正文锚点，避免被 16k 截断挤掉。"""
    full = str(data.get("target_file_evidence") or "")
    if not full.strip():
        return ""
    if len(full) <= limit:
        return full
    lines = full.splitlines()
    raw_target = data.get("target")
    target: dict[str, Any] = raw_target if isinstance(raw_target, dict) else {}
    target_path = str(target.get("path") or "")
    centers: set[int] = set()
    try:
        target_line = int(target.get("line") or 0)
    except (TypeError, ValueError):
        target_line = 0
    if target_line > 0:
        centers.add(target_line)
    variant = data.get("variant")
    body = str(variant.get("body") or "") if isinstance(variant, dict) else ""
    if body:
        from devprompt_ai.domain.generate.anchors import extract_anchors

        for anchor in extract_anchors(body):
            if not target_path or anchor.path == target_path:
                centers.add(anchor.line)
    if not centers:
        return full[:limit]
    selected: set[int] = set()
    for center in sorted(centers)[:8]:
        lo = max(1, center - 60)
        hi = min(len(lines), center + 60)
        selected.update(range(lo, hi + 1))
    parts: list[str] = []
    used = 0
    previous = 0
    for number in sorted(selected):
        if number <= 0 or number > len(lines):
            continue
        if previous and number != previous + 1:
            parts.append("...")
            used += 4
        row = f"{number}| {lines[number - 1]}"
        if used + len(row) + 1 > limit:
            break
        parts.append(row)
        used += len(row) + 1
        previous = number
    return "\n".join(parts)


def _case_task_first(case: Mapping[str, Any], default: bool) -> bool:
    if "task_first_code_enabled" in case:
        return bool(case["task_first_code_enabled"])
    if str(case.get("kind") or "").strip().lower() == "reply":
        return False
    return default


def _judge_evidence(data: Mapping[str, Any]) -> str:
    parts: list[str] = []
    target = data.get("target")
    if isinstance(target, dict):
        parts.append(
            f"target={target.get('name', '')}@{target.get('path', '')}:{target.get('line', '')}"
        )
    facts = data.get("facts") or []
    if facts:
        parts.append("facts=" + ", ".join(
            f"{f.get('key')}={'pass' if f.get('passed') else 'fail'}"
            for f in facts
            if isinstance(f, dict)
        ))
    excerpt = str(data.get("target_excerpt") or "")
    if excerpt.strip():
        parts.append(f"[excerpt]\n{excerpt[:5000]}")
    window = _target_file_window(data)
    if window.strip():
        parts.append(f"[target_file]\n{window}")
    tokens = data.get("design_tokens") or []
    if tokens:
        parts.append("[tokens]\n" + "\n".join(str(t) for t in tokens[:8]))
    skills = str(data.get("skill_block") or "")
    if skills.strip():
        parts.append("[skills]\n" + skills[:4000])
    impact = data.get("impact_files") or []
    if impact:
        parts.append(
            "[impact]\n"
            + "\n".join(
                str(item.get("path") if isinstance(item, dict) else item) for item in impact[:10]
            )
        )
    return "\n\n".join(parts)[:16000]


def _output_payload(snap: Any, data: Mapping[str, Any], case_id: str) -> dict[str, Any]:
    target = snap.target
    variant = snap.variant
    gate = snap.delivery_gate
    return {
        "case_id": case_id,
        "state": str(snap.state),
        "status": str(snap.status),
        "title": str(variant.title) if variant is not None else "",
        "body": str(variant.body) if variant is not None else "",
        "changes": list(variant.changes) if variant is not None else [],
        "reply_text": str(snap.reply_text),
        "target": (
            {"name": target.name, "path": target.path, "line": target.line}
            if target is not None
            else None
        ),
        "delivery_gate": (
            {"status": gate.status, "tone": gate.tone, "reasons": list(gate.reasons)}
            if gate is not None
            else None
        ),
        "stop_reason": str(snap.stop_reason),
        "skill_names": list(data.get("skill_names") or []),
        "repair_defects": list(data.get("generate_repair_defects") or [])[:12],
        "repair_attempts": int(data.get("generate_repair_attempts") or 0),
        "quality_report": data.get("quality_report") or {},
        "judge_evidence": _judge_evidence(data),
        "claims": [c.model_dump() for c in variant.claims] if variant is not None else [],
        "claim_report": data.get("claim_report"),
        "anchor_report": data.get("anchor_report"),
    }


class EvalReplayEnv:
    """构造隔离的 ForgeService 跑单个 case；证据走录制/回退端口，模型为本地真模型。"""

    async def run_case(
        self,
        base_cfg: Any,
        case: Mapping[str, Any],
        *,
        repo_root: Path,
        model_id: str,
        params: dict[str, Any] | None = None,
        skills: Any = None,
        strict: bool = True,
        record_path: Path | None = None,
    ) -> tuple[CaseOutcome, dict[str, Any], list[CaseOutcome], str]:
        """返回 (最终 outcome, 输出 payload, 逐轮 outcomes, skill_block_digest)。"""
        case_id = str(case.get("case_id") or "")
        fixture_rel = str(case.get("fixture_root") or "")
        project_root = (repo_root / fixture_rel).resolve() if fixture_rel else repo_root
        if fixture_rel and not project_root.is_dir():
            raise DevPromptError(
                f"fixture_root 不存在：{fixture_rel}", code=7003, context={"case_id": case_id}
            )
        skill_roots = _resolve_case_skills(repo_root, case, skills)
        cfg, _arm_info = arm_cfg(base_cfg, model_id, params=params, skill_roots=skill_roots)
        task_first = _case_task_first(case, bool(cfg.task_first_code_enabled))
        if task_first != bool(cfg.task_first_code_enabled):
            cfg = cfg.model_copy(update={"task_first_code_enabled": task_first})

        # 延迟 import：避免 evals 模块加载即拉起 service/harness 重依赖
        from devprompt_ai.decision.fallback import create_decider
        from devprompt_ai.harness.llm import LLMGenerator
        from devprompt_ai.harness.process import (
            LocalCommandRunner,
            LocalFileReader,
            SymbolTableProvider,
        )
        from devprompt_ai.service import ForgeService

        collector = NullTraceCollector()
        local_runner = LocalCommandRunner()
        local_reader = LocalFileReader()
        local_symbols = SymbolTableProvider(LocalCommandRunner())
        runner: Any = local_runner
        reader: Any = local_reader
        symbols_provider: Any = local_symbols
        recorder: _Recorder | None = None
        evidence_rel = str(case.get("evidence") or "")
        evidence_path = (repo_root / evidence_rel) if evidence_rel else None
        if (
            record_path is None
            and evidence_rel
            and (evidence_path is None or not evidence_path.is_file())
            and strict
        ):
            raise MissingRecordError("evidence", evidence_rel)
        use_evidence = record_path is None and evidence_path is not None and evidence_path.is_file()
        if record_path is not None:
            rec_runner = RecordingRunner(local_runner)
            rec_reader = RecordingReader(local_reader)
            rec_symbols = RecordingSymbolProvider(local_symbols)
            runner, reader, symbols_provider = rec_runner, rec_reader, rec_symbols
            recorder = rec_runner
            # reader 与 symbols 各自持有 records；通过共享列表合并
            rec_reader.records = rec_runner.records
            rec_symbols.records = rec_runner.records
        elif use_evidence and evidence_path is not None:
            playback = load_playback(evidence_path, str(project_root))
            recorded_runner = RecordedRunner(playback, collector)
            recorded_reader = RecordedReader(playback, collector)
            recorded_symbols = RecordedSymbolProvider(playback, collector)
            if strict:
                runner, reader, symbols_provider = (
                    recorded_runner,
                    recorded_reader,
                    recorded_symbols,
                )
            else:
                runner = FallbackRunner(recorded_runner, local_runner)
                reader = FallbackReader(recorded_reader, local_reader)
                symbols_provider = FallbackSymbolProvider(recorded_symbols, local_symbols)

        sessions = MemorySessionStore()
        turns = MemoryTurnStore()
        service = ForgeService(
            cfg=cfg,
            decider=create_decider(cfg),
            sessions=sessions,
            runner=runner,
            reader=reader,
            generator=LLMGenerator(cfg, runner=runner),
            symbols_provider=symbols_provider,
            turns=turns,
            notes=None,
            memory=None,
            token_ledger=None,
            trace=collector,
            pool=None,
        )

        turn_specs = case.get("turns") or [{"sentence": str(case.get("sentence") or "")}]
        session_id: str | None = None
        last_snap: Any = None
        turn_outcomes: list[CaseOutcome] = []
        prior_anchors: set[str] = set()
        first_target = ""
        last_target = ""
        anchor_reuse = 0.0
        started = time.monotonic()
        error_text = ""
        auto_seed = case.get("auto_answer_seed")
        if auto_seed is None:
            auto_seed = int.from_bytes(hashlib.sha256(case_id.encode("utf-8")).digest()[:8], "big")
        auto_rng = random.Random(auto_seed)
        auto_max_rounds = max(
            0, int(case.get("max_auto_answer_rounds", _DEFAULT_MAX_AUTO_ANSWER_ROUNDS))
        )
        auto_answers_log: list[dict[str, str]] = []
        auto_unanswered_log: list[str] = []
        auto_escaped = False
        try:
            for turn in turn_specs:
                sentence = str(turn.get("sentence") or case.get("sentence") or "")
                snap = await service.optimize(
                    "eval",
                    str(project_root),
                    sentence,
                    request_id=f"eval-{uuid.uuid4().hex[:8]}",
                    session_id=session_id,
                    locale="zh-CN",
                )
                session_id = snap.session_id
                snap, answered, escaped, unanswered = await _auto_answer_asking(
                    service,
                    session_id or "",
                    snap,
                    rng=auto_rng,
                    max_rounds=auto_max_rounds,
                    escape_on_limit=bool(case.get("auto_escape_on_limit", True)),
                )
                auto_answers_log.extend(answered)
                for key in unanswered:
                    if key not in auto_unanswered_log:
                        auto_unanswered_log.append(key)
                if escaped:
                    auto_escaped = True
                last_snap = snap
                loaded = await sessions.load(session_id) if session_id else None
                data = loaded.data if loaded is not None else {}
                elapsed = int((time.monotonic() - started) * 1000)
                turn_outcome = _outcome_from_snapshot(
                    snap, data, case_id=case_id, latency_ms=elapsed
                )
                turn_outcomes.append(turn_outcome)
                if turn_outcome.target_path:
                    if not first_target:
                        first_target = turn_outcome.target_path
                    last_target = turn_outcome.target_path
                cur_anchors = _anchors_of(turn_outcome.body)
                if prior_anchors or cur_anchors:
                    anchor_reuse = (
                        len(cur_anchors & prior_anchors) / len(cur_anchors) if cur_anchors else 0.0
                    )
                prior_anchors = cur_anchors
                if str(snap.state) not in {"DONE"}:
                    break
        except Exception as exc:  # noqa: BLE001 - 失败要落成可读结果，不丢上下文
            error_text = f"{type(exc).__name__}: {exc}"[:300]
            if not turn_outcomes and last_snap is None:
                empty = CaseOutcome(
                    case_id=case_id, state="ABORTED", status="aborted", error=error_text
                )
                turn_outcomes.append(empty)
        total_ms = int((time.monotonic() - started) * 1000)
        if last_snap is None:
            outcome = (
                turn_outcomes[0]
                if turn_outcomes
                else CaseOutcome(case_id=case_id, error=error_text)
            )
            outcome.latency_ms = total_ms
            outcome.error = error_text
            payload: dict[str, Any] = {"case_id": case_id, "error": error_text}
            return outcome, payload, turn_outcomes, ""
        loaded = await sessions.load(session_id) if session_id else None
        data = loaded.data if loaded is not None else {}
        outcome = turn_outcomes[-1]
        outcome.latency_ms = total_ms
        outcome.tokens = turn_outcomes[-1].tokens if turn_outcomes else 0
        outcome.error = error_text
        outcome.first_target_path = first_target
        outcome.last_target_path = last_target
        outcome.anchor_reuse = round(anchor_reuse, 4)
        payload = _output_payload(last_snap, data, case_id)
        payload["auto_answer_rounds"] = len(auto_answers_log)
        payload["auto_answers"] = auto_answers_log
        payload["auto_unanswered"] = auto_unanswered_log
        payload["auto_escaped"] = auto_escaped
        payload["auto_answer_seed"] = auto_seed
        payload["turns"] = [
            {
                "state": item.state,
                "target_path": item.target_path,
                "body_len": len(item.body),
                "stop_reason": item.stop_reason,
            }
            for item in turn_outcomes
        ]
        skill_digest = render_skill_digest(
            str(case.get("sentence") or ""),
            skill_roots,
            top_n=int(getattr(cfg, "skills_top_n", 3)),
            max_chars=int(getattr(cfg, "skills_max_chars", 4000)),
        )
        payload["skill_digest"] = skill_digest
        if recorder is not None and record_path is not None:
            export_evidence(recorder.records, str(project_root), record_path)
        return outcome, payload, turn_outcomes, skill_digest


__all__ = [
    "EvalReplayEnv",
    "export_evidence",
    "load_playback",
]
