"""F-604 设置持久化（T6-11 后端）：**全部落 0600 settings.json**。

2026-11-30 重构：流程参数原本存 SQLite ``app_settings`` 表，现并入同一 JSON 文件的
``process`` 段。原因是 ``load_local_settings()`` 由 pydantic-settings 的同步
``__call__`` 调用（``config.py``），无法等待 PostgreSQL 连接；为几十个标量配置把整条
配置加载链改成异步，代价远超收益。密钥与非密钥同处一个 0600 文件，边界不变。

AppConfig 加载链：init > 环境变量 > 本地设置（本模块） > .env > 默认值——
环境变量优先，本地设置兜底。

同一文件还承载多模型注册表（F-604）：`models`（条目列表）+ `active_model_id`
（当前生效条目）——各条目 api_key 与 model_service 同处 0600 文件，密钥边界不变；
`model_service` 段仍是 AppConfig 的唯一取值来源（激活条目由 service 层镜像写入）。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from devprompt_ai.domain.model_migration import (
    attach_providers,
    join_providers,
    normalize_providers,
    normalize_registry,
    split_registry,
)

_DEFAULT_SETTINGS_FILE = "~/.devprompt-ai/settings.json"
_FILE_PERMISSIONS = 0o600

# 多模型注册表在 settings.json 中的键（F-604：模型列表 + 当前生效条目 id）
_REGISTRY_KEY = "models"
_ACTIVE_KEY = "active_model_id"
# 供应商配置段（2026-10-18 供应商中心化重构）：端点与密钥只存一份，条目按 provider_id 引用
_PROVIDERS_KEY = "providers"


class SettingsStoreError(RuntimeError):
    """设置落盘失败（本地设置被禁用 / 磁盘不可写）。"""


def _settings_file_path() -> Path | None:
    raw = os.environ.get("DEVPROMPT_SETTINGS_FILE", _DEFAULT_SETTINGS_FILE)
    return Path(raw).expanduser() if raw else None


def _read_doc() -> dict[str, Any]:
    """读 settings.json 全文；文件缺失/损坏/非对象静默返回 {}（调用方按需兜底）。"""
    path = _settings_file_path()
    if path is None or not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_doc(doc: dict[str, Any], disabled_message: str) -> None:
    """原子替换写 settings.json 全文并强制 0600（tempfile + replace，避免半成品文件）。"""
    path = _settings_file_path()
    if path is None:
        raise SettingsStoreError(disabled_message)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except OSError as exc:
        Path(tmp_name).unlink(missing_ok=True)
        raise SettingsStoreError(f"设置文件写入失败：{exc}") from exc
    os.chmod(path, _FILE_PERMISSIONS)


def read_model_settings() -> dict[str, Any]:
    """读 settings.json 的 model_service 段；缺失/损坏静默返回 {}（默认值兜底）。"""
    section = _read_doc().get("model_service")
    return dict(section) if isinstance(section, dict) else {}


def write_model_settings(values: dict[str, Any]) -> None:
    """合并写 settings.json 的 model_service 段（None 值不覆盖既有值；原子替换 + 0600）。"""
    doc = _read_doc()
    section = dict(doc.get("model_service") or {})
    section.update({k: v for k, v in values.items() if v is not None})
    doc["model_service"] = section
    _write_doc(doc, "设置文件已禁用（DEVPROMPT_SETTINGS_FILE 为空），无法写模型配置")


def read_model_registry() -> dict[str, Any]:
    """读 settings.json 的模型注册表：返回 ``{"providers": [...], "models": [...],
    "active_model_id": str}``。

    **读时归一化 + 旧格式迁移**（2026-09-17 条目迁移；2026-10-18 供应商中心化）：
    旧格式条目（自带 ``provider``/``base_url``/``api_key``、无 ``provider_id``）由
    `attach_providers` 按端点归并进供应商段——**密钥不丢**，无需迁移脚本。
    归一化**永不抛异常**：数据文件由用户手工编辑也可能出错，读取失败不该让配置丢失。

    返回的 ``models`` 是**展平条目**（补回了 ``provider``/``base_url``/``api_key``），
    让 `service` 等内部消费方无需感知供应商段的存在。

    缺失/损坏静默返回空表（列表展示降级为空，不影响 model_service 生效配置）。
    """
    doc = _read_doc()
    providers = normalize_providers(doc.get(_PROVIDERS_KEY))
    raw_models = doc.get(_REGISTRY_KEY)
    seeded = (
        [dict(m) for m in raw_models if isinstance(m, dict)] if isinstance(raw_models, list) else []
    )
    # 先定 provider_id 与 provider（能力兜底要用），再归一化，最后展平端点与密钥
    models, providers = attach_providers(seeded, providers)
    models = normalize_registry(models)
    models = join_providers(models, providers)
    active = doc.get(_ACTIVE_KEY)
    active_id = active if isinstance(active, str) else ""
    # 激活位指向已被删除的条目时回落为空，避免上层拿到悬空引用
    if active_id and not any(str(item.get("id")) == active_id for item in models):
        active_id = ""
    return {"providers": providers, "models": models, "active_model_id": active_id}


def write_model_registry(
    models: list[dict[str, Any]],
    active_model_id: str | None,
    providers: list[dict[str, Any]] | None = None,
) -> None:
    """整表写注册表：``models`` 全量替换；``active_model_id`` None 不覆盖既有值。

    ``providers`` 为**权威供应商列表**（None = 按条目端点派生，兼容旧调用方）：
    显式给出时未出现的记录一并删除，其条目随 ``models`` 整表替换消失（级联删除）；
    刚配好、还没勾选任何模型的供应商记录在列表里，故保留。

    写入前统一经 :func:`normalize_registry` 归一化 + :func:`split_registry` 拆分——
    「读时补、写时全」，落盘条目只存 ``provider_id`` 引用。

    与 ``write_model_settings`` 共用同一原子替换 + 0600 实现（MUST-19：密钥唯一落盘处不变）。
    """
    doc = _read_doc()
    existing = normalize_providers(doc.get(_PROVIDERS_KEY))
    entries, records = split_registry(normalize_registry(models), providers, existing)
    doc[_PROVIDERS_KEY] = records
    doc[_REGISTRY_KEY] = entries
    if active_model_id is not None:
        doc[_ACTIVE_KEY] = active_model_id
    _write_doc(doc, "设置文件已禁用（DEVPROMPT_SETTINGS_FILE 为空），无法写模型注册表")


def read_mcp_servers() -> list[dict[str, Any]]:
    """读 settings.json 的 mcp_servers 段（含 env/headers 明文，调用方负责脱敏）。"""
    section = _read_doc().get("mcp_servers")
    if not isinstance(section, list):
        return []
    return [dict(item) for item in section if isinstance(item, dict)]


def write_mcp_servers(servers: list[dict[str, Any]]) -> None:
    """整表替换写 mcp_servers 段（0600；与 provider_configs 同处密钥文件）。"""
    doc = _read_doc()
    doc["mcp_servers"] = servers
    _write_doc(doc, "设置文件已禁用（DEVPROMPT_SETTINGS_FILE 为空），无法写 MCP 配置")


def read_process_settings() -> dict[str, Any]:
    """读 settings.json 的 process 段；缺失/损坏静默返回 {}（默认值兜底）。"""
    section = _read_doc().get("process")
    return dict(section) if isinstance(section, dict) else {}


def write_process_settings(values: dict[str, Any]) -> None:
    """合并写 settings.json 的 process 段（None 值不覆盖既有值；原子替换 + 0600）。"""
    doc = _read_doc()
    section = dict(doc.get("process") or {})
    section.update({k: v for k, v in values.items() if v is not None})
    doc["process"] = section
    _write_doc(doc, "设置文件已禁用（DEVPROMPT_SETTINGS_FILE 为空），无法写流程参数")


def load_local_settings() -> dict[str, Any]:
    """AppConfig 本地设置合并源（config.py 调用；任何缺失静默跳过，环境变量仍可覆盖）。"""
    return {"model_service": read_model_settings(), "process": read_process_settings()}
