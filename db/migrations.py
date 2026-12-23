"""应用层 SQL 迁移器(PostgreSQL 统一改造方案 §2.1 / §9 阶段 B)。

范围
----
本模块**只**管应用层的表:

- ``app_schema_migrations`` — 迁移版本台账(本模块自建,不算一条迁移)。
- ``chat_sessions``         — 聊天会话(阶段 B 新建;**legacy**:2026-11-04 单流水线
  架构收敛后应用层停止读写,已发布的迁移 1 定义原样保留,存量表与数据不 DROP)。
- ``workflow_runs``         — 运行台账(阶段 B 升级:CHECK / 索引 / TIMESTAMPTZ)。

LangGraph 自己的 4 张 checkpoint 表(``checkpoints`` / ``checkpoint_blobs`` /
``checkpoint_writes`` / ``checkpoint_migrations``)由
``AsyncPostgresSaver.setup()`` 建,本模块**不碰**(方案 §2.1「分工边界」)。

设计要点
--------
- **幂等**:每条语句自身幂等(``IF NOT EXISTS`` / ``DO $$ ... $$`` 守卫),
  且 ``app_schema_migrations`` 记录已应用版本 ⇒ 重复执行安全(阶段 B 门禁)。
- **原子**:所有迁移在**同一个事务**里跑;任一条失败 ⇒ 整体回滚,不留半截状态。
- **串行**:用 ``pg_advisory_xact_lock`` 抢占,多实例同时启动时只有一个跑迁移。
- **fail-closed**:连接失败 / 迁移失败一律抛异常,绝不静默降级。

编码注意(本机 Postgres 库编码 = ``SQL_ASCII``)
----------------------------------------------
``client_encoding`` 跟随库编码 = ``SQL_ASCII``,因此:
- 读 TEXT 列拿到的是 ``bytes``,调用方必须自己 ``decode("utf-8")``(方案 §3.2 A5)。
  ⇒ 迁移 003 把**库级默认**改成 UTF8,新连接直接给 ``str``;但代码里仍要能处理
  两种形态(旧连接的 bytes / 新连接的 str)。
- 写 JSONB **必须**用 ``ensure_ascii=False`` 序列化:默认的 ``ensure_ascii=True``
  会把中文变成 ``\\uXXXX``,PG 无法把 unicode 转义翻译成 SQL_ASCII ⇒
  ``UntranslatableCharacter``。⇒ 写 JSONB 的进程必须先调
  ``db.connection.configure_json_dumps()``(全局设置,LangGraph saver 也吃这一套)。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import psycopg

from db.connection import connection as _db_connection
from db.postgres_config import resolve_postgres_target

__all__ = [
    "MIGRATIONS",
    "MIGRATIONS_TABLE_NAME",
    "Migration",
    "apply_migrations",
    "apply_migrations_to_db",
    "applied_versions",
    "postgres_uri",
]


# ---------------------------------------------------------------------------
# 迁移版本台账
# ---------------------------------------------------------------------------
MIGRATIONS_TABLE_NAME = "app_schema_migrations"

MIGRATIONS_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE_NAME} (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# 应用私有 advisory lock key(避免多实例同时跑迁移)。
# 约定:换 key 之前先确认没有别的组件占用。
_ADVISORY_LOCK_KEY = 8_210_445_177_001


@dataclass(frozen=True)
class Migration:
    """一条版本化迁移。

    Attributes:
        version: 单调递增的整数版本号,从 1 开始。
        name: 人类可读的名字(写进 ``app_schema_migrations.name``)。
        statements: 该迁移要执行的 SQL 语句,按顺序执行。
    """

    version: int
    name: str
    statements: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError(f"migration version 必须 >= 1,got {self.version!r}")
        if not self.name.strip():
            raise ValueError(f"migration {self.version} 缺少 name")
        if not self.statements:
            raise ValueError(f"migration {self.version} ({self.name}) 没有任何语句")


# ---------------------------------------------------------------------------
# 001 — chat_sessions(legacy:应用层已停止读写,定义保留保迁移台账一致)
# ---------------------------------------------------------------------------
# 2026-11-04 单流水线架构收敛(阶段4):``chat_sessions`` 的仓储层
# (``db/session_repository.py``)已删除,存量表与数据**不 DROP、不清理**;
# 本迁移定义保留 —— 已发布迁移是历史记录,删掉会让新库与存量库的
# 迁移台账不一致(评审修订版 R-08)。
_CHAT_SESSIONS_SQL = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id     TEXT PRIMARY KEY
                   CHECK (session_id ~ '^[0-9a-f]{32}$'),
    title          TEXT NOT NULL DEFAULT '新对话',
    title_source   TEXT NOT NULL DEFAULT 'auto'
                   CHECK (title_source IN ('auto','manual')),
    state_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
    message_count  INTEGER NOT NULL DEFAULT 0 CHECK (message_count >= 0),
    last_message_preview TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at     TIMESTAMPTZ NULL,
    version        BIGINT NOT NULL DEFAULT 1 CHECK (version >= 1)
);
"""

