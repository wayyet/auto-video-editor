# 第17期：Workflow Monitor 顶部「背景音乐收割」按钮与左下方收割状态面板实现计划方案

> **编写日期**：2026-12-21  
> **文档性质**：只读分析后的实现计划方案（本轮只新增本文档，不修改任何代码、模板、草稿、缓存与配置）  
> **对应界面**：Workflow Monitor 监控首页（`GET /` → `web/monitor.html`，由 `monitor_fastapi.py` 提供）  
> **参考依据**：
> - 用户提供的 Workflow Monitor 界面截图（顶部 `#topbar`、左侧「历史任务」区、右侧「节点状态」区）
> - `resource/bgms/剪映背景音乐收割未识别问题排查记录.md`（下称「排查记录」；BGM 挖掘与收割规则以其为准）
> - `scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py`、`jy_common/jianying_music_library.py`
> - `storyline_capabilities/bgm_directory_rotation.py`、`storyline_capabilities/bgm_selector.py`
> - `docs/第17期开发/第17期_WorkflowMonitor左上角更新剪映内容按钮与同步流程实现计划方案_20261221.md`（界面与接口风格参考）

---

## 0. 结论摘要

1. **目标界面**：截图对应的是 Workflow Monitor 监控首页（`web/monitor.html`）。顶部 `#topbar` 左侧为标题、`threadInput`、连接状态 `#chip`；右侧为「创建任务 →」「节点图视图 →」「背景」按钮。左侧 `#left` 是历史任务区（搜索、刷新、清除缓存、表格、底部只读提示），右侧 `#nodes` 是节点状态区。
2. **按钮区域**：在 `#topbar` 右侧动作区、`创建任务 →` 左侧新增紧凑按钮 `背景音乐收割`（`button#btnHarvestBgm.btn`），复用现有 `.btn` 样式，不改变顶栏 52px 高度与既有控件顺序。
3. **左下方展示区**：在 `#left` 底部、`#history` 下方新增 `#bgmHarvestPanel` 状态面板（`flex: 0 0 auto`，可折叠/限高滚动）。面板展示：**当前状态徽标、收割进度条、当前阶段与当前曲目、成功/跳过/失败数量、异常提示列表、最终结果**。
4. **触发与接口**：
   - `POST /api/console/bgm/harvest`：同源 + CSRF 门禁，启动后台收割作业；若已有运行中作业则幂等返回现有 `job_id`（`already_running: true`），不重复启动。
   - `GET /api/console/bgm/harvest/{job_id}`：前端约 800ms 轮询获取进度快照。
   - `GET /api/console/bgm/harvest/latest`：页面初始化时恢复最近一次作业状态/结果（可选但推荐）。
5. **数据来源（以排查记录为准）**：权威来源是剪映草稿 `draft_content.json` 的 `materials.audios` 中 `type == "music"` 的条目；`type == "extract_music"` 的配音排除。剪映缓存目录 `Cache/music/` 仅作为音频二进制来源与可用性校验，**不作为独立候选来源**；素材库搜索结果、收藏夹不扫描。
6. **筛选与去重**：`music_id` 非空；`path` 指向的文件存在且大小 > 0；按 `music_id` 在单份草稿内、跨草稿、以及既有曲库索引间去重；同一 `music_id` 多次出现时后出现的有效候选覆盖前者。导出文件名沿用 `{music_id}_{曲名清洗后}.mp3`，`shutil.copy2` 逐字节复制、不转码。
7. **写盘范围**：仅写 `runtime/jianying_music_library.local.jsonl`、`resource/bgms/{music_id}_{曲名}.mp3`、`resource/bgms/bgm_info.json`；全部采用临时文件 + 原子替换。绝不修改剪映草稿、剪映缓存、模板、任务输出或工作流状态。
8. **关键缺陷修复**：排查记录 §6 指出草稿被剪映占用（`Permission denied`）时现有实现可能静默跳过。本方案改为**显式遍历草稿目录并逐个读取**，任何权限/解析异常都进入异常列表并在左下方展示；其他草稿继续处理，最终可为「部分成功」。
9. **代码复用**：将收割/去重/导出/清单刷新逻辑抽到共享模块 `jy_common/jianying_bgm_harvest.py`，`scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py` 保留为薄 CLI 包装（参数、退出码、既有单测行为不变），Web 服务 `web/bgm_harvest_service.py` 复用同一核心，避免 UI 与 CLI 规则漂移。

---

## 1. 需求理解与范围边界

### 1.1 需求拆解

| 编号 | 用户需求 | 本方案对应设计 |
|---|---|---|
| R1 | 在截图对应界面上方新增「背景音乐收割」按钮 | `#topbar` 右侧动作区、`创建任务 →` 之前新增 `#btnHarvestBgm` |
| R2 | 点击后扫描剪映草稿或缓存并收割 BGM 文件 | `POST /api/console/bgm/harvest` 启动作业；后台扫描 `JIANYING_DRAFT_ROOT` 下全部草稿的 `materials.audios`，校验 `Cache/music/` 音频并导出到 `resource/bgms/` |
| R3 | 在截图左下方区域展示收割进度 | `#left` 底部新增 `#bgmHarvestPanel`，包含进度条、百分比与「已处理 x/y」 |
| R4 | 展示当前状态 | 状态徽标：尚未运行 / 准备中 / 扫描草稿 / 导出音频 / 刷新清单 / 已完成 / 部分成功 / 失败；附当前阶段与当前曲目 |
| R5 | 展示成功/失败数量 | 计数区区分：草稿读取成功/失败、去重曲目数、文件导出成功/更新/跳过/失败；最终结果附曲库总数与音频总量 |
| R6 | 展示异常提示 | 异常列表逐条展示草稿被占用、JSON 损坏、缓存缺失、复制失败等；按级别（错误/警告）着色，支持滚动与条数上限 |
| R7 | 展示最终结果 | 完成态展示「本次新增 N 首 · 更新 N 首 · 跳过 N 首 · 失败 N 首 · 当前曲库 N 首（xx.x MB）· 清单已刷新」 |
| R8 | 细节以附件排查记录为准 | 数据源、筛选、去重、命名、幂等、缓存失效保留清单等规则全部对齐排查记录 §3、§4、§8 |

### 1.2 截图界面分析与区域定位

截图显示 Workflow Monitor 首页当前结构：

- **顶部 `#topbar`**：`Workflow Monitor` 标题 → `threadInput`（截图中为 `console-196a6f10979c`）→ 状态 `未连接` → 右侧「创建任务 →」「节点图视图 →」「背景 黑色」。
- **左侧 `#left`**：`历史任务` 标题、搜索框、「刷新」「清除缓存」按钮、历史任务表格（`thread_id / 创建时间 / 状态 / 操作`）、左下角只读提示文本。
- **右侧 `#nodes`**：`节点状态` 说明与节点列表（未订阅时显示 `—(订阅后显示)`）。

本方案布局示意（不改变既有区域结构）：

```text
┌─ #topbar (52px) ──────────────────────────────────────────────────────────────────────┐
│ Workflow Monitor [threadInput] [未连接]        [背景音乐收割] [创建任务 →] [节点图视图 →] [背景:黑色] │
├──────────────────────────────────────────┬────────────────────────────────────────────┤
│ 历史任务                                 │ 节点状态                                   │
│ 搜索… [刷新] [清除缓存]                  │ 说明文本                                   │
│ ┌──────────────────────────────────────┐ │                                            │
│ │ thread_id / 创建时间 / 状态 / 操作   │ │                                            │
│ │ …（可滚动历史表格）                  │ │                                            │
│ └──────────────────────────────────────┘ │                                            │
│ 只读提示文本                             │                                            │
│ ┌─ #bgmHarvestPanel（新增，左下方）────┐ │                                            │
│ │ 背景音乐收割   [已完成/部分成功/失败] │ │                                            │
│ │ [████████████░░░░░░] 进度 65%        │ │                                            │
│ │ 当前状态：正在导出 4/12 …            │ │                                            │
│ │ 成功 8 · 跳过 13 · 失败 0            │ │                                            │
│ │ 异常提示：…（可滚动）                │ │                                            │
│ │ 最终结果：曲库 21 首（47.2 MB）       │ │                                            │
│ └──────────────────────────────────────┘ │                                            │
└──────────────────────────────────────────┴────────────────────────────────────────────┘
```

**精确落点**：

- 按钮：`web/monitor.html` 的 `#topbar` 内，右侧动作区第一个位置（`<a href="/console">创建任务 →</a>` 之前）；建议把右侧动作包进 `.topbar-actions`（`margin-left:auto; display:flex; align-items:center; gap:10px;`），避免与既有链接的 `margin-left:auto` 冲突；不改动左侧标题/输入框/状态区。
- 状态面板：`web/monitor.html` 的 `#left` 内、`#history` 之后；`#history` 维持 `flex:1 1 auto; min-height:0`，面板 `flex:0 0 auto`，空闲态紧凑单行，运行/结果态展开（`max-height` 约 190–220px，内部滚动），确保历史表格仍可滚动、整体布局不溢出。
- 备用位置说明：如产品希望与「更新剪映内容」按钮风格一致，可将按钮移到 `h1` 之后、`threadInput` 之前；接口、状态机与面板不变，仅移动 DOM 一行。

### 1.3 明确不做的事

