"""业务库 DDL（PostgreSQL，2026-11-30 重构）：替代 ``memory/schema.py`` 与各 store 内嵌 DDL。

两条翻译取舍，写在这里免得下次重猜：

1. **时间列继续用 ISO8601 文本**（``TEXT``），不用 ``timestamptz``。全仓库的
   ``_now()`` / ``strftime`` 产出同一种字符串格式，改动成本最低；换成 timestamptz
   会让每个 store 的序列化与比较语义一起变，收益却只是省几个字节。
   需要「当前时间」的 SQL 一律用 :data:`NOW_SQL`，格式与 Python 侧完全一致。
2. **只有需要查询的 JSON 列改 ``jsonb``**（``forge_sessions.payload``、
   ``trace_events.attributes_json``）。asyncpg 默认把 jsonb 映射成 ``str``，
   与现有 ``json.dumps`` / ``json.loads`` 代码零冲突；纯归档型 JSON 保持 ``TEXT``。

``project_notes`` 不再建表：其内容全量迁入 Hindsight（见 memory/pg/migrate_from_sqlite.py）。
"""

from __future__ import annotations

import logging

import asyncpg

logger = logging.getLogger(__name__)

#: 与 Python 侧 ``datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%fZ")`` 等价。
NOW_SQL = """to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')"""

#: 结构版本：DDL 有破坏性变更时递增，供迁移脚本判断。
SCHEMA_VERSION = 1

SESSIONS_DDL = f"""
CREATE TABLE IF NOT EXISTS forge_sessions (
  session_id TEXT PRIMARY KEY,
  user_id    TEXT NOT NULL,
  state      TEXT NOT NULL,
  version    BIGINT NOT NULL DEFAULT 0,
  payload    JSONB NOT NULL,
  updated_at TEXT NOT NULL DEFAULT ({NOW_SQL})
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON forge_sessions (user_id);
-- SQLite 版靠 json_extract + json_valid 部分索引兜住畸形 payload；jsonb 列本身就
-- 拒绝非法 JSON，故直接对表达式建索引即可。
CREATE INDEX IF NOT EXISTS idx_sessions_project
  ON forge_sessions ((payload->>'project_root'));
"""

TURNS_DDL = f"""
CREATE TABLE IF NOT EXISTS forge_turns (
  turn_id             TEXT PRIMARY KEY,
  session_id          TEXT NOT NULL,
  turn_index          INTEGER NOT NULL,
  state               TEXT NOT NULL,
  input               TEXT NOT NULL,
  facts_json          TEXT NOT NULL DEFAULT '[]',
  clarifications_json TEXT NOT NULL DEFAULT '{{}}',
  output_json         TEXT NOT NULL DEFAULT '[]',
  summary_json        TEXT NOT NULL DEFAULT '{{}}',
  usage_json          TEXT NOT NULL DEFAULT '{{}}',
  created_at          TEXT NOT NULL DEFAULT ({NOW_SQL})
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_session_index ON forge_turns (session_id, turn_index);
"""

#: 流程参数已并入 0600 ``settings.json``（见 memory/settings_store.py）：配置读取由同步
#: 的 pydantic-settings ``__call__`` 触发，无法在这里等待数据库连接，故不建此表。

QUARANTINE_DDL = f"""
CREATE TABLE IF NOT EXISTS forge_quarantine (
  id         BIGSERIAL PRIMARY KEY,
  table_name TEXT NOT NULL,
  row_json   TEXT NOT NULL,
  reason     TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT ({NOW_SQL})
);
"""

MODEL_CATALOG_DDL = f"""
CREATE TABLE IF NOT EXISTS model_catalog (
  provider_key TEXT NOT NULL,
  base_url     TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  fetched_at   TEXT NOT NULL DEFAULT ({NOW_SQL}),
  PRIMARY KEY (provider_key, base_url)
);
"""