_CHAT_SESSIONS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_chat_sessions_active_updated
    ON chat_sessions (updated_at DESC)
    WHERE deleted_at IS NULL;
"""

# ---------------------------------------------------------------------------
# 002 — workflow_runs 升级
# ---------------------------------------------------------------------------
# 新建时直接建成目标结构(thread_id / status CHECK + TIMESTAMPTZ)。
# 已有旧表时 CREATE TABLE IF NOT EXISTS 是空操作,后面的 DO 块负责补齐。
_WORKFLOW_RUNS_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS workflow_runs (
    thread_id         TEXT PRIMARY KEY
                      CONSTRAINT workflow_runs_thread_id_check
                      CHECK (thread_id ~ '^[A-Za-z0-9_.:-]+$'),
    video_name        TEXT NOT NULL,
    current_checkpoint TEXT,
    status            TEXT NOT NULL
                      CONSTRAINT workflow_runs_status_check
                      CHECK (status IN ('running','suspended','completed','failed')),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# thread_id CHECK:禁止 bytes 造成的 ``\x<hex>`` 字面量(方案 §3.2 A2)。
# 先 NOT VALID 加约束(不扫全表),再 VALIDATE —— 存量违规 ⇒ 迁移失败(fail-closed)。
_WORKFLOW_RUNS_THREAD_ID_CONSTRAINT_SQL = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'workflow_runs_thread_id_check'
          AND conrelid = 'public.workflow_runs'::regclass
    ) THEN
        ALTER TABLE workflow_runs
            ADD CONSTRAINT workflow_runs_thread_id_check
            CHECK (thread_id ~ '^[A-Za-z0-9_.:-]+$') NOT VALID;
    END IF;
END
$$;
"""

_WORKFLOW_RUNS_VALIDATE_THREAD_ID_SQL = (
    "ALTER TABLE workflow_runs VALIDATE CONSTRAINT workflow_runs_thread_id_check;"
)

_WORKFLOW_RUNS_STATUS_CONSTRAINT_SQL = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'workflow_runs_status_check'
          AND conrelid = 'public.workflow_runs'::regclass
    ) THEN
        ALTER TABLE workflow_runs
            ADD CONSTRAINT workflow_runs_status_check
            CHECK (status IN ('running','suspended','completed','failed')) NOT VALID;
    END IF;
