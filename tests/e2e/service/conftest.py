"""轻量级真实服务端到端夹具：真起 uvicorn 子进程、随机端口、临时库与临时设置。

设计要点：
- 子进程环境变量覆盖 `DEVPROMPT_DATABASE_URL` / `DEVPROMPT_SETTINGS_FILE`，绝不碰用户真实库与设置；
- 随机空闲端口避免与本地 8000 冲突；
- 就绪探测用 `/api/v1/health`，超时直接杀进程并带出日志，避免挂死 CI；
- 退出时 terminate → 等待 → kill，Windows 下也不留僵尸进程。
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
READY_TIMEOUT_S = 60.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def live_pg_dsn(pg_admin_dsn: str) -> str:
    """给 live server 一个独立库：复用测试会话的 pg0，避免子进程再起一个实例。"""
    import asyncio
    import uuid
    from urllib.parse import urlsplit, urlunsplit

    name = f"live_{uuid.uuid4().hex[:10]}"
    parts = urlsplit(pg_admin_dsn)
    dsn = urlunsplit(parts._replace(path=f"/{name}"))

    async def _create() -> None:
        import asyncpg

        conn = await asyncpg.connect(pg_admin_dsn)
        try:
            await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()

    asyncio.run(_create())
    return dsn


class LiveServer:
    def __init__(self, *, base_url: str, data_dir: Path, process: subprocess.Popen[str]) -> None:
        self.base_url = base_url
        self.data_dir = data_dir
        self.process = process
        self.client = httpx.Client(base_url=base_url, timeout=30.0)

    def close(self) -> None:
        self.client.close()


@pytest.fixture(scope="session")
def live_server(tmp_path_factory: pytest.TempPathFactory, live_pg_dsn: str) -> Iterator[LiveServer]:
    data_dir = tmp_path_factory.mktemp("live-e2e")
    port = _free_port()
    env = os.environ.copy()
    env.update(
        {
            # 外部库模式：子进程直连测试库，不再起自己的 pg0
            "DEVPROMPT_DATABASE_URL": live_pg_dsn,
            "DEVPROMPT_SETTINGS_FILE": str(data_dir / "settings.json"),
            # 数据目录必须隔离：否则单写者锁落在 ~/.devprompt-ai/devprompt.lock，
            # 并行跑两个测试会话时会互相等锁（曾因此出现 SSE 用例 30s 读超时）。
            "DATA_DIR": str(data_dir / "data"),
            # session 夹具先于函数级 autouse 构造，环境必须在这里显式关掉记忆引擎：
            # 否则首个请求要等 Hindsight 建库+迁移+模型加载（实测 45s）才返回。
            "MEMORY_ENABLED": "0",
            "APP_ENV": "test",
            # 子进程日志不写用户目录
            "LOG_DIR": str(data_dir / "logs"),
        }
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "devprompt_ai.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + READY_TIMEOUT_S
    ready = False
    while time.time() < deadline:
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise RuntimeError(f"服务进程提前退出（code={process.returncode}）：\n{output[-4000:]}")
        try:
            response = httpx.get(f"{base_url}/api/v1/health", timeout=1.5)
            if response.status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    if not ready:
        process.kill()
        output = process.stdout.read() if process.stdout else ""
        raise RuntimeError(f"服务在 {READY_TIMEOUT_S}s 内未就绪：\n{output[-4000:]}")

    server = LiveServer(base_url=base_url, data_dir=data_dir, process=process)
    try:
        yield server
    finally:
        server.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture
def api(live_server: LiveServer) -> Iterator[httpx.Client]:
    yield live_server.client


def envelope(response: httpx.Response) -> dict[str, Any]:
    """拆统一响应信封；契约不符直接失败，避免测试静默通过。"""
    payload = response.json()
    assert isinstance(payload, dict) and "code" in payload, payload
    return payload


@pytest.fixture(scope="session")
def tiny_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("tiny-project")
    (root / "app.py").write_text(
        "def submit_button():\n    return 'old'\n\n\ndef cancel_button():\n    return 'cancel'\n",
        encoding="utf-8",
    )
    return root