- **不修改剪映数据**：不写 `draft_content.json`、`draft_info.json`、`.autovideo_draft_build_spec.json`、剪映 `Cache/music/`，不删除剪映缓存，不读取/修改 `rp.db`。
- **不扫描剪映素材库界面/收藏夹/缓存目录作为独立候选源**：排查记录 §4 已明确，收割程序只读草稿 `materials.audios`；缓存文件夹中 hash 命名的 mp3 没有 `music_id`/曲名元数据，不能凭空生成曲库条目。
- **不转码**：源缓存是什么格式/字节就复制什么，目标统一命名为 `.mp3`（与现有备份脚本一致）；不做音量、裁剪、格式转换。
- **不自动删除 `resource/bgms/` 中已有文件**：包括同一 `music_id` 因曲名变化产生的旧文件名；只追加/覆盖当前目标，不清理历史文件。
- **不触发或修改工作流**：不启动/恢复/取消任何任务，不改 checkpoint、事件流、`outputs/`、`templates/*.json`。
- **不改变现有只读边界**：`web/api_workflow.py` 的 `/api/workflow/*` 保持 GET-only；新写操作放在 `/api/console/*` 维护入口族。
- **v1 不提供取消按钮**：收割为只读源 + 追加导出，通常秒级完成；通过单飞作业避免重复启动，后续如有需要再增加取消（需要核心支持协作式取消标志）。

### 1.4 关键设计决策（默认口径）

| 决策点 | 默认口径 | 理由 |
|---|---|---|
| 扫描范围 | 扫描 `JIANYING_DRAFT_ROOT` 下全部草稿目录（含当前任务草稿、`en_branch_*` 草稿） | 曲库 `resource/bgms/` 是全局资源；排查记录 §4 也涉及多份草稿被占用的问题 |
| 输入框 `thread_id` 的作用 | 不限制扫描范围、不拼接服务端路径；仅可在结果中标注来源草稿 | 避免用户未订阅/输入为空时无法收割，也避免前端传路径的安全风险 |
| 扫描来源优先级 | 草稿 `materials.audios` 为唯一候选来源；缓存文件仅校验与复制 | 与排查记录 §4/§5 一致，避免收割未加入时间线的素材 |
| 去重键 | `music_id`（字符串去空白后比较） | 与现有 `harvest_jianying_music.py`、`bgm_info.json` 口径一致 |
| 同名文件策略 | 目标已存在且字节数一致 → 幂等跳过；字节数不同 → 重拷覆盖并校验 | 与 `backup_bgm_audio.py` 现有行为一致 |
| 缓存失效但本地备份可用 | 保留该条目在 `bgm_info.json` 与索引中 | 沿用 2026-12-21 `backup_bgm_audio.py` 修复口径，避免重跑把清单清空 |
| 作业状态存储 | 进程内内存作业表（单 uvicorn worker 假设） | 与现有 CSRF token、活跃进程表同口径；重启后作业状态丢失但已落盘文件原子安全 |

---

## 2. 现状核对（代码与实测基线）

### 2.1 前端界面现状

- `monitor_fastapi.py` 的 `GET /` 直接返回 `web/monitor.html`；`/api/console` router 已挂载（`monitor_fastapi.py` 第 185 行），新增接口无需改应用装配。
- `web/monitor.html` 顶栏（第 123–132 行）现有顺序：`h1` → `#threadInput` → `#chip` → `#counts` → `#meta` → `创建任务 →` → `节点图视图 →` → `#btnTheme`。
- 左侧 `#left`（第 134–150 行）只有 `#history`（`h2`、`.params`、`#historyWrap`、`.hint`）；当前没有 BGM 收割按钮、状态面板或任何 `/api/console/bgm/*` 调用。
- 已有 `ensureCsrf()` / `postJson()`（第 589–610 行），写请求自动携带 `X-CSRF-Token`；已有主题切换 CSS 变量（深/浅色）与 `.btn` 样式。
- 当前页面已有 SSE 订阅（`subscribe()`/`disconnect()`）与历史列表（`loadHistory()`）；新功能不得 reload 页面、不得重连/关闭 SSE。

### 2.2 后端接口现状

- `web/api_console.py` 的 router 前缀为 `/api/console`；写接口统一 `_verify_same_origin(request)` + `_enforce_csrf(request)`（第 138–152 行）。
- 现有维护入口 `POST /api/console/cache/clear`（第 998–1042 行）采用冷却限流 + 活跃任务 409 保护，可作为新维护入口的代码风格参考。
- 已存在 `POST /api/console/jianying-content/sync`（第 1048 行起）与 `web/jianying_content_service.py`，用于只读同步剪映文字/花字/动画快照；与 BGM 收割无关，本方案不改动它，但可复用其「DTO 白名单归一化、响应脱敏、`run_in_threadpool`、路径白名单」的写法。
- 响应与错误约定：400 参数 / 403 Origin 或 CSRF / 404 资源不存在 / 500 内部错误（不回显堆栈与绝对路径）。

### 2.3 收割、备份与曲库链路现状

| 环节 | 文件/函数 | 当前行为 | 本方案处理 |
|---|---|---|---|
| 草稿收割 CLI | `scripts/harvest_jianying_music.py::_find_draft_files` / `_collect_from_draft` / `main` | 必须显式传 `--draft-dir`；读取 `materials.audios`，筛 `type=="music"`，`music_id` 非空且缓存文件存在非空；按 `music_id` 去重；写 `runtime/jianying_music_library.local.jsonl`；`--backup-to-bgms` 时再调备份脚本 | 抽核心到共享模块；Web 自动扫描草稿库；保留 CLI 参数/退出码 |
| 音频备份 | `scripts/backup_bgm_audio.py::_safe_name` / `_backup` | 读索引全部条目；校验剪映缓存；复制为 `resource/bgms/{music_id}_{safe_name(name)}.mp3`；目标已存在且字节数一致跳过；刷新 `bgm_info.json`；写回索引 `project_audio_path`；原子写盘 | 共享核心实现同样规则，增加临时文件+原子替换与逐项进度回调 |
| 曲库加载器 | `jy_common/jianying_music_library.py` | `jianying_user_data_dir()` 解析 `JY_USER_DATA_DIR` 或 `%LOCALAPPDATA%\JianyingPro\User Data`；`load_jianying_music_library()` 按 `(路径, mtime_ns)` 缓存；`resolve_music_cache_path()` 优先 `project_audio_path` 本地备份 | 不改；收割写索引后 mtime 变化，下一次加载自动刷新 |
| 目录轮换选曲 | `storyline_capabilities/bgm_directory_rotation.py` | 每次调用实时扫描 `resource/bgms/` 音频文件，并用 `bgm_info.json` 补元数据 | 不改；新导出 mp3 与刷新后的清单自动成为候选 |
| 选曲器 | `storyline_capabilities/bgm_selector.py` / `select_bgm.py` | 消费本机 JSONL 索引与 `bgm_info.json` | 不改；依赖索引更新 |

**已知缺口（与排查记录 §6 对应）**：

1. `scripts/harvest_jianying_music.py` 不能自动扫描草稿库根目录，只接受一个或多个 `--draft-dir`；Web 无法直接调用出进度。
2. `_find_draft_files` 对父目录使用 `glob("*/draft_content.json")`；在 Windows 下遇到被剪映占用/权限拒绝的子目录时可能直接略过，导致「曲目没加入草稿」与「草稿被占用读取失败」表现相同，用户无法区分。
3. 脚本没有结构化的进度、计数、异常列表输出，也没有可被 Web 消费的作业模型。
4. 当前 `web/monitor.html` 没有任何 BGM 收割入口与状态展示区。

### 2.4 本机实测基线（2026-12-21 编写时只读核查）

