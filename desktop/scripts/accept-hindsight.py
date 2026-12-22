#!/usr/bin/env python3
"""打包形态 Hindsight 验收（2026-12-19，opt-in，不进 CI）。

对构建态或安装后的 sidecar 做真实记忆链路验收：临时 DATA_DIR（不碰
~/.devprompt-ai）→ 启动 sidecar → 首次 /api/v1/health → 确认 Hindsight 子进程
由打包内 hindsight-python 启动 → 通过 HindsightMemory 写入/召回/列表 →
通过 sidecar 的 /api/v1/memory 列出并删除 → 确认消失 → 整树清理。

用法：
    uv run python desktop/scripts/accept-hindsight.py
    uv run python desktop/scripts/accept-hindsight.py --sidecar-dir \
        "%LOCALAPPDATA%/Programs/DevPrompt AI/resources/sidecar" --keep
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_DIR = REPO_ROOT / "desktop"
DEFAULT_SIDECAR = DESKTOP_DIR / "dist" / "sidecar-dist" / "devprompt-ai-desktop"
READY_PREFIX = "DPROMPT_READY"
IS_WINDOWS = sys.platform == "win32"
_TH32CS_SNAPPROCESS = 0x00000002

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))


def _exe(name: str) -> str:
    return f"{name}.exe" if IS_WINDOWS else name


def _http(url: str, *, method: str = "GET", timeout: float = 10.0) -> tuple[int, bytes]:
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def _wait_ready(process: subprocess.Popen[str], deadline: float) -> int:
    assert process.stdout is not None
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if line:
            text = line.strip()
            if text.startswith(READY_PREFIX):
                payload = json.loads(text[len(READY_PREFIX) :].strip())
                return int(payload["port"])
            raise SystemExit(f"stdout polluted before ready line: {text!r}")
        if process.poll() is not None:
            raise SystemExit(f"sidecar exited early with code {process.returncode}")
        time.sleep(0.1)
    raise SystemExit("sidecar not ready within timeout")


def _cleanup_cluster_processes(workdir: Path) -> None:
    """清理被强杀 sidecar 遗留的 pg0 postgres（命令行含临时目录名）。"""
    if not IS_WINDOWS:
        return
    name = workdir.name.replace("'", "''")
    script = (
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.CommandLine -like '*{name}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        check=False,
    )


def _stop(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    if IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def _repo_llm_env() -> dict[str, str]:
    """读取仓库 .env 的 LLM_*（仅键值内存使用，不回显）；缺失则回落本地 Ollama。"""
    fallback = {
        "LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        "LLM_API_KEY": "ollama",
        "LLM_MODEL": "qwen3.5:4b",
    }
    path = REPO_ROOT / ".env"
    loaded: dict[str, str] = {}
    if path.is_file():
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key in fallback and value:
                loaded[key] = value
    return loaded if len(loaded) == len(fallback) else fallback


def _child_pids(root_pid: int) -> set[int]:
    """返回 root_pid 的全部后代 PID（不依赖 psutil）。"""
    if not IS_WINDOWS:
        out = subprocess.run(
            ["ps", "-eo", "pid=,ppid="], capture_output=True, text=True, check=False
        ).stdout
        children: dict[int, list[int]] = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                children.setdefault(int(parts[1]), []).append(int(parts[0]))
        found: set[int] = set()
        stack = list(children.get(root_pid, []))
        while stack:
            pid = stack.pop()
            if pid in found:
                continue
            found.add(pid)
            stack.extend(children.get(pid, []))
        return found

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == -1:
        return set()
    parent_of: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parent_of[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    found = set()
    for pid in parent_of:
        cursor = pid
        seen: set[int] = set()
        while cursor and cursor not in seen:
            seen.add(cursor)
            parent = parent_of.get(cursor, 0)
            if parent == root_pid:
                found.add(pid)
                break
            cursor = parent
    return found


def _listening_ports(pids: set[int]) -> set[int]:
    if not pids:
        return set()
    if IS_WINDOWS:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        ).stdout
        ports: set[int] = set()
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[3].upper() != "LISTENING":
                continue
            if parts[4].isdigit() and int(parts[4]) in pids:
                address = parts[1]
                port_text = address.rsplit(":", 1)[-1]
                if port_text.isdigit():
                    ports.add(int(port_text))
        return ports
    out = subprocess.run(["ss", "-ltnp"], capture_output=True, text=True, check=False).stdout
    ports = set()
    for line in out.splitlines():
        if any(f"pid={pid}," in line for pid in pids):
            for token in line.split():
                if ":" in token and token.rsplit(":", 1)[-1].isdigit():
                    ports.add(int(token.rsplit(":", 1)[-1]))
    return ports


def _find_hindsight_port(sidecar_pid: int, *, skip_port: int, timeout_s: float) -> int:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        pids = _child_pids(sidecar_pid)
        for port in sorted(_listening_ports(pids)):
            if port == skip_port:
                continue
            try:
                status, _ = _http(f"http://127.0.0.1:{port}/health", timeout=1.5)
            except OSError:
                continue
            if status == 200:
                image = _process_image(port, pids)
                print(f"[hindsight] port={port} process={image or 'unknown'}", flush=True)
                return port
        time.sleep(1.0)
    raise SystemExit("未在 sidecar 进程树内找到 Hindsight 监听端口")


def _process_image(port: int, pids: set[int]) -> str:
    """尽力返回监听该端口的进程路径（Windows 走 QueryFullProcessImageNameW）。"""
    if not IS_WINDOWS:
        return ""
    out = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    ).stdout
    pid = 0
    for line in out.splitlines():
        parts = line.split()
        if (
            len(parts) >= 5
            and parts[3].upper() == "LISTENING"
            and parts[1].endswith(f":{port}")
            and parts[4].isdigit()
            and int(parts[4]) in pids
        ):
            pid = int(parts[4])
            break
    if not pid:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


async def _memory_roundtrip(
    *,
    sidecar_base: str,
    hindsight_port: int,
    project_root: str,
    timeout_s: float,
) -> None:
    from devprompt_ai.domain.memory.banks import project_bank
    from devprompt_ai.domain.memory.ports import MemoryCandidate, Origin, SessionKind
    from devprompt_ai.harness.hindsight import HindsightMemory

    marker = f"PKG-{int(time.time())}-{os.getpid()}"
    bank = project_bank(project_root)
    memory = HindsightMemory(
        base_url=f"http://127.0.0.1:{hindsight_port}",
        timeout_seconds=max(60.0, timeout_s / 2),
    )
    try:
        candidate = MemoryCandidate(
            text=f"{marker}：桌面打包形态由独立 hindsight-python 启动记忆引擎。",
            origin=Origin.OWNER,
            session_kind=SessionKind.INTERACTIVE,
            session_id="desktop-accept",
            turn_index=1,
            score=0.9,
            recall_count=3,
            unique_queries=2,
        )
        retained = await memory.aretain(bank, candidate)
        if not retained:
            raise SystemExit("Hindsight retain 失败")

        deadline = time.monotonic() + timeout_s
        hit_id = ""
        while time.monotonic() < deadline and not hit_id:
            items = await memory.alist(bank, limit=100)
            matched = next((item for item in items if marker in item.text), None)
            if matched is not None:
                hit_id = matched.memory_id
                break
            await asyncio.sleep(2.0)
        if not hit_id:
            raise SystemExit("Hindsight alist 超时未见写入标记")
        print(f"[memory] retain + alist ok: {hit_id}", flush=True)

        quoted = urllib.parse.quote(project_root, safe="")
        status, body = _http(
            f"{sidecar_base}/api/v1/memory?project={quoted}", timeout=max(30.0, timeout_s)
        )
        if status != 200 or hit_id.encode() not in body:
            raise SystemExit(f"GET /api/v1/memory 未见新记忆：{status} {body[:200]!r}")
        print("[memory] GET /api/v1/memory 命中", flush=True)

        status, body = _http(
            f"{sidecar_base}/api/v1/memory/{hit_id}?project={quoted}",
            method="DELETE",
            timeout=max(30.0, timeout_s),
        )
        if status != 200:
            raise SystemExit(f"DELETE /api/v1/memory 失败：{status} {body[:200]!r}")
        gone = False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            items = await memory.alist(bank, limit=100)
            if all(item.memory_id != hit_id for item in items):
                gone = True
                break
            await asyncio.sleep(2.0)
        if not gone:
            raise SystemExit("失效后 alist 仍可见该记忆")
        print("[memory] DELETE 失效确认", flush=True)
    finally:
        with contextlib.suppress(Exception):
            await memory.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包形态 Hindsight 验收")
    parser.add_argument("--sidecar-dir", default=str(DEFAULT_SIDECAR))
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)

    sidecar_dir = Path(args.sidecar_dir)
    exe = sidecar_dir / _exe("devprompt-ai-desktop")
    if not exe.is_file():
        raise SystemExit(f"sidecar 不存在：{exe}")
    if (
        not (sidecar_dir / "hindsight-python").is_dir()
        or not (sidecar_dir / "hindsight-site").is_dir()
    ):
        raise SystemExit(f"缺少打包的 Hindsight 运行时：{sidecar_dir}")

    workdir = Path(tempfile.mkdtemp(prefix="devprompt-accept-"))
    data_dir = workdir / "data"
    settings = workdir / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    stderr_log = workdir / "sidecar-stderr.log"
    project_root = str(workdir / "project")

    env = dict(os.environ)
    for key in ("DEVPROMPT_DATABASE_URL", "DEVPROMPT_SETTINGS_FILE"):
        env.pop(key, None)
    llm_env = _repo_llm_env()
    env.update(
        {
            "DATA_DIR": str(data_dir),
            "DEVPROMPT_SETTINGS_FILE": str(settings),
            "MEMORY_ENABLED": "1",
            "MEMORY_START_TIMEOUT_SECONDS": str(args.timeout),
            **llm_env,
            "MEMORY_LLM_BASE_URL": llm_env["LLM_BASE_URL"],
            "MEMORY_LLM_API_KEY": llm_env["LLM_API_KEY"],
            "MEMORY_LLM_MODEL": llm_env["LLM_MODEL"],
        }
    )
    tools_dir = sidecar_dir.parent / "tools"
    for name in ("rg", "ctags"):
        candidate = tools_dir / _exe(name)
        if candidate.is_file():
            env[f"DPROMPT_{name.upper()}_PATH"] = str(candidate)
    frontend = REPO_ROOT / "frontend" / "dist"
    if frontend.is_dir():
        env["DEVPROMPT_FRONTEND_DIST"] = str(frontend)

    stderr_handle = stderr_log.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [str(exe)],
        cwd=str(sidecar_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=stderr_handle,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=not IS_WINDOWS,
    )
    failed = False
    try:
        port = _wait_ready(process, time.monotonic() + 30.0)
        base = f"http://127.0.0.1:{port}"
        status, body = _http(f"{base}/api/v1/health", timeout=args.timeout + 60)
        if status != 200:
            raise SystemExit(f"health 返回 {status}: {body[:300]!r}")
        payload = json.loads(body)
        data = payload.get("data", {})
        checks = {item["name"]: item for item in data.get("checks", [])}
        if not data.get("is_healthy"):
            raise SystemExit(f"health unhealthy: {body[:300]!r}")
        memory_check = checks.get("memory") or {}
        if memory_check.get("detail") == "disabled":
            raise SystemExit("sidecar 启动后记忆处于 disabled（未拉起内嵌 Hindsight）")
        print(f"[sidecar] health ok (port={port}, memory={memory_check.get('detail')})", flush=True)

        # health 是轻量探测，不触发 build_default；先请求一次需要 service 的端点
        # 让 sidecar 完成存储 + Hindsight 装配（首次可能等待 30s+）。
        status, body = _http(f"{base}/api/v1/settings", timeout=args.timeout + 60)
        if status != 200:
            raise SystemExit(f"初始化 service 失败：GET /settings 返回 {status} {body[:200]!r}")
        print("[sidecar] service initialized (settings 200)", flush=True)

        hindsight_port = _find_hindsight_port(
            process.pid, skip_port=port, timeout_s=min(120.0, args.timeout)
        )
        image = _process_image(hindsight_port, _child_pids(process.pid))
        if image and "hindsight-python" not in image.replace("\\", "/").lower():
            raise SystemExit(f"Hindsight 进程未使用打包运行时：{image}")
        log_path = data_dir / "hindsight" / "hindsight.log"
        if not log_path.is_file():
            raise SystemExit(f"缺少 Hindsight 日志：{log_path}")

        asyncio.run(
            _memory_roundtrip(
                sidecar_base=base,
                hindsight_port=hindsight_port,
                project_root=project_root,
                timeout_s=args.timeout,
            )
        )
        print(f"==> accept-hindsight ok: sidecar={sidecar_dir} hindsight_port={hindsight_port}")
        return 0
    except BaseException:
        failed = True
        print(f"diagnostics: workdir={workdir} stderr={stderr_log}", flush=True)
        if stderr_log.is_file():
            print(stderr_log.read_text(encoding="utf-8", errors="replace")[-1500:], flush=True)
        raise
    finally:
        _stop(process)
        _cleanup_cluster_processes(workdir)
        stderr_handle.close()
        if args.keep or failed:
            print(f"temp dir kept: {workdir}", flush=True)
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
