#!/usr/bin/env python3
"""记忆系统端到端验证（2026-12-03）：真起内嵌 pg0 + Hindsight，跑完整读写链。

覆盖：写入 → 语义召回 → 列表 → 单条失效 → 按会话批量失效 → dreaming 巩固 →
项目桶/全局桶偏好落库与召回。全部使用临时数据目录与随机 bank，退出即删，不碰
用户既有数据（pg0 实例是新建的，hindsight 库同样为空）。

用法：
    uv run python scripts/verify_memory_e2e.py [--timeout 180] [--keep] [--concurrent 4]

退出码：0 全过；1 有断言失败；2 基础设施起不来（pg0 / Hindsight）。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.memory.banks import project_bank
from devprompt_ai.domain.memory.dreaming import DreamingEngine
from devprompt_ai.domain.memory.ports import MemoryCandidate, MemoryHit, Origin, SessionKind
from devprompt_ai.domain.models import ProjectNote
from devprompt_ai.harness.hindsight import HindsightMemory
from devprompt_ai.harness.memory_notes import MemoryProjectNotes
from devprompt_ai.memory.hindsight_process import HindsightConfig, HindsightProcess
from devprompt_ai.memory.pg0_process import (
    HINDSIGHT_DATABASE,
    Pg0Config,
    Pg0Process,
    ensure_database,
)

T = TypeVar("T")


class Report:
    """收集每一步结果；失败不中断，最后统一给退出码。"""

    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str, int]] = []

    def add(self, name: str, ok: bool, detail: str = "", elapsed_ms: int = 0) -> None:
        self.rows.append((name, ok, detail, elapsed_ms))
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name} ({elapsed_ms} ms) {detail}", flush=True)

    @property
    def failed(self) -> int:
        return sum(1 for _, ok, _, _ in self.rows if not ok)

    def summary(self) -> str:
        return f"{len(self.rows) - self.failed}/{len(self.rows)} passed"


async def wait_for(
    probe: Callable[[], Awaitable[T | None]], *, budget_s: float, interval: float = 1.0
) -> T | None:
    """轮询直到 probe 返回真值；超时返回 None（索引是异步的，只能等）。"""
    deadline = time.monotonic() + budget_s
    while time.monotonic() < deadline:
        value = await probe()
        if value:
            return value
        await asyncio.sleep(interval)
    return None


def _memory_llm(cfg: AppConfig) -> tuple[str, str, str, str]:
    """与 service._memory_llm 同口径：显式配置优先，否则沿用主模型。"""
    provider = cfg.memory_llm_provider or "openai"
    model = cfg.memory_llm_model or cfg.llm_model
    key = cfg.memory_llm_api_key or cfg.llm_api_key
    base = cfg.memory_llm_base_url
    if not base and cfg.api_mode in ("", "chat_completions", "responses"):
        base = cfg.llm_base_url
    return provider, model, key, base


def _candidate(text: str, *, session_id: str, turn: int = 1) -> MemoryCandidate:
    return MemoryCandidate(
        text=text,
        origin=Origin.OWNER,
        session_kind=SessionKind.INTERACTIVE,
        session_id=session_id,
        turn_index=turn,
        score=0.9,
        recall_count=3,
        unique_queries=2,
    )


async def _exercise(memory: HindsightMemory, bank: str, report: Report, budget_s: float) -> None:
    # ---- 1. 写入 + 语义召回 ----
    text = "项目统一使用 pnpm 管理依赖，禁止使用 npm。"
    started = time.monotonic()
    ok = await memory.aretain(bank, _candidate(text, session_id="e2e-s1"))
    report.add("retain 写入", ok, f"bank={bank}", int((time.monotonic() - started) * 1000))
    if not ok:
        return

    async def first_hit() -> MemoryHit | None:
        hits = await memory.arecall(bank, "依赖安装该用什么工具？npm 还是 pnpm", max_tokens=500)
        return next((hit for hit in hits if "pnpm" in hit.text), None)

    started = time.monotonic()
    hit = await wait_for(first_hit, budget_s=budget_s)
    report.add(
        "语义召回（未原样复述的提问）",
        hit is not None,
        f"hit={(hit.text[:24] + '…') if hit else 'none'}",
        int((time.monotonic() - started) * 1000),
    )
    if hit is None:
        return

    # ---- 2. 列表 ----
    started = time.monotonic()
    listed = await memory.alist(bank, limit=50)
    report.add(
        "列表 alist",
        any(item.memory_id == hit.memory_id for item in listed),
        f"共 {len(listed)} 条",
        int((time.monotonic() - started) * 1000),
    )

    # ---- 3. 单条失效 ----
    started = time.monotonic()
    invalidated = await memory.ainvalidate(bank, hit.memory_id)

    async def gone_from_list() -> bool:
        remaining = await memory.alist(bank, limit=50)
        return all(item.memory_id != hit.memory_id for item in remaining)

    absent = await wait_for(gone_from_list, budget_s=budget_s)
    report.add(
        "单条失效 ainvalidate",
        invalidated and bool(absent),
        "已从列表剔除" if absent else "仍在列表（超时）",
        int((time.monotonic() - started) * 1000),
    )

    # ---- 4. 按会话批量失效 ----
    second = _candidate("提交前必须跑 ruff check 与 mypy strict。", session_id="e2e-s2")
    await memory.aretain(bank, second)

    async def second_visible() -> bool:
        hits = await memory.arecall(bank, "提交前的静态检查要求", max_tokens=500)
        return any("ruff" in item.text.lower() for item in hits)

    visible = await wait_for(second_visible, budget_s=budget_s)
    started = time.monotonic()
    forgotten = await memory.aforget(bank, session_id="e2e-s2")

    async def second_hidden() -> bool:
        hits = await memory.arecall(bank, "提交前的静态检查要求", max_tokens=500)
        return not any("ruff" in item.text.lower() for item in hits)

    hidden = await wait_for(second_hidden, budget_s=budget_s)
    report.add(
        "按会话批量失效 aforget",
        bool(visible) and forgotten >= 1 and bool(hidden),
        f"失效 {forgotten} 条",
        int((time.monotonic() - started) * 1000),
    )

    # ---- 5. dreaming 巩固（分桶 → 门禁 → 归纳 → 写 curated）----
    repeated = "团队约定：接口错误统一走 ApiResponse 信封，code=0 表示成功。"
    started = time.monotonic()
    dream = await DreamingEngine(memory).run(
        bank,
        [repeated] * 3,
        origin=Origin.AGENT,
        session_kind=SessionKind.INTERACTIVE,
        session_ids=("e2e-d1", "e2e-d2"),
    )

    async def curated_visible() -> bool:
        hits = await memory.arecall(bank, "接口错误码怎么返回给前端", max_tokens=500)
        return any("ApiResponse" in item.text for item in hits)

    found = await wait_for(curated_visible, budget_s=budget_s)
    report.add(
        "dreaming 巩固并可召回",
        dream.promoted >= 1 and bool(found),
        f"buckets={dream.buckets} promoted={dream.promoted} reflected={dream.reflected}",
        int((time.monotonic() - started) * 1000),
    )

    # ---- 6. 项目桶 / 全局桶：偏好写入与分路召回 ----
    notes = MemoryProjectNotes(memory)
    root = "D:/e2e-repo"
    started = time.monotonic()
    await notes.upsert(
        ProjectNote(
            project_root=root,
            kind="preference",
            key="clarify",
            value="回答偏好：改动范围=只改前端（2/2）",
            confidence=0.8,
        )
    )
    await notes.upsert(
        ProjectNote(
            project_root="",
            kind="preference",
            key="style",
            value="回答风格：偏好点选项（2/2）",
            confidence=0.8,
        )
    )

    async def project_visible() -> bool:
        found_notes = await notes.search(root, target_key="改动范围", limit=5)
        return any("只改前端" in note.value for note in found_notes)

    async def global_visible() -> bool:
        styles = await notes.recall_style(limit=2)
        return any("回答风格" in note.value for note in styles)

    project_ok = await wait_for(project_visible, budget_s=budget_s)
    global_ok = await wait_for(global_visible, budget_s=budget_s)
    report.add(
        "偏好项目桶召回",
        bool(project_ok),
        f"bank={project_bank(root)}",
        int((time.monotonic() - started) * 1000),
    )
    report.add(
        "偏好全局桶召回",
        bool(global_ok),
        "recall_style 命中回答风格",
        int((time.monotonic() - started) * 1000),
    )


async def _exercise_concurrent(
    memory: HindsightMemory, bank: str, report: Report, budget_s: float, count: int
) -> None:
    """opt-in 并发验证：并发 retain 唯一标记 → 全部可见 → 并发召回不报错。"""
    run_id = uuid.uuid4().hex[:8]
    markers = [f"CONC-{run_id}-{index}" for index in range(count)]
    # 每条内容彼此不同：Hindsight 的事实抽取会改写原文（标记常被丢弃），
    # 并发写入是否成功只能按「条目数与文本互异」判定，不能按原串命中。
    texts = [
        f"{marker}：项目规范第 {index} 号条目规定组件 {index} 使用包管理器 pnpm {index}。"
        for index, marker in enumerate(markers)
    ]
    started = time.monotonic()
    retained = await asyncio.gather(
        *(
            memory.aretain(
                bank, _candidate(text, session_id=f"e2e-c-{run_id}-{index}", turn=index + 1)
            )
            for index, text in enumerate(texts)
        )
    )
    report.add(
        f"并发写入 retain×{count}",
        all(retained),
        f"成功 {sum(bool(x) for x in retained)}/{count}",
        int((time.monotonic() - started) * 1000),
    )
    if not all(retained):
        return

    async def all_visible() -> bool:
        listed = await memory.alist(bank, limit=200)
        texts_seen = {item.text.strip() for item in listed if item.text.strip()}
        # 抽取会改写原文，不能按标记判命中：按条数与互异性判「都写进去了且可列出」。
        return len(texts_seen) >= count

    started = time.monotonic()
    visible = await wait_for(all_visible, budget_s=budget_s)
    listed_now = await memory.alist(bank, limit=200)
    hit = sum(1 for marker in markers if any(marker in item.text for item in listed_now))
    report.add(
        "并发写入全部可见 alist",
        bool(visible),
        f"可列出 {len({item.text.strip() for item in listed_now})} 条（原标记命中 {hit}/{count}）",
        int((time.monotonic() - started) * 1000),
    )
    started = time.monotonic()
    recalls = await asyncio.gather(
        *(
            memory.arecall(bank, "项目规范使用什么包管理器", max_tokens=500)
            for _ in range(min(3, count))
        )
    )
    report.add(
        "并发召回 arecall",
        all(isinstance(items, list) for items in recalls),
        f"并发 {len(recalls)} 次",
        int((time.monotonic() - started) * 1000),
    )


async def _run_exercises(
    memory: HindsightMemory,
    bank: str,
    report: Report,
    budget_s: float,
    concurrent: int,
) -> None:
    """串行链路与可选并发场景共用同一事件循环（Hindsight 客户端绑定 loop）。"""
    try:
        await _exercise(memory, bank, report, budget_s)
        if concurrent > 0:
            await _exercise_concurrent(memory, f"{bank}-concurrent", report, budget_s, concurrent)
    finally:
        with contextlib.suppress(Exception):
            await memory.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DevPrompt AI 记忆端到端验证")
    parser.add_argument("--timeout", type=float, default=180.0, help="等待索引/服务的秒数")
    parser.add_argument("--keep", action="store_true", help="保留临时数据目录便于排查")
    parser.add_argument(
        "--concurrent",
        type=int,
        default=0,
        help="可选并发写场景条数（默认 0 保持串行）",
    )
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    cfg = AppConfig()
    provider, model, key, base = _memory_llm(cfg)
    if not key and not base:
        print("FAIL: 未配置记忆模型（MEMORY_LLM_* 或主模型 LLM_*）", flush=True)
        return 2

    workdir = tempfile.mkdtemp(prefix="devprompt-e2e-")
    run_id = uuid.uuid4().hex[:8]
    # 实例名带随机后缀：避免与其它 pg0 实例（默认名 devprompt）抢端口/元数据
    pg = Pg0Process(Pg0Config(data_dir=f"{workdir}/pg", name=f"devprompt-e2e-{run_id}"))
    process: HindsightProcess | None = None
    memory: HindsightMemory | None = None
    bank = f"e2e-{run_id}"
    report = Report()

    try:
        started = time.monotonic()
        dsn = pg.start()
        hindsight_dsn = asyncio.run(ensure_database(dsn, HINDSIGHT_DATABASE))
        report.add(
            "pg0 启动并建 hindsight 库", True, f"{int((time.monotonic() - started) * 1000)}ms"
        )

        process = HindsightProcess(
            HindsightConfig(
                data_dir=f"{workdir}/hindsight",
                database_url=hindsight_dsn,
                timeout_seconds=args.timeout,
                llm_provider=provider,
                llm_model=model,
                llm_api_key=key,
                llm_base_url=base,
                hf_endpoint=cfg.memory_hf_endpoint,
            )
        )
        started = time.monotonic()
        url = process.start()
        if url is None:
            report.add("Hindsight 启动", False, "见临时目录 hindsight.log")
            print(report.summary(), flush=True)
            return 2
        report.add("Hindsight 启动", True, url, int((time.monotonic() - started) * 1000))

        memory = HindsightMemory(
            base_url=url,
            timeout_seconds=max(60.0, args.timeout / 2),
            api_key=cfg.memory_api_key or None,
        )
        asyncio.run(_run_exercises(memory, bank, report, args.timeout, args.concurrent))
    finally:
        if process is not None:
            process.stop()
        pg.stop()
        if args.keep:
            print(f"临时目录保留：{workdir}", flush=True)
        else:
            shutil.rmtree(workdir, ignore_errors=True)

    print(f"\n结论：{report.summary()}", flush=True)
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