| 项目 | 实测结果 |
|---|---|
| 草稿根目录 | `C:\Users\wayyet\AppData\Local\JianyingPro\User Data\Projects\com.lveditor.draft`（存在） |
| 草稿子目录 | `AutoVideo_console-196a6f10979c`、`AutoVideo_console-fe98a8d3c2f7`、`en_branch_console-196a6f10979c_20261220_232717_521498`、`en_branch_console-fe98a8d3c2f7_20261219_013354_953300` 可读；`AutoVideo_console-96a6a21a878d`、`AutoVideo_console-b08d31118a5e` 访问 `draft_content.json` 报权限拒绝；`snapshots` 不是草稿目录 |
| 主草稿 `AutoVideo_console-196a6f10979c` | `materials.audios` 共 16 条：14 条 `type=music`（按 `music_id` 去重 12 首）+ 2 条 `type=extract_music` 配音 |
| 其他可读草稿 | `fe98...`、两个 `en_branch_*` 各有 1 条 `music`（`music_id=7433506398824237095`，与主草稿重复） |
| 剪映缓存 | `...\User Data\Cache\music\` 存在，含 `.mp3` 与 `.beat` 文件（41 个文件） |
| 本机曲库索引 | `runtime/jianying_music_library.local.jsonl` 共 21 条 |
| 项目曲库 | `resource/bgms/` 共 21 个 mp3（约 47.2 MB）+ `bgm_info.json` 21 条 |
| 排查记录 §8 执行结果 | 主草稿 14 条 music → 去重 12 首；索引 13 → 21（新增 8、更新 4）；文件新拷 8 / 幂等跳过 13；21 首 SHA-256 与源缓存一致；无 skip |

---

## 3. 剪映草稿/缓存 BGM 挖掘与收割规则（以排查记录为准）

### 3.1 权威数据源与不扫描范围

1. **唯一权威数据源**：剪映草稿目录下的 `draft_content.json`，读取 `materials.audios` 数组。
2. **必须真正加入草稿时间线**：排查记录 §2/§4/§5 明确，剪映「音乐素材库」搜索结果、预览、收藏（★）都不会写入草稿；只有点击「＋」加入时间线并保存（`Ctrl+S` 或触发自动保存）后，曲目才会出现在 `materials.audios`。
3. **缓存目录的角色**：`Cache/music/<hash>.mp3` 仅用于：
   - 校验草稿记录中 `path` 指向的音频文件是否存在且非空；
   - 作为导出的二进制来源；
   - 记录 `jianying_cache_relative_path`（相对剪映 User Data 根目录的 POSIX 路径）。
   **不得**把 `Cache/music/` 中未被任何草稿 `materials.audios` 引用的文件直接收割为曲库条目。
4. **配音排除**：`type == "extract_music"` 是配音/提取音频，不是 BGM；与 `type != "music"` 的其他音频素材一并排除。

### 3.2 草稿目录与文件定位

- 草稿库根目录：`config.JIANYING_DRAFT_ROOT`，默认 `%LOCALAPPDATA%\JianyingPro\User Data\Projects\com.lveditor.draft`，环境变量 `JIANYING_DRAFT_ROOT` 可覆盖。
- 剪映用户数据根目录：`jy_common.jianying_music_library.jianying_user_data_dir()`，环境变量 `JY_USER_DATA_DIR` 可覆盖，默认 `%LOCALAPPDATA%\JianyingPro\User Data`。
- 草稿发现：显式枚举 `JIANYING_DRAFT_ROOT` 的一级子目录，逐个检查 `draft_content.json`：
  - 存在且可读 → 解析；
  - 无 `draft_content.json` 且目录可读 → 视为非草稿目录（如 `snapshots`），不计入失败；
  - 枚举/读取抛出 `PermissionError` 或 `OSError` → 记录为草稿级错误（不静默跳过），继续处理其他草稿。
- 若草稿根目录不存在或完全不可访问 → 作业直接失败，提示检查剪映安装/草稿目录配置。

### 3.3 音频条目筛选规则

对每份草稿的 `materials.audios` 逐条判断：

| 条件 | 处理 | 计数/提示 |
|---|---|---|
| `type == "music"` 且 `music_id` 非空、`path` 文件存在且大小 > 0 | 作为有效候选进入去重 | `music_records` +1；候选 |
| `type == "extract_music"` 或其他非 `music` 类型 | 跳过（配音/非 BGM） | 不计入失败 |
| `type == "music"` 但 `music_id` 缺失/空白 | 跳过该条 | 警告：`music 素材缺 music_id，跳过` |
| `type == "music"` 但 `path` 为空/文件不存在/大小为 0/不可访问 | 跳过该条 | 警告：`{music_id} 缓存不可用（{文件 basename}），跳过`；若本地 `resource/bgms/` 已有同 `music_id` 备份，导出阶段仍保留本地备份与清单条目 |
| `materials.audios` 缺失或不是列表 | 该草稿记警告 | 不中断其他草稿；草稿可读但无有效 BGM 时不视为失败 |
| 草稿 JSON 损坏、编码错误、读取被拒绝 | 该草稿记错误 | 继续其他草稿；最终状态按成功草稿数量决定 `partial` 或 `failed` |

候选提取字段（与现有 `_collect_from_draft` 对齐）：

```json
{
  "music_id": "7433506398824237095",
  "name": "旅行中的愉悦",
  "category_id": "7405872200315882277",
  "category_name": "会员热榜",
  "duration_us": 60000000,
  "request_id": "20261220233149C305E5B487DF6EBCA099",
  "cache_relative_path": "Cache/music/4f2a02d31e03a652b342105680f6a39b.mp3",
  "raw_material": { "...": "原始素材对象，写入本机索引，不返回前端" },
  "source_draft": "AutoVideo_console-196a6f10979c"
}
```

> 说明：`duration_us` 来自素材 `duration` 字段（微秒）；`bgm_info.json` 的 `duration_ms` 为 `duration_us // 1000`。

### 3.4 去重与合并规则

1. **草稿内/跨草稿去重**：以 `music_id` 为键。同一曲目在主草稿出现多次（如排查记录中「旅行中的愉悦」「旅途的风景」各出现 2 次）或跨草稿重复（如 `en_branch_*` 与主草稿重复）时只保留一条。
2. **覆盖顺序**：按草稿目录名排序（或服务端确定的稳定顺序）依次扫描，草稿内按 `materials.audios` 数组顺序；后出现的**有效候选**覆盖先出现的同 `music_id` 候选，`source_draft` 与 `raw_material` 随之更新（与现有脚本 `by_id[c["music_id"]] = c` 的「后到覆盖」语义一致）。
3. **与既有索引合并**：读取 `runtime/jianying_music_library.local.jsonl`（坏行跳过，写入时清理坏行）：
   - 机械字段（`name`、`category_id`、`category_name`、`duration_us`、`request_id`、`cache_relative_path`、`raw_material`、`source_draft`、`harvested_at`）以本次收割为准；
   - 人工标签（`mood`、`genre`、`tempo`、`notes`、`is_default`）默认保留；新条目按现有 `_MOOD_HINTS` 从曲名/分类推导 `mood`；
   - 新 `music_id` 计为「新增」，已存在计为「更新」。
4. **清单保留原则**：`bgm_info.json` 由索引全量条目生成，不是只生成「本次草稿出现的曲目」。对索引中某条：
   - 剪映缓存可用且目标文件缺失/字节数不同 → 复制/重拷；
   - 剪映缓存已失效但 `resource/bgms/` 本地备份存在且非空 → **保留**在清单中，跳过复制；
   - 剪映缓存与本地备份均不可用 → 不计入清单（保留索引条目），并记入异常/失败计数。
   这样重跑不会因为剪映清理 `Cache/music` 而把已有清单清空（2026-12-21 修复口径）。

### 3.5 文件命名、复制与清单

- **命名规则**：`{music_id}_{safe_name(name)}.mp3`
  - `safe_name` 与 `scripts/backup_bgm_audio.py::_safe_name` 一致：`[\\/:*?"<>|]` 替换为 `_`，空格替换为 `_`，去除首尾 `._`，空结果回退 `track`。
  - 示例：`7553871402870491155_旅途的风景.mp3`；`7378224123392575507_快乐节奏氛围__Summer_Embrace.mp3`（原名含双空格 → 两个下划线）；`7530091909969741875_Payphone（自由进行曲）.mp3`。
  - 这是曲库既有命名规则，不是剪映缓存 hash 原名；如需保留 hash 原名属于另行需求。
- **复制方式**：`shutil.copy2` 逐字节复制，不转码；目标与源文件字节数必须一致；验收时可用 SHA-256 全量比对（排查记录 §8 已按 SHA-256 验证 21 首一致）。
- **幂等**：目标已存在且字节数与源缓存一致 → 跳过（`skipped_existing` +1）；目标存在但字节数不同 → 从缓存重拷覆盖并校验（`exported_updated` +1）；缓存不可用但目标可用 → 保留（`skipped_existing` +1）。
- **原子写**：
  - 音频先写同目录临时文件（如 `.tmp-<pid>-<uuid>.part`，不匹配音频后缀，避免被 `bgm_directory_rotation` 扫到），校验字节数后 `os.replace` 到目标 `.mp3`；
  - 索引与 `bgm_info.json` 写 `.tmp` 后 `os.replace`（沿用现有原子写方式）。
- **`bgm_info.json` 结构**（数组，沿用既有字段）：

```json
[
  {
    "name": "旅途的风景",
    "music_id": "7553871402870491155",
    "mood": ["calm", "soft", "travel"],
    "duration_ms": 190766,
    "category_name": "search_audio",
    "file_path": "resource/bgms/7553871402870491155_旅途的风景.mp3",
    "jianying_cache_relative_path": "Cache/music/db0778c27c2b63b997cb0d494ee0b64e.mp3",
    "source_draft": "AutoVideo_console-196a6f10979c",
    "harvested_at": "2026-12-21T10:23:55+08:00"
  }
]
```

- **索引写回**：备份成功/保留的条目补 `project_audio_path`（仓库相对路径），与现有 `backup_bgm_audio.py` 一致；`load_jianying_music_library()` 的路径解析优先使用该字段。

### 3.6 与排查记录 §8 执行记录的对齐

| 项目 | 排查记录 §8 结果 | 本方案预期行为 |
|---|---|---|
| 范围 | 当前草稿 `AutoVideo_console-196a6f10979c` 的 `materials.audios` 中 `type=music` | 默认扫描全部草稿；同一主草稿结果一致，另含其他草稿去重 |
| 曲目数 | 14 条 music → 去重 12 首 | 同：按 `music_id` 去重；`extract_music` 排除 |
| 索引 | 13 → 21 首（新增 8、更新 4） | 同：按 `music_id` 合并，保留人工标签 |
| 文件复制 | 新拷 8 / 幂等跳过 13；21 个 mp3、47.2 MB；`bgm_info.json` 21 条 | 同：命名、复制、清单字段保持一致；重跑时新拷 0、跳过 21（除非有新增/变化） |
| 异常 | 无 | 若剪映占用草稿，显式进入异常列表并标 `partial`/`failed`，不静默 |
| 校验 | 目标与源 SHA-256 全部一致 | 字节数强校验；测试/验收可做 SHA-256 全量比对 |

---

## 4. 总体架构

### 4.1 架构图

