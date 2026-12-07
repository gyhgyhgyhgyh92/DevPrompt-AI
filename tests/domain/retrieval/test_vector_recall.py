"""向量候选合并、三路 RRF 与历史示例渲染（纯函数）。"""

from __future__ import annotations

from devprompt_ai.domain.models import Candidate, VectorHit
from devprompt_ai.domain.retrieval.candidates import reorder_by_lexicon
from devprompt_ai.domain.retrieval.vector_recall import (
    merge_vector_candidates,
    render_history_examples,
)


def _candidate(name: str, path: str, score: float) -> Candidate:
    return Candidate(name=name, path=path, line=1, score=score, source="symbol")


def _hit(name: str, path: str, score: float) -> VectorHit:
    return VectorHit(
        source_id=f"{path}#{name}",
        text=name,
        score=score,
        meta={"name": name, "path": path, "line": 10, "signature": "()"},
    )


def test_merge_keeps_lexical_and_appends_new() -> None:
    lexical = [_candidate("Alpha", "src/a.ts", 10.0), _candidate("Beta", "src/b.ts", 9.0)]
    hits = [_hit("Alpha", "src/a.ts", 0.9), _hit("Gamma", "src/c.ts", 0.8)]

    merged, vector_rank, added = merge_vector_candidates(lexical, hits)

    assert added == 1
    assert [item.name for item in merged] == ["Alpha", "Beta", "Gamma"]
    assert vector_rank == [0, 2]
    assert merged[2].source == "vector"
    assert merged[2].signature == "()"


def test_merge_dedupes_repeated_hits() -> None:
    lexical = [_candidate("Alpha", "src/a.ts", 10.0)]
    hits = [_hit("Alpha", "src/a.ts", 0.9), _hit("Alpha", "src/a.ts", 0.8)]

    merged, vector_rank, added = merge_vector_candidates(lexical, hits)

    assert added == 0
    assert len(merged) == 1
    assert vector_rank == [0]


def test_vector_rank_changes_order() -> None:
    lexical = [_candidate("Alpha", "src/a.ts", 10.0), _candidate("Beta", "src/b.ts", 9.0)]

    ordered = reorder_by_lexicon(lexical, "no lexical hit", vector_rank=[1])

    assert [item.name for item in ordered] == ["Beta", "Alpha"]


def test_render_history_examples_respects_budget() -> None:
    hits = [
        VectorHit(
            source_id="t1",
            text="需求",
            score=0.9,
            meta={
                "sentence": "把按钮改成橙色",
                "turn_index": 1,
                "title": "按钮主题调整",
                "body_excerpt": "修改 colorPrimary",
            },
        )
    ]

    block = render_history_examples(hits)

    assert "第2轮" in block
    assert "按钮主题调整" in block
    assert "修改 colorPrimary" in block