END
$$;
"""

_WORKFLOW_RUNS_VALIDATE_STATUS_SQL = (
    "ALTER TABLE workflow_runs VALIDATE CONSTRAINT workflow_runs_status_check;"
)

# updated_at: TIMESTAMP → TIMESTAMPTZ,走"加列 → 回填 → 换列"(方案 §2.1)。
# 存量行的时区语义按 **UTC** 解释(方案 §11 U1 的建议默认)。
# 只在列确实是 ``timestamp without time zone`` 时才动 —— 已经是 timestamptz 就跳过,
# 否则 ``AT TIME ZONE 'UTC'`` 会把已带时区的值再偏一次。
_WORKFLOW_RUNS_TZ_CONVERSION_SQL = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'workflow_runs'
          AND column_name = 'updated_at'
          AND data_type = 'timestamp without time zone'
    ) THEN
        ALTER TABLE workflow_runs ADD COLUMN updated_at_tz TIMESTAMPTZ;
        UPDATE workflow_runs SET updated_at_tz = updated_at AT TIME ZONE 'UTC';
        ALTER TABLE workflow_runs DROP COLUMN updated_at;
        ALTER TABLE workflow_runs RENAME COLUMN updated_at_tz TO updated_at;
    END IF;
END
$$;
"""

_WORKFLOW_RUNS_TZ_FINALIZE_SQL = """
ALTER TABLE workflow_runs ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE workflow_runs ALTER COLUMN updated_at SET NOT NULL;
"""

_WORKFLOW_RUNS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_runs_status_updated
    ON workflow_runs (status, updated_at DESC);
"""

# ---------------------------------------------------------------------------
# 003 — 库级 client_encoding
# ---------------------------------------------------------------------------
# 本机库编码是 SQL_ASCII(Windows 容器没设 LANG)。库级 ``client_encoding`` 默认
# 跟着库编码走 = SQL_ASCII ⇒ psycopg3 把 TEXT 列当 **bytes** 返回,调用方得自己
# decode(方案 §3.2 A5)。
#
# 这里把**库级默认**改成 UTF8:
# - 库本身的存储编码**不变**(仍是 SQL_ASCII,服务端不做任何字符集转换);
# - 只是让新连接默认用 UTF-8 ⇒ TEXT / JSONB 直接给 ``str``,少一个解码坑。
#
# ⚠️ 这条迁移**改不了已建立的连接**:已开的会话仍是旧值,重连才生效。
# ⚠️ 只影响"当前连接的库",所以用 ``current_database()`` 拼,不会误改别的库。
_CLIENT_ENCODING_UTF8_SQL = """
DO $$
BEGIN
    EXECUTE format(
        'ALTER DATABASE %I SET client_encoding TO %L',
        current_database(),
        'UTF8'
    );
END
$$;
"""


# ---------------------------------------------------------------------------
# 004 — workflow_run_events(逐节点事件明细,工作流流程图设计 §6.2-D)
# ---------------------------------------------------------------------------
# 与 workflow_runs 台账分工:台账 = 线程最新状态(覆盖式单行);
# 本表 = append-only 事件序列,供 SSE 断线补发与整场回放。
# 游标 = 全局 BIGSERIAL id:``WHERE thread_id = $1 AND id > $2`` 一条索引完成
# Last-Event-ID 补发;恢复运行同 thread_id 续写,游标天然不回退。
_WORKFLOW_RUN_EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS workflow_run_events (
    id          BIGSERIAL PRIMARY KEY,
    thread_id   TEXT NOT NULL,
    run_id      TEXT,
    event_type  TEXT NOT NULL,
    node_id     TEXT,
    attempt     INT NOT NULL DEFAULT 1 CHECK (attempt >= 1),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb
);
"""

