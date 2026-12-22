"""Hindsight 服务端进程回收（2026-12-01）。

实测：uvicorn/嵌入运行时会再拉起 worker，只 terminate 直接子进程会留下孤儿。
这里钉住两件事：显式命令优先；强杀时整棵进程树都要消失。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time

from devprompt_ai.memory.hindsight_process import (
    HindsightConfig,
    _embeddings_env,
    _resolve_command,
    _terminate_tree,
)


def _alive(pid: int) -> bool:
    if os.name == "nt":
        # 中文 Windows 的 tasklist 输出是 GBK；按字节取再宽松解码，避免读取线程崩溃
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
        ).stdout.decode("utf-8", "replace")
        return re.search(rf"(?m)^\S+\s+{pid}\s", out) is not None
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_explicit_command_wins() -> None:
    cfg = HindsightConfig(
        data_dir=".", database_url="postgresql://x/y", command="my-python -m hindsight_api.main"
    )
    command, site = _resolve_command(cfg)
    assert command[:2] == ["my-python", "-m"]
    assert site is None


def test_embeddings_env_uses_bundled_site_layout(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """打包态依赖装在独立 hindsight-site，不在 sidecar 解释器 sys.path 内。"""
    site = tmp_path / "hindsight-site"
    site.mkdir()
    assert _embeddings_env(site) == {}

    (site / "onnxruntime").mkdir()
    assert _embeddings_env(site) == {
        "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx",
        "HINDSIGHT_API_RERANKER_PROVIDER": "rrf",
    }

    other = tmp_path / "another-site"
    (other / "sentence_transformers").mkdir(parents=True)
    assert _embeddings_env(other) == {"HINDSIGHT_API_EMBEDDINGS_PROVIDER": "local"}


def test_terminate_tree_kills_grandchildren() -> None:
    """父进程再拉一个孙进程；强杀父进程后孙进程也不能残留。"""
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(120)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=os.name != "nt",
    )
    try:
        line = proc.stdout.readline() if proc.stdout else ""
        assert line.strip().isdigit(), f"子进程未报告孙进程 PID: {line!r}"
        grandchild = int(line)
        assert _alive(grandchild)

        _terminate_tree(proc, timeout_s=5)

        assert proc.poll() is not None
        deadline = time.time() + 5
        while time.time() < deadline and _alive(grandchild):
            time.sleep(0.1)
        assert not _alive(grandchild), "孙进程残留：进程树未被回收"
    finally:
        if proc.poll() is None:
            _terminate_tree(proc)
