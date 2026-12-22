"""评测路由公共装配（与 obs_common.py 同构的薄壳工具）。"""

from __future__ import annotations

import asyncio

from fastapi import Request

from devprompt_ai.domain.errors import DevPromptError
from devprompt_ai.evals.registry import EvalModules, build_eval_modules
from devprompt_ai.interfaces.api.routes import get_service
from devprompt_ai.interfaces.api.runtime_routes import _request_id

_eval_lock = asyncio.Lock()


async def eval_modules() -> EvalModules:
    """懒加载评测模块；已注入则复用同一实例（与 obs_modules 同模式）。"""
    service = await get_service()
    modules = getattr(service, "evals", None)
    if isinstance(modules, EvalModules):
        return modules
    async with _eval_lock:
        modules = getattr(service, "evals", None)
        if isinstance(modules, EvalModules):
            return modules
        modules = build_eval_modules(service.config, getattr(service, "pool", None))
        service.evals = modules
        await modules.startup()
        return modules


def require_eval_enabled(module: EvalModules) -> EvalModules:
    if not getattr(module, "enabled", False):
        raise DevPromptError("评测模块未启用", code=7001, context={})
    return module


def request_id_of(request: Request) -> str:
    return _request_id(request, None)