```text
Workflow Monitor 首页 (web/monitor.html)
  ├─ #topbar: [背景音乐收割] 按钮 (#btnHarvestBgm)
  │     │ 点击（禁用按钮，状态置为 starting）
  │     ▼
  │  POST /api/console/bgm/harvest   (web/api_console.py)
  │     ├─ _verify_same_origin + _enforce_csrf
  │     ├─ 单飞：已有运行中作业 → 返回已有 job_id（already_running=true）
  │     └─ 新建作业 → 启动后台线程 → 202 {job_id}
  │
  └─ #left 底部 #bgmHarvestPanel（左下方状态面板）
        │ 每 ~800ms GET /api/console/bgm/harvest/{job_id}
        │ 页面加载 GET /api/console/bgm/harvest/latest
        ▼
web/bgm_harvest_service.py（新增，进程内作业表 + 线程 + 进度快照）
  └─ 调用共享核心 jy_common/jianying_bgm_harvest.py（新增）
       ├─ 枚举草稿目录 → 逐份读取 draft_content.json
       ├─ 筛选 materials.audios[type=music] → 校验缓存 → 按 music_id 去重
       ├─ 合并 runtime/jianying_music_library.local.jsonl
       ├─ 导出 resource/bgms/{music_id}_{曲名}.mp3（临时文件 + 原子替换）
       └─ 刷新 resource/bgms/bgm_info.json + 索引 project_audio_path
        │
        ▼
进度快照 {status, stage, progress, current, counts, issues, result}
        │
        ▼
前端 #bgmHarvestPanel 局部更新（不 reload、不重连 SSE）
```

### 4.2 设计原则

1. **规则单一事实源**：筛选/去重/命名/幂等/清单保留规则只在 `jy_common/jianying_bgm_harvest.py` 实现一份，CLI 与 Web 共用；不在前端重算或猜测。
2. **只读源、原子写目标**：草稿与剪映缓存只读；目标目录写临时文件后原子替换，避免运行中的选曲节点读到半截文件。
3. **异步作业 + 轮询**：复制可能耗时数秒到数十秒，接口立即返回 `job_id`，不阻塞事件循环；进度由服务端计算并下发，前端只渲染。
4. **异常可见**：任何草稿读取/解析/复制/清单写入问题都进入结构化 `issues`，并映射为可读中文提示；不静默跳过、不返回堆栈与绝对路径。
5. **布局零回归**：只在顶栏加一个 `.btn`、左栏底部加一个限高面板；不改历史表格、节点区、SSE 与主题逻辑。
6. **可测试**：核心模块纯 Python 可 pytest；作业服务无 FastAPI 依赖；前端状态机/格式化放 `web/static/bgm_harvest.mjs` 可 Node 单测。

---

## 5. 交互流程

### 5.1 前端状态机

```text
idle ──click──▶ starting（按钮 disabled，文案「收割中…」；面板显示「准备中…」）
starting ──POST 202/200──▶ running（每 ~800ms 轮询；按钮保持 disabled）
starting ──HTTP/网络错误──▶ error（按钮恢复，面板红色错误文案）
running ──status=completed──▶ completed（按钮恢复，绿色徽标，展示最终结果）
running ──status=partial──▶ partial（按钮恢复，黄色徽标，展示计数 + 异常列表）
running ──status=failed──▶ failed（按钮恢复，红色徽标，展示错误与重试提示）
running ──轮询 404/服务重启──▶ error（按钮恢复，提示状态丢失可重试）
```

- 状态与按钮：
  - `idle`：按钮「背景音乐收割」，可点击；面板紧凑显示「尚未运行」或上次结果摘要。
  - `starting/running`：按钮 disabled，文案「收割中…」；面板展开显示进度。
  - 终态（`completed/partial/failed/error`）：按钮恢复「背景音乐收割」，可再次点击（幂等重跑）。
- 前端防重：按钮 `disabled` + JS `phase` 双重保护；同一页面不会并发发出两个 POST。
- 多标签页/重复请求：后端单飞，若已有运行中作业，POST 返回现有 `job_id` 与 `already_running: true`，新页面直接接管轮询展示同一进度，不启动第二份收割。

### 5.2 点击到完成的时序

1. 用户点击 `#btnHarvestBgm`。
2. 前端立即进入 `starting`：按钮禁用、面板展开、状态「准备中…」、清空上次错误但保留上次结果直到新快照到达（或显示骨架）。
3. 调用现有 `postJson(CONSOLE_API_PATHS.harvestBgm, {})`（自动取 CSRF）。
4. 后端校验同源/CSRF → 单飞检查 → 新建作业并启动后台线程 → 返回 `202` `{ok, job_id, status:"running", already_running:false}`。
5. 前端保存 `job_id`（并写入 `localStorage["wf_bgm_harvest_job"]` 以便刷新恢复），开始轮询 `GET /api/console/bgm/harvest/{job_id}`。
6. 每次轮询响应驱动 `#bgmHarvestPanel` 局部更新：进度条、百分比、阶段、当前曲目、计数、异常列表。
7. 收到终态 `completed/partial/failed` 后停止轮询，渲染最终结果，按钮恢复。
8. 若页面刷新：初始化时调用 `GET /api/console/bgm/harvest/latest`；若返回运行中作业则接管轮询，若返回终态则直接显示最终结果，无记录则回到 idle。

### 5.3 轮询策略

- 使用 `setTimeout` 递归调度（不用 `setInterval`），避免慢响应时请求堆积；间隔 800ms。
- 连续网络错误时退避到 1.5s / 3s / 5s，面板状态显示「进度查询失败，正在重试…」；恢复后继续。
- 收到 `404`（作业不存在，通常为服务重启或过期清理）→ 停止轮询，进入 `error`，提示「收割状态已丢失（服务可能已重启），请重新点击收割」；按钮恢复可重试。
- 终态后停止所有定时器；页面不可见（`document.hidden`）时仍可继续轮询（或放宽到 2s），回到前台立即刷新一次。
- 轮询为只读 GET，不触碰当前 SSE `source`、`monitor` 状态、`liveThreadId`，不调用 `location.reload()`。

### 5.4 按钮文案与提示

- 默认：`背景音乐收割`；`title="扫描剪映草稿中的 BGM 并导出到 resource/bgms（只读草稿与缓存，不修改剪映数据）"`。
- 运行中：`收割中…`（disabled）。
- 成功后可重复点击：幂等重跑，已有文件跳过并显示在计数中。

---

## 6. 数据来源与接口设计

### 6.1 数据来源与配置

| 数据/配置 | 位置/解析函数 | 用途 |
|---|---|---|
| 剪映草稿库根 | `config.JIANYING_DRAFT_ROOT`（环境变量可覆盖；默认 `%LOCALAPPDATA%\JianyingPro\User Data\Projects\com.lveditor.draft`） | 扫描一级子目录中的 `draft_content.json` |
| 剪映用户数据根 | `jy_common.jianying_music_library.jianying_user_data_dir()`（`JY_USER_DATA_DIR` 可覆盖） | 解析缓存相对路径、记录 `jianying_cache_relative_path` |
| 草稿文件 | `<draft_root>/<草稿名>/draft_content.json` | 读取 `materials.audios` |
| 剪映音频缓存 | `<user_data_dir>/Cache/music/<hash>.mp3`（由素材 `path` 指向） | 存在性/非空校验、复制源 |
| 本机曲库索引 | `jy_common.jianying_music_library.default_music_library_path()`（默认 `runtime/jianying_music_library.local.jsonl`，`JY_MUSIC_LIBRARY_PATH` 可覆盖；gitignored） | 读取旧条目、合并人工标签、写入 `project_audio_path` |
| 项目 BGM 目录 | `resource/bgms/`（仓库相对） | 持久音频副本 `{music_id}_{曲名}.mp3` |
| 曲库清单 | `resource/bgms/bgm_info.json` | 下游目录轮换选曲元数据；原子刷新 |
| 前端 API 路径 | `web/static/workflow_console.mjs::CONSOLE_API_PATHS` | 统一维护 `/api/console/bgm/harvest*` 路径 |

### 6.2 新增 API

均位于 `web/api_console.py` 的 `/api/console` router 下，无需改 `monitor_fastapi.py`：

| 方法 | 路径 | 门禁 | 说明 |
|---|---|---|---|
| `POST` | `/api/console/bgm/harvest` | `_verify_same_origin` + `_enforce_csrf` | 启动/接管收割作业；返回 `202`（新建）或 `200`（已有运行中作业） |
| `GET` | `/api/console/bgm/harvest/{job_id}` | `_verify_same_origin` | 查询单个作业快照；未知 `job_id` → 404 |
| `GET` | `/api/console/bgm/harvest/latest` | `_verify_same_origin` | 返回最近一次作业快照（无则 `{ok:true, job:null}`），用于页面刷新恢复 |

**请求体**：POST 允许空体或 `{}`；不接受任何路径/目录参数（防止任意路径读取）。若未来需要限定草稿白名单，只接受草稿目录名（`[A-Za-z0-9_.\-]+`）并在服务端白名单根内解析，本期不暴露。

**POST 响应示例（新建）**：

```json
{
  "ok": true,
  "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
  "status": "running",
  "already_running": false,
  "started_at": "2026-12-21T21:10:00+08:00"
}
```

**POST 响应示例（已有运行中作业）**：

```json
{
  "ok": true,
  "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
  "status": "running",
  "already_running": true,
  "started_at": "2026-12-21T21:10:00+08:00"
}
```

**GET 状态响应示例**：

