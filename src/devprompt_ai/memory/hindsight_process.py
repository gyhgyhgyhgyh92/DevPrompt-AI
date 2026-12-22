"""Hindsight 记忆引擎进程管理（2026-11-30）。

职责：拉起独立进程并给出 base_url，**不写配置、不建库**——库由
``pg0_process.ensure_database`` 建好，DSN 从这里注入。

为什么是独立进程而不是进程内嵌：``hindsight-api-slim`` 要求
``uvicorn>=0.38``，与应用自身的 ``uvicorn<0.35`` 冲突（uv.lock 里二者
不能同时存在）。打包时它被装进 ``resources/hindsight/`` 的独立运行时，
sidecar 只负责拉起与关停。

启动失败一律返回 None（由装配方进入 ``memory_disabled``），不抛异常：
记忆是增强，不能让引擎故障吃掉整个应用启动。
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

#: 轮询就绪的间隔与单次 HTTP 探测超时（秒）。
_POLL_INTERVAL: Final = 0.25
_PROBE_TIMEOUT: Final = 2.0


@dataclass(frozen=True, slots=True)
class HindsightConfig:
    """进程启动参数。密钥只进环境变量，不进命令行（进程列表可见）。"""

    data_dir: str
    database_url: str
    timeout_seconds: float = 120.0
    #: 显式命令（打包后指向自带解释器）；空串表示用当前解释器 ``-m hindsight_api.main``。
    command: str = ""
    llm_provider: str = "openai"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    #: HuggingFace 镜像（模型/分词器下载）；空串 = 不注入（用用户环境原值）。
    hf_endpoint: str = "https://hf-mirror.com"
    extra_env: dict[str, str] = field(default_factory=dict)


def _free_port() -> int:
    """向系统申请一个空闲端口；关闭后到子进程绑定之间存在极小的占用窗口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _bundled_runtime() -> tuple[Path, Path] | None:
    """打包产物里的（解释器, 站点包目录）；开发态不存在时返回 None。"""
    exe_dir = Path(sys.executable).resolve().parent
    roots = [exe_dir, Path(getattr(sys, "_MEIPASS", exe_dir))]
    names = ("python.exe", "python3.exe") if os.name == "nt" else ("bin/python3", "bin/python")
    for root in roots:
        runtime = root / "hindsight-python"
        site = root / "hindsight-site"
        for name in names:
            candidate = runtime / name
            if candidate.exists() and site.exists():
                return candidate, site
    return None


def _dev_venv() -> Path | None:
    """仓库内 ``.venv-hindsight``（scripts/setup-hindsight.py 建的开发态运行时）。"""
    root = Path(__file__).resolve().parents[3]
    name = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    candidate = root / ".venv-hindsight" / name
    return candidate if candidate.exists() else None


def _resolve_command(cfg: HindsightConfig) -> tuple[list[str], str | None]:
    """返回（命令行, 需要前置到 PYTHONPATH 的目录）。"""
    if cfg.command.strip():
        return shlex.split(cfg.command, posix=os.name != "nt"), None
    bundled = _bundled_runtime()
    if bundled is not None:
        python, site = bundled
        return [str(python), "-m", "hindsight_api.main"], str(site)
    dev = _dev_venv()
    if dev is not None:
        return [str(dev), "-m", "hindsight_api.main"], None
    if importlib.util.find_spec("hindsight_api") is None:
        return [], None
    return [sys.executable, "-m", "hindsight_api.main"], None


def _embeddings_env(site_dir: Path | None = None) -> dict[str, str]:
    """按「装了什么」自动选嵌入后端：ST → local（开发态），onnxruntime → onnx（桌面）。

    都没装时不注入——服务端默认 local 会在启动时报 ImportError，由装配方降级。
    桌面端用 onnx 是体积决策（用户裁定）：onnxruntime ≈60MB vs torch ≈1.5GB。
    打包态依赖装在独立 ``hindsight-site``（不在当前解释器 sys.path），故先按
    site_dir 目录内容判定，开发态再回落到当前解释器 find_spec。
    """
    if site_dir is not None and site_dir.is_dir():
        if any(site_dir.glob("onnxruntime*")):
            return {
                "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx",
                "HINDSIGHT_API_RERANKER_PROVIDER": "rrf",
            }
        if any(site_dir.glob("sentence_transformers*")):
            return {"HINDSIGHT_API_EMBEDDINGS_PROVIDER": "local"}
    if importlib.util.find_spec("sentence_transformers") is not None:
        return {"HINDSIGHT_API_EMBEDDINGS_PROVIDER": "local"}
    if importlib.util.find_spec("onnxruntime") is not None:
        return {
            "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx",
            "HINDSIGHT_API_RERANKER_PROVIDER": "rrf",
        }
    return {}


