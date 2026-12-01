#!/usr/bin/env python3
"""建开发态 Hindsight 运行时（2026-12-01）。

为什么独立 venv：``hindsight-api-slim`` 要求 ``uvicorn>=0.38``，与本项目
``uvicorn<0.35`` 冲突，不能进同一个依赖图。``.venv-hindsight`` 与应用互不干扰，
``hindsight_process`` 会自动探测它（无需配置 ``memory_command``）。

用法：
    uv run python scripts/setup-hindsight.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv-hindsight"
REQS = ROOT / "desktop" / "requirements-hindsight.txt"


def _python() -> Path:
    if sys.platform == "win32":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def main() -> int:
    if not _python().exists():
        subprocess.run(["uv", "venv", str(VENV), "--python", "3.13"], check=True)
    subprocess.run(
        ["uv", "pip", "install", "--python", str(_python()), "-r", str(REQS)],
        check=True,
        env={**os.environ, "VIRTUAL_ENV": str(VENV)},
    )
    # 开发态默认本地嵌入（sentence-transformers + torch，仅开发机装；桌面端走 onnx）
    subprocess.run(
        ["uv", "pip", "install", "--python", str(_python()), "sentence-transformers"],
        check=True,
        env={**os.environ, "VIRTUAL_ENV": str(VENV)},
    )
    print(f"ok: {_python()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
