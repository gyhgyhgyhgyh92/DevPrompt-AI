"""Top-k 确定性重排（2026-12-04）。

模型 top5 已覆盖大部分目标，但常把类/组件下沉到成员、把短名排到长名前。
这里只做本地规则重排，不调 LLM、不增删候选、不改 k 之后的顺序。
"""

from __future__ import annotations

import re
from typing import Final

from devprompt_ai.common.text import split_identifier
from devprompt_ai.domain.models import Candidate
from devprompt_ai.domain.retrieval.candidates import expand_zh_en
from devprompt_ai.domain.retrieval.salience import path_weight

_TOP_K: Final = 5
_TYPE_DECL_NAMES: Final = frozenset({"types.ts", "types.tsx", "index.d.ts"})
_INTERNAL_REEXPORT_NAMES: Final = frozenset({"__init__.py"})


def _contains_identifier(sentence: str, name: str) -> bool:
    """原句是否以完整标识符出现该名称（区分大小写，$/_ 视为标识符字符）。"""
    if not name:
        return False
    pattern = rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])"
    return re.search(pattern, sentence) is not None


def _normalized_name(name: str) -> str:
    return "".join(split_identifier(name))


def _is_pascal_case(name: str) -> bool:
    return bool(name) and name[0].isupper()


def _basename(path: str) -> str:
    return path.replace("\\", "/").lower().rsplit("/", 1)[-1]


def _is_type_declaration(path: str) -> bool:
    basename = _basename(path)
    return basename.endswith(".d.ts") or basename in _TYPE_DECL_NAMES


def _is_internal_reexport(path: str) -> bool:
    return _basename(path) in _INTERNAL_REEXPORT_NAMES


def _is_private_basename(path: str) -> bool:
    return _basename(path).startswith("_")


def _path_rank(candidate: Candidate) -> tuple[bool, bool, bool, float]:
    """越小越优：非类型声明 > 非 __init__ > 非 _ 开头 > path_weight 高。"""
    return (
        _is_type_declaration(candidate.path),
        _is_internal_reexport(candidate.path),
        _is_private_basename(candidate.path),
        -path_weight(candidate.path),
    )


def _prefer_specific(indices: list[int], candidates: list[Candidate], order: list[int]) -> int:
    """多个命中里选更具体的：短名是另一名子串 → PascalCase → 原序靠前。"""
    names = {index: candidates[index].name for index in indices}
    substrings = [
        index
        for index in indices
        if any(
            len(names[index]) < len(names[other]) and names[index].lower() in names[other].lower()
            for other in indices
            if other != index
        )
    ]
    if substrings:
        return min(substrings, key=lambda index: (len(names[index]), order.index(index)))
    pascal = [index for index in indices if _is_pascal_case(names[index])]
    if pascal:
        return min(pascal, key=lambda index: (len(names[index]), order.index(index)))
    return min(indices, key=order.index)


def _same_name_best(indices: list[int], candidates: list[Candidate], order: list[int]) -> int:
    # 路径信号完全相同时保留模型原序（例如 React/Vue 同名组件，不能按路径长度硬选）。
    return min(
        indices,
        key=lambda index: (_path_rank(candidates[index]), order.index(index)),
    )


def rerank_top5(
    sentence: str,
    candidates: list[Candidate],
    order: list[int],
    *,
    k: int = _TOP_K,
) -> list[int]:
    """在模型 top-k 内按确定性信号重排；不增删候选，不改 k 之后的顺序。"""
    if len(order) < 2 or not sentence.strip():
        return order
    top = order[:k]
    rest = order[k:]

    # 规则 1：原句完全同名（区分大小写）
    exact = [index for index in top if _contains_identifier(sentence, candidates[index].name)]
    if exact:
        chosen = _prefer_specific(exact, candidates, top)
    else:
        # 规则 2：中文映射同名
        tokens = set(expand_zh_en(sentence))
        pairs = [
            (index, token)
            for index in top
            for token in tokens
            if _normalized_name(candidates[index].name) == token
        ]
        if not pairs:
            return order
        counts: dict[str, int] = {}
        for _, token in pairs:
            counts[token] = counts.get(token, 0) + 1
        # 只有“同一归一名的多个候选”（argument vs Argument）才用大小写精确优先；
        # 不同 token 的候选（state vs $reset）按原序/子串/Pascal 规则。
        exact_case = [
            index for index, token in pairs if counts[token] > 1 and candidates[index].name == token
        ]
        chosen = _prefer_specific(exact_case or [index for index, _ in pairs], candidates, top)

    # 规则 3：同名跨文件，优先实现文件/公开实现
    same_name = [index for index in top if candidates[index].name == candidates[chosen].name]
    if len(same_name) > 1:
        chosen = _same_name_best(same_name, candidates, top)

    if chosen == order[0]:
        return order
    return [chosen] + [index for index in top if index != chosen] + rest