_WORKFLOW_RUN_EVENTS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_wre_thread ON workflow_run_events (thread_id, id);
CREATE INDEX IF NOT EXISTS idx_wre_run ON workflow_run_events (run_id);
"""


# ---------------------------------------------------------------------------
# 005 — workflow_chat_links(legacy:应用层已停止读写,定义保留保迁移台账一致)
# ---------------------------------------------------------------------------
# 2026-11-04 单流水线架构收敛(阶段4):关联的运行时写入链路
# (``monitoring/workflow_chat_link_store.py`` 与 workflow_runner 挂钩)已删除,
# 存量表与数据**不 DROP、不清理**;本迁移定义保留(理由同迁移 1,R-08)。
# 原语义(保留作历史记录):每个**聊天会话**保存最近一次关联的工作流线程:新运行启动时按
# ``chat_session_id`` upsert 覆盖;完成 / 失败后保留最后一行(刷新页面仍能
# 显示终态),新工作流启动再覆盖。对话页凭会话 ID 经本表解析 thread_id。
#
# 约束与既有表对齐(三个 ID 严格分离,执行设计 §10.3 红线 1):
# - ``chat_session_id`` FK → ``chat_sessions``(会话删除级联清理关联);
# - ``thread_id`` CHECK 与 ``workflow_runs`` 同规则(禁 bytes 字面量 / 路径注入)。
_WORKFLOW_CHAT_LINKS_SQL = """
CREATE TABLE IF NOT EXISTS workflow_chat_links (
    chat_session_id TEXT PRIMARY KEY
        REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
    thread_id   TEXT NOT NULL
        CONSTRAINT workflow_chat_links_thread_id_check
        CHECK (thread_id ~ '^[A-Za-z0-9_.:-]+$'),
    run_id      TEXT,
    status      TEXT NOT NULL
        CONSTRAINT workflow_chat_links_status_check
        CHECK (status IN ('running','waiting_human','completed','failed')),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

_WORKFLOW_CHAT_LINKS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_chat_links_thread
    ON workflow_chat_links (thread_id);
"""


# ---------------------------------------------------------------------------
# 006 — 统一历史目录(第十一期:数据库统一历史记录架构)
# ---------------------------------------------------------------------------
# 设计见 docs/第十一期开发/auto-video-editor_数据库统一历史记录架构设计与迁移执行计划_20261204.md §4.3/§7.2。
#
# 边界:
# - 只新增 5 张历史目录表与索引,**不改** workflow_runs / workflow_run_events /
#   chat_sessions / workflow_chat_links,**不碰** LangGraph Saver 四表。
# - 历史任务是否存在以本组表为准;事件表与 Checkpoint 表继续保存运行细节,
#   通过原始 thread_id 精确关联,不复制事件行或 Checkpoint blob。
# - thread_id 允许 ``\x<hex>``:历史存量 Checkpoint 里存在 psycopg bytes 字面量
#   (如 ``\x766964656f2d303031``),它们是原表真实主键;为了保持可关联,
#   历史目录必须原样登记,不能解码成新 ID。普通 ID 仍限制在 1-128 安全字符。
_HISTORY_THREAD_ID_CHECK = (
    "CHECK (thread_id ~ '^(?:[A-Za-z0-9_.:-]{1,128}|\\\\x[0-9a-fA-F]{2,255})$')"
)

_HISTORY_RUNS_SQL = f"""
CREATE TABLE IF NOT EXISTS workflow_history_runs (
    thread_id              TEXT PRIMARY KEY
                           {_HISTORY_THREAD_ID_CHECK},
    run_kind               TEXT NOT NULL DEFAULT 'unknown'
                           CHECK (run_kind IN ('console','workflow_only','legacy_orphan','unknown')),
    status                 TEXT NOT NULL DEFAULT 'unknown'
                           CHECK (status IN (
                               'prepared','starting','running','waiting_human',
                               'completed','failed','cancelled','need_input',
                               'budget_exhausted','stalled','crashed','suspended',
                               'orphaned','unknown'
                           )),
    source_status          TEXT,
    controller             TEXT,
    agent                  TEXT,
    worker_backend         TEXT,
    llm_backend            TEXT,
    created_at             TIMESTAMPTZ,
    created_at_source      TEXT,
    started_at             TIMESTAMPTZ,
    finished_at            TIMESTAMPTZ,
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    video_count            INTEGER NOT NULL DEFAULT 0 CHECK (video_count >= 0),
    metadata_completeness  TEXT NOT NULL DEFAULT 'partial'
                           CHECK (metadata_completeness IN (
                               'complete','partial','event_only',
                               'checkpoint_only','workflow_only'
                           )),
    storage_root_key       TEXT,
    task_relpath           TEXT,
    record_json            JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    initial_state_json     JSONB,
    metadata_json          JSONB NOT NULL DEFAULT '{{}}'::jsonb,
    first_seen_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    imported_at            TIMESTAMPTZ,
    deleted_at             TIMESTAMPTZ
);
"""

_HISTORY_RUNS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_history_runs_created
    ON workflow_history_runs (created_at DESC, thread_id DESC)
    WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_workflow_history_runs_status
    ON workflow_history_runs (status, updated_at DESC)
    WHERE deleted_at IS NULL;
"""

_HISTORY_ARTIFACTS_SQL = """
CREATE TABLE IF NOT EXISTS workflow_history_artifacts (
    id               BIGSERIAL PRIMARY KEY,
    thread_id        TEXT NOT NULL
                     REFERENCES workflow_history_runs(thread_id) ON DELETE RESTRICT,
    storage_root_key TEXT NOT NULL,
    relative_path    TEXT NOT NULL,
    artifact_type    TEXT NOT NULL,
    original_name    TEXT,
    size_bytes       BIGINT CHECK (size_bytes IS NULL OR size_bytes >= 0),
    sha256           TEXT,
    is_present       BOOLEAN NOT NULL DEFAULT TRUE,
    metadata_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (thread_id, storage_root_key, relative_path)
);
"""

_HISTORY_ARTIFACTS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_history_artifacts_thread
    ON workflow_history_artifacts (thread_id);
"""

_HISTORY_SOURCES_SQL = """
CREATE TABLE IF NOT EXISTS workflow_history_sources (
    id             BIGSERIAL PRIMARY KEY,
    thread_id      TEXT NOT NULL
                   REFERENCES workflow_history_runs(thread_id) ON DELETE RESTRICT,
    source_type    TEXT NOT NULL
                   CHECK (source_type IN (
                       'console_run_json','output_directory','workflow_runs',
                       'workflow_run_events','langgraph_checkpoint','manual'
                   )),
    source_key     TEXT NOT NULL,
    source_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_hash   TEXT,
    first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_type, source_key)
);
"""

_HISTORY_SOURCES_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_history_sources_thread
    ON workflow_history_sources (thread_id);
"""

