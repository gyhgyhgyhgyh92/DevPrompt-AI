"""评测 CLI（开发期）：preflight / run / ingest / export / import / calibrate。

真实 LLM 一律走模型注册表中的本地回环模型（Ollama 等，base_url=http://127.0.0.1:11434/v1）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from pydantic import BaseModel  # noqa: E402


class PreflightOut(BaseModel):
    ok: bool
    reply: str = ""


def _load_local_dataset(dataset_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from devprompt_ai.evals.dataset_service import DatasetService

    service = DatasetService(store=None)
    return service.read_local(dataset_id)


async def _modules() -> Any:
    from devprompt_ai.config import AppConfig
    from devprompt_ai.evals.registry import build_eval_modules
    from devprompt_ai.service import build_default

    cfg = AppConfig()
    cfg.validate()
    cfg = cfg.model_copy(update={"memory_enabled": False})
    service = await build_default(cfg)
    modules = build_eval_modules(cfg, service.pool)
    await modules.startup()
    return modules


def _read_json_file(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _parse_skills(raw: str) -> str | list[str] | None:
    value = (raw or "").strip()
    if not value:
        return None
    if value == "off":
        return "off"
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_params(items: list[str] | None) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            continue
        key, raw = item.split("=", 1)
        key = key.strip()
        if key == "temperature":
            params[key] = float(raw)
        elif key == "max_tokens":
            params[key] = int(raw)
        else:
            params[key] = raw
    return params


async def cmd_preflight(args: argparse.Namespace) -> int:
    from devprompt_ai.config import AppConfig
    from devprompt_ai.domain.errors import DevPromptError
    from devprompt_ai.evals.arm_config import arm_cfg
    from devprompt_ai.harness.llm import chat_structured

    cfg = AppConfig()
    try:
        arm, info = arm_cfg(cfg, args.model_id)
    except DevPromptError as exc:
        print(f"[preflight] 失败（{exc.code}）：{exc}")
        return 2
    print(f"model_id={info['model_id']} base_url={info['base_url']} provider={info['provider']}")
    try:
        verdict = await chat_structured(
            arm,
            PreflightOut,
            "你是评测预检助手，只输出 JSON。",
            '请返回 JSON：{"ok": true, "reply": "pong"}',
            timeout=float(args.timeout),
        )
    except Exception as exc:  # noqa: BLE001 - 预检失败给出可操作指引
        print(f"[preflight] 本地模型调用失败（7010）：{type(exc).__name__}: {exc}")
        return 2
    print(f"[preflight] structured_output ok={verdict.ok} reply={verdict.reply}")
    return 0 if verdict.ok else 1


async def cmd_record_evidence(args: argparse.Namespace) -> int:
    from devprompt_ai.config import AppConfig
    from devprompt_ai.evals.replay_env import EvalReplayEnv

    _meta, cases = _load_local_dataset(args.dataset)
    case = next((item for item in cases if str(item.get("case_id")) == args.case), None)
    if case is None:
        print(f"case 不存在：{args.case}")
        return 2
    evidence_rel = str(case.get("evidence") or f"eval/fixtures/{args.case}/evidence.jsonl")
    outcome, _payload, _turns, _digest = await EvalReplayEnv().run_case(
        AppConfig(),
        case,
        repo_root=ROOT,
        model_id=args.model_id,
        strict=True,
        record_path=ROOT / evidence_rel,
    )
    print(
        f"evidence -> {evidence_rel}\nstate={outcome.state} status={outcome.status} "
        f"target={outcome.target_path} tokens={outcome.tokens} latency_ms={outcome.latency_ms}"
    )
    return 0


async def cmd_run(args: argparse.Namespace) -> int:
    modules = await _modules()
    record = await modules.runs.create_run(
        dataset_id=args.dataset,
        mode=args.mode,
        model_id=args.model_id,
        params=_parse_params(args.param),
        skills=_parse_skills(args.skills),
        judge=args.judge,
        judge_model_id=args.judge_model_id,
    )
    run_id = str(record["run_id"])
    print(f"run_id={run_id} (后台执行，等待完成…)")
    await modules.runs.wait_pending()
    run = await modules.runs.get_run(run_id)
    print(
        json.dumps(
            {"run_id": run_id, "status": run["status"], "summary": run["summary"]},
            ensure_ascii=False,
        )
    )
    if args.compare_with:
        report = await modules.runs.compare(args.compare_with, run_id)
        print(
            json.dumps(
                {
                    "config_diff": report["config_diff"],
                    "metrics": report["metrics"],
                    "summary": report["summary"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0 if run["status"] == "done" else 1


async def cmd_ingest(args: argparse.Namespace) -> int:
    from devprompt_ai.evals.ingest_metrics import ingest_report

    modules = await _modules()
    run_id = await ingest_report(modules.store, Path(args.path), repo_root=ROOT)
    run = await modules.store.get_run(run_id)
    print(
        json.dumps(
            {"run_id": run_id, "summary": (run or {}).get("summary")}, ensure_ascii=False, indent=2
        )
    )
    return 0


async def cmd_import_promptfoo(args: argparse.Namespace) -> int:
    from devprompt_ai.evals.promptfoo_io import import_promptfoo

    modules = await _modules()
    data = await asyncio.to_thread(_read_json_file, args.file)
    run_id = await import_promptfoo(modules.store, data, source=Path(args.file).name)
    print(f"run_id={run_id}")
    return 0


async def cmd_calibrate(args: argparse.Namespace) -> int:
    modules = await _modules()
    saved = await modules.calibrations.compute(args.run_id)
    print(json.dumps(saved, ensure_ascii=False, indent=2))
    return 0


def cmd_export_promptfoo(args: argparse.Namespace) -> int:
    from devprompt_ai.evals.promptfoo_io import export_promptfoo

    meta, cases = _load_local_dataset(args.dataset)
    paths = export_promptfoo(
        {**meta, "dataset_id": args.dataset},
        cases,
        Path(args.out),
        repo_root=ROOT,
        model_id=args.model_id,
        judge_model_id=args.judge_model_id,
    )
    print(json.dumps(paths, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DevPrompt AI 评测 CLI（本地模型回放评测）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("preflight", help="检查本地模型条目是否可用")
    p.add_argument("--model-id", required=True)
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("record-evidence", help="跑一次真模型并录制证据 fixture")
    p.add_argument("--dataset", required=True)
    p.add_argument("--case", required=True)
    p.add_argument("--model-id", required=True)
    p.set_defaults(func=cmd_record_evidence)

    p = sub.add_parser("run", help="发起一次评测运行")
    p.add_argument("--dataset", required=True)
    p.add_argument("--model-id", required=True)
    p.add_argument("--mode", choices=["replay", "record"], default="replay")
    p.add_argument("--param", action="append", default=[])
    p.add_argument("--skills", default="")
    p.add_argument("--judge", action="store_true")
    p.add_argument("--judge-model-id", default="")
    p.add_argument("--compare-with", default="")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("ingest-report", help="摄入既有 eval report JSON")
    p.add_argument("--path", required=True)
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("export-promptfoo", help="导出 promptfoo 配置")
    p.add_argument("--dataset", required=True)
    p.add_argument("--model-id", required=True)
    p.add_argument("--judge-model-id", default="")
    p.add_argument("--out", default="eval/promptfoo")
    p.set_defaults(func=cmd_export_promptfoo)

    p = sub.add_parser("import-promptfoo", help="回读 promptfoo 结果 JSON")
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_import_promptfoo)

    p = sub.add_parser("calibrate", help="按人工标注计算自动判定校准")
    p.add_argument("--run-id", required=True)
    p.set_defaults(func=cmd_calibrate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    result = args.func(args)
    if asyncio.iscoroutine(result):
        return int(asyncio.run(result) or 0)
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
