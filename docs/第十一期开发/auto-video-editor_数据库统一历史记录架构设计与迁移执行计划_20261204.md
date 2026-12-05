# auto-video-editor 数据库统一历史记录架构设计与迁移执行计划

> 文档类型：设计审查、架构修订、数据迁移与执行验收计划  
> 日期：2026-12-04（GMT+8）  
> 仓库：`wayyet/auto-video-editor`  
> 代码基线：`a546982b3a46a562706a4f84ea2cc7913ec1133f`（`main`，以本次审查指定基线为准）  
> 原始依据：`auto-video-editor_历史任务页面为空与历史数据无法导入_根因分析报告_20261204.md`  
> 本文性质：设计与执行计划；**本次只审查代码和编写计划，没有连接用户本地 PostgreSQL、没有修改仓库代码、没有导入/更新/删除任何历史数据。**

> ⚠️ **as-built 状态更新（2026-12-05）**：本文代码基线 `a546982` 已过期——迁移 006、History Repository、Importer、历史 API 与前端改造大部分已随提交 `3afb70a` 落地；本文阶段 2–7 中"待新增文件/待实现"的描述应视为**已完成设计目标**，不再是待办。真正的实施基线、复核发现的问题与本轮修复状态见：
> `docs/第十一期开发/创建台历史任务重开显示为空_复核与新设计执行计划_20261205.md`。
> 本轮（2026-12-05）已按该复核计划修复 P0-01～P0-05、P1-01～P1-09、P2-01～P2-08、P3-01～P3-02 的代码问题，新增迁移 007（导入批次 fingerprint）。下面各阶段的"待实施"措辞仅为原始设计记录，实际状态以复核计划为准。

---

## 0. 执行摘要

### 0.1 最终目标

将项目的历史记录架构统一为：

1. **PostgreSQL 是历史任务元数据、任务状态、历史来源和文件索引的唯一权威数据源。** 历史列表和任务详情必须从 PostgreSQL 查询，不再通过扫描 `outputs/` 目录决定任务是否存在。
2. **任务文件继续保存在文件系统。** 视频、日志、剪映草稿、交付文件等大文件不整体塞入 PostgreSQL；数据库只保存稳定的相对路径、文件类型、名称、大小、可用状态及可选校验和。
3. **现有 PostgreSQL 数据全部保留并接入统一历史目录。** `workflow_runs`、`workflow_run_events`、LangGraph Checkpoint 相关表继续保留；通过精确 `thread_id` 关联到统一历史登记表，不重复导入已经在原数据库中的行。
4. **当前文件系统中的历史数据全部登记。** 有效 `console_run.json` 导入完整元数据；缺少记录文件的孤儿目录也创建可查询的最小历史记录，标注 `partial/unknown`，不伪造运行状态和创建时间。
5. **历史数据导入必须可预览、可续跑、幂等、可审计、可回滚。** 默认 dry-run；显式 `--apply` 才写入；不删除或覆盖源目录和原始 JSON。
6. **历史页面异常必须可区分。** “确实没有记录”“数据库不可用”“查询失败”“记录部分恢复”“关联文件缺失”不能再统一显示为“暂无任务”。

### 0.2 推荐设计

新增独立的数据库历史目录（History Catalog），而不是把创建台历史直接塞进既有 `workflow_runs`：

| 表 | 职责 |
|---|---|
| `workflow_history_runs` | 统一历史任务主表；每个 `thread_id` 一行 |
| `workflow_history_artifacts` | 任务文件索引；仅保存文件相对路径和元数据 |
| `workflow_history_sources` | 记录任务来自 JSON、目录、workflow 台账、事件表或 Checkpoint 的证据 |
| `workflow_history_import_batches` | 导入批次、统计、执行状态和审计信息 |
| `workflow_history_import_items` | 每个来源项的处理结果、错误和幂等记录 |

保留既有表的职责：

- `workflow_runs`：旧有单行运行台账，不升级成统一历史目录。
- `workflow_run_events`：追加式工作流事件序列，继续供 SSE 补发、状态派生和回放使用。
- `checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations`：由 LangGraph Postgres Saver 管理，不由新迁移或导入程序手工写入。
- `chat_sessions`、`workflow_chat_links`：按现有 legacy 约定保留；不把聊天会话误当作工作流任务。

### 0.3 重要现场数据基线

以下数量来自原始报告在 2026-12-04 的现场快照，**不是本次重新连接数据库得到的实时计数**：

| 项目 | 报告中的数量 | 迁移处理 |
|---|---:|---|
| `outputs/console-*` 任务目录 | 71 | 全部盘点和登记 |
| 有效 `console_run.json` | 10 | 导入完整记录 |
| 缺少 `console_run.json` 的目录 | 61 | 导入最小记录并标记部分恢复 |
| `workflow_runs` | 1 行 | 保留，并登记其线程来源 |
| `workflow_run_events` | 5,882 行 / 12 个 thread | 保留原表，按 thread 汇总并关联 |
| `checkpoints` | 8,020 行 / 463 个 thread | 保留原表，按 thread 汇总并关联 |
| `chat_sessions` | 16 行 | 保留，不混入任务目录 |
| `checkpoint_writes` / `checkpoint_blobs` | 存在 | 保留，执行前后核对数量与完整性 |

**注意：** 5,882 条事件、8,020 条 Checkpoint 已经位于报告所述的原 `video_workflow` 数据库卷中。不能因为历史 `recovered_pg/full_dump.sql` 文件找不到，就误判这些数据不存在或再次重复插入。正确做法是先对当前数据库做新备份，再将这些已存在的数据库数据登记到统一历史目录。

---

## 1. 审查范围与事实来源

### 1.1 审查基线

本次代码核对针对报告指定的 commit：

`a546982b3a46a562706a4f84ea2cc7913ec1133f`

主要核对文件：

- `web/console_service.py`
- `web/api_console.py`
- `web/api_workflow.py`
- `web/monitor.html`
- `web/gate_state.py`
- `monitoring/workflow_event_store.py`
- `monitoring/workflow_events.py`
- `monitoring/runs_table.py`
- `db/migrations.py`
- `db/connection.py`
- `config.py`
- `tests/unit/test_console_history.py`
- `tests/unit/test_db_migrations.py`

固定版本源码链接：