```json
{
  "ok": true,
  "job": {
    "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
    "status": "running",
    "stage": "exporting_audio",
    "stage_label": "导出音频",
    "started_at": "2026-12-21T21:10:00+08:00",
    "finished_at": null,
    "progress": {
      "percent": 62,
      "current": 4,
      "total": 12,
      "unit": "tracks"
    },
    "current": {
      "draft": "AutoVideo_console-196a6f10979c",
      "music_id": "7530091909969741875",
      "name": "Payphone（自由进行曲）"
    },
    "counts": {
      "drafts_total": 6,
      "drafts_ok": 4,
      "drafts_failed": 2,
      "music_records": 14,
      "unique_tracks": 12,
      "new_tracks": 8,
      "updated_tracks": 4,
      "exported_new": 8,
      "exported_updated": 0,
      "skipped_existing": 13,
      "failed_items": 0,
      "library_total": 21,
      "manifest_total": 21,
      "total_bytes": 49492787
    },
    "issues": [
      {
        "level": "error",
        "scope": "draft",
        "target": "AutoVideo_console-96a6a21a878d",
        "code": "draft_permission_denied",
        "message": "草稿被剪映占用或无权限读取，已跳过（请关闭剪映或对应草稿后重试）"
      }
    ],
    "result": null
  }
}
```

**终态示例（`completed` / `partial`）**：

```json
{
  "ok": true,
  "job": {
    "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
    "status": "completed",
    "stage": "done",
    "stage_label": "已完成",
    "started_at": "2026-12-21T21:10:00+08:00",
    "finished_at": "2026-12-21T21:10:06+08:00",
    "progress": {"percent": 100, "current": 21, "total": 21, "unit": "tracks"},
    "current": null,
    "counts": {
      "drafts_total": 4,
      "drafts_ok": 4,
      "drafts_failed": 0,
      "music_records": 17,
      "unique_tracks": 12,
      "new_tracks": 0,
      "updated_tracks": 12,
      "exported_new": 0,
      "exported_updated": 0,
      "skipped_existing": 21,
      "failed_items": 0,
      "library_total": 21,
      "manifest_total": 21,
      "total_bytes": 49492787
    },
    "issues": [],
    "result": {
      "new_tracks": 0,
      "updated_tracks": 12,
      "exported_new": 0,
      "exported_updated": 0,
      "skipped_existing": 21,
      "failed_items": 0,
      "library_total": 21,
      "manifest_count": 21,
      "total_mb": 47.2,
      "manifest_path": "resource/bgms/bgm_info.json",
      "new_files": [],
      "finished_at": "2026-12-21T21:10:06+08:00"
    }
  }
}
```

> 说明：上面终态示例是「本机已有 21 首曲库后再次运行」的幂等场景；首次按排查记录 §8 执行时对应 `exported_new=8`、`updated_tracks=4`、`skipped_existing=13`、`new_files` 含 8 个文件名。`issues` 最多返回 100 条、`new_files` 最多 50 条，超出时附 `issues_truncated`/`new_files_truncated` 标记；错误消息截断 200 字符并脱敏。

### 6.3 状态、阶段与进度模型

- `status`（终态/运行态）：`running` / `completed` / `partial` / `failed`。
- `stage`（阶段）：`queued`（排队）→ `scanning_drafts`（扫描草稿）→ `validating_tracks`（校验与去重）→ `exporting_audio`（导出音频）→ `refreshing_manifest`（刷新清单）→ `done`。
- 进度 `percent` 由后端计算（0–100，单调不减）：
  - `queued/scanning_drafts`：0–20%，按已扫描草稿数 / 总草稿数推进；
  - `validating_tracks`：20–35%，按已处理候选记录 / 总 music 记录推进；
  - `exporting_audio`：35–90%，按已处理索引条目 / 总索引条目推进；
  - `refreshing_manifest`：90–98%；
  - `done`：100%。
  - 若总数未知（例如草稿根枚举前），前端显示不确定进度条（indeterminate）与阶段文案；一旦拿到总数即显示确定百分比。
- 计数定义见 §7.4；所有计数只在作业锁内更新，GET 返回深拷贝快照，避免读到半更新状态。

### 6.4 并发、生命周期与安全

- **单飞互斥**：`web/bgm_harvest_service.py` 模块级 `threading.Lock` + `_active_job_id`；同一进程内只允许一个运行中收割作业。已存在运行中作业时 POST 返回现有 `job_id`（`already_running: true`），不新建线程。
- **后台执行**：使用 `threading.Thread(daemon=True)` 运行核心；所有异常在最外层捕获并写入作业 `failed` 状态与可读 `issues`，线程绝不裸抛导致作业永远停在 `running`。
- **作业表保留**：保留最近 20 个作业（或 24 小时内），超出淘汰最旧终态作业；运行中作业不淘汰。GET 查询未知/已淘汰 `job_id` 返回 404。
- **进程边界**：当前 `monitor_fastapi.py` 以单 uvicorn 进程启动（无 `--workers`）；作业表为进程内内存。若未来多 worker 部署，需要改为共享存储/粘性路由，否则轮询可能落到没有该作业的 worker；本方案在文档与错误提示中明确该限制。
- **安全**：
  - 不接受前端路径；只扫描 `config.JIANYING_DRAFT_ROOT` 与 `jianying_user_data_dir()` 推导的目录；
  - 响应不包含本机绝对路径：草稿用目录名，缓存用 `Cache/music/<hash>.mp3` 相对路径或 basename，目标用 `resource/bgms/...` 仓库相对路径；
  - `OSError` 的原始消息可能含绝对路径，进入 `issues` 前统一脱敏（替换 User Data 根与仓库根为 `<user_data>` / `<repo>`，或使用固定中文文案）；
  - POST 需 CSRF；GET 状态接口只读、同源校验；不记录敏感内容到日志明文（日志可记录 job_id/草稿名/计数，不记录完整 raw_material）。

---

## 7. 文件筛选与去重实现细则

### 7.1 草稿扫描算法（伪代码）

```python
def scan_drafts(draft_root: Path, user_data_dir: Path, progress_cb) -> ScanResult:
    drafts = []
    if not draft_root.is_dir():
        raise HarvestFatalError("draft_root_missing", "未找到剪映草稿目录")
    try:
        entries = sorted(draft_root.iterdir(), key=lambda p: p.name)
    except OSError as e:
        raise HarvestFatalError("draft_root_unreadable", "剪映草稿目录无法读取")
    candidates = []
    issues = []
    for child in entries:
        if not child.is_dir():
            continue
        try:
            # 显式检查/打开，捕获权限拒绝，避免 glob/is_file 静默吞错
            draft_file = child / "draft_content.json"
            if not draft_file.exists():
                # 可读目录但没有草稿文件：如 snapshots，不计失败
                continue
            data = json.loads(draft_file.read_text(encoding="utf-8"))
        except PermissionError:
            issues.append(issue("error", "draft", child.name,
                                "draft_permission_denied",
                                "草稿被剪映占用或无权限读取，已跳过（请关闭剪映或对应草稿后重试）"))
            drafts.append(DraftStat(child.name, ok=False))
            continue
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            issues.append(issue("error", "draft", child.name,
                                "draft_read_failed", "草稿读取失败（JSON 损坏或被占用）"))
            drafts.append(DraftStat(child.name, ok=False))
            continue
        # 解析 materials.audios ...
        progress_cb(...)
    return ScanResult(drafts, candidates, issues)
```

要点：

- 不用 `Path.glob("*/draft_content.json")` 作为草稿发现主逻辑，避免 Windows 权限拒绝时静默跳过；逐目录 `try/except`。
- `exists()`/`is_file()` 本身在某些 Python 版本会吞掉 `OSError`，因此对每个目录优先尝试打开 `draft_content.json` 或 `os.scandir(child)`，将 `PermissionError` 显式转成草稿级错误；同时保留对「目录可读但无 `draft_content.json`」的区分（不计失败）。
- 草稿内 `materials.audios` 逐条筛选见 §3.3；`extract_music` 不进入候选、不产生错误。

### 7.2 去重顺序与冲突矩阵

| 场景 | 处理 | 计数 |
|---|---|---|
| 同一草稿内同 `music_id` 多条 | 后出现的有效候选覆盖前者 | `music_records` 按原始条数计；`unique_tracks` 去重后计 |
| 跨草稿同 `music_id` | 按草稿目录名排序，后扫描到的有效候选覆盖前者；`source_draft` 更新 | 同上 |
| 同 `music_id` 某条缓存不可用、另一条可用 | 不可用条目不进入候选（记警告），可用条目保留 | `failed_items` 不因该条 +1（有可用备份时） |
| 既有索引已有同 `music_id` | 合并更新机械字段，保留人工标签 | `updated_tracks` +1 |
| 既有索引无此 `music_id` | 新增条目，自动推导 `mood` | `new_tracks` +1 |
| 目标文件已存在且大小一致 | 跳过复制 | `skipped_existing` +1 |
| 目标文件存在但大小不同 | 从缓存重拷覆盖，校验字节数 | `exported_updated` +1 |
| 同一 `music_id` 曲名变化导致新文件名 | 新文件按新名导出；旧文件保留不删；记 warning | 正常导出计数 + warning |
| 缓存不可用但目标本地备份可用 | 保留清单与索引，跳过复制 | `skipped_existing` +1 |
| 缓存与本地备份均不可用 | 不进入 `bgm_info.json`；索引保留；记错误 | `failed_items` +1 |

### 7.3 导出算法（原子写与幂等）