_HISTORY_BATCHES_SQL = """
CREATE TABLE IF NOT EXISTS workflow_history_import_batches (
    id            BIGSERIAL PRIMARY KEY,
    status        TEXT NOT NULL DEFAULT 'planned'
                  CHECK (status IN (
                      'planned','running','completed',
                      'completed_with_errors','failed','rolled_back'
                  )),
    source_roots  JSONB NOT NULL DEFAULT '[]'::jsonb,
    mode          TEXT NOT NULL CHECK (mode IN ('dry_run','apply','resume')),
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    counts_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_summary JSONB NOT NULL DEFAULT '[]'::jsonb
);
"""

_HISTORY_ITEMS_SQL = """
CREATE TABLE IF NOT EXISTS workflow_history_import_items (
    id            BIGSERIAL PRIMARY KEY,
    batch_id      BIGINT NOT NULL
                  REFERENCES workflow_history_import_batches(id) ON DELETE RESTRICT,
    source_type   TEXT NOT NULL,
    source_key    TEXT NOT NULL,
    thread_id     TEXT,
    action        TEXT NOT NULL
                  CHECK (action IN (
                      'inserted','updated','skipped','conflict','failed'
                  )),
    status        TEXT NOT NULL,
    content_hash  TEXT,
    error_message TEXT,
    processed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, source_type, source_key)
);
"""

_HISTORY_ITEMS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_workflow_history_import_items_batch
    ON workflow_history_import_items (batch_id, action);
