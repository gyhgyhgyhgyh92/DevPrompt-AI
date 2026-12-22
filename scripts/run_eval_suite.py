#!/usr/bin/env python3
"""评测套件实跑（2026-12-19）：隔离 pg0 + 本地 Ollama，顺序跑全套用例。

设计边界：评测逻辑、断言、Judge 全部留在 `evals/`；本脚本只做环境编排、
子进程调度、超时默认值与汇总报告。所有数据落在 `.tmp/eval-suite/<stamp>/`，
通过独立 pg0 实例 + 外部 DSN 隔离，不触碰 `~/.devprompt-ai`。

用法：
    uv run python scripts/run_eval_suite.py [--model-id m-qwen] [--skip-promptfoo] [--skip-agent]

退出码：0 全部完成；1 有步骤失败；2 预检/基础设施不可用。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
OLLAMA_MODEL = "qwen3.5:4b"
DEFAULT_SETTINGS_FILE = ROOT / ".tmp" / "eval-local-settings.json"

DEFAULT_TIMEOUTS: dict[str, str] = {
    "LLM_TIMEOUT": "300",
    "LLM_PROBE_TIMEOUT": "180",
    "LLM_RANK_TIMEOUT": "180",
    "LLM_GENERATE_TIMEOUT": "300",
}


def _suite_env(
    base: dict[str, str],
    *,
    settings_file: Path,
    data_dir: Path,
    dsn: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(base)
    for key, value in DEFAULT_TIMEOUTS.items():
        env.setdefault(key, value)
    env["DEVPROMPT_SETTINGS_FILE"] = str(settings_file)
    env["DATA_DIR"] = str(data_dir)
    env["DEVPROMPT_DATABASE_URL"] = dsn
    env["MEMORY_ENABLED"] = "0"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def _parse_last_json(stdout: str) -> dict[str, Any]:
    for line in reversed((stdout or "").splitlines()):
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def _parse_run_id(stdout: str) -> str:
    for line in (stdout or "").splitlines():
        text = line.strip()
        if text.startswith("run_id="):
            return text.split("=", 1)[1].split()[0]
    return ""


def _skill_compare(runs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    off = runs.get("skill-off") or {}
    off_summary = off.get("summary") or {}
    for label in ("skill-v1", "skill-v2"):
        other = runs.get(label) or {}
        other_summary = other.get("summary") or {}
        if not off or not other:
            continue
        deltas: dict[str, Any] = {}
        for key in ("pass_rate", "total_tokens", "avg_latency_ms"):
            left = off_summary.get(key)
            right = other_summary.get(key)
            if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                deltas[key] = {"left": left, "right": right, "delta": right - left}
        out[f"off_vs_{label}"] = {
            "left_run_id": off.get("run_id", ""),
            "right_run_id": other.get("run_id", ""),
            "metrics": deltas,
        }
    return out


def _ollama_models(*, timeout: float = 3.0) -> list[str]:
    try:
        with urllib.request.urlopen(f"{OLLAMA_BASE_URL}/api/tags", timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return []
    models = payload.get("models") if isinstance(payload, dict) else None
    names: list[str] = []
    for item in models if isinstance(models, list) else []:
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("model") or "")
            if name:
                names.append(name)
    return names


def _resolve_cmd(parts: list[str]) -> list[str]:
    """解析可执行文件；Windows 的 .cmd/.bat 需经 cmd.exe 才能被 CreateProcess 启动。"""
    exe = shutil.which(parts[0]) or parts[0]
    resolved = [exe, *parts[1:]]
    if os.name == "nt" and Path(exe).suffix.lower() in {".cmd", ".bat"}:
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", *resolved]
    return resolved


def _run(
    parts: list[str],
    *,
    env: dict[str, str],
    cwd: Path = ROOT,
    timeout: float = 1800.0,
) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(parts)}", flush=True)
    return subprocess.run(
        _resolve_cmd(parts),
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _eval_cli(
    args: list[str], *, env: dict[str, str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return _run(
        [sys.executable, str(ROOT / "scripts" / "eval_cli.py"), *args],
        env=env,
        timeout=timeout,
    )


async def _valid_verdict_counts(dsn: str, run_id: str) -> dict[str, int]:
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(
            "SELECT judge_version, COUNT(*) AS valid FROM eval_judge_verdicts "
            "WHERE run_id = $1 AND verdict IN ('pass', 'fail') GROUP BY judge_version",
            run_id,
        )
    finally:
        await conn.close()
    return {str(row["judge_version"]): int(row["valid"]) for row in rows}


def _write_summary(suite_dir: Path, summary: dict[str, Any]) -> Path:
    path = suite_dir / "summary.json"
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="DevPrompt AI 评测套件实跑（隔离 pg0 + 本地 Ollama）"
    )
    parser.add_argument("--model-id", default="m-qwen", help="本地评测 arm 的注册表 model_id")
    parser.add_argument("--judge-model-id", default="m-qwen", help="自建 Judge 的本地 model_id")
    parser.add_argument(
        "--promptfoo-model-id",
        default=OLLAMA_MODEL,
        help="promptfoo 导出/grader 使用的模型名（需与 Ollama 模型一致）",
    )
    parser.add_argument("--settings-file", default=str(DEFAULT_SETTINGS_FILE))
    parser.add_argument("--stamp", default=time.strftime("%Y%m%d-%H%M%S"))
    parser.add_argument("--promptfoo-jobs", type=int, default=1)
    parser.add_argument("--skip-promptfoo", action="store_true")
    parser.add_argument("--skip-agent", action="store_true")
    parser.add_argument("--skip-skills", action="store_true")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    settings_file = Path(args.settings_file).resolve()
    if not settings_file.is_file():
        print(f"本地评测设置文件不存在：{settings_file}", flush=True)
        return 2
    models = _ollama_models()
    if not models or not any(OLLAMA_MODEL in name for name in models):
        print(
            f"Ollama 不可用或缺少 {OLLAMA_MODEL}（{OLLAMA_BASE_URL} 当前模型：{models or '无'}）。"
            "请先启动 D:/Ollama/ollama 并确认已拉取 qwen3.5:4b。",
            flush=True,
        )
        return 2

    suite_dir = ROOT / ".tmp" / "eval-suite" / args.stamp
    data_dir = suite_dir / "data"
    pg_dir = suite_dir / "pg"
    pg_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "stamp": args.stamp,
        "model_id": args.model_id,
        "judge_model_id": args.judge_model_id,
        "settings_file": str(settings_file),
        "data_dir": str(data_dir),
        "runs": {},
        "promptfoo": {},
        "skill_compare": {},
        "calibration": {"ready": False, "run_id": "", "valid_verdicts": {}, "required": 20},
        "errors": [],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    from pg0 import Pg0

    pg = Pg0(
        name=f"devprompt-eval-{args.stamp}",
        data_dir=str(pg_dir),
        username="eval",
        password="eval",
        database="devprompt",
    )
    started_pg = False
    try:
        info = pg.start()
        started_pg = True
        dsn = str(info.uri)
        base_env = dict(os.environ)
        env = _suite_env(
            base_env,
            settings_file=settings_file,
            data_dir=data_dir,
            dsn=dsn,
        )
        print(f"==> isolated pg0 ready: {dsn}", flush=True)

        preflight = _eval_cli(
            ["preflight", "--model-id", args.model_id, "--timeout", "120"],
            env=env,
            timeout=240,
        )
        print(preflight.stdout.strip(), flush=True)
        if preflight.returncode != 0:
            print(preflight.stderr.strip(), flush=True)
            summary["errors"].append("preflight failed")
            _write_summary(suite_dir, summary)
            return 2

        def record_run(
            label: str, result: subprocess.CompletedProcess[str], started: float
        ) -> None:
            payload = _parse_last_json(result.stdout)
            entry = {
                "run_id": str(payload.get("run_id") or _parse_run_id(result.stdout)),
                "status": str(
                    payload.get("status") or ("done" if result.returncode == 0 else "error")
                ),
                "summary": payload.get("summary") or {},
                "elapsed_s": round(time.time() - started, 1),
                "returncode": result.returncode,
            }
            if result.returncode != 0:
                tail = (result.stderr or result.stdout or "")[-600:]
                entry["error_tail"] = tail
                summary["errors"].append(f"{label}: rc={result.returncode}")
            summary["runs"][label] = entry
            print(json.dumps({"label": label, **entry}, ensure_ascii=False), flush=True)

        jobs: list[tuple[str, str, str | None]] = [
            ("skill-off", "skill_v1", "off"),
            ("skill-v1", "skill_v1", "eval/fixtures/skills/v1"),
            ("skill-v2", "skill_v1", "eval/fixtures/skills/v2"),
            ("smoke", "smoke_v1", None),
            ("reply-multiturn", "reply_multiturn_v1", None),
        ]
        for label, dataset, skills in [] if args.skip_skills else jobs:
            started = time.time()
            cli_args = [
                "run",
                "--dataset",
                dataset,
                "--mode",
                "replay",
                "--model-id",
                args.model_id,
                "--judge",
                "--judge-model-id",
                args.judge_model_id,
            ]
            if skills is not None:
                cli_args += ["--skills", skills]
            result = _eval_cli(cli_args, env=env, timeout=3600)
            record_run(label, result, started)

        if not args.skip_promptfoo:
            pf_dir = ROOT / "eval" / "promptfoo"
            export = _eval_cli(
                [
                    "export-promptfoo",
                    "--dataset",
                    "agent_v1",
                    "--model-id",
                    args.promptfoo_model_id,
                    "--judge-model-id",
                    args.promptfoo_model_id,
                    "--out",
                    "eval/promptfoo",
                ],
                env=env,
                timeout=300,
            )
            if export.returncode != 0:
                summary["errors"].append("promptfoo export failed")
                print(export.stderr.strip(), flush=True)
            else:
                pf_env = dict(env)
                pf_env["OPENAI_BASE_URL"] = f"{OLLAMA_BASE_URL}/v1"
                pf_env["OPENAI_API_KEY"] = "ollama"
                # promptfoo 默认用 PATH 里的系统 python（缺 pydantic_settings），显式指向 .venv
                pf_env["PROMPTFOO_PYTHON"] = sys.executable
                out_file = pf_dir / "out.json"
                started = time.time()
                pf = _run(
                    [
                        "pnpm",
                        "exec",
                        "promptfoo",
                        "eval",
                        "-c",
                        "../eval/promptfoo/promptfooconfig.yaml",
                        "-o",
                        "../eval/promptfoo/out.json",
                        "--no-cache",
                        "--no-table",
                        "-j",
                        str(max(1, args.promptfoo_jobs)),
                    ],
                    env=pf_env,
                    cwd=ROOT / "frontend",
                    timeout=7200,
                )
                summary["promptfoo"] = {
                    "returncode": pf.returncode,
                    "elapsed_s": round(time.time() - started, 1),
                    "out_exists": out_file.is_file(),
                }
                import_ok = False
                if out_file.is_file():
                    imp = _eval_cli(
                        ["import-promptfoo", "--file", "eval/promptfoo/out.json"],
                        env=env,
                        timeout=300,
                    )
                    summary["promptfoo"]["run_id"] = _parse_run_id(imp.stdout)
                    summary["promptfoo"]["import_returncode"] = imp.returncode
                    import_ok = imp.returncode == 0
                    print(imp.stdout.strip(), flush=True)
                # promptfoo 已知 telemetry shutdown 会在结果完整写出后返回 100：
                # 只有 out.json 存在且 import 成功时才把 100 记为 warning。
                if pf.returncode == 100 and import_ok:
                    summary["promptfoo"]["warning"] = (
                        "telemetry shutdown rc=100 ignored (output imported)"
                    )
                elif pf.returncode != 0:
                    summary["errors"].append(f"promptfoo eval rc={pf.returncode}")
                    summary["promptfoo"]["error_tail"] = (pf.stderr or pf.stdout or "")[-600:]
                if not out_file.is_file():
                    summary["errors"].append("promptfoo output file missing")
                elif not import_ok:
                    summary["errors"].append("promptfoo import failed")
                if out_file.is_file():
                    try:
                        raw = json.loads(out_file.read_text(encoding="utf-8"))
                        rows = (raw.get("results") or {}).get("results") or []
                        summary["promptfoo"]["rows"] = len(rows)
                        summary["promptfoo"]["nonempty_outputs"] = sum(
                            1
                            for row in rows
                            if isinstance(row, dict)
                            and isinstance(row.get("response"), dict)
                            and str(row["response"].get("output") or "").strip()
                        )
                    except Exception:  # noqa: BLE001
                        pass

        if not args.skip_agent:
            started = time.time()
            agent = _eval_cli(
                [
                    "run",
                    "--dataset",
                    "agent_v1",
                    "--mode",
                    "replay",
                    "--model-id",
                    args.model_id,
                    "--judge",
                    "--judge-model-id",
                    args.judge_model_id,
                ],
                env=env,
                timeout=7200,
            )
            record_run("agent-v1", agent, started)

        summary["skill_compare"] = _skill_compare(summary["runs"])

        agent_run = summary["runs"].get("agent-v1") or {}
        agent_run_id = str(agent_run.get("run_id") or "")
        if agent_run_id and agent_run.get("status") == "done":
            try:
                counts = asyncio.run(_valid_verdict_counts(dsn, agent_run_id))
            except Exception as exc:  # noqa: BLE001 - 统计失败不抹掉已完成结果
                summary["errors"].append(f"verdict count failed: {type(exc).__name__}")
                counts = {}
            summary["calibration"]["valid_verdicts"] = counts
            summary["calibration"]["ready"] = bool(counts) and max(counts.values()) >= 20
            summary["calibration"]["run_id"] = (
                agent_run_id if summary["calibration"]["ready"] else ""
            )

        path = _write_summary(suite_dir, summary)
        print(f"\n==> summary: {path}", flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
        return 1 if summary["errors"] else 0
    finally:
        if started_pg:
            try:
                pg.stop()
            except Exception as exc:  # noqa: BLE001 - 收尾失败不掩盖主结果
                print(f"pg0 stop failed: {exc}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
