"""评测指纹（含文件 I/O 的摘要计算）：Prompt 模板、Skill 臂、证据 fixture、数据集摘要。"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

_PKG_ROOT = Path(__file__).resolve().parents[1]

#: Prompt 指纹覆盖的模板源文件（相对 devprompt_ai 包根）
_PROMPT_FILES: tuple[str, ...] = (
    "decision/prompts.py",
    "domain/generate/templates/b_standard.py",
    "domain/generate/templates/reply.py",
    "common/i18n.py",
)


def prompt_digest() -> str:
    """源码状态下的 Prompt 指纹：任一模板文件内容变化即变化。"""
    hasher = hashlib.sha256()
    for rel in _PROMPT_FILES:
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        try:
            hasher.update((_PKG_ROOT / rel).read_bytes())
        except OSError:
            hasher.update(b"<missing>")
        hasher.update(b"\0")
    return hasher.hexdigest()[:16]


def skill_arm_digest(skill_roots: Sequence[str]) -> str:
    """Skill 臂指纹：给定目录集合下所有 SKILL.md 的路径与内容摘要；空集返回空串。"""
    hasher = hashlib.sha256()
    found = False
    for root in sorted({str(r) for r in skill_roots if str(r).strip()}):
        directory = Path(root)
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("SKILL.md")):
            try:
                data = path.read_bytes()
            except OSError:
                continue
            found = True
            rel = path.relative_to(directory).as_posix()
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(data)
            hasher.update(b"\0")
    return hasher.hexdigest()[:16] if found else ""


def fixture_digest(paths: Sequence[str]) -> str:
    """给定 fixture/报告文件的路径与内容摘要；列表为空返回空串。"""
    hasher = hashlib.sha256()
    for raw in sorted({str(p) for p in paths if str(p).strip()}):
        path = Path(raw)
        hasher.update(path.name.encode("utf-8"))
        hasher.update(b"\0")
        try:
            hasher.update(path.read_bytes())
        except OSError:
            hasher.update(b"<missing>")
        hasher.update(b"\0")
    return hasher.hexdigest()[:16] if paths else ""


_IGNORED_TREE_PARTS = frozenset(
    {".git", "node_modules", "__pycache__", ".venv", "dist", "build", ".pytest_cache"}
)


def fixture_tree_digest(roots: Sequence[str]) -> str:
    """Bounded manifest digest of fixture repos (relative path + size + content sha256)."""
    hasher = hashlib.sha256()
    found = False
    for raw in sorted({str(r) for r in roots if str(r).strip()}):
        root = Path(raw)
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            try:
                rel_parts = path.relative_to(root).parts
            except ValueError:
                continue
            if any(part in _IGNORED_TREE_PARTS for part in rel_parts):
                continue
            if not path.is_file():
                continue
            try:
                stat = path.stat()
                content_hasher = hashlib.sha256()
                with path.open("rb") as handle:
                    while chunk := handle.read(65536):
                        content_hasher.update(chunk)
            except OSError:
                continue
            found = True
            rel = "/".join(rel_parts)
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\x00")
            hasher.update(f"{stat.st_size}:{content_hasher.hexdigest()}".encode("ascii"))
            hasher.update(b"\x00")
    return hasher.hexdigest()[:16] if found else ""


def render_skill_digest(
    sentence: str, skill_roots: Sequence[str], *, top_n: int = 3, max_chars: int = 4000
) -> str:
    """按生产同款匹配函数复算某句实际注入的 skill block 摘要（不触网、不写库）。"""
    if not skill_roots:
        return ""
    # 延迟 import：避免模块加载即拉起 harness 的较重依赖
    from devprompt_ai.domain.skills.matching import fit_skills, rank_skills, render_skills
    from devprompt_ai.harness.skills import loader

    metas = loader.scan(list(skill_roots))
    ranked = rank_skills(metas, sentence, "code", limit=max(1, top_n))
    if not ranked:
        return ""
    picked = [loader.load_body(meta) for _score, meta in ranked]
    kept, _truncated = fit_skills(picked, max_chars)
    rendered = render_skills(kept)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16] if rendered else ""
