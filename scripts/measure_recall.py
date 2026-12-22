"""F-801 第一段召回率实测（离线，不调任何外部 API）。

用法：uv run python scripts/measure_recall.py [--manifest ...] [--out ...] [--cases-root ...]
输出：report-<日期>.json（机器可读）+ report-<日期>.md（人读报告）

测量链路直接使用 src 的 LocalCommandRunner + SymbolTableProvider（计划 §8.2 原始形态）；
.tsx 映射与路径归一已由 build_ctags_args / SymbolTableProvider 负责，脚本层零补偿。
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from devprompt_ai.config import AppConfig
from devprompt_ai.domain.models import Symbol, VectorHit
from devprompt_ai.domain.retrieval.candidates import build_candidates, reorder_by_lexicon
from devprompt_ai.domain.retrieval.vector_recall import merge_vector_candidates
from devprompt_ai.harness.embeddings import EmbeddingClient
from devprompt_ai.harness.process import LocalCommandRunner, SymbolTableProvider
from devprompt_ai.harness.symbol_index import build_symbol_card, symbol_key


@dataclass(frozen=True, slots=True)
class Case:
    case_id: str
    sentence: str
    expected_symbol: str
    expected_path: str


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    sentence: str
    expected_symbol: str
    expected_path: str
    hit: bool
    candidate_count: int
    matched_rank: int | None
    top5: list[str]


@dataclass(frozen=True, slots=True)
class RepoResult:
    repo_id: str
    symbol_total: int
    small_repo: bool
    results: list[CaseResult]
    vector_ready: bool = False

    @property
    def hits(self) -> int:
        return sum(1 for r in self.results if r.hit)

    @property
    def recall(self) -> float:
        return self.hits / len(self.results) if self.results else 0.0


class VectorIndex:
    """评测用内存向量索引：只验证「符号卡 + bge-m3」的召回质量，不启 PG。"""

    def __init__(
        self,
        symbols: list[Symbol],
        vectors: list[list[float]],
        embedder: EmbeddingClient,
    ) -> None:
        self._entries = list(zip(symbols, vectors, strict=True))
        self._embedder = embedder

    async def search(
        self, sentence: str, *, limit: int = 20, min_score: float = 0.35
    ) -> list[VectorHit]:
        query = await self._embedder.embed_one(sentence)
        if query is None or not self._entries:
            return []
        scored = sorted(
            (
                (sum(a * b for a, b in zip(query, vector, strict=True)), symbol)
                for symbol, vector in self._entries
            ),
            key=lambda pair: pair[0],
            reverse=True,
        )
        filtered = [(score, symbol) for score, symbol in scored if score >= min_score]
        return [
            VectorHit(
                source_id=symbol_key(symbol),
                text=build_symbol_card(symbol),
                score=float(score),
                meta={
                    "name": symbol.name,
                    "path": symbol.path,
                    "line": symbol.line,
                    "kind": symbol.kind,
                    "signature": symbol.signature,
                },
            )
            for score, symbol in filtered[:limit]
        ]


async def build_vector_index(
    symbols: list[Symbol], embedder: EmbeddingClient, max_symbols: int
) -> VectorIndex | None:
    capped = symbols[: max(1, max_symbols)]
    by_path: dict[str, list[str]] = {}
    for symbol in capped:
        by_path.setdefault(symbol.path, []).append(symbol.name)
    cards = [build_symbol_card(symbol, by_path[symbol.path]) for symbol in capped]
    vectors = await embedder.embed_texts(cards)
    if vectors is None:
        return None
    return VectorIndex(capped, vectors, embedder)


def _load_cases(repo_dir: Path) -> list[Case]:
    cases: list[Case] = []
    with open(repo_dir / "cases.jsonl", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            cases.append(
                Case(obj["id"], obj["sentence"], obj["expected_symbol"], obj["expected_path"])
            )
    return cases


async def measure_repo(
    repo: dict[str, object],
    provider: SymbolTableProvider,
    cases_root: Path,
    *,
    embedder: EmbeddingClient | None = None,
    max_symbols: int = 30000,
    min_score: float = 0.35,
) -> RepoResult:
    root = str(repo["path"])
    repo_id = str(repo["id"])
    table = await provider.get(root)
    symbols = table.symbols
    small = bool(repo.get("small", False)) or len(symbols) < 25
    cases = await asyncio.to_thread(_load_cases, cases_root / repo_id)
    vector_index = (
        await build_vector_index(symbols, embedder, max_symbols) if embedder is not None else None
    )
    results: list[CaseResult] = []
    for case in cases:
        cand = build_candidates(case.sentence, symbols)
        candidates = cand.candidates
        if vector_index is not None:
            hits = await vector_index.search(case.sentence, min_score=min_score)
            merged, vector_rank, _added = merge_vector_candidates(candidates, hits)
            candidates = reorder_by_lexicon(merged, case.sentence, vector_rank=vector_rank)[:50]
        hit_rank: int | None = None
        for i, c in enumerate(candidates):
            if c.name == case.expected_symbol and c.path == case.expected_path:
                hit_rank = i
                break
        results.append(
            CaseResult(
                case_id=case.case_id,
                sentence=case.sentence,
                expected_symbol=case.expected_symbol,
                expected_path=case.expected_path,
                hit=hit_rank is not None,
                candidate_count=len(candidates),
                matched_rank=hit_rank,
                top5=[f"{c.name}@{c.path}" for c in candidates[:5]],
            )
        )
    return RepoResult(
        repo_id=repo_id,
        symbol_total=len(symbols),
        small_repo=small,
        results=results,
        vector_ready=vector_index is not None,
    )


def _report_md(repos: list[RepoResult], out: Path, corpus: str) -> Path:
    total_cases = sum(len(r.results) for r in repos)
    total_hits = sum(r.hits for r in repos)
    lines = [
        "# F-801 第一段 * 候选集召回率实测报告",
        "",
        f"- 日期：{date.today().isoformat()}　仓库数：{len(repos)}　样本数：{total_cases}",
        (
            f"- **总召回率：{total_hits}/{total_cases} = {total_hits / total_cases:.1%}**"
            "（通过线 ≥80%）"
        ),
        "",
    ]
    if corpus == "mock":
        lines += [
            "## [!] 语料声明（mock 占位）",
            "",
            (
                "> **本报告基于 eval/recall 的 mock 占位语料（5 合成仓库），"
                "仅证明测量链路与报告渲染正确；不作为 MUST-25 生死线判定依据；"
                "生死线判定待真实仓库语料接入后重测（README 标注规范）。**"
            ),
            "",
        ]
    lines += [
        "| 仓库 | 符号总数 | <25 标注 | 命中 | 召回率 |",
        "|---|---|---|---|---|",
    ]
    for r in repos:
        flag = "[!] 是" if r.small_repo else "否"
        hits = f"{r.hits}/{len(r.results)}"
        lines.append(f"| {r.repo_id} | {r.symbol_total} | {flag} | {hits} | {r.recall:.1%} |")
    small_repos = [r for r in repos if r.small_repo]
    if small_repos:
        lines += ["", "## 小仓库警告", ""]
        small_hits = sum(x.hits for x in small_repos)
        small_cases = sum(len(x.results) for x in small_repos)
        for r in small_repos:
            lines.append(
                f"- {r.repo_id}（{r.symbol_total} 符号）：召回率虚高，"
                f"小仓合计单独统计为 {small_hits}/{small_cases}"
            )
    misses = [(r, c) for r in repos for c in r.results if not c.hit]
    if misses:
        lines += ["", "## 失败案例（逐条）", ""]
        for r, c in misses[:20]:
            lines.append(f"- [{r.repo_id}/{c.case_id}] 原句：{c.sentence}")
            lines.append(
                f"  - 期望：{c.expected_symbol}@{c.expected_path} 未入候选；"
                f"top5：{'; '.join(c.top5)}"
            )
    passed = total_hits / total_cases >= 0.8
    verdict = (
        "[OK] 达标，可进入阶段四"
        if passed
        else (
            "[X] 未达标：检索层必须重做（放宽匹配 / 加入相似度排序 / 分层召回），"
            "不得进入阶段四（MUST-25）"
        )
    )
    lines += ["", "## 结论", "", f"- {verdict}"]
    report = out / f"report-{date.today().isoformat()}.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def _write_report_files(
    payload: dict[str, object], repos: list[RepoResult], out_dir: Path, corpus: str
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"report-{date.today().isoformat()}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return _report_md(repos, out_dir, corpus)


async def main_async(
    manifest_path: Path,
    out_dir: Path,
    cases_root: Path,
    *,
    embedder: EmbeddingClient | None = None,
    max_symbols: int = 30000,
    min_score: float = 0.35,
    only: set[str] | None = None,
) -> int:
    raw = await asyncio.to_thread(manifest_path.read_text, encoding="utf-8")
    manifest = json.loads(raw)
    selected = [repo for repo in manifest["repos"] if not only or str(repo.get("id", "")) in only]
    if not selected:
        print(f"没有匹配的仓库：{sorted(only or [])}")
        return 2
    provider = SymbolTableProvider(LocalCommandRunner())
    repos: list[RepoResult] = []
    for repo in selected:
        repos.append(
            await measure_repo(
                repo,
                provider,
                cases_root,
                embedder=embedder,
                max_symbols=max_symbols,
                min_score=min_score,
            )
        )
    total_cases = sum(len(r.results) for r in repos)
    total_hits = sum(r.hits for r in repos)
    recall = total_hits / total_cases if total_cases else 0.0
    corpus = "mock" if all(bool(r.get("mock", False)) for r in selected) else "real"
    if embedder is not None and any(not r.vector_ready for r in repos):
        failed = [r.repo_id for r in repos if not r.vector_ready]
        print(
            f"向量索引构建失败（{', '.join(failed)}）：嵌入调用失败或冷却，"
            "已中止且不写报告（避免词法结果被标成 vector）",
            flush=True,
        )
        await embedder.aclose()
        return 3

    payload: dict[str, object] = {
        "date": date.today().isoformat(),
        "corpus": corpus,
        "mode": "vector" if embedder is not None else "lexical",
        "embedding_model": embedder.model if embedder is not None else "",
        "min_score": min_score,
        "recall": recall,
        "passed": recall >= 0.8,
        "repos": [
            {
                "id": r.repo_id,
                "symbol_total": r.symbol_total,
                "small": r.small_repo,
                "vector_ready": r.vector_ready,
                "hits": r.hits,
                "cases": len(r.results),
                "details": [
                    {
                        "id": c.case_id,
                        "hit": c.hit,
                        "rank": c.matched_rank,
                        "sentence": c.sentence,
                        "top5": c.top5,
                    }
                    for c in r.results
                ],
            }
            for r in repos
        ],
    }
    md_path = await asyncio.to_thread(_write_report_files, payload, repos, out_dir, corpus)
    status = "通过" if payload["passed"] else "未通过"
    mode = payload["mode"]
    print(
        f"召回率 {total_hits}/{total_cases} = {recall:.1%}"
        f"（{status}；mode={mode}；corpus={corpus}）"
    )
    print(f"报告：{md_path}")
    if embedder is not None:
        await embedder.aclose()
    return 0 if payload["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="F-801 第一段召回率实测（离线）")
    parser.add_argument("--manifest", default="eval/recall/manifest.json")
    parser.add_argument("--out", default="eval/recall")
    parser.add_argument("--cases-root", default="eval/recall")
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        help="只评测指定仓库 id（可重复）；默认全部",
    )
    parser.add_argument(
        "--vector",
        action="store_true",
        help="启用符号卡向量召回（需 EMBEDDING_* 或下面三个 CLI 参数）",
    )
    parser.add_argument("--embedding-base-url", default="")
    parser.add_argument("--embedding-api-key", default="")
    parser.add_argument("--embedding-model", default="")
    parser.add_argument("--embedding-dim", type=int, default=0)
    parser.add_argument("--vector-max-symbols", type=int, default=30000)
    parser.add_argument("--min-score", type=float, default=0.35)
    args = parser.parse_args()

    embedder: EmbeddingClient | None = None
    if args.vector:
        cfg = AppConfig()
        updates: dict[str, object] = {}
        if args.embedding_base_url:
            updates["embedding_base_url"] = args.embedding_base_url
        if args.embedding_api_key:
            updates["embedding_api_key"] = args.embedding_api_key
        if args.embedding_model:
            updates["embedding_model"] = args.embedding_model
        if args.embedding_dim > 0:
            updates["embedding_dim"] = args.embedding_dim
        if updates:
            cfg = cfg.model_copy(update=updates)
        embedder = EmbeddingClient(cfg)
        if not embedder.available:
            print(
                "嵌入未配置：请提供 --embedding-base-url/--embedding-api-key/"
                "--embedding-model，或在 .env 设置 EMBEDDING_*"
            )
            return 2

    return asyncio.run(
        main_async(
            Path(args.manifest),
            Path(args.out),
            Path(args.cases_root),
            embedder=embedder,
            max_symbols=args.vector_max_symbols,
            min_score=args.min_score,
            only=set(args.repo) or None,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
