"""桌面端 sidecar 入口：Electron 桌面壳拉起的 Python 子进程（Windows / macOS / Linux）。

与 Web 形态入口 main.py 的分工：

- ``main.py``：``uv run devprompt-ai``，固定 8000，输出面向人类终端；
- 本模块：被 Electron 主进程 spawn，输出面向**程序解析**——
  1. 127.0.0.1 绑定随机端口，把已绑定 socket 直接交给 uvicorn
     （消除「先取端口再回传」被抢占的竞态；随机端口也天然避开 Web 版 8000）；
  2. 就绪后向 stdout 打印单行 ``DPROMPT_READY {"port": N}`` 并 flush。
     uvicorn 默认把 access 日志写在 stdout，会污染协议流，故显式改道 stderr；
  3. 优雅退出复用 uvicorn 自带信号处理（POSIX 的 SIGINT/SIGTERM、Windows 的 SIGBREAK），
     内嵌 PostgreSQL 由 pg0 自身的 atexit/子进程生命周期兜底。

业务逻辑零改动：serve 的就是 ``interfaces.api.app:app`` 同一实例（MUST-10）。
本模块不 import 任何基础设施实现模块（薄壳约束，同 main.py）。
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

#: 仅监听回环：桌面壳与 sidecar 同机，无对外暴露面（与 main.py 的本地工具定位一致）
HOST = "127.0.0.1"
#: stdout 就绪协议前缀；主进程（desktop/src/main.ts）按此前缀 + 单行 JSON 解析
READY_LINE_PREFIX = "DPROMPT_READY"


def bind_ephemeral_socket(host: str = HOST) -> socket.socket:
    """在 host 上绑定随机端口并 listen，返回已绑定 socket。

    端口由内核分配（port 0），已 listen 的 socket 直接交给 uvicorn——
    不存在「sidecar 先报端口、uvicorn 后 bind」之间被其他进程抢占的窗口。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((host, 0))
    sock.listen(128)
    return sock


def _emit_ready(port: int) -> None:
    """向 stdout 打印单行就绪协议并 flush；此后 stdout 不再写任何内容。"""
    line = f"{READY_LINE_PREFIX} {json.dumps({'port': port}, separators=(',', ':'))}"
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 固定为 UTF-8。

    Windows 上 Python 的标准流默认用 locale 代码页（中文环境为 cp936/gbk），
    任何非 ASCII 输出都会抛 UnicodeEncodeError；stdout 又是协议通道，
    一旦写入失败主进程会一直等不到就绪行。POSIX 本就是 UTF-8，重复设置无害。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        with contextlib.suppress(OSError, ValueError):
            # 已被替换为不可重配的流（如 pytest 捕获）时忽略
            reconfigure(encoding="utf-8")


def _stderr_access_log_config() -> dict[str, Any]:
    """uvicorn 默认日志配置的副本：access 日志从 stdout 改道 stderr。

    uvicorn 默认 default handler（自身启动日志）已在 stderr，但 access handler
    在 stdout——每请求一行会混进协议流，主进程按行解析必崩。deepcopy 后只改
    这一个键，不动 uvicorn 模块级配置（其他进程还要用）。
    """
    import uvicorn.config

    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["handlers"]["access"]["stream"] = "ext://sys.stderr"
    return config


def _configure_bundled_tree_sitter_cache() -> None:
    """冻结包内若带离线语法缓存，启动时指向它（避免首次联网下载语法库）。"""
    if not getattr(sys, "frozen", False):
        return
    meipass = getattr(sys, "_MEIPASS", "")
    if not meipass:
        return
    candidate = Path(meipass) / "tree_sitter_cache"
    if not candidate.is_dir():
        return
    os.environ.setdefault("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(candidate))
    libs_candidates = sorted(candidate.glob("*/libs"))
    if (candidate / "libs").is_dir():
        libs_dir = candidate / "libs"
    elif libs_candidates:
        libs_dir = libs_candidates[-1]
    else:
        libs_dir = None
    if libs_dir is not None:
        os.environ.setdefault("TREE_SITTER_LANGUAGE_PACK_LIBS_DIR", str(libs_dir))


def _check_tree_sitter() -> int:
    """离线自检：Python / TypeScript 语法解析均可用时返回 0。"""
    from devprompt_ai.domain.retrieval.ast_structure import parse_document

    py_doc = parse_document("def f(x):\n    return x\n", "a.py")
    ts_doc = parse_document("const value: number = 1;\n", "a.ts")
    if py_doc.available and ts_doc.available:
        print("tree-sitter ok: python/typescript", flush=True)
        return 0
    print(
        f"tree-sitter unavailable: python={py_doc.available} typescript={ts_doc.available}",
        file=sys.stderr,
    )
    return 1


def main() -> int:
    """sidecar 入口：绑定随机端口 → 起 uvicorn（socket 直传）→ 阻塞至退出信号。

    返回进程退出码。uvicorn 的 ``Server.run`` 内部以 ``capture_signals`` 接管
    SIGINT/SIGTERM/SIGBREAK（Windows 三者全有），优雅关停无需自注册信号处理器。
    """
    _configure_bundled_tree_sitter_cache()
    if "--check-tree-sitter" in sys.argv[1:]:
        return _check_tree_sitter()
    import uvicorn

    from devprompt_ai.interfaces.api.app import app as fastapi_app

    _force_utf8_stdio()

    sock = bind_ephemeral_socket()
    port: int = sock.getsockname()[1]

    config = uvicorn.Config(
        fastapi_app,
        host=HOST,
        port=0,  # sockets 直传时此值不参与 bind，仅为满足 Config 签名
        log_config=_stderr_access_log_config(),
    )
    server = uvicorn.Server(config)

    # 先于 serve：端口已 listen，早到的连接在 backlog 里排队，不会丢
    _emit_ready(port)
    server.run(sockets=[sock])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
