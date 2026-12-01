"""运行时装配：把存储、总线、会话池与运行管理器组装成单例。

放在 runtime 层而不是 interfaces：表现层不得直接 import `memory/`（MUST-06）。
快照序列化由调用方注入，避免 runtime 反向依赖 interfaces。

存储（2026-11-30 重构）：全部落在 service 持有的 PostgreSQL 池上；SQLite 已退场。
单写者锁保留文件实现，但基准路径从 ``db_path`` 改为数据目录——它防的是
「两个 sidecar 同时用同一份数据」，与具体库文件无关。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

from devprompt_ai.memory.pg.event_store import PgEventStore
from devprompt_ai.memory.pg.intervention_store import PgInterventionStore
from devprompt_ai.memory.pg.run_store import PgRunStore
from devprompt_ai.memory.pg.startup_safety import abort_orphans_after_lock_takeover
from devprompt_ai.runtime.events import EventBus
from devprompt_ai.runtime.interventions import InterventionBroker
from devprompt_ai.runtime.lock import SingleWriterLock, acquire_writer_lock, release_writer_lock
from devprompt_ai.runtime.runs import RunManager, SnapshotSerializer
from devprompt_ai.runtime.sessions import SessionPool
from devprompt_ai.service import ForgeService

logger = logging.getLogger(__name__)


@dataclass
class RuntimeBundle:
    service: ForgeService
    events: Any
    runs: Any
    bus: EventBus
    pool: SessionPool
    manager: RunManager
    interventions: InterventionBroker
    lock: SingleWriterLock


_runtime: RuntimeBundle | None = None


def _lock_base(service: ForgeService) -> str:
    """锁文件基准路径：数据目录下的实例名，不含库文件扩展名。"""
    return os.path.join(os.path.expanduser(str(service.config.data_dir)), "devprompt")


async def get_runtime(service: ForgeService, serialize: SnapshotSerializer) -> RuntimeBundle:
    """懒加载单例；复用同一条 service 与同一个 PostgreSQL 池。"""
    global _runtime
    if _runtime is None:
        pool = service.pool
        if pool is None:
            raise RuntimeError("PostgreSQL 未就绪，无法装配运行时存储")
        # 先拿写锁再开库：失败时不留半初始化状态（fail-closed）。
        lock = acquire_writer_lock(
            _lock_base(service),
            enabled=service.config.single_writer_lock,
            stale_after_s=service.config.writer_lock_stale_seconds,
        )
        try:
            events = PgEventStore(pool)
            await events.init_schema()
            # H5 启动校验：篡改/截断的事件行在此暴露（只告警，不阻断启动）。
            await events.verify_checksums()
            runs = PgRunStore(pool)
            await runs.init_schema()
            # H1 崩溃恢复：写锁成功意味着旧持有者确认死亡，立即收尾全部遗留 run 与
            # 活跃 turn/session；否则新 run 会被 start_turn 以 6001 拒绝，前端卡死
            # 在「进行中」直到 30 分钟兜底阈值生效。锁未启用时退回保守 30 分钟。
            stale_minutes = 0 if lock.acquired else 30
            await runs.mark_orphans_aborted(stale_minutes)
            if lock.acquired:
                await abort_orphans_after_lock_takeover(pool)
            bus = EventBus(events)
            session_pool = SessionPool()

            # 阶段7 周期 checkpoint：service 每 5 步经此把进度落 run_events（执行体不依赖订阅）。
            async def _checkpoint(session_id: str, payload: dict[str, Any]) -> None:
                await bus.append(session_id, "agent.checkpoint", payload)
                # 断点续跑（2026-11-19）：同一 run 的最新全量快照落表，一次 get 即可恢复。
                # 旁路失败只降级，不影响主循环。
                try:
                    current = await runs.latest_for_session(session_id)
                    if current is not None and current.status == "running":
                        await runs.save_snapshot(current.run_id, payload)
                except Exception:  # noqa: BLE001 - checkpoint 是旁路
                    logger.debug("checkpoint.snapshot_failed", exc_info=True)

            service.checkpoint_sink = _checkpoint
            interventions = InterventionBroker(PgInterventionStore(pool), bus)
            manager = RunManager(
                service=service,
                bus=bus,
                runs=runs,
                pool=session_pool,
                serialize=serialize,
                interventions=interventions,
            )
            _runtime = RuntimeBundle(
                service=service,
                events=events,
                runs=runs,
                bus=bus,
                pool=session_pool,
                manager=manager,
                interventions=interventions,
                lock=lock,
            )
        except BaseException:
            release_writer_lock(lock)
            raise
    return _runtime


def reset_runtime() -> None:
    """测试用：释放写锁并丢弃单例（不影响已运行的执行体）。"""
    global _runtime
    if _runtime is not None:
        release_writer_lock(_runtime.lock)
    _runtime = None