def _spawn_kwargs() -> dict[str, Any]:
    """启动参数：Windows 不弹窗；POSIX 独立进程组，便于整树回收。"""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _terminate_tree(proc: subprocess.Popen[bytes], timeout_s: float = 5.0) -> None:
    """终止整棵进程树（2026-12-01）。

    uvicorn/嵌入运行时会在子进程里再拉起 worker（实测强杀父进程后会留下孤儿），
    只 ``terminate()`` 直接子进程不够。Windows 用 ``taskkill /T /F``（必须在父进程
    仍存活时执行，否则子孙被重新挂到父级、/T 找不到）；POSIX 用进程组信号。
    """
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )  # 输出按字节丢弃：中文 Windows 是 GBK，按 UTF-8 解码会炸读取线程
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=timeout_s)
        return
    # Windows 类型存根没有进程组 API；该分支仅在 POSIX 执行
    posix: Any = os
    try:
        own_session = posix.getsid(proc.pid) == proc.pid
    except ProcessLookupError:
        return
    if own_session:
        posix.killpg(posix.getpgid(proc.pid), signal.SIGTERM)
    else:
        # 非独立会话（调用方未用 start_new_session）：只杀直接子进程，绝不碰同组他人
        proc.terminate()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if own_session:
            # Windows stub 里没有 SIGKILL；该分支只在 POSIX 执行
            force = getattr(signal, "SIGKILL", signal.SIGTERM)
            with contextlib.suppress(ProcessLookupError):
                posix.killpg(posix.getpgid(proc.pid), force)
        else:
            proc.kill()
        proc.wait(timeout=timeout_s)


class HindsightProcess:
    """持有子进程句柄；``start()`` 返回 base_url，失败返回 None。"""

    def __init__(self, cfg: HindsightConfig) -> None:
        self._cfg = cfg
        self._proc: subprocess.Popen[bytes] | None = None
        self._log: Any = None
        self.base_url = ""

    def start(self) -> str | None:
        if self._proc is not None and self._proc.poll() is None:
            return self.base_url
        command, site_dir = _resolve_command(self._cfg)
        if not command:
            return None

        port = _free_port()
        env = os.environ.copy()
        env.update(
            {
                "HINDSIGHT_API_HOST": "127.0.0.1",
                "HINDSIGHT_API_PORT": str(port),
                "HINDSIGHT_API_DATABASE_URL": self._cfg.database_url,
                "HINDSIGHT_API_LOG_LEVEL": "warning",
                "HINDSIGHT_API_LLM_PROVIDER": self._cfg.llm_provider,
            }
        )
        if self._cfg.llm_model:
            env["HINDSIGHT_API_LLM_MODEL"] = self._cfg.llm_model
        if self._cfg.llm_api_key:
            env["HINDSIGHT_API_LLM_API_KEY"] = self._cfg.llm_api_key
        if self._cfg.llm_base_url:
            env["HINDSIGHT_API_LLM_BASE_URL"] = self._cfg.llm_base_url
        if site_dir:
            env["PYTHONPATH"] = os.pathsep.join([site_dir, env.get("PYTHONPATH", "")]).strip(
                os.pathsep
            )
        env.update(_embeddings_env(Path(site_dir) if site_dir else None))
        if self._cfg.hf_endpoint:
            env.setdefault("HF_ENDPOINT", self._cfg.hf_endpoint)
        env.update(self._cfg.extra_env)

        os.makedirs(self._cfg.data_dir, exist_ok=True)
        self._log = open(  # noqa: SIM115 - 句柄要活到子进程退出
            os.path.join(self._cfg.data_dir, "hindsight.log"), "ab"
        )
        try:
            self._proc = subprocess.Popen(
                [*command, "--host", "127.0.0.1", "--port", str(port)],
                cwd=self._cfg.data_dir,
                env=env,
                stdout=self._log,
                stderr=subprocess.STDOUT,
                **_spawn_kwargs(),
            )
        except OSError:
            self._close_log()
            return None

        self.base_url = f"http://127.0.0.1:{port}"
        if not self._wait_ready():
            self.stop()
            self.base_url = ""
            return None
        return self.base_url

    def _wait_ready(self) -> bool:
        """等 ``/health`` 返回 2xx；进程提前退出立即失败。"""
        deadline = time.monotonic() + self._cfg.timeout_seconds
        url = f"{self.base_url}/health"
        while time.monotonic() < deadline:
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                return False
            try:
                with urllib.request.urlopen(url, timeout=_PROBE_TIMEOUT) as response:
                    if 200 <= response.status < 300:
                        return True
            except (urllib.error.URLError, OSError, ValueError):
                pass
            time.sleep(_POLL_INTERVAL)
        return False

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            _terminate_tree(proc)
        self._close_log()

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None