"""


# ---------------------------------------------------------------------------
# 007 — 导入批次 fingerprint(P1-06 / P1-07)
# ---------------------------------------------------------------------------
# 迁移 006 已发布,不能改写;007 additive-only 给批次表补三列,用于:
# - source_roots_canonical:规范化后的来源根(key→path),防 resume 套用错误根;
# - db_fingerprint:目标库标识(脱敏 hash),防跨库续跑;
# - params_fingerprint:导入器版本 + 参数(include_db_threads/verify_hash 等)hash。
# 旧行允许 NULL(resume 时遇到 NULL 一律拒绝,符合"未冻结指纹不得续跑"的纪律)。
_HISTORY_BATCH_FINGERPRINT_SQL = """
ALTER TABLE workflow_history_import_batches
    ADD COLUMN IF NOT EXISTS source_roots_canonical JSONB,
    ADD COLUMN IF NOT EXISTS db_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS params_fingerprint TEXT;
"""

# ---------------------------------------------------------------------------
# 008 — 跨任务效果轮换状态与预留(第18期,2026-12-24)
# ---------------------------------------------------------------------------
# state 表记录每个 selection_scope_key 最近一次已提交任务的有效效果指纹与
# 递增 version;reservations 表记录执行中/已提交/已释放/已过期的预留,
# 用于并发任务之间互相排除,防止两个并行任务同时选中同一效果。
_EFFECT_ROTATION_STATE_SQL = """
CREATE TABLE IF NOT EXISTS workflow_effect_rotation_state (
    scope_key TEXT PRIMARY KEY,
    last_committed_thread_id TEXT,
    last_committed_fingerprint JSONB NOT NULL DEFAULT '{}'::jsonb,
    version INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

_EFFECT_ROTATION_RESERVATIONS_SQL = """
CREATE TABLE IF NOT EXISTS workflow_effect_rotation_reservations (
    scope_key TEXT NOT NULL
               REFERENCES workflow_effect_rotation_state(scope_key),
    thread_id TEXT NOT NULL,
    reservation_status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (reservation_status IN ('reserved','committed','released','expired')),
    reserved_fingerprint JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (scope_key, thread_id)
);
"""

_EFFECT_ROTATION_RESERVATIONS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_effect_rotation_reservations_expires
    ON workflow_effect_rotation_reservations
       (scope_key, reservation_status, expires_at);
"""

# ---------------------------------------------------------------------------
# 迁移清单
# ---------------------------------------------------------------------------
MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="create_chat_sessions",
        statements=(
            _CHAT_SESSIONS_SQL,
            _CHAT_SESSIONS_INDEX_SQL,
        ),
    ),
    Migration(
        version=2,
        name="upgrade_workflow_runs",
        statements=(
            _WORKFLOW_RUNS_CREATE_SQL,
            _WORKFLOW_RUNS_THREAD_ID_CONSTRAINT_SQL,
            _WORKFLOW_RUNS_VALIDATE_THREAD_ID_SQL,
            _WORKFLOW_RUNS_STATUS_CONSTRAINT_SQL,
            _WORKFLOW_RUNS_VALIDATE_STATUS_SQL,
            _WORKFLOW_RUNS_TZ_CONVERSION_SQL,
            _WORKFLOW_RUNS_TZ_FINALIZE_SQL,
            _WORKFLOW_RUNS_INDEX_SQL,
        ),
    ),
    Migration(
        version=3,
        name="set_client_encoding_utf8",
        statements=(_CLIENT_ENCODING_UTF8_SQL,),
    ),
    Migration(
        version=4,
        name="create_workflow_run_events",
        statements=(
            _WORKFLOW_RUN_EVENTS_SQL,
            _WORKFLOW_RUN_EVENTS_INDEX_SQL,
        ),
    ),
    Migration(
        version=5,
        name="create_workflow_chat_links",
        statements=(
            _WORKFLOW_CHAT_LINKS_SQL,
            _WORKFLOW_CHAT_LINKS_INDEX_SQL,
        ),
    ),
    Migration(
        version=6,
        name="create_workflow_history_catalog",
        statements=(
            _HISTORY_RUNS_SQL,
            _HISTORY_RUNS_INDEX_SQL,
            _HISTORY_ARTIFACTS_SQL,
            _HISTORY_ARTIFACTS_INDEX_SQL,
            _HISTORY_SOURCES_SQL,
            _HISTORY_SOURCES_INDEX_SQL,
            _HISTORY_BATCHES_SQL,
            _HISTORY_ITEMS_SQL,
            _HISTORY_ITEMS_INDEX_SQL,
        ),
    ),
    Migration(
        version=7,
        name="add_import_batch_fingerprint",
        statements=(_HISTORY_BATCH_FINGERPRINT_SQL,),
    ),
    Migration(
        version=8,
        name="create_effect_rotation_tables",
        statements=(
            _EFFECT_ROTATION_STATE_SQL,
            _EFFECT_ROTATION_RESERVATIONS_SQL,
            _EFFECT_ROTATION_RESERVATIONS_INDEX_SQL,
        ),
    ),
)


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------
def applied_versions(conn: psycopg.Connection) -> set[int]:
    """返回已应用的迁移版本号集合(台账表不存在时返回空集)。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            (MIGRATIONS_TABLE_NAME,),
        )
        if cur.fetchone() is None:
            return set()
        cur.execute(f"SELECT version FROM {MIGRATIONS_TABLE_NAME}")
        return {int(row[0]) for row in cur.fetchall()}


