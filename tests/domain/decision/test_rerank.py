"""top5 确定性重排（2026-12-04）：精确同名、中文映射、短名子串、同名路径。"""

from devprompt_ai.domain.decision.rerank import rerank_top5
from devprompt_ai.domain.models import Candidate


def _cand(name: str, path: str) -> Candidate:
    return Candidate(name=name, path=path, line=1, score=1.0, source="symbol")


def test_exact_identifier_promotes_session() -> None:
    cands = [
        _cand("Session", "src/requests/sessions.py"),
        _cand("session", "src/requests/sessions.py"),
    ]

    assert rerank_top5("requests.session() 建的会话支持 with", cands, [0, 1]) == [1, 0]


def test_multiple_exact_prefers_class() -> None:
    cands = [
        _cand("getUri", "lib/core/Axios.js"),
        _cand("Axios", "lib/core/Axios.js"),
    ]

    assert rerank_top5("Axios 实例上要暴露 getUri 方法", cands, [0, 1]) == [1, 0]


def test_exact_prefers_shorter_component_name() -> None:
    path = "packages/ui/src/components/popover/popover.tsx"
    cands = [_cand("PopoverPanel", path), _cand("Popover", path)]

    assert rerank_top5("Popover 与 PopoverPanel 的区别", cands, [0, 1]) == [1, 0]


def test_chinese_mapping_promotes_menu() -> None:
    path = "packages/ui/src/components/menu/menu.tsx"
    cands = [_cand("MenuButton", path), _cand("Menu", path)]

    assert rerank_top5("菜单打开时按 ESC 关闭", cands, [0, 1]) == [1, 0]


def test_mapped_name_prefers_exact_case() -> None:
    cands = [
        _cand("Argument", "src/click/core.py"),
        _cand("argument", "src/click/decorators.py"),
    ]

    assert rerank_top5("参数默认值", cands, [0, 1]) == [1, 0]


def test_same_name_path_tie_keeps_model_order() -> None:
    react = _cand(
        "ComboboxOption",
        "packages/@headlessui-react/src/components/combobox/combobox.tsx",
    )
    vue = _cand(
        "ComboboxOption",
        "packages/@headlessui-vue/src/components/combobox/combobox.ts",
    )

    assert rerank_top5("ComboboxOption 选中后滚动到可视区域", [react, vue], [0, 1]) == [0, 1]


def test_mapped_different_tokens_keeps_model_order() -> None:
    reset = _cand("$reset", "packages/pinia/src/store.ts")
    state = _cand("state", "packages/pinia/src/store.ts")

    assert rerank_top5("表单 store 支持一键重置回初始状态", [reset, state], [0, 1]) == [0, 1]


def test_same_name_prefers_public_implementation() -> None:
    cands = [
        _cand("getchar", "src/click/_termui_impl.py"),
        _cand("getchar", "src/click/termui.py"),
    ]

    assert rerank_top5("getchar 读取按键", cands, [0, 1]) == [1, 0]


def test_same_name_prefers_implementation_over_type_decl() -> None:
    cands = [
        _cand("CancelToken", "index.d.ts"),
        _cand("CancelToken", "lib/cancel/CancelToken.js"),
    ]

    assert rerank_top5("CancelToken 取消请求", cands, [0, 1]) == [1, 0]


def test_no_signal_keeps_order() -> None:
    cands = [_cand("foo", "a.py"), _cand("bar", "b.py")]

    assert rerank_top5("完全无关的需求", cands, [0, 1]) == [0, 1]


def test_only_reorders_top5() -> None:
    cands = [
        _cand("A", "a.py"),
        _cand("session", "src/sessions.py"),
        _cand("B", "b.py"),
        _cand("C", "c.py"),
        _cand("D", "d.py"),
        _cand("E", "e.py"),
    ]
    order = [0, 1, 2, 3, 4, 5]

    reranked = rerank_top5("session 复用", cands, order)

    assert reranked == [1, 0, 2, 3, 4, 5]
    assert reranked[5:] == order[5:]


def test_candidate_outside_top5_is_not_promoted() -> None:
    cands = [
        _cand("A", "a.py"),
        _cand("session", "src/sessions.py"),
    ]
    order = [0, 1]

    assert rerank_top5("session 复用", cands, order, k=1) == order


def test_short_order_is_unchanged() -> None:
    cands = [_cand("session", "src/sessions.py")]

    assert rerank_top5("session 复用", cands, [0]) == [0]
