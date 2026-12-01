"""单写者锁测试：互斥、同进程复用、崩溃后过期接管、禁用时 no-op。

锁仍是文件实现；基准路径已从库文件改为数据目录（``<data_dir>/devprompt.lock``）。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from devprompt_ai.runtime.lock import (
    SingleWriterLock,
    WriterLockError,
    acquire_writer_lock,
    release_writer_lock,
)


def _base(tmp_path: Path) -> str:
    """锁的基准路径：数据目录下的实例名，不带扩展名。"""
    return str(tmp_path / "devprompt")


def test_acquire_creates_lock_and_release_removes_it(tmp_path: Path) -> None:
    lock = SingleWriterLock(_base(tmp_path))
    lock.acquire()

    assert lock.acquired is True
    assert lock.lock_path.exists()

    lock.release()
    assert lock.acquired is False
    assert not lock.lock_path.exists()


def test_fresh_foreign_lock_blocks_second_process(tmp_path: Path) -> None:
    """活进程持锁必须互斥（用真进程，不用假 pid——假 pid 会被存活检测判死）。"""
    import subprocess
    import sys

    path = Path(f"{_base(tmp_path)}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        path.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
        lock = SingleWriterLock(_base(tmp_path))
        with pytest.raises(WriterLockError):
            lock.acquire()
    finally:
        proc.terminate()
        proc.wait()

    # 不存在的大 pid + 新鲜 mtime：必须立即接管，不再等 120s stale
    dead_path = Path(f"{_base(tmp_path)}.lock")
    dead_path.write_text(json.dumps({"pid": 2_000_000_000}), encoding="utf-8")
    takeover = SingleWriterLock(_base(tmp_path))
    takeover.acquire()
    assert takeover.acquired is True
    takeover.release()


def test_reused_pid_is_taken_over(tmp_path: Path) -> None:
    """pid 活着但启动时间与锁记录不符 → 判为号码被复用，立即接管。"""
    import socket

    path = Path(f"{_base(tmp_path)}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"pid": os.getpid(), "startedAtMs": 1, "machineId": socket.gethostname()}),
        encoding="utf-8",
    )

    lock = SingleWriterLock(_base(tmp_path))
    lock.acquire()

    assert lock.acquired is True
    lock.release()


def test_legacy_lock_without_identity_is_conservative(tmp_path: Path) -> None:
    """旧格式锁（无 startedAtMs/machineId）不可核验身份：新鲜时保守阻塞。"""
    path = Path(f"{_base(tmp_path)}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")

    lock = SingleWriterLock(_base(tmp_path))
    with pytest.raises(WriterLockError):
        lock.acquire()


def test_stale_lock_is_taken_over(tmp_path: Path) -> None:
    path = Path(f"{_base(tmp_path)}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"pid": 999999}', encoding="utf-8")
    old = time.time() - 600
    os.utime(path, (old, old))

    lock = SingleWriterLock(_base(tmp_path), stale_after_s=120)
    lock.acquire()

    assert lock.acquired is True
    lock.release()


def test_same_process_reuses_lock(tmp_path: Path) -> None:
    first = acquire_writer_lock(_base(tmp_path))
    second = acquire_writer_lock(_base(tmp_path))

    assert first is second
    release_writer_lock(first)
    assert not first.lock_path.exists()


def test_disabled_lock_is_noop(tmp_path: Path) -> None:
    lock = acquire_writer_lock(_base(tmp_path), enabled=False)

    assert lock.acquired is False
    assert not lock.lock_path.exists()
    release_writer_lock(lock)


async def test_runtime_bootstrap_acquires_and_releases_lock(tmp_path: Path, pg_pool) -> None:  # type: ignore[no-untyped-def]
    """装配时拿锁、reset 时释放——这是防多进程写坏会话的入口。"""
    from typing import cast

    from devprompt_ai.runtime.bootstrap import get_runtime, reset_runtime
    from devprompt_ai.service import ForgeService

    class _Cfg:
        #: 锁的基准路径 = 数据目录下的实例名（与库文件无关）。
        data_dir = str(tmp_path / "data")
        single_writer_lock = True
        writer_lock_stale_seconds = 120.0

    class _Svc:
        pass

    svc = _Svc()
    svc.config = _Cfg()
    svc.pool = pg_pool

    reset_runtime()
    await get_runtime(cast(ForgeService, svc), lambda _snapshot: {})
    lock_path = f"{os.path.join(_Cfg.data_dir, 'devprompt')}.lock"

    assert await asyncio.to_thread(os.path.exists, lock_path)

    reset_runtime()
    assert not await asyncio.to_thread(os.path.exists, lock_path)