def apply_migrations(
    conn: psycopg.Connection,
    *,
    migrations: Sequence[Migration] | None = None,
) -> list[int]:
    """应用尚未执行的迁移,返回本次实际应用的版本号列表。

    幂等:已记录在案的版本会被跳过;语句本身也可重复执行。
    原子:全部迁移在同一个事务里执行,失败整体回滚并抛异常。

    Args:
        conn: 已打开的 psycopg 连接(本函数负责 commit / rollback)。
        migrations: 迁移清单,默认用模块级 ``MIGRATIONS``。

    Raises:
        Exception: 任何语句失败都会回滚并向上抛出(fail-closed)。
    """
    todo = tuple(migrations if migrations is not None else MIGRATIONS)
    applied: list[int] = []
    try:
        with conn.cursor() as cur:
            # 事务级 advisory lock:多实例同时启动时只有一个真正跑迁移。
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_KEY,))
            cur.execute(MIGRATIONS_TABLE_SQL)
            cur.execute(f"SELECT version FROM {MIGRATIONS_TABLE_NAME}")
            done = {int(row[0]) for row in cur.fetchall()}

            for mig in sorted(todo, key=lambda m: m.version):
                if mig.version in done:
                    continue
                for stmt in mig.statements:
                    cur.execute(stmt)
                cur.execute(
                    f"INSERT INTO {MIGRATIONS_TABLE_NAME}(version, name) "
                    "VALUES (%s, %s) ON CONFLICT (version) DO NOTHING",
                    (mig.version, mig.name),
                )
                applied.append(mig.version)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return applied


def postgres_uri() -> str:
    """当前生效的 Postgres 连接串。

    与主图 / worker 共用 :func:`db.postgres_config.resolve_postgres_target`,
    优先级:``AGENT_GATE_POSTGRES_URI`` → ``POSTGRES_URI`` → ``config.POSTGRES_URI``
    → 默认值。DSN 形状非法会抛 ``ValueError``;``APP_ENV=production`` 且设置了
    ``AGENT_GATE_POSTGRES_URI`` 会抛 ``RuntimeError``。
    """
    return resolve_postgres_target().uri


def apply_migrations_to_db(
    *,
    uri: str | None = None,
    migrations: Sequence[Migration] | None = None,
) -> list[int]:
    """连库并应用迁移(便捷入口,给脚本 / 启动流程用)。"""
    target = uri or postgres_uri()
    with _db_connection(target) as conn:
        return apply_migrations(conn, migrations=migrations)