RUNS_DDL = f"""
CREATE TABLE IF NOT EXISTS runs (
  run_id        TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL,
  turn_index    INTEGER NOT NULL,
  status        TEXT NOT NULL,
  stop_reason   TEXT NOT NULL DEFAULT '',
  request_id    TEXT NOT NULL DEFAULT '',
  model_id      TEXT NOT NULL DEFAULT '',
  error_code    INTEGER,
  error_message TEXT NOT NULL DEFAULT '',
  started_at    TEXT NOT NULL DEFAULT ({NOW_SQL}),
  ended_at      TEXT,
  snapshot_json TEXT NOT NULL DEFAULT '{{}}',
  applied_ops   TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs (session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs (status);
"""

RUN_EVENTS_DDL = f"""
CREATE TABLE IF NOT EXISTS run_events (
  session_id TEXT NOT NULL,
  seq        BIGINT NOT NULL,
  run_id     TEXT NOT NULL DEFAULT '',
  type       TEXT NOT NULL,
  payload    TEXT NOT NULL DEFAULT '{{}}',
  created_at TEXT NOT NULL DEFAULT ({NOW_SQL}),
  checksum   TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (session_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events (run_id, seq);
"""

INTERVENTIONS_DDL = f"""
CREATE TABLE IF NOT EXISTS interventions (
  request_id  TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL,
  run_id      TEXT NOT NULL DEFAULT '',
  kind        TEXT NOT NULL,
  payload     TEXT NOT NULL DEFAULT '{{}}',
  status      TEXT NOT NULL DEFAULT 'pending',
  decision    TEXT NOT NULL DEFAULT '',
  answer      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL DEFAULT ({NOW_SQL}),
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_interventions_pending ON interventions (session_id, status);
"""

ARTIFACTS_DDL = f"""
CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL DEFAULT '',
  run_id      TEXT NOT NULL DEFAULT '',
  kind        TEXT NOT NULL,
  content     TEXT NOT NULL,
  meta_json   TEXT NOT NULL DEFAULT '{{}}',
  created_at  TEXT NOT NULL DEFAULT ({NOW_SQL})
);
CREATE INDEX IF NOT EXISTS idx_artifacts_session ON artifacts (session_id, created_at);
"""

REPO_GRAPH_DDL = f"""
CREATE TABLE IF NOT EXISTS repo_symbols (
  project_root TEXT NOT NULL,
  path         TEXT NOT NULL,
  symbol       TEXT NOT NULL,
  kind         TEXT NOT NULL,
  line         INTEGER NOT NULL,
  end_line     INTEGER NOT NULL DEFAULT 0,
  signature    TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (project_root, path, symbol, line)
);
CREATE INDEX IF NOT EXISTS idx_repo_symbols_project ON repo_symbols (project_root, symbol);

CREATE TABLE IF NOT EXISTS repo_edges (
  project_root TEXT NOT NULL,
  src_path     TEXT NOT NULL,
  dst_path     TEXT NOT NULL,
  kind         TEXT NOT NULL,
  symbol       TEXT NOT NULL DEFAULT '',
  weight       DOUBLE PRECISION NOT NULL DEFAULT 1.0,
  updated_at   TEXT NOT NULL DEFAULT ({NOW_SQL}),
  PRIMARY KEY (project_root, src_path, dst_path, kind, symbol)
);
CREATE INDEX IF NOT EXISTS idx_repo_edges_dst ON repo_edges (project_root, dst_path);
"""

ROUTING_STATS_DDL = f"""
CREATE TABLE IF NOT EXISTS routing_stats (
  model_id         TEXT NOT NULL,
  task_kind        TEXT NOT NULL,
  attempts         INTEGER NOT NULL DEFAULT 0,
  successes        INTEGER NOT NULL DEFAULT 0,
  total_latency_ms BIGINT NOT NULL DEFAULT 0,
  updated_at       TEXT NOT NULL DEFAULT ({NOW_SQL}),
  PRIMARY KEY (model_id, task_kind)
);
"""

