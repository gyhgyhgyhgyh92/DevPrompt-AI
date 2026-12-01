"""环境自检（原 CLI doctor 检查项平移）：rg/ctags/git 版本、DB 文件可写、llm 配置非空。

探测通道统一走 common.process.run_command（MUST-13）；SQLite 会话库探测以
「DB 文件可写」替代——api 层禁 import memory 实现模块（Web 薄壳约束）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from devprompt_ai.common.envhint import render_env_hint
from devprompt_ai.common.process import run_command
from devprompt_ai.config import AppConfig
from devprompt_ai.domain.startup_report import ACTION_FAILED, latest_report
from devprompt_ai.interfaces.api.schemas import HealthCheckItem, HealthResponse


def _probe_dir_writable(data_dir: str) -> str:
    """数据目录可写探测（同步 I/O，经 to_thread 卸载，MUST-13）。"""
    directory = Path(data_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".health").touch()
    return str(directory)


async def run_checks(cfg: AppConfig) -> HealthResponse:
    """逐项探测并聚合；单项失败不中断其余检查（与原 doctor 行为一致）。"""
    llm_missing = cfg.llm_problems()
    if llm_missing:
        llm_detail = render_env_hint(llm_missing)
        llm_ok = False
    else:
        llm_detail = f"{cfg.llm_base_url} / {cfg.llm_model}"
        llm_ok = True
    checks: list[HealthCheckItem] = [
        HealthCheckItem(name="llm_config", ok=llm_ok, detail=llm_detail)
    ]
    for tool in ("rg", "ctags", "git"):
        try:
            out = await run_command([tool, "--version"], timeout=5.0)
            checks.append(HealthCheckItem(name=tool, ok=True, detail=out.splitlines()[0][:60]))
        except Exception as exc:  # 自检需逐项报告而非中断（原 doctor 同语义）
            checks.append(HealthCheckItem(name=tool, ok=False, detail=repr(exc)[:80]))
    try:
        detail = await asyncio.to_thread(_probe_dir_writable, cfg.data_dir)
        checks.append(HealthCheckItem(name="data_dir", ok=True, detail=detail))
    except OSError as exc:
        checks.append(HealthCheckItem(name="data_dir", ok=False, detail=repr(exc)[:80]))
    # 记忆层（2026-11-30）：这里报告的是配置态，不是活性——引擎由 sidecar 同进程拉起，
    # 失败时已在装配期降级为 memory_disabled；稳定标记供前端区分「未启用」。
    memory_ok, memory_detail = (
        (True, f"external:{cfg.memory_base_url}" if cfg.memory_base_url else "embedded")
        if cfg.memory_enabled
        else (True, "disabled")
    )
    checks.append(HealthCheckItem(name="memory", ok=memory_ok, detail=memory_detail))
    # N-1 启动自愈报告（报告类型在 domain，此处只读——薄壳禁 import memory，MUST-06）
    repair = latest_report()
    checks.append(
        HealthCheckItem(
            name="storage_repair",
            ok=repair.action != ACTION_FAILED,
            detail=repair.summary(),
        )
    )
    return HealthResponse(checks=checks, is_healthy=all(c.ok for c in checks))
