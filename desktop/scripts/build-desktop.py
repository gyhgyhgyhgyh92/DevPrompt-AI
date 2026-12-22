#!/usr/bin/env python3
"""Cross-platform desktop build orchestration (Windows / macOS / Linux).

Replaces build-desktop.ps1 + build-sidecar.ps1: both were PowerShell and
Windows-only (backslash literals, WinGet dirs, taskkill, Inno Setup iscc).
Three platforms would mean two sets of shell logic. PyInstaller cannot cross
compile, so the sidecar must be built natively per platform -- CI matrix
covers that.

Pipeline:
  1. build frontend (frontend/dist)
  2. compile Electron shell (desktop/dist/main.js, preload.js)
  3. PyInstaller sidecar (one-dir, console=True)
  4. collect rg / ctags into sidecar-dist/tools/
  5. run electron-builder to produce the installer

Step 4 mirrors the resolution chain in src/devprompt_ai/common/process.py:
PATH -> common install dirs -> DPROMPT_<NAME>_PATH env var.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_DIR = REPO_ROOT / "desktop"
DIST = DESKTOP_DIR / "dist"
SIDECAR_DIST = DIST / "sidecar-dist"
TOOLS_DIR = SIDECAR_DIST / "tools"
TREE_SITTER_CACHE = DIST / "tree-sitter-cache"
TREE_SITTER_LANGUAGES = ("python", "javascript", "typescript", "tsx")

IS_WINDOWS = sys.platform == "win32"
TOOLS = ("rg", "ctags")

INSTALL_HINTS = {
    "win32": {
        "rg": "winget install BurntSushi.ripgrep.MSVC",
        "ctags": "winget install universal-ctags.ctags",
    },
    "darwin": {
        "rg": "brew install ripgrep",
        "ctags": "brew install universal-ctags",
    },
    "linux": {
        "rg": "apt install ripgrep",
        "ctags": "apt install universal-ctags",
    },
}


def run(cmd: list[str], cwd: Path | None = None) -> None:
    """Run a command; a non-zero exit aborts the pipeline (no half-built output).

    The executable is resolved through shutil.which: on Windows `pnpm` is a
    `.cmd` shim, which subprocess cannot launch without the extension.
    """
    exe = shutil.which(cmd[0])
    if exe is None:
        raise SystemExit(f"command not found: {cmd[0]}")
    resolved = [exe, *cmd[1:]]
    print(f"  $ {' '.join(resolved)}", flush=True)
    subprocess.run(resolved, cwd=str(cwd or REPO_ROOT), check=True)


def tool_filename(name: str) -> str:
    """Executable file name: .exe suffix on Windows, none on POSIX."""
    return f"{name}.exe" if IS_WINDOWS else name


def candidate_dirs() -> list[Path]:
    """Common tool install dirs (a GUI app's PATH usually omits these)."""
    dirs: list[Path] = []
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            dirs.append(Path(local) / "Microsoft" / "WinGet" / "Links")
            dirs.append(Path(local) / "Programs")
    else:
        dirs.extend(
            [
                Path("/opt/homebrew/bin"),
                Path("/opt/homebrew/sbin"),
                Path("/usr/local/bin"),
                Path("/usr/bin"),
                Path("/bin"),
                Path.home() / ".cargo" / "bin",
                Path.home() / ".local" / "bin",
            ]
        )
    return [d for d in dirs if d.is_dir()]


def resolve_tool(name: str) -> Path | None:
    """Locate a tool binary: PATH -> common install dirs -> explicit env var."""
    found = shutil.which(name)
    if found:
        return Path(found)
    filename = tool_filename(name)
    for base in candidate_dirs():
        candidate = base / filename
        if candidate.is_file():
            return candidate
    env_val = os.environ.get(f"DPROMPT_{name.upper()}_PATH")
    if env_val and Path(env_val).is_file():
        return Path(env_val)
    return None


def build_frontend() -> None:
    print("==> [1/5] build frontend", flush=True)
    run(["pnpm", "-C", str(REPO_ROOT / "frontend"), "build"])


def build_shell() -> None:
    print("==> [2/5] compile Electron shell", flush=True)
    run(["pnpm", "-C", str(DESKTOP_DIR), "build"])


def build_sidecar() -> None:
    print("==> [3/5] PyInstaller sidecar (one-dir)", flush=True)
    run(
        [
            "uv",
            "run",
            "pyinstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(SIDECAR_DIST),
            "--workpath",
            str(REPO_ROOT / ".tmp" / "pyinstaller-work"),
            str(DESKTOP_DIR / "pyinstaller" / "sidecar.spec"),
        ]
    )
    exe = SIDECAR_DIST / "devprompt-ai-desktop" / tool_filename("devprompt-ai-desktop")
    if not exe.exists():
        raise SystemExit(f"PyInstaller output missing: {exe}")


_HINDSIGHT_PTH_ENTRIES: tuple[str, ...] = (
    r"..\hindsight-site",
    r"..\hindsight-site\win32",
    r"..\hindsight-site\win32\lib",
    r"..\hindsight-site\pywin32_system32",
)


def _ensure_hindsight_pth(python_dir: Path) -> None:
    """嵌入式 Python 的 ``._pth`` 忽略环境变量：显式写入 hindsight-site 及其 pywin32 子路径。

    pywin32 的 ``.pth`` 在嵌入式解释器里不会自动处理，缺 ``win32/lib`` 与
    ``pywin32_system32`` 时 ``import pywintypes`` 失败，Hindsight 的 MCP 依赖
    ``fastmcp -> mcp -> pywintypes`` 会导致服务端起不来。
    """
    pth_files = list(python_dir.glob("python*._pth"))
    if not pth_files:
        return
    pth = pth_files[0]
    lines = [
        line for line in pth.read_text(encoding="utf-8").splitlines() if not line.startswith("#")
    ]
    for entry in _HINDSIGHT_PTH_ENTRIES:
        if entry not in lines:
            lines.append(entry)
    pth.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _install_embedded_python(target: Path) -> bool:
    """下载官方 Windows 嵌入式解释器并解压到 ``hindsight-python/``（仅 Windows）。

    - 版本/镜像可覆盖：``DPROMPT_HINDSIGHT_PYTHON_VERSION``（默认 3.13.1）、
      ``DPROMPT_PYTHON_EMBED_URL``（默认 python.org 官方 FTP）；
    - 嵌入式包的 ``._pth`` 默认忽略环境变量，必须把 ``hindsight-site`` 及其
      pywin32 子路径写进 ``sys.path``（相对 exe 目录）。
    """
    import urllib.request
    import zipfile

    version = os.environ.get("DPROMPT_HINDSIGHT_PYTHON_VERSION", "3.13.1")
    url = os.environ.get("DPROMPT_PYTHON_EMBED_URL") or (
        f"https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip"
    )
    archive = DIST / f"python-{version}-embed-amd64.zip"
    print(f"  downloading interpreter <- {url}", flush=True)
    urllib.request.urlretrieve(url, archive)
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(target)
    if not list(target.glob("python*._pth")):
        return False
    _ensure_hindsight_pth(target)
    archive.unlink(missing_ok=True)
    return True


def collect_hindsight() -> None:
    """Hindsight 服务端：装进 sidecar 旁边的独立目录（2026-11-30）。

    与服务端依赖分开装是硬约束：``hindsight-api-slim`` 要求 ``uvicorn>=0.38``，
    与 sidecar 自身的 ``uvicorn<0.35`` 冲突，只能靠独立运行时/独立站点目录隔离。
    解释器三选一（按优先级）：已解压的 ``hindsight-python``、构建机预置
    （``desktop/runtime/python`` 或 ``DPROMPT_HINDSIGHT_PYTHON_DIR``）、
    官方嵌入式包自动下载（仅 Windows）。全部缺失时只警告——记忆引擎进入
    ``memory_disabled``，主功能不受影响。
    """
    print("==> [3b/5] Hindsight server runtime", flush=True)
    target = SIDECAR_DIST / "devprompt-ai-desktop"
    site = target / "hindsight-site"

    interpreter = target / "hindsight-python" / tool_filename("python")
    if not interpreter.exists():
        source = Path(
            os.environ.get("DPROMPT_HINDSIGHT_PYTHON_DIR", str(DESKTOP_DIR / "runtime" / "python"))
        )
        preset = source / ("python.exe" if IS_WINDOWS else "bin/python3")
        if IS_WINDOWS and preset.exists():
            shutil.copytree(source, target / "hindsight-python", dirs_exist_ok=True)
            print(f"  bundled interpreter <- {source}", flush=True)
        elif IS_WINDOWS and _install_embedded_python(target / "hindsight-python"):
            print("  interpreter downloaded (python.org embeddable)", flush=True)
        else:
            print(
                "  ! interpreter unavailable; memory engine stays memory_disabled "
                "(set DPROMPT_HINDSIGHT_PYTHON_DIR or allow python.org access)",
                flush=True,
            )
            return
        interpreter = target / "hindsight-python" / tool_filename("python")

    _ensure_hindsight_pth(target / "hindsight-python")

    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(interpreter),
            "-r",
            str(DESKTOP_DIR / "requirements-hindsight.txt"),
            "--target",
            str(site),
        ]
    )