TOKEN_LEDGER_DDL = f"""
CREATE TABLE IF NOT EXISTS token_ledger (
  id                BIGSERIAL PRIMARY KEY,
  session_id        TEXT NOT NULL,
  run_id            TEXT NOT NULL DEFAULT '',
  turn_index        INTEGER NOT NULL DEFAULT 0,
  model_id          TEXT NOT NULL DEFAULT '',
  prompt_tokens     INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens     INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL DEFAULT ({NOW_SQL})
);
CREATE INDEX IF NOT EXISTS idx_token_ledger_session ON token_ledger (session_id, created_at);
"""

SKILLS_DDL = """
CREATE TABLE IF NOT EXISTS skills (
  skill_id    TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  body        TEXT NOT NULL DEFAULT '',
  domains     TEXT NOT NULL DEFAULT '',
  enabled     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_skills_name ON skills (name);
"""

TRACE_EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS trace_events (
  trace_id         TEXT NOT NULL,
  seq              INTEGER NOT NULL,
  event_id         TEXT NOT NULL,
  session_id       TEXT NOT NULL,
  turn_id          TEXT NOT NULL,
  turn_index       INTEGER NOT NULL,
  run_id           TEXT NOT NULL DEFAULT '',
  parent_id        TEXT NOT NULL DEFAULT '',
  kind             TEXT NOT NULL,
  name             TEXT NOT NULL,
  status           TEXT NOT NULL,
  started_at       TEXT NOT NULL,
  ended_at         TEXT NOT NULL DEFAULT '',
  duration_ms      INTEGER NOT NULL DEFAULT 0,
  input_json       TEXT NOT NULL DEFAULT '{}',
  output_json      TEXT NOT NULL DEFAULT '{}',
  error_json       TEXT NOT NULL DEFAULT '{}',
  attributes_json  JSONB NOT NULL DEFAULT '{}',
  schema_version   INTEGER NOT NULL,
  PRIMARY KEY (trace_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_trace_session ON trace_events (session_id, turn_index, seq);
CREATE INDEX IF NOT EXISTS idx_trace_kind ON trace_events (session_id, kind, started_at);
CREATE INDEX IF NOT EXISTS idx_trace_event ON trace_events (event_id);
CREATE INDEX IF NOT EXISTS idx_trace_started ON trace_events (started_at);
CREATE INDEX IF NOT EXISTS idx_trace_input_hash ON trace_events ((attributes_json->>'input_hash'));
"""

#: SQLite 版用 ``rowid`` 做「同 scope 只留最早一条 active」的清理；PG 的等价物是 ``ctid``。
METRICS_ALERTS_DDL = """
CREATE TABLE IF NOT EXISTS metrics_alerts (
  alert_id      TEXT PRIMARY KEY,
  rule_id       TEXT NOT NULL,
  severity      TEXT NOT NULL,
  status        TEXT NOT NULL,
  scope_kind    TEXT NOT NULL,
  scope_key     TEXT NOT NULL,
  metric        TEXT NOT NULL,
  observed      DOUBLE PRECISION NOT NULL,
  threshold     DOUBLE PRECISION NOT NULL,
  message       TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at  TEXT NOT NULL,
  resolved_at   TEXT NOT NULL DEFAULT '',
  cooldown_until TEXT NOT NULL DEFAULT '',
  schema_version INTEGER NOT NULL
);
DELETE FROM metrics_alerts WHERE status = 'active' AND ctid NOT IN (
  SELECT MIN(ctid) FROM metrics_alerts WHERE status = 'active'
  GROUP BY rule_id, scope_kind, scope_key
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_active
  ON metrics_alerts (rule_id, scope_kind, scope_key) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_alert_status ON metrics_alerts (status, last_seen_at);
"""

REPLAY_DDL = """
CREATE TABLE IF NOT EXISTS replay_runs (
  run_id          TEXT PRIMARY KEY,
  mode            TEXT NOT NULL,
  status          TEXT NOT NULL,
  left_trace_id   TEXT NOT NULL,
  right_trace_id  TEXT NOT NULL DEFAULT '',
  matched_nodes   INTEGER NOT NULL DEFAULT 0,
  mismatched_nodes INTEGER NOT NULL DEFAULT 0,
  missing_nodes   INTEGER NOT NULL DEFAULT 0,
  result_json     TEXT NOT NULL DEFAULT '{}',
  error_json      TEXT NOT NULL DEFAULT '{}',
  created_at      TEXT NOT NULL,
  ended_at        TEXT NOT NULL DEFAULT '',
  schema_version  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_replay_created ON replay_runs (created_at);

CREATE TABLE IF NOT EXISTS replay_nodes (
  run_id        TEXT NOT NULL,
  seq           INTEGER NOT NULL,
  kind          TEXT NOT NULL,
  name          TEXT NOT NULL,
  match         BOOLEAN NOT NULL,
  expected_json TEXT NOT NULL DEFAULT '{}',
  actual_json   TEXT NOT NULL DEFAULT '{}',
  diff_json     TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (run_id, seq)
);
"""

MEMORY_RECALL_DDL = f"""
CREATE TABLE IF NOT EXISTS memory_recall (
  bank       TEXT NOT NULL,
  memory_id  TEXT NOT NULL,
  query_hash TEXT NOT NULL,
  hits       INTEGER NOT NULL DEFAULT 1,
  last_at    TEXT NOT NULL DEFAULT ({NOW_SQL}),
  PRIMARY KEY (bank, memory_id, query_hash)
);
CREATE INDEX IF NOT EXISTS idx_memory_recall_bank ON memory_recall (bank);
"""

#: RAG 向量表（2026-12）。单独执行：pgvector 缺失时只告警，不让应用启动失败。
#: 不锁维度：同一 model 的维度由 ``EmbeddingClient`` 校验，不同 model 的行按
#: ``meta->>'model'`` 过滤后互不干扰；旧库建过 ``vector(1024)`` 的就地解除 typmod。
VECTOR_DDL = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS vector_entries (
  namespace    TEXT NOT NULL,
  scope        TEXT NOT NULL,
  source_id    TEXT NOT NULL,
  chunk_index  INTEGER NOT NULL DEFAULT 0,
  text         TEXT NOT NULL,
  meta         JSONB NOT NULL DEFAULT '{{}}',
  embedding    vector NOT NULL,
  content_hash TEXT NOT NULL,
  updated_at   TEXT NOT NULL DEFAULT ({NOW_SQL}),
  PRIMARY KEY (namespace, scope, source_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_vector_entries_scope
  ON vector_entries (namespace, scope, updated_at DESC);

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM pg_attribute
    WHERE attrelid = 'vector_entries'::regclass
      AND attname = 'embedding'
      AND atttypmod <> -1
  ) THEN
    ALTER TABLE vector_entries ALTER COLUMN embedding TYPE vector;
  END IF;
END $$;
"""

EVAL_DDL = """
CREATE TABLE IF NOT EXISTS eval_datasets (
  dataset_id      TEXT PRIMARY KEY,
  kind            TEXT NOT NULL DEFAULT '',
  version         INTEGER NOT NULL DEFAULT 1,
  schema_version  INTEGER NOT NULL DEFAULT 1,
  meta_json       TEXT NOT NULL DEFAULT '{}',
  created_at      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS eval_runs (
  run_id           TEXT PRIMARY KEY,
  dataset_id       TEXT NOT NULL,
  dataset_version  INTEGER NOT NULL DEFAULT 1,
  mode             TEXT NOT NULL DEFAULT 'replay',
  status           TEXT NOT NULL DEFAULT 'running',
  config_hash      TEXT NOT NULL DEFAULT '',
  config_json      TEXT NOT NULL DEFAULT '{}',
  parent_run_id    TEXT NOT NULL DEFAULT '',
  external_ref     TEXT NOT NULL DEFAULT '',
  summary_json     TEXT NOT NULL DEFAULT '{}',
  error_json       TEXT NOT NULL DEFAULT '{}',
  started_at       TEXT NOT NULL DEFAULT '',
  ended_at         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_dataset ON eval_runs (dataset_id, started_at);

CREATE TABLE IF NOT EXISTS eval_results (
  run_id          TEXT NOT NULL,
  case_id         TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'ok',
  passed          BOOLEAN NOT NULL DEFAULT FALSE,
  score           DOUBLE PRECISION NOT NULL DEFAULT 0,
  assertions_json TEXT NOT NULL DEFAULT '[]',
  output_json     TEXT NOT NULL DEFAULT '{}',
  trace_id        TEXT NOT NULL DEFAULT '',
  latency_ms      INTEGER NOT NULL DEFAULT 0,
  tokens_json     TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (run_id, case_id)
);

CREATE TABLE IF NOT EXISTS eval_judge_verdicts (
  verdict_id      TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL,
  case_id         TEXT NOT NULL,
  judge_version   TEXT NOT NULL,
  rubric_version  TEXT NOT NULL DEFAULT '',
  model           TEXT NOT NULL DEFAULT '',
  swap_order      INTEGER NOT NULL DEFAULT 0,
  verdict         TEXT NOT NULL DEFAULT '',
  consistent      BOOLEAN NOT NULL DEFAULT TRUE,
  reason          TEXT NOT NULL DEFAULT '',
  raw_hash        TEXT NOT NULL DEFAULT '',
  created_at      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_eval_verdicts_run ON eval_judge_verdicts (run_id, case_id);

CREATE TABLE IF NOT EXISTS eval_annotations (
  annotation_id  TEXT PRIMARY KEY,
  run_id         TEXT NOT NULL,
  case_id        TEXT NOT NULL,
  annotator      TEXT NOT NULL DEFAULT 'local',
  label          TEXT NOT NULL,
  note           TEXT NOT NULL DEFAULT '',
  created_at     TEXT NOT NULL DEFAULT '',
  UNIQUE (run_id, case_id, annotator)
);

CREATE TABLE IF NOT EXISTS eval_calibrations (
  calibration_id  TEXT PRIMARY KEY,
  judge_version   TEXT NOT NULL,
  dataset_id      TEXT NOT NULL DEFAULT '',
  run_id          TEXT NOT NULL DEFAULT '',
  sample_n        INTEGER NOT NULL DEFAULT 0,
  metrics_json    TEXT NOT NULL DEFAULT '{}',
  created_at      TEXT NOT NULL DEFAULT ''
);
"""

#: 顺序即依赖顺序：先建被引用的表，再建引用它的（当前无外键，保留顺序只为可读）。
ALL_DDL: tuple[str, ...] = (
    SESSIONS_DDL,
    TURNS_DDL,
    QUARANTINE_DDL,
    MODEL_CATALOG_DDL,
    RUNS_DDL,
    RUN_EVENTS_DDL,
    INTERVENTIONS_DDL,
    ARTIFACTS_DDL,
    REPO_GRAPH_DDL,
    ROUTING_STATS_DDL,
    TOKEN_LEDGER_DDL,
    SKILLS_DDL,
    TRACE_EVENTS_DDL,
    METRICS_ALERTS_DDL,
    REPLAY_DDL,
    MEMORY_RECALL_DDL,
    EVAL_DDL,
)


async def init_schema(pool: asyncpg.Pool) -> None:
    """建表（幂等）。单事务执行：任一语句失败则整体回滚，不留半套结构。

    向量表单独一事：``CREATE EXTENSION vector`` 可能因权限或安装缺失失败，
    此时只告警并跳过，主流程仍可启动（RAG 自动降级）。
    """
    async with pool.acquire() as conn, conn.transaction():
        for ddl in ALL_DDL:
            await conn.execute(ddl)
    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(VECTOR_DDL)
    except Exception:  # noqa: BLE001 - 向量是增强项，缺扩展不能阻断启动
        logger.warning("rag.schema_unavailable", exc_info=True)