```python
def export_entry(entry, user_data_dir, bgm_dir) -> ExportOutcome:
    music_id = entry.music_id
    filename = f"{music_id}_{safe_name(entry.name or music_id)}.mp3"
    dest = bgm_dir / filename
    cache = user_data_dir / (entry.cache_relative_path or "")
    cache_usable = cache.is_file() and cache.stat().st_size > 0
    dest_usable = dest.is_file() and dest.stat().st_size > 0

    if cache_usable and (not dest_usable or dest.stat().st_size != cache.stat().st_size):
        tmp = bgm_dir / f".{filename}.{uuid4().hex}.part"  # 非 .mp3 后缀，选曲扫描忽略
        try:
            shutil.copy2(cache, tmp)
            if tmp.stat().st_size != cache.stat().st_size:
                raise OSError("copied_size_mismatch")
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return UPDATED if dest_usable else NEW
    if dest_usable:
        return SKIPPED  # 缓存失效但本地备份可用，或大小一致
    return UNAVAILABLE  # 缓存与本地备份均不可用
```

- 索引合并与写盘：临时文件 + `os.replace`；`bgm_info.json` 同理。
- 导出顺序：按索引条目顺序（保持与现有 `backup_bgm_audio.py` 一致），进度回调逐条触发。
- `project_audio_path` 写入索引：`resource/bgms/{filename}`（仓库相对 POSIX 路径）。
- 不对 `resource/bgms/` 执行删除操作；临时文件异常时在 `finally` 清理。

### 7.4 计数口径

| 字段 | 含义 |
|---|---|
| `drafts_total` | 草稿根下被识别为草稿目录的数量（有 `draft_content.json` 或访问被拒绝的候选目录） |
| `drafts_ok` / `drafts_failed` | 草稿读取解析成功 / 失败数量 |
| `music_records` | 所有可读草稿中 `type=="music"` 的原始记录条数（去重前） |
| `unique_tracks` | 按 `music_id` 去重后的有效候选曲目数 |
| `new_tracks` / `updated_tracks` | 与既有索引合并时新增 / 更新的 `music_id` 数量 |
| `exported_new` | 本次从缓存新复制到 `resource/bgms/` 的文件数 |
| `exported_updated` | 目标已存在但字节数不同、本次重拷覆盖的文件数 |
| `skipped_existing` | 目标已可用且无需复制（含大小一致、或缓存失效但本地备份可用）的数量 |
| `failed_items` | 缓存与本地备份均不可用、或复制/校验失败的数量 |
| `library_total` | 操作后索引条目总数 |
| `manifest_total` | 操作后 `bgm_info.json` 条目数 |
| `total_bytes` | `resource/bgms/` 下 `*.mp3` 总字节数（与现有脚本统计口径一致） |

---

## 8. 异常处理

| 场景 | 检测方式 | 处理 | 用户可见提示（左下方异常列表/状态） | 对最终状态影响 |
|---|---|---|---|---|
| 剪映正在打开某份草稿，读取 `Permission denied` | 逐草稿读取捕获 `PermissionError`/`OSError` | 记录草稿级错误，继续其他草稿；不关闭剪映、不重试写入 | `AutoVideo_console-96a6a21a878d：草稿被剪映占用或无权限读取，已跳过（请关闭剪映或对应草稿后重试）` | 有可读草稿 → `partial`；全部草稿不可读 → `failed` |
| 草稿 JSON 损坏/截断/编码异常 | `json.JSONDecodeError`/`UnicodeDecodeError` | 记录草稿级错误，继续 | `{草稿名}：草稿 JSON 读取失败，已跳过` | 同上 |
| `materials.audios` 缺失或非列表 | 结构校验 | 草稿记警告，继续 | `{草稿名}：materials.audios 缺失或格式异常` | `completed` 或 `partial`（有警告） |
| 草稿根目录不存在/不可访问 | 启动前检查 | 立即失败，不启动复制 | `未找到剪映草稿目录，请检查 JIANYING_DRAFT_ROOT 配置` | `failed` |
| music 条目缺 `music_id` | 字符串去空白后为空 | 跳过该条，记警告 | `{草稿名}：music 素材缺 music_id，跳过` | 警告，不单独导致失败 |
| 缓存文件不存在/为空/路径无效 | `is_file()` + `st_size > 0` 失败 | 跳过该条候选；若本地备份存在仍保留清单 | `{music_id}：剪映缓存不可用（{basename}），跳过` | 警告/失败计数视是否本地备份可用 |
| 未发现任何可收割 BGM（草稿都正常但无 `music` 或都为 `extract_music`） | `unique_tracks == 0` 且无草稿级错误 | 正常完成，不抛错 | 状态「已完成（0 首）」+ 提示：`未发现可收割的 BGM。请确认已在剪映中点击「＋」加入时间线并保存草稿（仅搜索/收藏不会写入草稿）` | `completed` |
| 复制音频失败（磁盘满/目标被占用/权限） | 捕获 `OSError`/`shutil.Error` | 删除临时文件，记录条目级错误，继续下一条 | `{music_id} {曲名}：复制失败（{可读原因}）` | `partial`（有成功项）或 `failed`（全部失败/致命） |
| 复制后字节数不一致 | 复制后 `stat().st_size` 比对 | 删除临时文件，不替换目标，记错误 | `{music_id}：复制后字节数不一致，已中止该条` | `partial`/`failed` |
| 索引/清单写盘失败 | `OSError`（临时文件写入/`os.replace`） | 作业记致命错误；已复制音频保留（原子替换不会半写目标） | `曲库清单/索引写入失败：{可读原因}` | `failed` |
| 运行中再次点击/多标签页点击 | 前端按钮 disabled + 后端单飞锁 | 后端返回已有 `job_id`（`already_running: true`），前端接管轮询 | 面板继续显示当前进度，不报错 | 无影响 |
| 轮询网络错误 | `fetch` 抛错/超时 | 退避重试，面板显示「进度查询失败，正在重试…」 | 同上 | 作业后台继续，不受影响 |
| 轮询 404（服务重启/作业过期） | HTTP 404 | 停止轮询，按钮恢复 | `收割状态已丢失（服务可能已重启），请重新点击收割` | 前端 `error`；已落盘文件安全，可幂等重跑 |
| 未预期异常 | 后台线程最外层 `except Exception` | 记录日志（堆栈进服务日志），作业置 `failed`，响应只给可读文案 | `收割失败：内部错误（详见服务日志）` | `failed` |
| 非法请求/越权 | 同源/CSRF/参数校验 | 400/403，不泄露路径 | 前端复用 `friendlyError()` 可读提示 | 不启动作业 |

**异常提示原则**：

- 每条异常包含 `level`（`error`/`warning`）、`scope`（`draft`/`track`/`export`/`manifest`）、`target`（草稿名/`music_id`/文件名）、`code`（稳定机器码）、`message`（中文可读）。
- 前端异常列表最多渲染 100 条，按 `error` 优先排序；默认显示前 5 条，其余可滚动查看。
- 不弹出阻塞式 `alert`（与监控页其他操作一致，避免打断 SSE 观察）；错误文案不包含本机绝对路径与堆栈。

---

## 9. 结果展示（左下方状态面板）

### 9.1 DOM 结构与布局

在 `web/monitor.html` 的 `#left` 内、`#history` 之后新增：

```html
<section id="bgmHarvestPanel" aria-label="背景音乐收割状态">
  <div class="bgm-head">
    <h2>背景音乐收割</h2>
    <span id="bgmHarvestBadge" class="st" role="status" aria-live="polite">尚未运行</span>
    <span id="bgmHarvestStage" class="hint"></span>
  </div>
  <div id="bgmHarvestProgress" class="bgm-progress" role="progressbar"
       aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
    <div id="bgmHarvestBar" class="bgm-bar"></div>
  </div>
  <div id="bgmHarvestCurrent" class="bgm-line"></div>
  <div id="bgmHarvestCounts" class="bgm-line"></div>
  <ul id="bgmHarvestIssues" class="bgm-issues"></ul>
  <div id="bgmHarvestResult" class="bgm-result"></div>
</section>
```

样式要点：

- `#bgmHarvestPanel{ flex:0 0 auto; border-top:1px solid var(--border); padding:8px 10px; max-height:200px; overflow:auto; }`
- 空闲态紧凑（约 30–40px）：只显示标题、徽标与「尚未运行/上次结果摘要」；运行/终态自动展开显示进度、计数、异常与结果。
- 进度条宽度 100%、高约 6px，轨道用 `var(--border)`，填充色按状态使用 `var(--st-run)` / `var(--st-done)` / `var(--st-wait)` / `var(--st-fail)`；`percent` 由后端下发。
- 异常列表 `max-height:72px; overflow:auto;`，每条带级别色（error 用 `var(--err-text)`，warning 用 `var(--chip-wait-text)`）。
- 颜色全部复用现有主题变量，深色/浅色主题自动适配；不新增固定色值（除透明/当前变量）。

### 9.2 状态与视觉语义