def collect_tools() -> None:
    print("==> [4/5] collect rg / ctags", flush=True)
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    hints = INSTALL_HINTS.get(sys.platform, INSTALL_HINTS["linux"])
    for tool in TOOLS:
        src = resolve_tool(tool)
        if src is None:
            raise SystemExit(
                f"tool not found: {tool}. The installer must ship the search "
                f"toolchain or desktop symbol lookup is unusable.\n"
                f"install: {hints[tool]}\n"
                f"or set DPROMPT_{tool.upper()}_PATH to its full path and retry."
            )
        dst = TOOLS_DIR / tool_filename(tool)
        shutil.copy2(src, dst)
        print(f"  collected {tool} <- {src}", flush=True)


def _tree_sitter_cache_base() -> Path:
    env = os.environ.get("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local) / "tree-sitter-language-pack"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "tree-sitter-language-pack"
    return Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / (
        "tree-sitter-language-pack"
    )


def _tree_sitter_version_dir() -> Path:
    from importlib.metadata import version

    base = _tree_sitter_cache_base()
    preferred = base / f"v{version('tree-sitter-language-pack')}"
    if (preferred / "manifest.json").is_file():
        return preferred
    candidates = [item for item in base.glob("*") if (item / "manifest.json").is_file()]
    if not candidates:
        raise SystemExit(f"tree-sitter grammar cache missing under {base}")
    return sorted(candidates)[-1]


def _tree_sitter_libs_present(version_dir: Path) -> bool:
    libs = version_dir / "libs"
    if not libs.is_dir():
        return False
    names = " ".join(path.name for path in libs.iterdir())
    return all(
        any(lang in name for name in names.split()) for lang in TREE_SITTER_LANGUAGES
    )


def prepare_tree_sitter_cache() -> Path:
    """把离线语法文件（manifest + libs + ledger）复制到随包目录，避免运行时联网下载。"""
    print("==> prepare tree-sitter grammar cache", flush=True)
    try:
        version_dir: Path | None = _tree_sitter_version_dir()
    except SystemExit:
        version_dir = None
    if version_dir is None or not _tree_sitter_libs_present(version_dir):
        code = (
            "from tree_sitter_language_pack import pack_with_config; "
            f"pack_with_config().prefetch({list(TREE_SITTER_LANGUAGES)!r})"
        )
        run([sys.executable, "-c", code])
        version_dir = _tree_sitter_version_dir()
        if not _tree_sitter_libs_present(version_dir):
            raise SystemExit(f"tree-sitter languages incomplete under {version_dir}")
    if TREE_SITTER_CACHE.exists():
        shutil.rmtree(TREE_SITTER_CACHE)
    target = TREE_SITTER_CACHE / version_dir.name
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(version_dir / "manifest.json", target / "manifest.json")
    for folder in ("libs", "ledger"):
        source = version_dir / folder
        if source.is_dir():
            shutil.copytree(source, target / folder)
    print(f"  collected tree-sitter cache <- {version_dir}", flush=True)
    return TREE_SITTER_CACHE


def build_installer() -> None:
    print("==> [5/5] electron-builder", flush=True)
    run(["pnpm", "-C", str(DESKTOP_DIR), "dist"])


def main() -> int:
    build_frontend()
    build_shell()
    prepare_tree_sitter_cache()
    build_sidecar()
    collect_hindsight()
    collect_tools()
    build_installer()
    print("==> desktop build done:", DIST / "packages", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
