"""F-003 配置管理测试：默认值、环境覆盖、热重载、权重校验。"""

from pathlib import Path

import pytest

from devprompt_ai.config import AppConfig

# mypy 的 dataclass_transform 不识别 pydantic-settings 注入的 _env_file 形参（生态已知限制），
# 故下文 AppConfig(_env_file=None) 均标注 type: ignore[call-arg]（计划代码 × mypy 冲突的最小修复）。


def test_validate_passes_on_defaults() -> None:
    AppConfig(_env_file=None).validate()  # type: ignore[call-arg]  # 不抛即过


def test_permission_policy_defaults_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    from devprompt_ai.domain.permissions import ApprovalMode

    default = AppConfig(_env_file=None).permission_policy()  # type: ignore[call-arg]
    assert default.mode is ApprovalMode.MANUAL
    assert default.allowlist == set()
    assert default.path_grants == set()

    monkeypatch.setenv("PERMISSION_MODE", "bypass")
    monkeypatch.setenv("PERMISSION_ALLOWLIST", "delegate:patcher, read_file")
    monkeypatch.setenv("PERMISSION_PATH_GRANTS", "src/")
    cfg = AppConfig(_env_file=None)  # type: ignore[call-arg]
    policy = cfg.permission_policy()
    assert policy.mode is ApprovalMode.BYPASS
    assert policy.allowlist == {"delegate:patcher", "read_file"}
    assert policy.path_grants == {"src/"}


def test_permission_policy_from_local_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from devprompt_ai.domain.permissions import ApprovalMode
    from devprompt_ai.memory.settings_store import write_process_settings

    settings_file = tmp_path / "settings.json"
    monkeypatch.setenv("DEVPROMPT_SETTINGS_FILE", str(settings_file))
    write_process_settings(
        {
            "permission_mode": "auto-safe",
            "permission_allowlist": "search",
            "permission_path_grants": "src/",
        }
    )
    cfg = AppConfig(_env_file=None)  # type: ignore[call-arg]
    policy = cfg.permission_policy()
    assert policy.mode is ApprovalMode.AUTO_SAFE
    assert policy.allowlist == {"search"}
    assert policy.path_grants == {"src/"}


# ---------- 本地设置加载链（T6-11：init > env > 本地设置 > .env > 默认值） ----------


def test_local_settings_merged_below_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """本地设置补默认缺口；环境变量仍优先于本地设置（MUST-19 修订后语义）。

    分段存储：模型段在 settings.json，流程段在 app_settings 表（F-604）。
    """
    import json

    from devprompt_ai.memory.settings_store import write_process_settings

    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps({"model_service": {"base_url": "https://from-file", "model_id": "file-model"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DEVPROMPT_SETTINGS_FILE", str(settings_file))
    monkeypatch.setenv("DEVPROMPT_SETTINGS_DB", str(tmp_path / "settings.db"))
    write_process_settings({"followup_soft_round_guard": 8})
    monkeypatch.setenv("LLM_BASE_URL", "https://from-env")

    cfg = AppConfig(_env_file=None)  # type: ignore[call-arg]
    assert cfg.llm_base_url == "https://from-env"  # env > 本地设置
    assert cfg.llm_model == "file-model"  # 本地设置 > 默认值
    assert cfg.followup_soft_round_guard == 8  # 流程参数经 app_settings 表生效


def test_local_process_settings_from_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """流程参数并入 settings.json 后进入加载链（JSON 值类型还原）。"""
    from devprompt_ai.memory.settings_store import write_process_settings

    monkeypatch.setenv("DEVPROMPT_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setenv("DEVPROMPT_SETTINGS_DB", "")
    write_process_settings({"telemetry": False, "followup_cost_budget": 12.5})

    cfg = AppConfig(_env_file=None)  # type: ignore[call-arg]
    assert cfg.telemetry is False
    assert cfg.followup_cost_budget == 12.5
