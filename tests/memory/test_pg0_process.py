"""pg0 生命周期（2026-12-03）：同名实例已运行时复用，而不是让整站 500。

背景：Ctrl+C 被强杀时 atexit 不会执行，pg0 实例会留在后台；下一次启动
`Pg0.start()` 抛 Pg0AlreadyRunningError，若直接冒泡，build_default 失败，
除 /health 外所有接口 500。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from devprompt_ai.memory.pg0_process import Pg0Config, Pg0Process, resolve_password

_URI = "postgresql://devprompt:devprompt@127.0.0.1:5433/devprompt"


class _RunningPg0:
    """start() 失败但实例在跑（Windows 下 pg0.exe 把提示写 stdout，包装层读不到）。"""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.stopped = False

    def start(self) -> Any:
        from pg0 import Pg0Error

        raise Pg0Error("pg0 command failed with code 5")

    @property
    def uri(self) -> str:
        return _URI

    def stop(self) -> None:
        self.stopped = True


class _ColdPg0(_RunningPg0):
    def start(self) -> Any:
        return SimpleNamespace(uri=_URI)


class _BrokenPg0(_RunningPg0):
    """start 失败且实例确实没在跑：错误必须原样抛出，不能假装成功。"""

    @property
    def uri(self) -> Any:
        return None


def test_reuses_instance_left_by_killed_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pg0.Pg0", _RunningPg0)
    process = Pg0Process(Pg0Config(data_dir="D:/tmp/pg"))

    assert process.start() == _URI


def test_cold_start_returns_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pg0.Pg0", _ColdPg0)
    process = Pg0Process(Pg0Config(data_dir="D:/tmp/pg"))

    assert process.start() == _URI


def test_reraises_when_instance_is_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
    from pg0 import Pg0Error

    monkeypatch.setattr("pg0.Pg0", _BrokenPg0)

    with pytest.raises(Pg0Error):
        Pg0Process(Pg0Config(data_dir="D:/tmp/pg")).start()


def test_external_dsn_skips_pg0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEVPROMPT_DATABASE_URL", _URI)

    def _boom(**kwargs: Any) -> Any:
        raise AssertionError("设置了外部 DSN 就不该起 pg0")

    monkeypatch.setattr("pg0.Pg0", _boom)
    process = Pg0Process(Pg0Config(data_dir="D:/tmp/pg"))

    assert process.start() == _URI


def test_resolve_password_generates_once(tmp_path: Any) -> None:
    data_dir = str(tmp_path / "pg")

    first = resolve_password(data_dir)
    second = resolve_password(data_dir)

    assert first == second
    assert len(first) >= 20
    assert (tmp_path / "pg.password").read_text(encoding="utf-8").strip() == first


def test_resolve_password_keeps_legacy_install(tmp_path: Any) -> None:
    data_dir = tmp_path / "pg"
    data_dir.mkdir()
    (data_dir / "PG_VERSION").write_text("18", encoding="utf-8")

    assert resolve_password(str(data_dir)) == "devprompt"


def test_resolve_password_prefers_saved_value(tmp_path: Any) -> None:
    data_dir = tmp_path / "pg"
    data_dir.mkdir()
    (data_dir / "PG_VERSION").write_text("18", encoding="utf-8")
    (tmp_path / "pg.password").write_text("chosen", encoding="utf-8")

    assert resolve_password(str(data_dir)) == "chosen"