| 作业状态 | 徽标文案 | 颜色语义 | 按钮 | 面板内容 |
|---|---|---|---|---|
| 无作业/尚未运行 | `尚未运行` | 中性 `--muted` | 可点击 | 紧凑单行 |
| `starting` | `准备中…` | 中性/运行 `--st-run` | disabled「收割中…」 | 不确定进度条 +「准备扫描剪映草稿…」 |
| `running` + `scanning_drafts` | `扫描草稿` | 运行 `--st-run` | disabled | 进度 0–20%；`正在扫描草稿（x/y）：{草稿名}` |
| `running` + `validating_tracks` | `校验曲目` | 运行 | disabled | 进度 20–35%；`已校验 x/y 条音乐记录` |
| `running` + `exporting_audio` | `导出音频` | 运行 | disabled | 进度 35–90%；`正在导出 x/y：{曲名}`；实时计数 |
| `running` + `refreshing_manifest` | `刷新清单` | 运行 | disabled | 进度 90–98%；`正在刷新 bgm_info.json 与曲库索引…` |
| `completed` | `已完成` | 成功 `--st-done` / `--chip-done-text` | 恢复可点击 | 100%；最终结果 + 无错误异常（警告仍可列出） |
| `partial` | `部分成功` | 警告 `--st-wait` / `--chip-wait-text` | 恢复可点击 | 最终结果 + 异常列表（如被占用草稿） |
| `failed` | `失败` | 失败 `--st-fail` / `--chip-fail-text` | 恢复可点击 | 错误文案 + 异常列表；保留上次成功结果可选 |
| 前端 `error`（请求/轮询失败） | `失败` | 失败 | 恢复可点击 | 可读错误 + 重试提示 |

### 9.3 文案与展示示例

**运行中示例**：

```text
背景音乐收割    [导出音频]
[████████████░░░░░░░░] 62%
当前状态：正在导出 4/12 · Payphone（自由进行曲）
计数：草稿 4/6 可读（失败 2） · 去重曲目 12 · 成功 8 · 跳过 0 · 失败 0
异常提示：AutoVideo_console-96a6a21a878d：草稿被剪映占用或无权限读取，已跳过…
```

**完成示例（对应排查记录 §8 首次执行）**：

```text
背景音乐收割    [已完成]  100%
最终结果：本次新增 8 首 · 更新 4 首 · 跳过 13 首 · 失败 0 首；曲库共 21 首（47.2 MB），bgm_info.json 已刷新
计数：草稿 4/4 可读 · 去重曲目 12 · 成功 8 · 跳过 13 · 失败 0
异常提示：无
```

**部分成功示例**：

```text
背景音乐收割    [部分成功]  100%
最终结果：本次新增 0 首 · 更新 12 首 · 跳过 21 首 · 失败 0 首；曲库共 21 首（47.2 MB）
计数：草稿 4/6 可读（失败 2） · 去重曲目 12 · 成功 0 · 跳过 21 · 失败 0
异常提示：
  [错误] AutoVideo_console-96a6a21a878d：草稿被剪映占用或无权限读取，已跳过（请关闭剪映或对应草稿后重试）
  [错误] AutoVideo_console-b08d31118a5e：草稿被剪映占用或无权限读取，已跳过（请关闭剪映或对应草稿后重试）
```

**0 首示例**：

```text
背景音乐收割    [已完成]  100%
最终结果：未发现可收割的 BGM（去重曲目 0）
提示：请确认已在剪映中点击「＋」将音乐加入时间线并保存草稿；仅搜索/收藏不会写入草稿。
```

### 9.4 可访问性、主题与响应式

- 状态区 `role="status" aria-live="polite"`，仅在阶段/终态变化时更新文本，避免频繁播报；进度条设置 `role="progressbar"`、`aria-valuenow`、`aria-valuetext`（如 `导出音频 4/12`）。
- 按钮 `type="button"`；运行中 `disabled` + `aria-busy="true"`；完成后恢复。
- 深/浅主题：全部使用现有 CSS 变量（`--border`、`--muted`、`--st-run/done/wait/fail`、`--chip-*-text`、`--input-bg`），不新增写死颜色。
- 窄屏/小高度：面板 `max-height:200px` 内部滚动；历史表格保持 `min-height:0; overflow:auto`；异常文本 `word-break:break-all` 或省略号 + `title` 全文；不改变 `#topbar` 52px 高度，不挤压右侧「节点状态」。
- 不自动滚动页面；不弹出 `alert`；不调用 `location.reload()`；不重连 SSE。

---

## 10. 文件改动清单（计划）

| 文件 | 类型 | 改动内容 |
|---|---|---|
| `jy_common/jianying_bgm_harvest.py` | 新增 | 共享核心：草稿发现与逐份读取、`materials.audios` 筛选、按 `music_id` 去重、索引合并、命名清洗、原子导出、清单刷新、结构化进度/计数/异常回调；不依赖 FastAPI |
| `scripts/harvest_jianying_music.py` | 修改 | 保留 CLI 参数（`--draft-dir`、`--index`、`--dry-run`、`--mood/--genre/--tempo/--notes/--default`、`--backup-to-bgms`）与退出码；内部改为调用共享核心，输出兼容既有测试 |
| `scripts/backup_bgm_audio.py` | 修改 | 保留 CLI 参数（`--index`、`--force`）与 `BGMDIR_RELPATH`/`_safe_name` 等被引用符号（或保留兼容包装）；内部复用共享核心的原子导出与清单刷新 |
| `web/bgm_harvest_service.py` | 新增 | 进程内作业表、单飞锁、后台线程、进度快照、`start_or_attach()` / `get_job()` / `latest_job()`、异常兜底与路径脱敏 |
| `web/api_console.py` | 修改 | 新增 `POST /api/console/bgm/harvest`、`GET /api/console/bgm/harvest/{job_id}`、`GET /api/console/bgm/harvest/latest`；同源/CSRF/404/错误映射 |
| `web/static/bgm_harvest.mjs` | 新增 | 前端纯逻辑：状态常量、状态机 reducer、进度/阶段/计数/异常格式化、按钮文案、可读错误映射；无 DOM/fetch 依赖，可 Node 单测 |
| `web/static/workflow_console.mjs` | 修改 | `CONSOLE_API_PATHS` 增加 `harvestBgm` 与 `harvestBgmStatus(jobId)`、`harvestBgmLatest` |
| `web/monitor.html` | 修改 | `#topbar` 右侧动作区新增 `#btnHarvestBgm`；`#left` 底部新增 `#bgmHarvestPanel`；新增少量 CSS；接入 `postJson`、轮询、恢复与渲染；不改变 SSE/历史/节点逻辑 |
| `tests/unit/test_jianying_bgm_harvest_core.py` | 新增 | 核心模块单测：筛选/去重/命名/幂等/清单保留/原子写/权限拒绝/进度回调/脱敏 |
| `tests/unit/test_api_bgm_harvest.py` | 新增 | API 测试：同源/CSRF、202/200 接管、轮询、latest、404、单飞、错误映射、响应不含绝对路径 |
| `web/tests/bgm_harvest.test.mjs` | 新增 | Node 单测：状态机、摘要/计数/异常格式化、进度百分比、终态判断、错误态 |
| `tests/unit/test_monitor_bgm_harvest_ui.py`（可选） | 新增 | 静态检查 `monitor.html` 含按钮/面板锚点与 API 路径引用，参考 `test_monitor_login_gate_ui.py` |
| `tests/unit/test_harvest_jianying_music.py` | 保持不变/回归 | 现有 CLI 测试必须全部通过（验证抽核心后行为兼容） |

**明确不改动**：`monitor_fastapi.py`（router 已挂载）、`web/api_workflow.py`、`web/jianying_content_service.py`、`templates/*.json`、`storyline_capabilities/bgm_directory_rotation.py`、`jy_common/jianying_music_library.py`、任何剪映草稿/缓存/任务输出。

---

## 11. 测试与验证要点

### 11.1 后端核心单测（pytest，临时目录隔离）

1. **草稿扫描**：草稿根下多个子目录（含无 `draft_content.json` 的 `snapshots` 类目录）只扫描草稿；`en_branch_*` 等含草稿文件的目录被扫描。
2. **权限拒绝显式报告**：用 monkeypatch 让某草稿读取抛 `PermissionError`，断言 `issues` 含 `draft_permission_denied` 且 `drafts_failed=1`，其他草稿仍成功；不出现静默跳过。
3. **JSON 损坏/缺失**：坏 JSON 记草稿级错误；`materials.audios` 缺失/非列表记警告。
4. **筛选**：`type=music` 保留；`extract_music` 排除；缺 `music_id` 跳过并警告；`path` 缺失/0 字节/不存在跳过并警告。
5. **去重**：同草稿重复 `music_id`、跨草稿重复 `music_id` 只留一条，后出现有效候选覆盖；`unique_tracks` 正确。
6. **索引合并**：既有索引人工标签（`mood/genre/tempo/notes/is_default`）保留；机械字段更新；坏行清理；`project_audio_path` 写回；原子写（模拟写入中断不破坏旧文件）。
7. **导出幂等**：目标不存在 → 新拷；目标同大小 → 跳过；目标不同大小 → 重拷覆盖；复制后字节数校验；临时 `.part` 文件不残留；`resource/bgms/` 不出现非预期文件。
8. **清单保留**：剪映缓存被删但本地备份存在 → 条目仍在 `bgm_info.json`；两者均不可用 → 从清单剔除并计失败/警告（索引保留）。
9. **命名清洗**：非法字符/空格/双空格/空曲名回退 `track`；与 `backup_bgm_audio._safe_name` 一致。
10. **进度与计数**：回调顺序覆盖 `scanning_drafts → validating_tracks → exporting_audio → refreshing_manifest → done`；`percent` 单调不减；计数与 §7.4 定义一致；0 候选正常完成。
11. **脱敏**：`issues` 与响应不含本机绝对路径、`raw_material`；异常消息截断。
12. **CLI 兼容**：现有 `test_harvest_jianying_music.py` 全部通过；`--dry-run` 不写盘；无候选返回码 2；`--backup-to-bgms` 行为与旧版一致（含 `bgm_info.json` 字段）。

### 11.2 API 与安全测试