- [console_service.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/web/console_service.py)
- [api_console.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/web/api_console.py)
- [api_workflow.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/web/api_workflow.py)
- [workflow_event_store.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/monitoring/workflow_event_store.py)
- [migrations.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/db/migrations.py)
- [test_console_history.py](https://github.com/wayyet/auto-video-editor/blob/a546982b3a46a562706a4f84ea2cc7913ec1133f/tests/unit/test_console_history.py)

### 1.2 证据等级

- **代码已核实：** 本次对指定 commit 的源码和测试进行了读取。
- **现场快照：** 目录数量、数据库行数、进程 PID、端口和路径等来自原始报告；本次没有访问用户机器复测。
- **设计建议：** 本文新设计的表结构、导入流程、API 变化和验收标准，尚未实现。
- **待执行验证：** 需要在用户本机的实际仓库、环境变量、Docker 容器和 PostgreSQL 实例中执行。

### 1.3 不在本次执行范围内的事项

本次没有执行数据库迁移、备份、数据导入、路径搬迁、服务重启、文件复制或删除。本文是实施蓝图，不代表数据已经导入。

---

## 2. 原始报告结论复核

### 2.1 核实成立的结论

| 原报告内容 | 复核结果 | 说明 |
|---|---|---|
| `list_console_runs()` 通过输出目录和 `console_run.json` 枚举创建台任务 | **成立** | 当前实现仍然遍历 `CONSOLE_OUTPUTS_ROOT`，目录名需匹配 `console-<12hex>`，并且必须存在可解析的 `console_run.json`。 |
| 缺少 `console_run.json` 的目录不进入创建台历史列表 | **成立** | 当前代码直接 `continue`，不会从目录产物反推主记录。 |
| `CONSOLE_OUTPUTS_ROOT` 默认跟随当前代码副本 | **成立** | 默认值为 `Path(__file__).resolve().parent / "outputs"`；未显式设置环境变量时，代码副本迁移会改变默认输出根。 |
| `outputs/` 被 Git 忽略 | **成立于报告所述基线** | 输出目录不是可靠的版本控制备份。不能以 Git clone 作为历史数据恢复手段。 |
| `console_run.json` 保存了旧机器/旧仓库的绝对路径 | **报告现场样本成立** | 需要做路径重定位和相对路径索引；不得把旧绝对路径直接当成当前可用路径。 |
| 当前没有历史数据导入入口 | **成立** | 指定基线中的创建台 API 没有历史批量导入接口，仓库也没有对应的历史导入执行器。 |
| 前端把请求失败静默表现为空历史 | **成立** | `loadHistory()` 在非 2xx 和 fetch 异常时直接 `return`，不显示错误原因。 |
| `workflow_runs` 不是逐事件历史表 | **成立** | 它是一条 thread 一行的最新运行台账，状态由 upsert 覆盖。 |
| `workflow_run_events` 是追加式事件表 | **成立** | 该表保存逐节点/运行事件，用于 SSE 断线补发和事件回放。 |
| LangGraph Checkpoint 表由 Saver 管理 | **成立** | `db/migrations.py` 明确不操作 Saver 四表；表结构由 `AsyncPostgresSaver.setup()` 创建。 |

### 2.2 原报告需要纠正的关键结论

#### A. “PostgreSQL 历史数据没有任何读取接口”不准确

原报告第 3 节和第 5.5 节把“创建台列表没有直接 SQL”扩大成了“系统完全没有 PostgreSQL 历史读取接口”。这不符合指定 commit 的实际代码。

当前代码存在以下数据库读取链路：

1. `web/console_service.py::_latest_snapshot()` 延迟调用 `monitoring.workflow_event_store.latest_snapshot(thread_id)`。
2. `reconcile_run_state()` 会根据事件表中的最近事件派生任务状态。
3. `monitoring/workflow_event_store.py::fetch_events_after()` 从 `workflow_run_events` 读取历史事件。
4. `monitoring/workflow_event_store.py::latest_snapshot()` 查询事件数量、最早/最新事件 ID、节点 attempt 汇总和最近事件。
5. `web/api_workflow.py` 提供 `GET /api/workflow/runs/{thread_id}` 和 `GET /api/workflow/runs/{thread_id}/events`，支持数据库快照和 SSE 事件补发。
6. `web/gate_state.py` 通过 LangGraph Postgres Checkpointer 的 `aget_state()` 读取 Checkpoint state；创建台的 gates、恢复门禁和内容明细也使用此读取层。

**准确结论应为：** 创建台历史任务的“任务枚举/主记录”仍由文件系统提供；状态调和、工作流事件快照、SSE 事件和 Checkpoint 详情已经读取 PostgreSQL。系统目前是混合数据源，而不是 PostgreSQL 完全没有读取能力。

#### B. “四层同时成立才导致必然为空”逻辑不严谨

目录根错误、目录名不匹配、记录文件缺失、JSON 损坏等因素是不同过滤/故障条件，不要求四个因素同时出现。任何一项都可能让全部结果为空；也可能只影响部分记录。因此不应把四项描述成严格的必要且充分条件。

#### C. “找不到旧 SQL dump，所以没有数据库数据可导入”推论不成立

报告自己确认当前 `edb-postgres16` 容器和 `edb_pgdata` 卷仍在运行，且现存 `video_workflow` 中有事件与 Checkpoint 数据。旧 `full_dump.sql` 缺失只说明**旧导出文件不可用**，不代表在线数据库没有数据。

应以在线数据库作为第一数据源：先核实连接目标、备份当前库、读取现存数据；只有发现另一个独立旧数据库实例时，才需要额外迁移它。

#### D. “不建议接入数据库”与用户最新目标冲突

原报告反对方案 C 的理由是双数据源冲突。这个风险判断本身成立，但不能据此继续让文件系统作为唯一列表源。正确解法不是把两套列表并行展示，而是新建**统一的数据库历史目录**：文件系统只保存物理文件；事件表和 Checkpoint 表继续保存运行历史细节；统一主表负责任务发现、展示、索引和关联。

### 2.3 原报告中尚不能由本次代码审查独立验证的现场数据

以下数字和运行现象均保留为原报告记录，不将其写成已在本次环境复测的结论：

- `outputs/` 下 71 个 `console-*` 目录、其中 10 个有效 `console_run.json`、61 个孤儿目录。
- `workflow_runs` 1 行、`checkpoints` 8,020 行/463 个 thread、`workflow_run_events` 5,882 行/12 个 thread、`chat_sessions` 16 行。
- `edb-postgres16` 容器状态、`edb_pgdata` 卷来源、`PID 3300`、端口 `7860`。
- `recovered_pg/full_dump.sql` 不存在及历史目录迁移位置。
- 10 条记录的时间戳、绝对路径失效情况和孤儿目录 mtime。

执行前必须重新采集真实值，不能把这批旧快照硬编码进导入脚本。

---

## 3. 当前架构的问题清单

### 3.1 数据源职责混乱

当前系统至少有三套持久化信息：

- 任务主记录：`outputs/<thread_id>/console_run.json`。
- 工作流事件：PostgreSQL `workflow_run_events`。
- 工作流状态/恢复快照：`workflow_runs` 与 LangGraph Checkpoint 表。

它们都包含部分任务信息，但没有统一的任务目录表。历史列表必须先找到文件目录，才能显示任务；即使 PostgreSQL 里仍然存在事件和 Checkpoint，只要没有文件记录，就不能从创建台历史列表发现它。

### 3.2 输出根路径绑定代码副本

`config.CONSOLE_OUTPUTS_ROOT` 的默认值绑定 `config.py` 所在仓库目录。代码复制到 OneDrive、E 盘、C 盘或新的 clone 后，默认 `outputs/` 可能改变。

**影响：** 同一份任务元数据可能指向不同目录；新代码副本无法自动发现旧目录。

### 3.3 主记录缺失时没有恢复通路

有效列表必须同时满足：

- 文件夹名满足 `console-<12hex>`；
- 文件夹内存在 `console_run.json`；
- JSON 可解析。

孤儿目录没有导入或反向重建机制。当前 61 个孤儿目录不能进入历史列表。

### 3.4 绝对路径不具备可移植性

旧记录中 `files[].path`、`initial_state_path`、`log_path` 等字段可能指向 OneDrive 或已不存在的仓库副本。直接读取这些绝对路径会失败。

不能用简单字符串替换路径前缀作为最终方案，因为：

- 可能替换错误的同名前缀；
- 可能产生越过任务目录的路径；
- 无法处理多个旧仓库根和重复 thread 目录；
- 文件可能已经在新目录中，但旧记录仍指向旧机器。

### 3.5 当前历史 API 的读路径不纯

`GET /api/console/runs` 当前调用 `reap_now()`，再调用文件系统扫描式 `list_console_runs()`。这意味着列表 API 并非单纯数据库查询，读取页面还可能触发状态收割/对账。

新方案要求：列表查询是只读数据库查询，不因刷新页面而扫描文件系统或修改运行记录。进程收割和状态对账应从历史查询路径拆出，由独立维护入口完成。

### 3.6 前端空态不能区分数据为空和请求失败

`web/monitor.html` 中 `loadHistory()` 在 HTTP 非成功或网络异常时直接返回。前端初始化的 `historyRows` 又是空数组，因此可能把后端错误显示为“暂无任务”。

### 3.7 缺少历史导入的审计和幂等能力

当前没有：

- 导入批次 ID；
- 源目录/文件身份记录；
- 已导入项唯一键；
- 重复 thread 冲突报告；
- 逐条成功/跳过/失败统计；
- 断点续跑；
- 数据导入前后的核对报告。

### 3.8 现有迁移与 Checkpoint 边界必须保护

指定基线 `db/migrations.py` 中应用层迁移版本为 1–5：

- 001：`chat_sessions`；
- 002：`workflow_runs`；
- 003：客户端编码设置；
- 004：`workflow_run_events`；
- 005：`workflow_chat_links`。

迁移器已具备事务、advisory lock 和迁移版本台账。新功能应追加版本 6，不能重写已发布的 1–5。

LangGraph Saver 的 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations` 由 Saver 管理。**严禁在应用迁移 006 中重建、清空、改写或手工导入这些表。**

---

## 4. 目标架构设计

### 4.1 架构原则

1. **单一主数据源：** 任务是否存在、历史列表、任务状态投影、创建参数和文件索引，以 PostgreSQL 历史目录为准。
2. **文件与元数据分离：** 数据库保存元数据与相对路径；视频/草稿/日志保留在持久化磁盘。
3. **事件与快照分离：** `workflow_run_events` 保存事件序列；Checkpoint 表保存 LangGraph 恢复状态；历史目录只维护任务级索引和展示元数据。
4. **精确关联：** 所有跨表关联使用原始 `thread_id`，不对旧 thread ID 重新生成或模糊匹配。
5. **可追溯：** 每条导入数据都保存来源类型、来源定位、导入时间、证据等级和处理结果。
6. **不伪造历史：** 缺字段就保留 NULL/unknown；不能把目录复制时间当作任务创建时间。
7. **失败关闭：** 数据库不可用时历史 API 返回明确 503，不能回退扫描文件目录并把结果伪装成正常历史。
8. **增量兼容：** 先建表、导入、双写校验，再切读路径；不一次性删除旧记录文件。

### 4.2 组件关系

```mermaid
flowchart TB
    UI[监控首页 / 创建台] --> API[历史任务 API]
    API --> HR[History Repository]
    HR --> CAT[(PostgreSQL: workflow_history_runs)]
    HR --> ART[(PostgreSQL: workflow_history_artifacts)]
    HR --> SRC[(PostgreSQL: workflow_history_sources)]
    HR --> EVT[(workflow_run_events)]
    HR --> CK[(LangGraph Checkpoint tables)]
    HR --> RUN[(workflow_runs)]
    API --> FS[受控文件解析器]
    FS --> DISK[(outputs / 持久化媒体目录)]
    IMP[历史导入器] --> HR
    IMP --> SCAN[旧 outputs 根目录扫描]
    IMP --> DBSCAN[现有 PG 线程清单扫描]
    SCAN --> IMP
    DBSCAN --> IMP
```

### 4.3 新增数据库表

#### A. `workflow_history_runs`：统一历史任务主表

建议字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `thread_id` | `TEXT PRIMARY KEY` | 原始 thread ID，唯一任务标识，不重新生成 |
| `run_kind` | `TEXT NOT NULL` | `console`、`workflow_only`、`legacy_orphan`、`unknown` |
| `status` | `TEXT NOT NULL` | 当前历史状态投影；无法判断时为 `unknown` |
| `source_status` | `TEXT NULL` | 原始文件/旧台账的状态值，保留原始语义 |
| `controller` | `TEXT NULL` | `agent_gate`、legacy controller 等 |
| `agent` | `TEXT NULL` | Claude/MCode/Qoder 等运行 Agent |
| `worker_backend` | `TEXT NULL` | 原记录中的 worker backend |
| `llm_backend` | `TEXT NULL` | 原记录中的 LLM backend |
| `created_at` | `TIMESTAMPTZ NULL` | 有证据的真实创建时间；无证据允许 NULL |
| `created_at_source` | `TEXT NULL` | `console_record`、`first_event`、`checkpoint`、`unknown` 等 |
| `started_at` | `TIMESTAMPTZ NULL` | 有证据才填充 |
| `finished_at` | `TIMESTAMPTZ NULL` | 有终态证据才填充 |
| `updated_at` | `TIMESTAMPTZ NOT NULL` | 数据库记录最近更新时间 |
| `video_count` | `INTEGER NOT NULL DEFAULT 0` | 可确认的视频文件数量 |
| `metadata_completeness` | `TEXT NOT NULL` | `complete`、`partial`、`event_only`、`checkpoint_only`、`workflow_only` |
| `storage_root_key` | `TEXT NULL` | 逻辑存储根标识，不存用户界面可操作的任意绝对路径 |
| `task_relpath` | `TEXT NULL` | 相对于配置存储根的任务目录路径 |
| `record_json` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 原始 console 记录的结构化副本，保留旧字段 |
| `initial_state_json` | `JSONB NULL` | 初始 State 的只读副本（按敏感信息策略过滤） |
| `metadata_json` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 来源摘要、缺失原因、迁移备注等 |
| `first_seen_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | 首次登记时间 |
| `imported_at` | `TIMESTAMPTZ NULL` | 导入时间；新任务可为空 |
| `deleted_at` | `TIMESTAMPTZ NULL` | 软删除字段；默认历史查询排除软删除项 |

状态约束至少覆盖当前系统使用的状态：

`prepared`、`starting`、`running`、`waiting_human`、`completed`、`failed`、`cancelled`、`need_input`、`budget_exhausted`、`stalled`、`crashed`、`suspended`、`orphaned`、`unknown`。

如代码中出现新状态，必须同步更新状态常量、迁移约束与前端标签测试；禁止静默映射成 `completed`。

#### B. `workflow_history_artifacts`：任务文件索引

建议字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | `BIGSERIAL PRIMARY KEY` | 文件索引 ID |
| `thread_id` | `TEXT NOT NULL` | 外键关联 `workflow_history_runs.thread_id` |
| `storage_root_key` | `TEXT NOT NULL` | 逻辑存储根标识 |
| `relative_path` | `TEXT NOT NULL` | 相对任务目录路径，统一使用 `/` 分隔 |
| `artifact_type` | `TEXT NOT NULL` | `input_video`、`initial_state`、`run_log`、`drive_log`、`draft`、`delivery`、`storyline`、`other` |
| `original_name` | `TEXT NULL` | 原始文件名 |
| `size_bytes` | `BIGINT NULL` | 文件大小 |
| `sha256` | `TEXT NULL` | 可选 SHA-256 校验值 |
| `is_present` | `BOOLEAN NOT NULL DEFAULT TRUE` | 导入/查询时是否确认文件存在 |
| `metadata_json` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 文件探测信息等 |
| `created_at` | `TIMESTAMPTZ NULL` | 文件时间信息；不等同任务创建时间 |
| `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | 索引更新时间 |

唯一约束：`(thread_id, storage_root_key, relative_path)`。

安全规则：`relative_path` 不允许盘符绝对路径、UNC 路径、`..` 路径穿越、空路径或以 `/` 开头。解析后必须确认物理路径仍位于受信任存储根之内。

#### C. `workflow_history_sources`：历史来源登记

用于说明每条任务记录是从哪里发现的，建议字段：

- `id BIGSERIAL PRIMARY KEY`
- `thread_id TEXT NOT NULL REFERENCES workflow_history_runs(thread_id)`
- `source_type TEXT NOT NULL`：`console_run_json`、`output_directory`、`workflow_runs`、`workflow_run_events`、`langgraph_checkpoint`、`manual`
- `source_key TEXT NOT NULL`：源记录唯一定位，例如 `primary:console-.../console_run.json` 或 `workflow_run_events:console-...`
- `source_payload JSONB NOT NULL DEFAULT '{}'::jsonb`：源摘要，不复制完整事件/Checkpoint 大对象
- `content_hash TEXT NULL`：源文件/JSON 内容哈希（可选）
- `first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()`
- `last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()`
- 唯一约束：`(source_type, source_key)`

事件源摘要可保存 `event_count`、`first_event_id`、`last_event_id`、`first_occurred_at`、`last_occurred_at`；Checkpoint 源摘要可保存 `checkpoint_count` 及可确认的时间范围。**事件行和 Checkpoint blob 本体仍留在原有表中，不复制到来源摘要表。**

#### D. `workflow_history_import_batches`：导入批次

记录批次 ID、来源根目录、开始/结束时间、运行模式、状态、统计和错误摘要。批次至少支持 `planned`、`running`、`completed`、`completed_with_errors`、`failed`、`rolled_back`。

#### E. `workflow_history_import_items`：逐条导入审计

记录批次、来源类型、来源键、thread ID、处理动作（`inserted`、`updated`、`skipped`、`conflict`、`failed`）、状态、错误信息、源哈希和完成时间。支持批次内断点续跑；跨批次幂等由 `workflow_history_sources` 唯一约束和内容哈希共同保证。

### 4.4 既有表的职责边界

| 既有表/组件 | 新架构中的职责 | 是否搬表/重写 |
|---|---|---|
| `workflow_runs` | 旧有 workflow 最新状态台账；导入线程索引 | 否，保留原表和行 |
| `workflow_run_events` | 运行/节点事件序列、状态派生、SSE 补发 | 否，保留原表和行 |
| `checkpoints` | LangGraph checkpoint 快照 | 否，Saver 管理 |
| `checkpoint_blobs` | Checkpoint blob 附属数据 | 否，Saver 管理 |
| `checkpoint_writes` | Checkpoint pending writes | 否，Saver 管理 |
| `checkpoint_migrations` | Saver 自身迁移台账 | 否，Saver 管理 |
| `chat_sessions` | legacy 聊天会话表 | 否，保留原数据，不默认显示为工作流任务 |
| `workflow_chat_links` | legacy 会话与 thread 关联数据 | 否，保留原数据 |
| `console_run.json` | 兼容期本地副本/迁移输入；不再作为读取权威 | 过渡期保留；验证完成前不删除 |

### 4.5 历史列表的状态优先级

统一规则：

1. 若 `workflow_run_events` 有可用的最近事件，按 `web/api_workflow.py::_derive_state()` 的状态语义派生状态。
2. 没有可识别事件时，使用 `workflow_history_runs.status` 中的数据库状态投影。
3. 对仍在运行的任务，生命周期服务应在状态迁移时更新主表；事件表追加和状态投影更新应在同一事务/统一 repository 层中处理。
4. 仅有 Checkpoint、没有事件和已知主状态时，状态为 `unknown` 或 `checkpoint_only`，不能推断为成功或正在运行。
5. 旧 `workflow_runs.status='suspended'` 可映射到 UI 的等待状态，但 `source_status` 保留原值。
6. `console_run.json` 和 Agent Gate 控制文件在过渡期可以用作运维/恢复辅助，但不能再作为历史列表的主查询来源。

### 4.6 文件路径策略

数据库中只保存：

- `storage_root_key`：逻辑存储根，例如 `console_primary`、`legacy_root_01`；
- `task_relpath`：相对于存储根的任务目录；
- `relative_path`：相对于任务目录的文件路径。

绝对路径仅可在迁移审计信息中保留为受限原始来源字段，不直接用于 API 响应和文件打开操作。

路径解析器必须：

1. 从服务端配置的 allowlist 解析 `storage_root_key`；
2. 对 `task_relpath` 和 `relative_path` 做规范化；
3. `resolve()` 后校验位于根目录之下；
4. 不接受客户端提交的任意绝对路径；
5. 文件不存在时返回 `artifact_missing`，不使整条任务历史消失。

### 4.7 输出根目录稳定化

`CONSOLE_OUTPUTS_ROOT` 不应继续在生产环境隐式跟随代码副本。建议：

- 生产环境显式配置绝对路径；
- 开发环境可以保留仓库内默认值；
- 启动日志打印最终解析的 root key 和路径；
- `APP_ENV=production` 且未显式配置持久化根时启动失败或发出明确高优先级告警；
- 历史目录迁移不要求把大视频文件存入数据库。

---

## 5. 历史数据导入设计

### 5.1 导入范围

本次历史迁移必须覆盖三类来源，并在统一主表中去重：

**来源 A：文件系统任务目录**

- 所有已配置旧输出根中的 `console-*` 目录；
- 有效 `console_run.json`；
- 缺失记录文件的孤儿目录；
- `initial_state.json`、输入视频、运行日志、Agent Gate 产物、storyline、草稿和交付产物等文件清单。

**来源 B：原 `video_workflow` 数据库中的任务线程**

- `workflow_runs` 的所有 thread ID；
- `workflow_run_events` 的所有 distinct thread ID；
- LangGraph `checkpoints` 的所有 distinct thread ID。

它们已经在原库中的数据不做重复写入；只将线程摘要登记进 `workflow_history_runs` / `workflow_history_sources`，并保留对原事件和 Checkpoint 表的原生关联。

**来源 C：其他可能存在的旧数据库副本**

执行前若发现另一个 PostgreSQL 实例、数据库备份或历史卷，必须先作为独立来源盘点。不得直接覆盖当前库；先恢复到隔离的临时数据库，核实版本/行数/来源后，再按 thread ID 和源身份做增量合并。

`chat_sessions` 是聊天会话，不应因为它是一张历史表就自动伪装成工作流任务。它及其现存数据必须保留；若后续明确要求恢复聊天会话 UI，应独立设计会话迁移，不纳入本次任务历史列表。

### 5.2 三种主要导入情形

| 情形 | 导入规则 | 状态与完整性 |
|---|---|---|
| 有效 JSON 记录 | 解析 JSON、保留原字段、规范化路径、扫描文件清单 | `metadata_completeness=complete`，状态优先使用有效事件/状态记录 |
| 孤儿目录（无 JSON） | 以目录名作为 thread ID，扫描文件清单，读取存在的 initial state/事件/Checkpoint 摘要 | `run_kind=legacy_orphan`，`metadata_completeness=partial`；默认状态 `unknown` |
| 只有 PG 事件/Checkpoint/台账的线程 | 按原始 thread ID 登记，不要求存在 `outputs` 目录 | `event_only`、`checkpoint_only` 或 `workflow_only`；无终态证据时 `unknown` |

### 5.3 创建时间与状态的证据规则

**created_at 来源优先级：**

1. 有效 `console_run.json.created_at`；
2. 明确的工作流首事件 `occurred_at`；
3. 可确认的 Checkpoint 时间字段（先按当前 Saver schema 检查字段，不可假设一定存在）；
4. 无可靠来源则 `created_at=NULL`，列表按 `imported_at` 或 `first_seen_at` 排序，并在 UI 标注“创建时间未知”。

禁止使用目录 mtime 直接冒充创建时间。原报告中的 71 个目录 mtime 接近，可能是复制时间。

**状态来源优先级：**

1. 可解释的最新工作流事件；
2. 有效 `console_run.json.status` 或 `workflow_runs.status`；
3. 可确认的 Agent Gate/Checkpoint 状态证据；
4. 没有可靠证据则 `unknown`。

不能仅因为目录存在、Checkpoint 存在或日志存在就标为成功。

### 5.4 线程去重与冲突规则

- 数据库主键为原始 `thread_id`。
- `console-*` 与 `video-*` 等不同格式的 thread ID 不得自动互相改名。
- 多个旧根目录出现相同 thread ID 时，登记多个 source；比较 JSON 内容哈希和文件清单。
- 若多个来源的 `console_run.json` 内容冲突，默认记录 `conflict`，不自动用目录 mtime 覆盖。
- 选取主记录时优先：JSON 合法、schema_version 较高、来源根优先级明确、业务时间证据完整。无法唯一确定时保留冲突状态并要求人工判定。
- 对重复 artifact 使用 `(thread_id, storage_root_key, relative_path)` 去重；不同 root 下同名文件不视为同一文件。

### 5.5 路径重定位规则

旧 JSON 里的绝对路径只用于推断原始路径，不直接打开：

1. 管理员通过 `--source-root` 或环境配置明确提供旧存储根；
2. 导入器对绝对路径做标准化；
3. 只有路径位于已登记旧 root 之下时才计算相对路径；
4. 对计算出的相对路径进行 `..`/盘符/UNC 检查；
5. 将路径映射到新的 storage root key；
6. 实际文件存在则登记 `is_present=true`；不存在则登记 `is_present=false` 并保留来源说明；
7. 对 `initial_state_path`、`log_path`、`files[].path`、交付目录和草稿路径采用同一套解析器，不只修复 `initial_state_path`。

禁止用普通字符串 `replace()` 对所有路径做全局替换。

### 5.6 导入程序设计

新增脚本建议：

`scripts/import_history_to_postgres.py`

要求：

- 默认 dry-run，不产生任何数据库或文件写入；
- 支持多个 `--source-root`；
- 支持 `--include-db-threads`，从原生表枚举线程；
- 支持 `--apply` 显式写入；
- 支持 `--batch-id` / 自动生成批次 ID；
- 支持 `--resume` 断点续跑；
- 支持 `--verify-hash` 对文件计算 SHA-256（视频大文件默认可关闭，避免 dry-run 长时间读取整个媒体文件）；
- 支持输出 JSON/Markdown 导入报告；
- 对每条记录记录 inserted/updated/skipped/conflict/failed；
- 任意单条损坏不得让整个扫描中断；数据库连接失败、schema 错误或目标库不符必须 fail-closed；
- 不删除、不改名、不移动源文件；不重写源 `console_run.json`；不手工写入 Saver 表。

建议命令接口（脚本实现后使用）：

```powershell
# 只读预览：不写数据库、不修改文件
.\.venv\Scripts\python.exe scripts\import_history_to_postgres.py `
  --source-root .\outputs `
  --include-db-threads `
  --dry-run `
  --report .\reports\history-import-dry-run.json

# 确认预览报告、备份与目标数据库后，才执行写入
.\.venv\Scripts\python.exe scripts\import_history_to_postgres.py `
  --source-root .\outputs `
  --include-db-threads `
  --apply `
  --report .\reports\history-import-apply.json

# 对已中断批次续跑（实现时必须校验 batch_id 与来源配置一致）
.\.venv\Scripts\python.exe scripts\import_history_to_postgres.py `
  --batch-id <实际批次ID> `
  --resume `
  --apply
```

如果存在多个旧输出根，必须逐个显式添加 `--source-root`。不能在没有盘点的情况下对整个 C:/D:/E: 递归搜索所有文件。

### 5.7 幂等性规则

1. `workflow_history_runs.thread_id` 主键确保任务不重复。
2. `workflow_history_sources(source_type, source_key)` 唯一约束确保同一来源不会重复登记。
3. `workflow_history_artifacts(thread_id, storage_root_key, relative_path)` 唯一约束确保文件索引不重复。
4. 每个 import item 记录输入哈希和处理动作。
5. 再次执行时：源哈希未变化 → `skipped`；源变化 → 记录差异后执行受控更新；存在冲突 → `conflict`，不得静默覆盖。
6. 导入程序不删除数据库已有事件、Checkpoint 或原始业务记录。

---

## 6. 新任务写入与历史读取改造

### 6.1 新任务创建流程

新任务创建改为以下顺序：

```mermaid
sequenceDiagram
    participant UI as 创建台
    participant API as Console API
    participant FS as 文件存储
    participant DB as PostgreSQL History Repository
    participant Worker as Agent Gate / Workflow
    UI->>API: POST /api/console/runs
    API->>FS: 创建任务目录并保存视频/initial_state
    FS-->>API: 返回相对路径和文件元数据
    API->>DB: 事务写入 workflow_history_runs + artifacts
    DB-->>API: commit
    API->>Worker: 启动工作流
    Worker->>DB: 持续追加事件/更新状态投影
    DB-->>UI: 202 + thread_id
```

实施要求：

- 视频上传和任务目录准备成功后，写入数据库主记录及 artifact 索引。
- 数据库写入失败时，不启动 worker；清理由本次请求新建且尚未提交的目录，保留失败审计日志。
- 数据库提交后启动 worker；启动失败时更新数据库状态为明确 `failed` 或 `prepared`，保存错误信息；不伪装成成功。
- `console_run.json` 可在兼容期继续作为本地副本写入，但它只是镜像，不是历史读取权威。
- 不允许出现任务启动成功但数据库没有主记录的情况。

### 6.2 状态写入

统一新增 `db/history_repository.py`，集中实现：

- `create_history_run()`
- `update_history_run()`
- `update_history_status()`
- `upsert_history_artifacts()`
- `list_history_runs()`
- `get_history_run()`
- `record_history_source()`
- `create_import_batch()` / `finish_import_batch()`
- `record_import_item()`
- `soft_delete_history_run()`

运行状态更新必须从创建、启动、等待人工、恢复、取消、完成、失败等生命周期入口调用统一 repository。对 `workflow_run_events` 的新增事件，应在同一事务中维护对应的主表状态投影（若历史主表已存在该 thread）；否则先写事件、后登记历史主表时由导入/登记流程回填最新事件摘要。

Agent Gate 的文件状态允许保留为控制器内部状态或排障辅助，但历史 API 不应在每次列表读取时依赖 Gate 目录扫描。可观察的状态转换需要由控制器状态变化事件或统一状态更新入口写入数据库。

### 6.3 历史列表 API

保持既有前端兼容字段，底层实现切换到数据库：

`GET /api/console/runs?limit=50`

建议返回：

```json
{
  "ok": true,
  "runs": [
    {
      "thread_id": "console-8956e4f14bf1",
      "created_at": "2026-11-29T04:53:45Z",
      "record_status": "starting",
      "state": "unknown",
      "controller": "agent_gate",
      "agent": "qoder",
      "llm_backend": null,
      "video_count": 2,
      "metadata_completeness": "complete",
      "artifact_health": "partial"
    }
  ],
  "page": {
    "limit": 50,
    "next_cursor": null,
    "has_more": false
  }
}
```

上例仅用于说明响应形状，不代表某条现场任务的真实状态。

要求：

- 列表 SQL 只查询历史主表和必要的事件摘要；不扫描 `outputs/`；
- 默认过滤 `deleted_at IS NOT NULL`；
- 限制 `limit` 上限，例如 100；
- 数据量变大后使用基于 `(created_at, thread_id)` 的 keyset pagination，不依赖大 offset；
- 时间未知的历史记录排在有时间记录之后，并显示“创建时间未知”；
- 状态字段沿用现有前端契约，新增字段向后兼容。

数据库不可用返回 HTTP 503，例如：

```json
{
  "ok": false,
  "error": {
    "code": "history_store_unavailable",
    "message": "历史数据库暂时不可用，请检查 PostgreSQL 连接"
  }
}
```

严禁捕获数据库异常后返回 `{"ok":true,"runs":[]}`。

### 6.4 详情、日志和交付 API

以下接口必须以数据库主记录作为任务是否存在的判断依据：

- `GET /api/console/runs/{thread_id}`
- `GET /api/console/runs/{thread_id}/logs`
- `GET /api/console/runs/{thread_id}/delivery`
- `GET /api/console/runs/{thread_id}/gates`
- `GET /api/console/runs/{thread_id}/content-details`
- `POST /api/console/runs/{thread_id}/open-draft-dir`
- `POST /api/console/runs/{thread_id}/resume`
- `POST /api/console/runs/{thread_id}/cancel`
- 删除/软删除相关入口

其中日志、交付物、草稿和视频仍从文件系统读取，但必须先从 DB 取得受信任的 artifact 索引，再由服务端路径解析器定位物理文件。

事件与节点历史继续复用：

- `GET /api/workflow/runs/{thread_id}`
- `GET /api/workflow/runs/{thread_id}/events`

Checkpoint 详情继续走 `web.gate_state` / Postgres Saver。禁止通过历史主表 JSONB 复制整个 Checkpoint 内容。

### 6.5 清理历史读取路径中的文件扫描

历史读路径切换后，必须逐项审计并替换：

- `list_console_runs()` 的文件枚举逻辑；
- `get_console_run()` 对 `console_run.json` 的强依赖；
- API 对 `console_run.json` 是否存在的判断；
- `reconcile_stale_starting()`、`reap_now()` 对历史列表请求的隐式副作用；
- `monitor.html` 中的错误静默处理。

`reap_now()` 和 stale reconciliation 不应再由 `GET /api/console/runs` 隐式触发。改为独立维护操作或受控后台维护任务，并且以 DB 记录枚举需要核对的任务。

---

## 7. PostgreSQL 迁移方案

### 7.1 新迁移版本

指定基线的 `db/migrations.py` 目前有版本 1–5。新增：

`Migration(version=6, name="create_workflow_history_catalog", ...)`

迁移 006 只新增历史目录相关表、约束和索引，不修改或删除旧表，不操作 LangGraph Saver 表。

### 7.2 迁移 DDL 约束

- 所有新表使用 `CREATE TABLE IF NOT EXISTS` 或可重入的守卫语句。
- 约束创建应检查 `pg_constraint` 并支持重复执行。
- 索引使用 `CREATE INDEX IF NOT EXISTS`。
- 外键只指向新目录表，不强制要求所有旧 thread 都有 `workflow_runs` 行。
- 不对已有大表执行不必要的全表锁/重写。
- 使用现有 `app_schema_migrations` 和 `pg_advisory_xact_lock` 迁移机制。
- 迁移 1–5 的定义和版本号保持不变。

### 7.2.1 迁移 006 的 DDL 草案

以下 SQL 是与本设计对应的 DDL 草案。实际落地时应将语句拆入 `Migration(version=6, ...)`，并为约束添加幂等守卫；不要在生产环境直接复制执行。

```sql
CREATE TABLE IF NOT EXISTS workflow_history_runs (
    thread_id              TEXT PRIMARY KEY
                           CHECK (thread_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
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
    record_json            JSONB NOT NULL DEFAULT '{}'::jsonb,
    initial_state_json     JSONB,
    metadata_json          JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    imported_at            TIMESTAMPTZ,
    deleted_at             TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_workflow_history_runs_created
    ON workflow_history_runs (created_at DESC, thread_id DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_workflow_history_runs_status
    ON workflow_history_runs (status, updated_at DESC)
    WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS workflow_history_artifacts (
    id              BIGSERIAL PRIMARY KEY,
    thread_id       TEXT NOT NULL
                    REFERENCES workflow_history_runs(thread_id) ON DELETE RESTRICT,
    storage_root_key TEXT NOT NULL,
    relative_path   TEXT NOT NULL,
    artifact_type   TEXT NOT NULL,
    original_name   TEXT,
    size_bytes      BIGINT CHECK (size_bytes IS NULL OR size_bytes >= 0),
    sha256          TEXT,
    is_present      BOOLEAN NOT NULL DEFAULT TRUE,
    metadata_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (thread_id, storage_root_key, relative_path)
);

CREATE INDEX IF NOT EXISTS idx_workflow_history_artifacts_thread
    ON workflow_history_artifacts (thread_id);

CREATE TABLE IF NOT EXISTS workflow_history_sources (
    id              BIGSERIAL PRIMARY KEY,
    thread_id       TEXT NOT NULL
                    REFERENCES workflow_history_runs(thread_id) ON DELETE RESTRICT,
    source_type     TEXT NOT NULL
                    CHECK (source_type IN (
                        'console_run_json','output_directory','workflow_runs',
                        'workflow_run_events','langgraph_checkpoint','manual'
                    )),
    source_key      TEXT NOT NULL,
    source_payload  JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_hash    TEXT,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_type, source_key)
);

CREATE INDEX IF NOT EXISTS idx_workflow_history_sources_thread
    ON workflow_history_sources (thread_id);

CREATE TABLE IF NOT EXISTS workflow_history_import_batches (
    id              BIGSERIAL PRIMARY KEY,
    status          TEXT NOT NULL DEFAULT 'planned'
                    CHECK (status IN (
                        'planned','running','completed',
                        'completed_with_errors','failed','rolled_back'
                    )),
    source_roots    JSONB NOT NULL DEFAULT '[]'::jsonb,
    mode            TEXT NOT NULL CHECK (mode IN ('dry_run','apply','resume')),
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    counts_json     JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_summary   JSONB NOT NULL DEFAULT '[]'::jsonb
);

CREATE TABLE IF NOT EXISTS workflow_history_import_items (
    id              BIGSERIAL PRIMARY KEY,
    batch_id        BIGINT NOT NULL
                    REFERENCES workflow_history_import_batches(id) ON DELETE RESTRICT,
    source_type     TEXT NOT NULL,
    source_key      TEXT NOT NULL,
    thread_id       TEXT,
    action          TEXT NOT NULL
                    CHECK (action IN (
                        'inserted','updated','skipped','conflict','failed'
                    )),
    status          TEXT NOT NULL,
    content_hash    TEXT,
    error_message   TEXT,
    processed_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, source_type, source_key)
);

CREATE INDEX IF NOT EXISTS idx_workflow_history_import_items_batch
    ON workflow_history_import_items (batch_id, action);
```

注意：上述 DDL 用于冻结结构讨论，不替代实际 migration review。`relative_path`、`task_relpath` 的路径安全校验必须在 Python 解析层执行；若需要数据库层额外 CHECK，应补充 Windows 盘符、UNC 和 `..` 的完整测试，不能用一条未经验证的正则代替安全解析。

### 7.3 SQL_ASCII 兼容要求

当前项目已有 PostgreSQL 字符集特殊处理：`db.connection.connection()` 将客户端编码设置为 UTF-8；写 JSONB 时必须避免默认 `ensure_ascii=True` 造成 SQL_ASCII 环境的 unicode 转换问题。

新 repository/importer 必须：

- 统一通过 `db.connection.connection()` 创建连接；
- JSONB 采用 `json.dumps(value, ensure_ascii=False)` 后以 `%s::jsonb` 写入，或遵循项目已验证的 `configure_json_dumps()` 全局设置；
- 测试包含中文提示词、中文文件名和中文错误信息；
- 不假设 TEXT 字段在所有已有连接中一定以 `str` 而不是 `bytes` 返回。

### 7.4 启动顺序

1. 连接目标 PostgreSQL；
2. 确认 `current_database()` 为预期 `video_workflow`（或由显式配置的目标 DB 名确认）；
3. 执行现有迁移器，应用待执行的版本 6；
4. 检查 `app_schema_migrations` 中版本 1–6 完整；
5. 再启用新的历史 repository/API。

如果生产环境数据库目标解析到意外库、错误容器或测试库，必须停止，不允许自动创建一个新库后把它当成原数据库。

---

## 8. 前端修改

### 8.1 历史列表状态

前端最少需要区分：

| 状态 | 显示内容 |
|---|---|
| `loading` | 正在加载历史任务 |
| `empty` | 数据库查询成功，确实没有任务 |
| `loaded` | 已加载历史任务 |
| `error` | PostgreSQL/API 查询失败，显示错误和重试入口 |
| `partial` | 任务元数据存在，但部分文件缺失或历史信息不完整 |

### 8.2 每条历史任务的完整性提示

- `complete`：主记录和基本元数据完整；文件是否存在由 artifact 健康状态另行表达。
- `partial`：目录可发现，但缺少原始记录或部分字段。
- `event_only`：只有事件记录，没有创建台元数据。
- `checkpoint_only`：只有 Checkpoint 线程，没有其他历史证据。
- `workflow_only`：只有 `workflow_runs` 台账。

UI 不得把这些记录伪装成完整创建台任务；可以显示“历史元数据不完整”标签，但允许用户查看可用事件/Checkpoint 信息。

### 8.3 搜索和分页

首期保留 thread ID 搜索；列表 API 支持 cursor pagination。前端不能因为一次分页只返回 50 条就误显示“总共只有 50 条”。后端要返回 `has_more` 或 cursor。

---

## 9. 分阶段执行计划

> 执行安全要求：本计划包含 PostgreSQL DDL、数据写入和文件目录扫描。每个有副作用的阶段必须先展示执行清单、目标数据库/来源根、预计变更和回滚方式，并得到明确确认后再执行。任何参数变化都重新核对计划。本文当前仅生成方案，不执行这些动作。

### 阶段 0：固定基线与只读盘点

**目标：** 证明当前仓库、服务和数据库真实状态，确认所有历史来源。

任务：

1. 确认 `git rev-parse HEAD` 与目标 commit；若已经前进，重新审查变更，不得直接套用旧行号。
2. 确认 `CONSOLE_OUTPUTS_ROOT` 实际解析值、所有候选旧 outputs 根目录和文件系统可读性。
3. 统计任务目录、有效 JSON、损坏 JSON、孤儿目录及每个目录下的 artifact 清单。
4. 连接当前 PostgreSQL，只读采集 `current_database()`、版本、字符集、迁移版本和各表数量。
5. 按 distinct thread ID 采集 `workflow_runs`、`workflow_run_events`、`checkpoints` 的线程集合。
6. 采集旧根目录重复 thread ID、内容冲突、绝对路径失效和缺失文件清单。
7. 生成 `history-inventory-<timestamp>.json` 和 Markdown 报告。

验收：

- 已确认目标库确实是原 `video_workflow`；
- 所有扫描根目录都明确记录；
- 所有来源都有数量和线程 ID 清单；
- 不存在“扫描失败却按空目录继续”的情况；
- 本阶段数据库只读，文件零修改。

### 阶段 1：数据库备份与恢复验证

**目标：** 在任何 DDL/导入之前得到可验证备份。

建议 PowerShell 命令（实际执行前确认容器名、数据库名和备份盘空间）：

```powershell
New-Item -ItemType Directory -Force .\backups | Out-Null

docker exec edb-postgres16 pg_dump -U postgres -d video_workflow -Fc `
  -f /tmp/video_workflow_before_history_20261204.dump

docker cp edb-postgres16:/tmp/video_workflow_before_history_20261204.dump `
  .\backups\video_workflow_before_history_20261204.dump

docker exec edb-postgres16 pg_restore --list `
  /tmp/video_workflow_before_history_20261204.dump
```

说明：

- 使用在线当前库做新备份；不依赖已经丢失的旧 `full_dump.sql`。
- 先确认备份文件存在、大小合理、`pg_restore --list` 可读取。
- 建议把备份复制到独立磁盘；不要仅把唯一备份留在 PostgreSQL 数据卷内部。
- 需要恢复演练时，先恢复到隔离测试库，不直接覆盖生产 `video_workflow`。
- 对 `outputs` 源目录另外制作只读清单；如需要搬迁文件，单独备份源目录。

验收：备份文件、文件大小、SHA-256、`pg_restore --list` 输出和数据库基线计数均已留档。

### 阶段 2：实现数据库历史目录迁移 006

**修改文件：**

- `db/migrations.py`
- `tests/unit/test_db_migrations.py`
- 新增 `tests/integration/test_history_catalog_migrations.py`

任务：

1. 增加 5 张历史目录相关表和索引。
2. 追加迁移版本 6；禁止改写 1–5。
3. 增加状态、run_kind、完整性枚举约束。
4. 增加来源、artifact 的唯一约束与外键。
5. 检查迁移在空库、版本 5 已存在的旧库、重复执行三种场景下的行为。
6. 核对迁移 SQL 不引用、不修改 Saver 四表。

验收：

- 原迁移版本不变；新库和现有库都可升级到 6；
- 重复执行没有重复建表或重复迁移记录；
- 故意注入 DDL 失败时整批事务回滚；
- Saver 四表行数和结构未变化。

### 阶段 3：实现 History Repository

**新增文件：** `db/history_repository.py`

**测试文件：**

- `tests/unit/test_history_repository.py`
- `tests/integration/test_history_repository_postgres.py`

任务：

1. 实现历史主表 CRUD（默认只软删除，不物理删除）。
2. 实现 artifact 索引 upsert、来源登记和导入批次审计。
3. 实现 DB 列表分页和详情查询。
4. 实现最新事件摘要关联及状态投影。
5. 统一连接、JSONB 编码、事务和异常映射。
6. 数据库不可达时明确抛出/映射为 `HistoryStoreUnavailable`，禁止返回空列表。
7. 所有查询按 thread ID 参数化，禁止拼接用户输入 SQL。

验收：重复 upsert 不增加重复记录；并发写入不会产生重复 thread；中文 JSONB 可正常存取；异常事务可回滚。

### 阶段 4：实现历史扫描和导入器（dry-run 优先）

**新增文件：**

- `scripts/import_history_to_postgres.py`
- `web/history_importer.py`（如导入逻辑需要从 CLI 独立测试）
- `tests/unit/test_history_importer.py`
- `tests/integration/test_history_importer_postgres.py`

任务：

1. 实现目录扫描、JSON schema 解析、文件 manifest 生成。
2. 实现 `console_run.json` 原绝对路径的 root mapping。
3. 实现孤儿目录的最小记录生成。
4. 实现 DB 现有 thread 集合扫描：`workflow_runs`、`workflow_run_events`、`checkpoints`。
5. 对事件和 Checkpoint 只做 thread 摘要登记，不复制/重写其底层行。
6. 实现冲突探测、内容哈希、批次审计和幂等逻辑。
7. 默认 dry-run，只输出计划；`--apply` 才写入。
8. 输出完整清单：将导入、跳过、冲突、失败、缺文件和未知时间分别列出。

首轮预期（以重新盘点结果为准）：

- 有效 JSON 约 10 条：完整元数据导入；
- 孤儿目录约 61 个：最小任务记录导入；
- DB 线程至少覆盖报告中的 463 个 Checkpoint thread、12 个 event thread 和 1 个 workflow_runs thread；
- 同一 thread 在多来源出现时合并为一条主记录和多条 source 证据。

验收：dry-run 前后数据库所有表行数不变；源文件内容/mtime 不变；重复 dry-run 输出稳定；实际执行可断点续跑。

### 阶段 5：执行一次正式历史数据导入

**前置条件：**

- 阶段 0 的来源清单已确认；
- 阶段 1 的数据库备份已验证；
- 阶段 2 迁移 006 已在目标库完成；
- 阶段 3–4 的测试已通过；
- dry-run 报告中的冲突和未知来源已人工审阅。

执行步骤：

1. 对当前原库应用迁移 006。
2. 执行 dry-run 并保存批次计划。
3. 对报告中的来源冲突、重复 thread、时间来源和失效文件逐项确认。
4. 明确批准后执行 `--apply`。
5. 导入完成后再次运行同一命令，预期所有未变化来源均为 `skipped`，新增主记录数为 0。
6. 生成导入结果报告和数据库计数对比报告。

验收：所有可发现来源都在主表或 import item 中有结论；不存在未解释的静默漏项；原始历史文件未被修改或删除。

### 阶段 6：切换历史读取 API

**修改文件：**

- `web/console_service.py`
- `web/api_console.py`
- 新增必要的 `web/history_service.py`
- `tests/unit/test_console_history.py`
- `tests/unit/test_api_console_runs.py`
- 新增数据库 API 集成测试

任务：

1. `list_console_runs()` 改为调用 History Repository，不再枚举输出目录。
2. `get_console_run()` 改为从数据库读主记录和文件索引。
3. API 的“任务是否存在”判断改为查询数据库主表。
4. logs/delivery/open-draft-dir 等文件访问经 artifact 索引和安全路径解析器进行。
5. `GET /api/console/runs` 不再通过 `reap_now()` 触发文件扫描或状态写操作。
6. 状态维护与列表查询分离；必要的 stale reconciliation 以 DB 主记录为枚举源。
7. API 对 DB 不可用返回 503，不能回退到旧文件系统列表。
8. 既有响应字段继续保留；新增完整性/文件健康状态字段。

验收：把 `CONSOLE_OUTPUTS_ROOT` 临时指向一个不存在的目录，历史列表仍能从数据库返回已登记记录；数据库断开时返回 503，而不是空列表。

### 阶段 7：前端改造

**修改文件：**

- `web/monitor.html`
- 如拆分模块，则修改 `web/static/workflow_monitor.mjs` 等对应逻辑
- `web/tests/workflow_monitor.test.mjs`

任务：

1. `loadHistory()` 明确维护 loading/empty/loaded/error 状态。
2. 非 2xx 响应读取错误详情并展示；fetch 异常展示网络错误。
3. 区分 `暂无任务` 与 `历史数据加载失败`。
4. 展示 `metadata_completeness` 和 `artifact_health`。
5. 未知创建时间、未知状态、孤儿目录恢复项均使用明确标签。
6. 支持 cursor pagination；刷新后根据 DB 数据重新加载。

验收：模拟 200 空数组、200 有数据、503、500、超时、部分文件缺失，UI 显示正确且不会混淆。

### 阶段 8：全链路回归与稳定化

测试范围：

- 新任务上传、创建、启动、完成、失败、取消和恢复；
- 浏览器刷新、服务重启、代码目录迁移；
- SSE Last-Event-ID 断线补发；
- Checkpoint 查询、人工关卡显示和恢复；
- 历史列表分页、筛选和详情；
- artifact 路径越界、文件丢失和目录不可读；
- PostgreSQL 断开/恢复；
- 导入器重复执行和中断续跑；
- legacy 与 Agent Gate 两种控制器兼容。

最终验收后，才允许考虑停止写入 `console_run.json`。建议继续保留一段兼容期，至少完成一次代码副本切换和一次数据库备份恢复演练后，再另行决定是否删除本地副本写入。

---

## 10. 测试与验收标准

### 10.1 数据完整性

| 检查项 | 验收标准 |
|---|---|
| 主记录唯一性 | 每个 thread ID 仅一条 `workflow_history_runs` |
| 文件目录覆盖 | 盘点到的每个任务目录均有主表记录或明确的失败审计项 |
| JSON 记录覆盖 | 每份有效 `console_run.json` 均有 source 记录 |
| 孤儿目录覆盖 | 每个孤儿目录均生成 partial 主记录，或明确记录无法读取原因 |
| PG thread 覆盖 | `workflow_runs`、events、checkpoints 中每个 distinct thread 均登记来源 |
| 事件完整性 | 迁移前后 `workflow_run_events` 行数、min/max ID 不变 |
| Checkpoint 完整性 | Saver 四表行数和关键结构不变 |
| artifact 路径 | 所有路径都相对化；每个文件存在性有明确状态 |
| 时间准确性 | 推断字段来源可追溯；未知时间不伪造 |
| 导入幂等 | 同一来源重复导入不产生重复主记录/文件索引 |

### 10.2 API 验收

- `/api/console/runs` 只从 PostgreSQL 读取任务目录；
- `/api/console/runs/{thread_id}` 从数据库读取主记录；
- 页面不依赖 `outputs` 目录是否可枚举；
- DB 不可用返回 503；
- 不会把异常误显示为“暂无任务”；
- 日志/草稿等文件仍能通过受控相对路径打开；
- 旧的 10 条记录、61 个孤儿目录以及 PG-only thread 的完整性等级和状态符合证据。

### 10.3 回归命令

实际文件实现后执行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\test_db_migrations.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_console_history.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_api_console_runs.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_history_repository.py -q
.\.venv\Scripts\python.exe -m pytest tests\unit\test_history_importer.py -q
.\.venv\Scripts\python.exe -m pytest tests\integration\test_postgres_checkpointer.py -q
.\.venv\Scripts\python.exe -m pytest tests\integration\test_workflow_stream_events.py -q
.\.venv\Scripts\python.exe -m pytest tests\integration\test_console_e2e.py -q
```

上面 `test_history_repository.py`、`test_history_importer.py` 等为本文建议新增的测试文件；只有在对应阶段实现后才会存在。

---

## 11. 备份、回滚与数据安全

### 11.1 执行前必须备份

- PostgreSQL 原库 `video_workflow`；
- 如存在独立旧 PG 源库，也单独备份；
- 所有旧 outputs 根目录的只读文件清单；
- 关键 JSON 记录的哈希清单；
- 迁移前数据库表数量和 thread 集合。

### 11.2 迁移原则

- 迁移 006 是 additive-only（只新增，不删除或重写旧结构）。
- 导入不清空原表，不删除源文件。
- 不更新 Checkpoint 原始数据。
- 不因新历史表为空而自动清理旧表或旧目录。
- 文件缺失只标记，不自动从其他目录覆盖同名文件。

### 11.3 回滚原则

1. 如果迁移 006 失败，迁移器事务应自动回滚；修复后重试。
2. 如果 importer 某批次失败，使用批次 ID 续跑；不要全库重新导入。
3. 如果导入结果不正确，先把批次标记为 `rolled_back` 并将该批次新建的主记录软删除/隔离；不物理删除既有记录或源文件。
4. 如果 API 切换有问题，通过功能开关回退到旧 API 代码，但**数据库新表保留**；不要删除已导入数据。
5. 只有在确认要恢复整个数据库时，才从备份恢复到隔离实例比较；恢复生产前必须评估备份时间点之后的新写入，避免覆盖新数据。

### 11.4 禁止事项

- 禁止把 `.gitignore` 移除 `outputs/` 当作历史持久化方案。
- 禁止把视频和剪映草稿的大文件存入 JSONB。
- 禁止把所有旧绝对路径直接返回给前端。
- 禁止把目录 mtime 当成任务创建时间。
- 禁止把“存在 Checkpoint”当成“任务成功”。
- 禁止对 Saver 四张表执行手工 INSERT/UPDATE/DELETE。
- 禁止因为旧 `full_dump.sql` 不存在而新建一个空库代替原库。
- 禁止导入器默认覆盖重复 thread 的数据库主记录。
- 禁止把数据库连接失败转换成正常空列表。

---

## 12. 原始报告内容保留与逐项对应

本节保留原报告中的关键现场数据、原有建议与可复跑命令，供实施时对照。现场数字仍应在阶段 0 重新采集。

### 12.1 原报告的两个现象

1. 监控首页 `/` 左侧“历史任务”显示“暂无任务”；顶栏连接状态与历史列表并非同一状态。
2. 期望把旧任务目录和旧 PostgreSQL 历史数据恢复到当前实例，但当前没有历史批量导入入口。

原报告指出：12:04 的历史 API 曾返回 0 条；12:48 重启后同一 API 返回 10 条。其解释是两个实例使用了不同代码副本，默认 `CONSOLE_OUTPUTS_ROOT` 随代码路径变化。该机制与当前源码相符，但本次没有复测用户当时的两个实例。

### 12.2 原报告的文件系统现场

- 任务目录数：71；
- 有效 `console_run.json`：10；
- 缺少 `console_run.json`：61；
- 目录名与记录文件同时满足时才被当前列表扫描器接受；
- `.gitignore` 忽略 `outputs/`，`git ls-files outputs` 为 0 是报告中的实测结果；
- 有效记录的旧路径可能指向 OneDrive 仓库目录，但对应物理文件位于当前 `outputs/console-.../`。

原报告列出的 10 条有效历史记录：

| thread_id | created_at（报告值） | 原记录状态 |
|---|---|---|
| `console-8956e4f14bf1` | `2026-11-29T04:53:45+00:00` | `starting` |
| `console-055cdfd3c714` | `2026-11-29T04:18:27+00:00` | `prepared` |
| `console-838ee8f23754` | `2026-11-29T04:17:36+00:00` | `prepared` |
| `console-c357f02a8aba` | `2026-11-28T20:26:49+00:00` | `stalled` |
| `console-4f97c7818e4c` | `2026-11-23T08:37:26+00:00` | `starting` |
| `console-3e866b87d5d6` | `2026-11-21T19:10:28+00:00` | `starting` |
| `console-1d98fe3a7bec` | `2026-11-21T14:28:32+00:00` | `starting` |
| `console-49264340fa60` | `2026-11-21T07:52:56+00:00` | `starting` |
| `console-654141c9890e` | `2026-11-20T18:53:38+00:00` | `cancelled` |
| `console-011419d9ceec` | `2026-11-19T17:41:25+00:00` | `starting` |

孤儿目录样例（原报告）：

```text
outputs/console-00dcb13277c7/  -> 仅 storyline/
outputs/console-0c4d68a268a1/  -> 仅 storyline/
outputs/console-1b98ea118a25/  -> 仅 agent_gate/
```

新方案不再要求这些目录必须有 `console_run.json` 才能出现于历史列表；会创建 partial 历史主记录。

### 12.3 原报告的 PostgreSQL 现场

| 对象 | 原报告数量 | 新方案动作 |
|---|---:|---|
| `workflow_runs` | 1 | 原表保留，thread 加入统一目录 |
| `checkpoints` | 8,020 / 463 threads | 原表保留，按 thread 加 source summary |
| `workflow_run_events` | 5,882 / 12 threads | 原表保留，按 thread 加 source summary |
| `chat_sessions` | 16 | 原表保留，不伪装工作流任务 |
| `checkpoint_writes` / `checkpoint_blobs` | 存在 | 不触碰，迁移前后核对 |

原报告给出的 `workflow_runs` 唯一行：

```text
thread_id           = video-wiring-001
video_name          = x
current_checkpoint  = NULL
status              = running
updated_at          = 2026-10-29 15:16:26.152532+00
```

这个值应在阶段 0 重新验证。它是一条旧运行台账记录，不足以单独证明任务仍在运行。

### 12.4 原报告第 8 节的 A/B/C/D 选项修订

| 原选项 | 原做法 | 修订后的定位 |
|---|---|---|
| A | 读取 record 时映射旧绝对路径前缀 | 保留为**文件路径兼容子功能**，不能作为总修复方案 |
| B | 扫描 61 个孤儿目录，补建最小 JSON | 改成数据库导入器的**孤儿目录来源扫描**，不要求补建 JSON 文件；数据库中生成 partial 记录 |
| C | 新增 PostgreSQL 历史列表接口，聚合事件/Checkpoint | 改造为**统一数据库历史目录**，避免另一套独立列表，不直接把事件表或 Saver 表当任务主表 |
| D | 仅保留报告 | 不满足用户现在的数据库统一和全量登记目标 |

推荐执行顺序：**新增历史目录表 → 备份 → dry-run 盘点 → 导入文件系统记录和 PG thread 索引 → 切换 API → 前端状态改造 → 回归验证**。

### 12.5 原报告的低成本改进保留

- 前端区分“空历史”与“读取失败”；
- 启动日志输出 `CONSOLE_OUTPUTS_ROOT` 的最终解析值；
- 加入路径重定位；
- 目录损坏、记录缺失和数据库异常分别记录日志与指标。

其中路径重定位升级为相对路径/逻辑存储根策略，不再只做一次性的前缀替换。

---

## 13. 原报告中的可复跑现场命令（保留）

以下命令用于阶段 0 复核原始报告中的现场数量；它们不执行数据导入。请在仓库根目录执行。

```bash
# 1. 历史 API 返回条数
curl -s "http://127.0.0.1:7860/api/console/runs?limit=50" \
  | python -c "import json,sys;d=json.load(sys.stdin);print('runs =',len(d.get('runs',[])))"

# 2. 输出目录与有效记录数
find outputs -maxdepth 1 -type d -name 'console-*' | wc -l
find outputs -maxdepth 2 -name console_run.json | wc -l

# 3. 孤儿目录样例（缺 console_run.json）
for d in outputs/console-*; do
  [ -f "$d/console_run.json" ] || echo "$d"
done | head

# 4. outputs 是否被 Git 跟踪/忽略
git ls-files outputs | wc -l
git check-ignore -v outputs/console-654141c9890e/console_run.json

# 5. 检查旧记录路径是否存在
python - <<'PY'
import json
from pathlib import Path
p = Path("outputs/console-654141c9890e/console_run.json")
d = json.loads(p.read_text(encoding="utf-8"))
for key in ("initial_state_path", "log_path"):
    value = d.get(key) or ""
    print(key, "exists:", Path(value).exists() if value else False)
for item in (d.get("files") or [])[:2]:
    value = item.get("path") or ""
    print("file exists:", Path(value).exists() if value else False)
PY

# 6. PostgreSQL 侧数据分布
docker exec edb-postgres16 psql -U postgres -d video_workflow -Atc \
  "select 'workflow_runs',count(*) from workflow_runs
   union all select 'checkpoints',count(*) from checkpoints
   union all select 'workflow_run_events',count(*) from workflow_run_events
   union all select 'chat_sessions',count(*) from chat_sessions"

# 7. 数据库迁移版本

docker exec edb-postgres16 psql -U postgres -d video_workflow -Atc \
  "select version,name,applied_at from app_schema_migrations order by version"
```

说明：Windows PowerShell 环境下可用 `docker exec ...` 对数据库执行只读 SQL；目录扫描命令可使用 Git Bash/WSL，或在 PowerShell 中用 `Get-ChildItem` / Python 实现等价检查。不要把 shell 环境差异导致的命令失败误判为数据不存在。

---

## 14. 文件修改清单（目标，不代表已修改）

| 类别 | 文件 | 变更内容 |
|---|---|---|
| DB migration | `db/migrations.py` | 追加迁移 006，创建历史目录表 |
| DB repository | `db/history_repository.py` | 新增统一历史查询、更新、来源、artifact 和批次接口 |
| Importer | `scripts/import_history_to_postgres.py` | dry-run、导入、幂等、断点续跑、审计 |
| Importer service | `web/history_importer.py` | 可选，将扫描/映射逻辑从 CLI 拆开 |
| Console service | `web/console_service.py` | 由 DB 读主记录；移除列表的目录枚举主路径 |
| Console API | `web/api_console.py` | 列表/详情/日志/交付任务存在性改为 DB 主记录 |
| Workflow event store | `monitoring/workflow_event_store.py` | 事件追加后更新数据库状态投影（按事务设计实现） |
| Config | `config.py` | 增加逻辑 storage root 配置/生产环境持久化目录校验 |
| Monitor UI | `web/monitor.html` | loading/empty/error/partial 状态 |
| Tests | `tests/unit/test_db_migrations.py` | 迁移 006 单测 |
| Tests | `tests/unit/test_history_repository.py` | repository 单测 |
| Tests | `tests/unit/test_history_importer.py` | 导入器单测 |
| Tests | `tests/integration/test_history_repository_postgres.py` | PG 集成测试 |
| Tests | `tests/integration/test_history_importer_postgres.py` | 导入幂等和恢复测试 |
| Tests | `tests/unit/test_console_history.py` | 改为 DB 主表读取测试 |
| Tests | `tests/unit/test_api_console_runs.py` | API DB 读取、错误码和兼容性测试 |
| Tests | `web/tests/workflow_monitor.test.mjs` | 前端历史状态测试 |

### 14.1 重点需要全文检索的旧依赖

实现前在当前分支全文搜索并逐项登记：

```text
list_console_runs
get_console_run
console_run.json
CONSOLE_OUTPUTS_ROOT
reap_now
reconcile_stale_starting
workflow_run_events
latest_snapshot
open-draft-dir
run_delivery
run_logs
```

任何一个 API 仍用“文件存在”作为任务存在的唯一判断，都未完成数据库切换。

---

## 15. 最终交付标准

全部阶段完成后，必须同时满足：

- [ ] 数据库统一历史目录已在原 `video_workflow` 中创建；
- [ ] 现有 `workflow_runs`、`workflow_run_events`、Checkpoint 和 chat 数据均保留；
- [ ] 当前所有有效 JSON 记录已经登记；
- [ ] 当前所有孤儿目录已经登记为 partial 或有明确失败审计；
- [ ] 所有 PG-only thread ID 已登记且不重复复制底层事件/Checkpoint；
- [ ] 新建任务写入数据库成功后才允许启动工作流；
- [ ] 历史列表/详情从数据库读取；
- [ ] 文件只通过数据库 artifact 索引和 allowlist 路径解析器访问；
- [ ] `outputs/` 不存在或不可读时，已登记历史仍可在页面显示；
- [ ] PostgreSQL 不可用时页面明确显示错误，不伪装为空列表；
- [ ] 前端支持完整/部分/事件-only/Checkpoint-only 历史；
- [ ] 导入器重复运行幂等，支持断点续跑；
- [ ] 数据库和文件源的迁移前备份可验证；
- [ ] 自动化测试、API 集成测试、SSE 和 Checkpoint 恢复测试通过；
- [ ] 完成至少一次代码副本迁移后的历史可见性回归。

---

## 16. 推荐实施顺序与结论

最终推荐方案：

**以 PostgreSQL 的 `workflow_history_runs` 作为统一历史目录主表，以 `workflow_history_artifacts` 管理文件索引，以 `workflow_history_sources` 关联已有事件和 Checkpoint 线程；使用幂等导入器把现存 outputs 任务和原数据库中的全部历史线程登记到原 `video_workflow`。**

不要选择“只做路径映射”的局部修复，也不要把 `workflow_run_events` 或 Checkpoint 表直接改造成任务列表主表。这样既保留现有 LangGraph/PostgreSQL 持久化机制，也可以让历史任务不再依赖当前代码副本和 `console_run.json` 的存在。

执行顺序必须是：

`只读盘点 → 数据库备份 → 迁移 006 → repository → dry-run → 审核冲突 → 正式导入 → API 切换 → UI 改造 → 全链路回归`。

**本文件交付的是设计与执行计划，不表示上述迁移已经执行；所有数据库写入必须在现场核对并得到明确执行确认后开展。**

---

*文档结束。*