1. 无 Origin 的本机脚本可调用（沿用现有豁免）；带跨源 Origin → 403；带 Origin 缺/错 CSRF → 403。
2. 首次 POST → 202 + `job_id`；运行中再次 POST → 200 + 同一 `job_id` + `already_running: true`，只启动一个后台作业。
3. `GET /bgm/harvest/{job_id}` 返回完整快照；非法/未知 `job_id` → 404；`GET /latest` 无作业返回 `{ok:true, job:null}`。
4. 后台异常被捕获并转为 `failed` 状态，接口不返回堆栈/绝对路径。
5. 响应体大小限制：`issues`/`new_files` 截断标记正确；`raw_material` 不出现在响应。
6. 只读性：作业前后草稿 `draft_content.json`、剪映缓存文件字节不变；仅索引/`resource/bgms`/`bgm_info.json` 变化。

### 11.3 前端 Node 单测（`web/tests/bgm_harvest.test.mjs`）

1. 初始 `idle`；点击进入 `starting`，按钮文案「收割中…」且 disabled。
2. POST 返回 202/200 → `running`；重复触发被忽略。
3. 快照 `completed` → `completed`，摘要含成功/跳过/失败计数与曲库总数；按钮恢复。
4. 快照 `partial` → `partial`，异常列表格式化包含草稿名与中文原因；警告色语义。
5. 快照 `failed`/网络错误/404 → 错误态，按钮恢复，旧结果保留策略正确。
6. 进度百分比与阶段文案格式化（含 0 总数、不确定态）。
7. 纯模块无 DOM/fetch 依赖，Node 直接 import 可运行（沿用 `workflow_monitor.test.mjs` 风格）。

### 11.4 浏览器/实机验收

1. 启动/打开 `http://127.0.0.1:7860/`：确认顶栏右侧出现「背景音乐收割」按钮；左下方出现状态面板（空闲紧凑态）；历史表格、节点状态区、右侧链接、主题按钮位置与尺寸无回归。
2. 点击按钮：按钮立即禁用并显示「收割中…」；面板依次显示扫描草稿/校验/导出/刷新清单阶段与进度；若本机存在被剪映占用的草稿，异常列表明确列出草稿名与「被占用/无权限」提示，而不是静默跳过。
3. 完成后核对计数与最终结果：对照当前基线（可读草稿 4、去重曲目 12、曲库 21 首）；核对 `resource/bgms/` 文件、`bgm_info.json` 条目与 `runtime/jianying_music_library.local.jsonl`；对新增/重拷文件比对源缓存字节数（可选 SHA-256）。
4. 再次点击：幂等重跑，成功/更新/跳过计数合理，文件不重复增长，清单不减少。
5. 剪映占用场景：打开剪映打开某草稿后点击收割 → 该草稿进入异常列表、其他草稿仍处理、最终为「部分成功」；关闭剪映/草稿后重试成功。
6. 空结果场景：在无 BGM 草稿环境点击 → 状态「已完成（0 首）」+ 提示「点击＋加入时间线并保存草稿」，不显示为失败。
7. 防重复/多标签页：快速连点只发一次 POST；第二标签页点击接管同一进度；单飞锁生效。
8. 页面刷新/恢复：运行中刷新页面能通过 `/latest` 或本地保存的 `job_id` 恢复进度/结果；服务重启后轮询 404 给出可读提示并可重试。
9. 无刷新/无副作用：收割期间先订阅某任务，确认 SSE 未断开、节点状态未重置、历史列表未被清空；页面未 reload；源草稿与剪映缓存字节不变。
10. 主题与窄屏：深色/浅色主题、窄窗口下按钮与面板正常换行/省略/滚动，无横向溢出；面板不遮挡历史表格操作按钮。
11. 下游联动：收割后 `storyline_capabilities.bgm_directory_rotation.scan_bgm_directory()` 能扫到新 mp3 并读取 `bgm_info.json` 元数据；`load_jianying_music_library()` 可用曲目数更新。

### 11.5 验收标准

- [ ] 顶栏右侧新增「背景音乐收割」按钮，点击可启动收割；布局与既有控件无回归。
- [ ] 左下方状态面板实时展示进度、当前状态、成功/失败数量、异常提示与最终结果；终态/错误态有明确视觉语义。
- [ ] 收割规则与排查记录一致：只读 `draft_content.json` 的 `materials.audios[type=music]`；排除 `extract_music`；缓存仅作二进制来源；按 `music_id` 去重；命名 `{music_id}_{曲名}.mp3`；字节复制不转码；幂等跳过；清单保留本地备份。
- [ ] 草稿被占用/权限拒绝时显式进入异常列表，不静默跳过；部分成功语义正确。
- [ ] 写盘范围仅限索引、`resource/bgms/*.mp3`、`bgm_info.json`，且原子写；源草稿/缓存字节不变。
- [ ] 单飞、CSRF/同源、脱敏（无本机绝对路径/堆栈）、响应大小限制满足要求。
- [ ] 现有 `test_harvest_jianying_music.py` 与新增前后端测试全部通过；实机验收 1–11 项通过。

---

## 12. 实施顺序

1. **共享核心**：新增 `jy_common/jianying_bgm_harvest.py`，迁入筛选/去重/索引合并/命名/原子导出/清单刷新逻辑与进度回调；改写 `scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py` 为薄包装；跑通既有 CLI 单测。
2. **作业服务与接口**：新增 `web/bgm_harvest_service.py`（单飞、线程、作业表、快照、脱敏）；`web/api_console.py` 增加 3 个路由；补 API/安全/并发测试。
3. **前端纯逻辑**：新增 `web/static/bgm_harvest.mjs`（状态机/格式化/摘要），`workflow_console.mjs` 增加 API 路径；补 Node 单测。
4. **页面接线**：`web/monitor.html` 加顶栏按钮、左下方状态面板、CSS、点击/轮询/恢复/渲染逻辑；确保不触碰 SSE 与历史列表逻辑。
5. **回归与实机验收**：运行既有前端/后端测试、新增测试；启动 7860 服务按 §11.4 验收（含真实被占用草稿场景、幂等重跑、源文件字节不变）。
6. **文档收尾**：如实施后需要，补充实际验收记录（本轮只产出本计划文档，不改代码）。

---

## 13. 风险、假设与待确认项

### 13.1 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 剪映占用草稿导致 `Permission denied`（本机已存在 2 份） | 相关草稿无法收割，用户误以为全部失败 | 显式逐草稿异常列表 + 中文提示；其他草稿继续；`partial` 语义；关闭剪映后可幂等重试 |
| 大量音频复制耗时 | 同步接口超时/页面卡顿 | 后台线程 + 作业表 + 轮询；进度按条更新；不阻塞事件循环 |
| 作业表仅进程内存 | 服务重启后轮询 404，多 worker 不共享 | 前端给出可读提示并恢复按钮；文件原子写入保证无半成品；文档注明单 worker 前提 |
| 运行中的选曲节点读到半写文件 | 选曲失败/读到损坏 mp3 | 音频写 `.part` 后 `os.replace`；索引/清单原子替换；目录扫描只认音频后缀 |
| 曲名变化产生同 `music_id` 新旧两个文件名 | 目录轮换可能把旧文件也当候选 | 本期不删除旧文件，结果中给 warning；后续可评估「同 music_id 旧文件归档/清理」独立需求 |
| 抽取核心重构破坏现有 CLI/测试 | 既有脚本行为回归 | 保留 CLI 参数/退出码/输出关键字；现有单测全跑；必要时保留兼容函数名（如 `_safe_name`、`BGMDIR_RELPATH`） |
| 响应泄露本机绝对路径 | 隐私/安全 | 统一脱敏与字段白名单；错误文案固定中文；测试断言不含盘符/用户目录 |
| 面板展开压缩历史表格 | 小屏操作不便 | 面板限高 + 内部滚动；空闲紧凑；`#history` 保持 `min-height:0`；深/浅主题与窄屏验收 |
| 前端轮询与 SSE 竞争/页面卸载 | 定时器泄漏 | 单定时器链、终态清除、`beforeunload` 清理；不触碰 `source` 与 `monitor` |

### 13.2 假设

1. `monitor_fastapi.py` 以单 uvicorn 进程运行（与现有 CSRF token、活跃进程表假设一致）。
2. 草稿库与剪映 User Data 在本机可读；被剪映占用的草稿允许报错跳过，不要求强制关闭剪映。
3. `resource/bgms/` 与 `runtime/` 有写权限，磁盘空间充足。
4. 收割目标只包含 `type=="music"` 的 BGM；`extract_music` 配音永远排除。
5. 默认扫描全部草稿；如产品明确只需要当前 `threadInput` 对应草稿，可在后续增加可选过滤，不影响核心与面板。

### 13.3 待确认项（默认按推荐执行）

1. **按钮位置**：推荐顶栏右侧动作区（`创建任务 →` 左侧）；备选为 `h1` 后、`threadInput` 前（与「更新剪映内容」按钮一致）。默认按推荐实施。
2. **扫描范围**：推荐全部草稿；备选为仅当前任务草稿（`AutoVideo_<thread_id>` 及对应 `en_branch_*`）。默认全部草稿。
3. **是否提供取消按钮**：v1 不做取消；如需要可在核心增加协作式取消标志与前端「取消」小按钮，默认不启用。
4. **旧命名文件清理**：v1 不删除 `resource/bgms/` 中任何已有文件；如需按 `music_id` 清理旧命名，另立清理策略与确认流程。
5. **SHA-256 校验范围**：运行时以字节数强校验为准；验收/测试可对全部导出文件做 SHA-256 比对（排查记录 §8 已采用该验收口径）。
