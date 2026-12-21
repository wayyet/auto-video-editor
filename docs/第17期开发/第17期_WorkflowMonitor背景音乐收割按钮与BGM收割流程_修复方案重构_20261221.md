# 第17期：Workflow Monitor 背景音乐收割按钮与 BGM 收割流程修复方案重构

> **编写日期**：2026-12-21  
> **方案性质**：基于原实现计划与 `main` 分支代码的审查、纠偏和实施方案  
> **审查基线**：`wayyet/auto-video-editor`，`main`，commit `8fff72aba62d7cefe44c0a43bf416edccc8ce09a`  
> **原方案**：`docs/第17期开发/第17期_WorkflowMonitor背景音乐收割按钮与BGM收割流程实现计划方案_20261221.md`  
> **边界**：本文件只重构设计和执行计划，不代表 BGM 收割功能已经实现；本轮未修改仓库代码、剪映草稿、缓存、索引或曲库文件。

---

## 0. 执行结论

### 0.1 总体结论

原方案的产品目标、核心数据源和主执行链路是合理的，可以保留：在 Workflow Monitor 顶栏增加「背景音乐收割」入口，在左侧历史任务区下方显示作业状态；点击后由后台作业扫描剪映草稿，将真正加入时间线的 BGM 登记到本机索引并复制到 `resource/bgms/`，最终刷新 `bgm_info.json`。

但原方案不能不经修订直接实施。代码交叉核验发现：

1. 当前音频备份代码直接复制到最终 `.mp3` 文件，不是原子复制；原方案把现有行为描述成已具备原子写盘能力，与代码不符。
2. 草稿中的 `music_id` 和 `path` 当前没有充分的路径边界校验。若元数据损坏或被篡改，可能造成越界读取或将文件写出 `resource/bgms/`。
3. 目标文件只按大小相同判断幂等，不能证明文件内容相同。
4. 曲名变化会产生同一 `music_id` 的多个 `.mp3`。当前下游目录扫描逐文件生成候选，不按 `music_id` 去重，可能把同一首音乐重复纳入选曲池。
5. 方案中的“缓存失效时保留本地备份”只检查按当前曲名计算的新目标路径，没有可靠使用索引中原有的 `project_audio_path`；曲名变化后，旧备份可能被误判为不可用。
6. 草稿扫描伪代码仍使用 `exists()` 判断文件是否存在，不能可靠区分“确实没有草稿文件”和“无权限访问”。需要改为显式目录枚举、直接打开和错误分类。
7. 前端状态、后端作业状态和进度阶段存在混用；`starting`、`error` 的归属，以及空结果、部分成功、全部失败的判定需要统一。
8. 原方案对当前 Monitor 顶栏的结构描述已过时：最新代码已包含「更新剪映内容」按钮和状态提示，新增按钮时必须以当前 DOM 为准。
9. 原方案引用的 `resource/bgms/剪映背景音乐收割未识别问题排查记录.md` 无法从 GitHub 仓库读取；`.gitignore` 将整个 `/resource/` 目录排除。原文中的本机实测数据不能由当前远端仓库独立复核，必须标记为“原文记载，待现场复测”。

### 0.2 推荐实施结论

保留原方案的四层结构，但修正关键实现约束：

```text
Workflow Monitor 页面
  ├─ 顶栏：背景音乐收割按钮
  └─ 左侧底部：收割状态面板
          │
          ▼
POST/GET /api/console/bgm/harvest*
          │
          ▼
web/bgm_harvest_service.py
  ├─ 单飞作业、作业状态、进度快照
  └─ 后台线程调用共享核心
          │
          ▼
jy_common/jianying_bgm_harvest.py
  ├─ 安全扫描草稿
  ├─ 提取 materials.audios[type=music]
  ├─ 校验路径、去重、合并本机索引
  ├─ 原子导出音频、归档旧命名文件
  └─ 原子刷新索引和 bgm_info.json
          │
          ├─ scripts/harvest_jianying_music.py（兼容 CLI）
          ├─ scripts/backup_bgm_audio.py（兼容 CLI）
          └─ storyline_capabilities/bgm_directory_rotation.py（按 music_id 过滤重复候选）
```

### 0.3 必须保留的原方案要求

以下内容属于原方案核心要求，本重构不删除：

- 顶栏新增 `button#btnHarvestBgm`，左侧 `#left` 的 `#history` 下方新增 `#bgmHarvestPanel`。
- 扫描范围默认是 `config.JIANYING_DRAFT_ROOT` 下的全部一级草稿目录，包含 `AutoVideo_*` 和 `en_branch_*`；不依赖 `threadInput` 限制扫描范围。
- 唯一候选来源是剪映草稿 `draft_content.json` 的 `materials.audios`；只保留 `type == "music"`，排除 `extract_music` 和其他类型。
- `Cache/music/` 只提供候选音频的二进制来源和可用性校验，不独立扫描未被草稿引用的缓存文件。
- 以 `music_id` 去重；后出现的有效候选覆盖前一个候选；保留索引中的人工标签。
- 保留文件名主体 `{music_id}_{safe_name(name)}.mp3`，复制原始音频字节，不转码。
- 缓存失效但项目本地备份仍可用时，必须保留索引和清单中的该曲目。
- 不写入剪映草稿、剪映缓存、模板、工作流状态、checkpoint、事件流或任务输出。
- 保留 CLI 参数、退出码及既有 CLI 测试语义；默认 `harvest_jianying_music.py` 仍只登记索引，不复制音频。
- Web 页面不 reload、不重连 SSE、不修改历史任务或节点状态；状态轮询与 SSE 完全独立。
- v1 不增加取消按钮；运行中重复点击或多标签页点击必须接管同一作业，而不是启动重复作业。

---

## 1. 代码基线与核验范围

### 1.1 仓库版本

| 项目 | 核验结果 |
|---|---|
| 仓库 | `wayyet/auto-video-editor` |
| 分支 | `main` |
| 审查 commit | `8fff72aba62d7cefe44c0a43bf416edccc8ce09a` |
| commit 时间 | `2026-12-21T15:40:32Z` |
| 当前 BGM 收割按钮 | 未实现 |
| 当前 BGM 收割 API | 未实现 |
| 当前 BGM 后台作业服务 | 未实现 |
| 当前共享 BGM 收割核心 | 未实现 |

本方案依据的是该 commit 下的代码快照。若开始实施前 `main` 已有新提交，应重新获取最新 commit，并重新核对下文列出的关键文件，不能直接把本文件的行号当作新代码行号。

### 1.2 已核验文件

| 文件 | 已核验内容 | 结论 |
|---|---|---|
| `web/monitor.html` | 顶栏、左右布局、CSRF helper、`postJson()`、SSE 订阅 | 顶栏和左栏已有明确接入点；当前没有 BGM 按钮/面板/API 调用 |
| `web/api_console.py` | router 前缀、CSRF、Origin 校验、维护接口、剪映同步接口 | `/api/console` router 已存在；当前没有 `/bgm/harvest*` 路由 |
| `monitor_fastapi.py` | 启动方式、router 装配 | `console_router` 已挂载，不需要为本功能重复挂载 router |
| `scripts/harvest_jianying_music.py` | 草稿发现、提取、索引合并、CLI 参数和退出码 | 当前是索引登记脚本，不负责默认复制音频 |
| `scripts/backup_bgm_audio.py` | 音频复制、清单刷新、索引写回 | 已有缓存失效时保留本地目标文件的逻辑，但复制不是原子操作 |
| `jy_common/jianying_music_library.py` | 用户数据目录、索引路径、音频路径解析、索引缓存 | 支持 `project_audio_path` 优先；`JY_MUSIC_LIBRARY_PATH` 由 `resolve_music_library_path()` 处理 |
| `storyline_capabilities/bgm_directory_rotation.py` | 扫描 `resource/bgms/`、读取 `bgm_info.json` | 每个非空音频文件都会成为候选；没有按 `music_id` 去重 |
| `tests/unit/test_harvest_jianying_music.py` | CLI 行为测试 | 已有测试覆盖单/多草稿、dry-run、去重、人工标签、缓存缺失、坏 JSONL 行等 |
| `tests/unit/test_bgm_directory_rotation.py` | 目录扫描和轮换测试 | 已覆盖空文件过滤与清单元数据加载，但未覆盖同一 `music_id` 多个文件 |
| `web/tests/` | 前端纯逻辑测试目录 | 当前有 `jianying_content_sync.test.mjs`、`workflow_monitor.test.mjs` 等；没有 BGM 收割测试 |
| `.gitignore` | 资源和本机索引忽略规则 | `/resource/` 与本机 JSONL 索引均被忽略，远端仓库无法据此审查本机曲库文件 |

### 1.3 关键代码依据

以下链接固定到审查 commit，避免后续 `main` 改动造成引用漂移：

- [当前 Monitor 页面](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/web/monitor.html)
- [Monitor FastAPI 装配](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/monitor_fastapi.py)
- [Console API](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/web/api_console.py)
- [同源校验函数](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/web/api_workflow.py#L148-L167)
- [草稿收割 CLI](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/scripts/harvest_jianying_music.py)
- [音频备份 CLI](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/scripts/backup_bgm_audio.py)
- [曲库加载器](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/jy_common/jianying_music_library.py)
- [BGM 目录轮换扫描](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/storyline_capabilities/bgm_directory_rotation.py)
- [CLI 既有测试](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/tests/unit/test_harvest_jianying_music.py)
- [目录轮换既有测试](https://github.com/wayyet/auto-video-editor/blob/8fff72aba62d7cefe44c0a43bf416edccc8ce09a/tests/unit/test_bgm_directory_rotation.py)

> 注：上面链接中仓库路径均指向同一个审查 commit；如 GitHub 链接访问失败，应使用本节给出的 commit SHA 和文件路径重新定位，不要改用未经核验的相似文件。

---

## 2. 原文目标、执行流程与关键内容梳理

### 2.1 产品目标

| 编号 | 目标 | 保留的实现要求 |
|---|---|---|
| R1 | 在 Workflow Monitor 顶栏新增「背景音乐收割」 | `#btnHarvestBgm`，沿用现有 `.btn` 样式 |
| R2 | 自动扫描全部剪映草稿并收割 BGM | 根目录由 `config.JIANYING_DRAFT_ROOT` 提供，不接收前端目录参数 |
| R3 | 在左下方显示收割状态 | `#bgmHarvestPanel` 放在 `#history` 之后 |
| R4 | 展示实时阶段和进度 | 扫描草稿、校验曲目、导出音频、刷新清单、完成 |
| R5 | 展示统计计数 | 草稿成功/失败、原始 music 记录数、去重曲目数、新增/更新、导出/跳过/失败 |
| R6 | 展示异常 | 草稿拒绝访问、JSON 损坏、缓存缺失、复制失败、索引/清单写盘失败 |
| R7 | 展示结果 | 新增、更新、跳过、失败、曲库数量和音频总量 |
| R8 | 保持既有工作流和剪映数据安全 | 只读草稿/缓存；写入限定在本机索引和项目 BGM 资源目录 |

### 2.2 原方案中的执行流程

1. 用户在 Monitor 点击「背景音乐收割」。
2. 前端进入准备态并调用 `POST /api/console/bgm/harvest`。
3. 后端执行同源和 CSRF 检查；若存在运行中作业，返回已有 `job_id`；否则创建作业并启动后台线程。
4. 后台扫描 `JIANYING_DRAFT_ROOT` 下的草稿目录，逐一读取 `draft_content.json`。
5. 提取 `materials.audios` 中 `type == "music"` 的记录，排除 `extract_music`，校验 `music_id` 与缓存文件。
6. 按 `music_id` 去重，后出现的有效素材覆盖较早素材。
7. 将本次候选与 `runtime/jianying_music_library.local.jsonl` 合并，保留人工标签。
8. 将音频复制到 `resource/bgms/{music_id}_{safe_name(name)}.mp3`，刷新 `bgm_info.json`，并回写 `project_audio_path`。
9. 前端通过 `GET /api/console/bgm/harvest/{job_id}` 轮询进度；页面初始化通过 `GET /api/console/bgm/harvest/latest` 恢复最近作业。
10. 作业结束后停止轮询，展示最终结果；用户可重新执行幂等收割。

### 2.3 原方案明确的非目标

以下边界必须继续保留：

- 不写 `draft_content.json`、`draft_info.json`、`.autovideo_draft_build_spec.json`。
- 不修改或删除剪映 `Cache/music/` 文件。
- 不读写剪映 `rp.db`。
- 不扫描素材库搜索结果、收藏夹或未被草稿引用的缓存文件。
- 不对音频做转码、裁剪、音量处理。
- 不触发、恢复、取消工作流，不更改 checkpoint、SSE 事件、`outputs/` 或 `templates/*.json`。
- 不改变 `web/api_workflow.py` 中 `/api/workflow/*` 的只读职责。
- v1 不提供取消按钮。

---

## 3. 原方案审查结果与优先级

优先级说明：

- **P0：上线阻断**。涉及越界文件读取/写入或可能破坏用户数据，必须在开放按钮前完成。
- **P1：高优先级**。会造成文件损坏、曲库错误、状态错误或并发数据竞争，必须在本期完成。
- **P2：中优先级**。文档准确性、布局、可维护性或测试覆盖缺口，需在实施阶段修正。
- **待确认**：当前仓库证据不足，不能把原文声称的现场数据当作已验证事实。

### 3.1 问题清单

| ID | 优先级 | 原方案/当前代码问题 | 影响范围 | 根因与修正 |
|---|---|---|---|---|
| F-01 | P0 | `music_id` 仅检查非空，直接拼入目标文件名；`path` 仅检查存在和非空 | 可能越界读取源文件，或把导出目标写到 `resource/bgms/` 之外 | 在共享核心校验 `music_id` 字符集/长度；解析并限定源文件必须位于 `JY_USER_DATA_DIR/Cache/music/` 内；目标路径解析后必须位于 `resource/bgms/` 内 |
| F-02 | P1 | `backup_bgm_audio.py` 使用 `shutil.copy2(cache, dest)` 直接写最终文件 | 复制中断时可能留下半截 `.mp3`；目录扫描有机会看到损坏文件 | 同目录写唯一临时文件，验证文件大小和 SHA-256，再 `os.replace()` 发布；异常时删除临时文件 |
| F-03 | P1 | 同一 `music_id` 的曲名变化会创建不同文件名；目录扫描逐文件加入候选 | 一首歌可能以旧名、新名同时出现在轮换选曲池 | 新文件校验成功后，将旧文件移入 `resource/bgms/.archive/`；同时给目录扫描增加按 `music_id` 的规范文件优先规则，防止历史重复文件污染候选 |
| F-04 | P1 | 原子导出伪代码只检查按当前曲名计算的 `dest`，没有使用既有 `project_audio_path` | 缓存失效且曲名变化时，已有本地备份可能被误判为不存在 | 先验证索引中的 `project_audio_path` 是否位于项目 BGM 目录且文件非空；该路径有效时作为本地备份兜底；清单必须引用实际存在的路径 |
| F-05 | P1 | 文件大小相同即跳过被视为幂等 | 同大小但不同字节的文件可能被错误保留 | `size` 不同直接重拷；`size` 相同再比较 SHA-256；哈希一致才跳过 |
| F-06 | P1 | 原扫描伪代码仍依赖 `Path.exists()`；现有 CLI 的 `_find_draft_files()` 使用 `glob()` 和 `is_file()` | 访问拒绝可能被呈现为“没有草稿文件”，无法与真实空目录区分 | 使用 `os.scandir()`/显式 `open()`，分别处理 `FileNotFoundError`、`PermissionError`、其他 `OSError`；不可访问错误写入 `issues` |
| F-07 | P1 | 当前 `_collect_from_draft()` 对 `materials` 结构、素材 `duration` 转换、路径 `stat()` 缺少完整异常边界 | JSON 结构异常或路径异常可能使整轮 CLI/后台作业中断 | 对 JSON 根对象、`materials` 字典、`audios` 列表、每条素材字段做类型校验；单条错误不终止其他曲目 |
| F-08 | P1 | 当前 `backup_bgm_audio.py` 用 `json.loads()` 列表推导式读取索引；坏行会导致整次备份失败 | 索引中一条损坏记录可阻断所有曲目备份 | 统一使用容错 JSONL loader；逐行跳过并记录坏行号/机器码；在安全写回时规范化索引 |
| F-09 | P1 | 原方案混用 UI `starting/error` 与服务端 `running/completed/partial/failed` | 前端可能无法正确判断终态，或把网络错误误报为服务器作业失败 | 分离 UI phase、job status、stage 三种状态；后端状态不使用 `starting/error` |
| F-10 | P1 | `partial`、`failed`、空结果和仅有 warning 的状态判定不够明确 | 相同执行结果可能被不同实现呈现成不同终态 | 在本方案 §7.4 固化唯一状态映射和计数语义 |
| F-11 | P1 | 作业锁只在 Web 进程内，不能阻止 CLI 进程同时更新同一索引/清单 | Web 收割与手动运行 CLI 并发时可能覆盖对方的 JSONL/清单 | 核心写盘入口增加跨进程文件锁；Web 另保留进程内单飞锁。多 worker 仍不支持，须明确部署约束 |
| F-12 | P1 | 多个文件各自 `os.replace()` 不构成跨文件事务 | 进程在音频、索引、manifest 更新之间退出时，可能短暂不一致 | 固定发布顺序、原子替换单文件、保留回滚快照；下次幂等运行必须能修复不完整发布 |
| F-13 | P2 | 原方案顶栏现状描述遗漏已存在的 `#btnSyncJianyingContent` 和 `#jianyingSyncStatus` | 新增按钮可能挤压现有按钮或改变控件顺序 | 以审查 commit 的真实 DOM 为准；新增按钮放入右侧动作区，不重排现有同步按钮/输入框/状态区 |
| F-14 | P2 | `JY_MUSIC_LIBRARY_PATH` 的说明与 CLI 实际调用不一致 | 用户设置自定义索引路径时，CLI 可能仍读取默认 `runtime` 路径 | 当前 CLI 直接用 `default_music_library_path()`；它不读取该环境变量。统一改用 `resolve_music_library_path()`，并测试显式参数优先级 |
| F-15 | P2 | 原方案把整个曲库清单和音频复制都描述成原子写盘 | 实际音频复制不是原子操作，不能按文档验收 | 将“现状”与“本期修复目标”分开写，按 F-02 实现后才可宣称原子导出 |
| F-16 | P2 | 原方案没有 BGM API、作业服务、核心模块、前端模块的现有测试 | 新接口、并发、状态恢复和 UI 行为缺乏回归保障 | 新增核心、备份 CLI、API、前端 Node 测试；保留既有 CLI/目录轮换测试 |
| F-17 | P2 | 原方案写“同大小即幂等”且只以 SHA-256 作为验收可选项 | 运行时实际可能保留错误文件 | SHA-256 比对必须属于运行时正确性判断，不应只是可选的人工验收 |
| F-18 | 待确认 | 原方案依赖的 `resource/bgms/剪映背景音乐收割未识别问题排查记录.md` 无法从当前 GitHub 仓库读取 | 数据源现场证据、权限拒绝样本和原始 SHA-256 结果无法独立复核 | 该路径位于 `.gitignore` 的 `/resource/` 忽略范围；需在实施机本地读取原文件后补充证据，不得伪称远端已核验 |
| F-19 | 待确认 | 原文声称 4 份可读草稿、2 份拒绝访问、12 首去重曲目、21 首曲库、47.2 MB | 这些数字可能随剪映草稿、缓存和本机曲库变化 | 仅记为“原方案于 2026-12-21 记载的基线”，实施前现场重扫复测 |
| F-20 | 待确认 | 原方案提到用户提供的 Monitor 截图，但本次可用证据主要是仓库代码和 MD 文档 | 不能核验截图尺寸、窗口宽度和最终视觉效果 | UI 精确验收以实际浏览器为准；源码只验证 DOM 锚点与布局规则 |

### 3.2 代码事实与原方案描述对照

#### A. 当前前端

- `web/monitor.html` 已有 `#topbar`、`#left`、`#history`、`#nodes`。
- 顶栏当前顺序包含：`h1`、`#btnSyncJianyingContent`、`#jianyingSyncStatus`、`#threadInput`、`#chip`、`#counts`、`#meta`、创建任务链接、节点图链接、`#btnTheme`。
- 因此原方案只列 `h1 → threadInput → chip → ...` 的描述不完整。
- `#left` 是纵向 flex 容器，`#history` 当前 `flex:1 1 auto; min-height:0`。在 `#history` 后追加一个 `flex:0 0 auto` 的有限高面板是合理的，但必须验证小窗口下历史表格剩余高度。
- 页面已有 `ensureCsrf()` 和 `postJson()`；`postJson()` 会先获取 CSRF token，再附带 `X-CSRF-Token` 发 POST。
- 页面已有 SSE `subscribe()`/`disconnect()`。BGM 状态轮询只能独立更新面板，不得更改 `source`、`monitor`、`liveThreadId` 或 `subscribe()`。

#### B. 当前后端

- `web/api_console.py` 中 `router = APIRouter(prefix="/api/console")`。
- `monitor_fastapi.py` 已执行 `app.include_router(console_router)`，无需重复装配。
- `_verify_same_origin()` 对带 Origin 的浏览器请求进行同源校验；`_enforce_csrf()` 要求带 Origin 的请求提供有效 token，无 Origin 的本机脚本请求沿用既有豁免。
- 现有 `POST /api/console/cache/clear` 和 `POST /api/console/jianying-content/sync` 可以作为代码风格参考，但不应复制它们与 BGM 无关的业务逻辑。
- 当前没有 `/api/console/bgm/harvest`、`/api/console/bgm/harvest/{job_id}`、`/api/console/bgm/harvest/latest`。

#### C. 当前收割 CLI

- `_find_draft_files()` 接受一个草稿目录，查找目录本身或一层子目录中的 `draft_content.json`；不负责自动扫描完整草稿库根目录。
- `_collect_from_draft()` 只登记 `type == "music"` 且 `music_id` 非空、路径文件存在且非空的素材；当前没有验证源路径必须位于 `Cache/music/`。
- `main()` 支持 `--draft-dir`、`--index`、`--dry-run`、`--mood`、`--genre`、`--tempo`、`--notes`、`--default`、`--backup-to-bgms`。
- 无有效候选时返回码为 `2`；成功登记返回 `0`。
- 默认不复制音频；只有显式传入 `--backup-to-bgms` 才调用备份逻辑。
- `_load_existing_index()` 可以跳过坏 JSONL 行；备份脚本目前没有同等保护。

#### D. 当前音频备份与下游选曲

- `backup_bgm_audio.py` 通过 `cache_relative_path` 定位缓存，导出到 `{music_id}_{safe_name(name)}.mp3`。
- 缓存可用时，若目标不存在或大小不同，当前代码直接 `shutil.copy2(cache, dest)`，然后才校验大小；不是临时文件发布。
- 缓存失效但按当前曲名计算的 `dest` 仍存在且非空时，当前代码会把它保留到 manifest；没有查找旧的 `project_audio_path` 目标。
- `bgm_info.json` 和 JSONL 索引当前使用临时文件 + `os.replace()`。
- `load_jianying_music_library()` 优先解析有效的 `project_audio_path`，然后才考虑 `raw_material.path` 和 `cache_relative_path`。
- `scan_bgm_directory()` 每次直接扫描目录中的非空音频文件；`bgm_info.json` 只用于补充元数据，没有按 `music_id` 去重。旧命名文件留在根目录会成为额外候选。

---

## 4. 根因分析

### 4.1 收割链路分散，缺少唯一业务实现

当前至少存在三个不同职责：

1. `harvest_jianying_music.py`：从草稿提取素材并写 JSONL 索引。
2. `backup_bgm_audio.py`：从 JSONL 索引读取缓存，复制音频并生成 manifest。
3. `jianying_music_library.py` / `bgm_directory_rotation.py`：分别加载曲库索引和扫描本地音频目录。

这几个模块共享字段，但没有一个独立的业务核心统一管理候选校验、路径安全、去重、旧备份回退、原子导出、manifest 生成和进度回调。Web 若自行实现一遍，必然产生第二套规则；若直接从 Web 调 CLI，则无法可靠获得逐项结构化进度和异常。

**修复方向**：抽取不依赖 FastAPI 的 `jy_common/jianying_bgm_harvest.py`，CLI 和 Web 都只调用它；Web 只负责作业生命周期和进度传输。

### 4.2 易失效缓存与持久备份之间的回退契约不完整

剪映 `Cache/music/` 是易失缓存；`resource/bgms/` 是项目内持久副本；JSONL 的 `project_audio_path` 是加载器找到持久副本的重要依据。

当前加载器已经优先使用 `project_audio_path`，但备份脚本主要依赖 `cache_relative_path` 和由当前曲名生成的目标路径。两端对“持久备份在哪里”的理解不一致。曲名变更时，旧文件路径无法通过新文件名推导出来，缓存失效后就会丢失可用备份。

**修复方向**：以索引中的有效 `project_audio_path` 作为已有本地备份的权威引用；校验其路径边界和文件非空；manifest 使用实际被选中的本地路径。

### 4.3 文件发布与文件清单更新并非完整安全事务

当前 JSON 文件写入是临时文件替换，但 mp3 是直接写最终目标。音频复制异常或进程退出时，最终文件可能已被截断。另一方面，音频、索引和 manifest 是多个独立文件，`os.replace()` 不能让它们组成跨文件事务。

**修复方向**：

- 音频先复制到同目录唯一临时文件；字节数、SHA-256 均校验通过后再 `os.replace()`。
- 索引和 manifest 各自临时写入、校验 JSON/JSONL 格式后再替换。
- 固定写入顺序并让整个过程可重跑修复；执行前对将被覆盖的本地索引、manifest 和音频建立回滚快照。

### 4.4 文件名承载了业务标识，却没有完整路径安全约束

`music_id` 不只是索引字段，也参与输出文件名；源 `path` 则来自剪映草稿 JSON。两者均不能直接被视为可信输入。现有代码对 `music_id` 只做 `strip()`，对源文件路径只做 `is_file()` 和大小检查。

**修复方向**：

- 将 `music_id` 约束为受控字符集与长度；不符合规则的记录记为 `music_id_invalid` 并跳过。
- 将相对源路径按 `JY_USER_DATA_DIR` 解析；绝对路径直接解析；最终都必须确认解析后的路径位于 `<JY_USER_DATA_DIR>/Cache/music/` 内。
- 拒绝符号链接或最终解析后逃逸根目录的路径。
- 目标路径 `resolve()` 后必须仍位于项目 `resource/bgms/` 根目录内。

### 4.5 目录轮换以“文件”为候选，而收割以“曲目 ID”为实体

收割按 `music_id` 去重，但目录轮换按磁盘文件逐个扫描。只要同一曲目出现两个文件名，就可能出现两个选曲候选。这是两个模块数据模型不一致导致的下游重复，不是前端展示问题。

**修复方向**：manifest 对每个 `music_id` 只保留一个规范 `file_path`；目录扫描优先按 manifest 中每个 `music_id` 的规范文件建立候选，忽略同 ID 的旧文件；旧文件可以移入 `.archive/` 保留，但不参与根目录扫描。

### 4.6 目录枚举错误与业务异常没有分层

当前 CLI 只处理显式传入的草稿目录，草稿发现用 `glob()`，读取失败的原因输出到字符串。Web 新功能需要扫描完整草稿库并展示结构化错误，不能简单复用一段返回文本的脚本。

**修复方向**：扫描结果结构化；区分根目录致命错误、单草稿读取错误、素材字段 warning、单曲复制错误和 manifest 致命错误。只允许单个草稿/单曲失败影响对应计数，不允许普通异常无边界终止整轮任务。

### 4.7 文档与仓库状态没有同步更新

原方案部分描述来自本机现场检查，部分来自远端代码；但 `/resource/` 处于 Git 忽略范围。远端仓库不能证明原方案中关于本机草稿权限、曲库数量、SHA-256 的现场结论。

**修复方向**：本方案区分“代码已核验”“原文记载”“现场待复测”；实现时把本机诊断报告作为操作员本地证据，不将其当作已提交代码事实。

---

## 5. 修复目标与验收边界

### 5.1 功能目标

- Monitor 顶栏新增「背景音乐收割」按钮。
- 左侧历史任务区下方新增状态面板，能显示运行、完成、部分成功、失败和最近一次结果。
- 后台扫描剪映草稿，提取有效 BGM，安全合并索引并备份音频。
- 前端支持重复请求接管、轮询、刷新后恢复最近一次作业。
- 收割完成后，下游 `load_jianying_music_library()` 和 `scan_bgm_directory()` 能读取新曲目与正确元数据。

### 5.2 数据正确性目标

- 只收割草稿 `materials.audios[type=music]` 中真正存在的记录。
- `extract_music` 永远不进入 BGM 候选。
- 所有有效候选按 `music_id` 唯一化。
- 保留已有人工标签：`mood`、`genre`、`tempo`、`notes`、`is_default`；本次 CLI 显式覆盖除外。
- 易失缓存失效时，优先使用 `project_audio_path` 的本地持久备份。
- manifest 只包含实际存在、非空、在允许目录范围内的音频文件。
- 同一 `music_id` 在下游候选中只出现一次。

### 5.3 文件安全目标

- 源草稿和剪映缓存只读。
- `music_id`、源 `path`、`project_audio_path`、目标文件名都必须做白名单/路径边界校验。
- 音频、索引和 manifest 的最终路径不允许直接写入半成品。
- 不自动删除任何旧音频；旧命名文件归档保留。
- 写盘前备份本地索引、manifest 和将被替换的音频，保证可以恢复。

### 5.4 性能与运行目标

- API 立即返回 `job_id`；音频处理不得阻塞 FastAPI 事件循环。
- 同一服务进程最多一个 BGM 作业运行。
- 默认每约 800ms 轮询一次；网络故障采用退避，不得堆叠并行请求。
- Monitor 的 SSE、历史任务、节点状态与主题切换不受影响。
- v1 部署约束：单 uvicorn worker。多 worker 共享作业状态不在本期范围内。

---

## 6. 目标架构与接口契约

### 6.1 模块职责

| 模块 | 职责 | 禁止承担的职责 |
|---|---|---|
| `web/monitor.html` | 按钮、状态面板、轮询、DOM 更新 | 不自行扫描目录、不操作索引或音频文件 |
| `web/static/bgm_harvest.mjs` | 前端状态转换、进度/异常/摘要格式化 | 不调用 fetch，不读取本机路径，不写业务数据 |
| `web/static/workflow_console.mjs` | 暴露 API path 常量 | 不重复定义收割业务规则 |
| `web/api_console.py` | Origin/CSRF、参数校验、HTTP 状态码和响应 DTO | 不直接操作剪映文件，不执行收割循环 |
| `web/bgm_harvest_service.py` | 单飞、后台线程、job 生命周期、线程安全快照、异常兜底 | 不包含候选筛选/文件名规则/清单构造逻辑 |
| `jy_common/jianying_bgm_harvest.py` | 唯一业务核心：扫描、筛选、合并、导出、manifest、进度回调 | 不依赖 FastAPI、Request、Response 或 DOM |
| `scripts/harvest_jianying_music.py` | 保持原 CLI 接口，调用共享核心的索引登记能力 | 默认不得复制音频 |
| `scripts/backup_bgm_audio.py` | 保持原 CLI 接口，调用共享核心的导出/manifest 能力 | 不重复实现命名和路径安全规则 |
| `storyline_capabilities/bgm_directory_rotation.py` | 目录候选扫描，按 manifest 规范文件和 `music_id` 去重 | 不访问剪映缓存、不重建收割索引 |

### 6.2 新增 API

全部放在现有 `web/api_console.py` 的 `/api/console` router 下。

| 方法 | 路径 | 安全要求 | 说明 |
|---|---|---|---|
| `POST` | `/api/console/bgm/harvest` | `_verify_same_origin()` + `_enforce_csrf()` | 启动或接管当前收割作业 |
| `GET` | `/api/console/bgm/harvest/{job_id}` | `_verify_same_origin()` | 查询指定作业快照 |
| `GET` | `/api/console/bgm/harvest/latest` | `_verify_same_origin()` | 获取最近一次作业，用于页面初始化恢复 |

**POST 请求体**：允许空请求体或 `{}`，不接受目录路径、文件路径、缓存路径和任意自定义索引路径。服务端只使用 `config.JIANYING_DRAFT_ROOT`、`jianying_user_data_dir()` 和项目内固定曲库路径。

**响应码约定**：

- 新建作业：`202 Accepted`。
- 已有运行中作业：`200 OK`，返回同一个 `job_id`，`already_running: true`。
- 请求体不合法：`400`。
- 跨源/CSRF 不通过：`403`。
- 不存在或已淘汰的 job：`404`。
- 运行环境或目录配置不可用：返回作业级 `failed`；只有无法创建作业记录等 API 本身错误才返回 HTTP 5xx。

**POST 新建响应示例**：

```json
{
  "ok": true,
  "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
  "status": "running",
  "already_running": false,
  "started_at": "2026-12-21T21:10:00+08:00"
}
```

**接管响应示例**：

```json
{
  "ok": true,
  "job_id": "bgmh_7f3c9a2e4b1d4c8e9a0b6d2f1e3c5a7b",
  "status": "running",
  "already_running": true,
  "started_at": "2026-12-21T21:10:00+08:00"
}
```

**GET 快照建议结构**：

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
      "unit": "tracks",
      "indeterminate": false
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
    "issues": [],
    "issues_truncated": false,
    "result": null
  }
}
```

**DTO 安全要求**：

- 不返回 `raw_material`。
- 不返回本机绝对路径、用户目录、缓存绝对路径、Python 堆栈。
- `target` 只返回草稿目录名、`music_id` 或项目相对文件名。
- `issues` 最多返回 100 条；超过上限返回 `issues_truncated: true` 和 `issues_total`。
- `new_files` 如需展示最多返回 50 条，并用 `new_files_truncated` 标记；不要把整个索引序列化给前端。
- 对异常原始文本先映射到固定中文错误，不要尝试只做字符串替换后直接回显原始异常。

### 6.3 作业状态、阶段与前端状态必须分离

**后端 job status** 只允许：

| 状态 | 含义 | 是否终态 |
|---|---|---|
| `running` | 作业正在执行 | 否 |
| `completed` | 无错误完成；允许存在 warning | 是 |
| `partial` | 有可用结果，但至少存在草稿级或曲目级错误 | 是 |
| `failed` | 致命错误，或没有可用结果且全部关键输入失败 | 是 |

**后端 stage**：

`queued → scanning_drafts → validating_tracks → exporting_audio → refreshing_manifest → done`

**前端 phase** 独立定义：

`idle → starting → running → terminal`

前端网络异常可有独立的 `uiError`，但不能写入后端 `job.status`。`starting` 仅属于前端等待 POST 响应阶段；`error` 仅用于无法获取作业快照的页面状态。这样就不会出现状态表把 `starting` 当后端 job status、同时 POST 又返回 `running` 的冲突。

### 6.4 作业生命周期与并发

- `web/bgm_harvest_service.py` 使用模块级互斥锁和 `_active_job_id` 实现单飞。
- 创建作业时先在锁内写入状态，再启动线程；如果线程启动失败，必须写入 `failed` 并释放 active 状态。
- 每个状态更新和 GET 快照读取都必须在同一状态锁保护下完成；GET 返回深拷贝快照，避免前端读到半更新字段。
- 后台线程最外层捕获 `Exception`，写入 `failed`，清理临时资源并释放 active 状态；不得让线程裸抛后永久停留在 `running`。
- 作业表保存最近 20 个终态作业，或按明确的 24 小时 TTL 清理；建议实现为“最多 20 个且超过 24 小时可淘汰”，运行中作业永不淘汰。
- 页面初始化必须调用 `/latest`；不应把 localStorage 当作作业存在性的权威依据。localStorage 可保存最近 `job_id` 作为辅助，但服务器返回 `404` 或 `job:null` 后必须清理陈旧 ID。
- 当前 `monitor_fastapi.py` 的文档启动命令未配置 `--workers`，默认单 worker；本期明确只支持单 worker。未来启用多 worker 时，必须先把 job 状态迁移到共享存储（优先项目已有 PostgreSQL/专门任务队列），不能继续依赖进程内字典。
- 为防止 Web 与独立 CLI 同时更新相同文件，核心写入过程应使用跨进程文件锁；Web 的单飞锁不能替代跨进程锁。

---

## 7. BGM 数据处理规则

### 7.1 路径和配置

| 数据 | 获取方式 | 规则 |
|---|---|---|
| 草稿库根目录 | `config.JIANYING_DRAFT_ROOT` | 运行时取 config 常量；该常量由环境变量 `JIANYING_DRAFT_ROOT` 在配置导入时解析，修改环境变量后需重启 Monitor 进程 |
| 剪映用户数据根目录 | `jy_common.jianying_music_library.jianying_user_data_dir()` | `JY_USER_DATA_DIR` 优先，否则按 `%LOCALAPPDATA%\JianyingPro\User Data` 推导 |
| 缓存根目录 | `<user_data_dir>/Cache/music/` | 只允许此目录及其真实子目录中的文件作为源音频 |
| 曲库索引 | `resolve_music_library_path()` | 显式 `--index` 优先，其次 `JY_MUSIC_LIBRARY_PATH`，最后项目默认 `runtime/jianying_music_library.local.jsonl` |
| 项目 BGM 目录 | `<repo_root>/resource/bgms/` | 固定项目路径，不接受 HTTP 参数覆盖 |
| manifest | `<repo_root>/resource/bgms/bgm_info.json` | 数组格式，沿用现有字段契约 |

**重要修正**：当前 CLI 使用 `default_music_library_path()`，而该函数本身不读取 `JY_MUSIC_LIBRARY_PATH`；加载器的 `resolve_music_library_path()` 才处理该环境变量。重构后 CLI 与 Web 必须统一使用 `resolve_music_library_path()` 或显式解析结果，避免文档说可覆盖、脚本却继续写默认文件。

### 7.2 草稿扫描规则

扫描范围：

1. 先检查草稿库根目录是否存在、是否可读取。
2. 若根目录自身包含 `draft_content.json`，按一份草稿处理；同时扫描其一级子目录。
3. 一级子目录中存在 `draft_content.json` 的目录作为草稿处理。
4. 可读取但没有 `draft_content.json` 的普通目录（例如原文所述 `snapshots`）跳过，不计为草稿失败。
5. 对目录/文件枚举或读取时发生的 `PermissionError`、`OSError`，写入草稿级 issue；不能静默当作“无草稿”。
6. 本期先按一级子目录扫描；若现场目录结构存在更深层嵌套，列入待确认，不默认递归整个用户数据树。

**实现要求**：

- 不能只依赖 `Path.glob("*/draft_content.json")`、`Path.exists()` 或 `Path.is_file()` 推断权限是否正常。
- 对根目录使用 `os.scandir()` 显式枚举；对疑似草稿目录显式尝试打开 `draft_content.json`。
- `FileNotFoundError` 表示该目录没有直接草稿文件；`PermissionError` / 其他 `OSError` 进入 issue；`JSONDecodeError` / `UnicodeDecodeError` 进入 JSON 解析失败。
- `os.scandir()`、`DirEntry.is_dir()`、`stat()` 的异常也必须纳入处理，不能只给 `read_text()` 加 try/except。
- 目录名不可信，输出时只使用 basename；不将绝对路径返回前端。

若草稿根目录不存在或完全不可读，作业直接 `failed`，不进入音频导出阶段。

### 7.3 音频素材筛选

对每份草稿的 `materials.audios`：

| 条件 | 动作 | 统计/issue |
|---|---|---|
| `type == "music"`、`music_id` 合法、源文件路径位于 Cache/music 且文件非空 | 有效候选 | `music_records`、候选集 |
| `type == "extract_music"` | 排除 | 不计失败 |
| 其他 `type` | 排除 | 不计失败 |
| `music_id` 缺失、空白或不符合白名单 | 跳过该素材 | `music_id_invalid` warning |
| `path` 缺失 | 跳过该素材 | `cache_path_missing` warning |
| 源文件不存在或大小为 0 | 跳过候选；检查本地备份是否可用 | `cache_unavailable` warning |
| 源文件无法访问 | 跳过候选；检查本地备份是否可用 | `cache_read_denied` warning/error |
| `materials` 不是对象、`audios` 不是数组 | 草稿结构异常 | `draft_schema_invalid` warning；不影响其他草稿 |
| 草稿 JSON 损坏或编码错误 | 跳过该草稿 | `draft_json_invalid` error |

**字段类型检查**：

- JSON 顶层必须是对象。
- `materials` 必须是对象。
- `materials.audios` 必须是数组；缺字段可按“没有音频列表”记 warning，不得把字符串/对象当数组遍历。
- 每个音频条目必须是对象。
- `duration` 非整数、超范围或类型不正确时不能让整轮失败；统一归一化为 `0` 并记录字段 warning，或按既有字段契约明确跳过。优先采用归一化为 `0`，不伪造时长。

### 7.4 源路径和 music_id 安全规则

**源路径**：

1. 如果 `path` 是相对路径，按 `user_data_dir` 作为基准解析；不得按当前工作目录解析。
2. 如果 `path` 是绝对路径，先规范化解析。
3. 对路径执行 `resolve(strict=True)`，检查最终路径是普通文件且非空。
4. 最终路径必须位于 `user_data_dir/Cache/music/` 的解析后根目录内；否则记 `cache_path_outside_allowlist` 并拒绝读取。
5. 拒绝目录、网络共享路径、符号链接逃逸和任何解析后位于允许根目录之外的路径。
6. `cache_relative_path` 必须使用相对于 `user_data_dir` 的 POSIX 路径，正常值形如 `Cache/music/<hash>.mp3`。
7. 如果无法生成相对路径，不得将空字符串写入索引后继续当作有效候选。

**music_id**：

- 只允许字母、数字、下划线和连字符，长度设置上限（建议 64）；具体字符集应以剪映实际 music ID 样本复核。
- 不能包含 `/`、`\\`、`.` 路径片段、控制字符或路径分隔符。
- 如果实施机确认剪映 music ID 永远是十进制数字，可进一步收紧为数字白名单；在没有更多样本前，不把“只允许数字”写成已确认事实。
- 文件名必须同时限制总长度；保留 ID 作为稳定前缀，过长曲名截断并保留可读后缀。

**目标路径**：

- `safe_name()` 替换 Windows 非法字符 `[\\/:*?"<>|]`，空白归一化，去除首尾点/空格。
- 处理 Windows 保留设备名（`CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9`）；空字符串回退 `track`。
- 目标文件路径 `resolve()` 后必须位于 `<repo_root>/resource/bgms/` 内。
- 临时文件必须在目标目录同一卷，后缀使用 `.part`，不得以 `.mp3` 结尾，避免被下游扫描器识别。

### 7.5 去重、覆盖和索引合并

1. 只对通过路径和字段校验的有效候选做去重。
2. `music_id` 转为字符串后去除首尾空白，作为唯一键。
3. 草稿按目录名稳定排序；每份草稿按 `materials.audios` 原数组顺序处理。
4. 同一 ID 多次出现时，后出现的有效候选覆盖先出现的候选；无效候选不能覆盖有效候选。
5. 与旧 JSONL 索引合并：
   - 机械字段以本次有效素材为准：`name`、`category_id`、`category_name`、`duration_us`、`request_id`、`cache_relative_path`、`raw_material`、`source_draft`、`harvested_at`。
   - 人工字段默认保留：`mood`、`genre`、`tempo`、`notes`、`is_default`、`beat_period_ms`、`default_volume` 等现有非机械字段。
   - 新曲目可按当前 `_MOOD_HINTS` 由名称/分类推导 mood；不得自动猜测 tempo。
   - 原有 `project_audio_path` 必须保留，除非本次成功导出一个新的规范文件后再更新。
6. 坏 JSONL 行不得阻断其余记录；写回时输出规范 JSONL，并把坏行计入 `index_invalid_lines`。
7. 读取索引必须按 `resolve_music_library_path()` 的优先级执行；不得让 Web 与 CLI 使用两份不同默认索引。

### 7.6 音频导出、校验和旧版本管理

对每个合并后的索引条目执行：

1. 计算当前规范文件名 `{music_id}_{safe_name(name)}.mp3`。
2. 解析并检查 `project_audio_path`：若路径存在、非空且位于 `resource/bgms/` 内，则视为已有本地备份。
3. 检查剪映缓存路径是否可用且位于允许目录。
4. 如果缓存可用：
   - 目标不存在：复制到同目录唯一 `.part` 临时文件；校验字节数和 SHA-256；`os.replace(tmp, dest)`；计入 `exported_new`。
   - 目标存在：先比较大小；大小相同再比较 SHA-256；哈希相同则计入 `skipped_existing`；哈希不同则先备份旧目标，再临时复制/校验/替换，计入 `exported_updated`。
   - 如果存在旧 `project_audio_path` 且其文件名与新规范文件名不同，新文件成功发布后，将旧文件移动到 `resource/bgms/.archive/`（不删除），并更新 `project_audio_path` 指向新文件。
5. 如果剪映缓存不可用，但 `project_audio_path` 指向的本地文件有效：保留该文件路径和清单条目，计入 `skipped_existing`，记录 warning，不因剪映清理缓存而丢失曲目。
6. 如果缓存与本地备份都不可用：不写入 manifest；保留索引记录并计入 `failed_items`，记录 issue。
7. 复制异常时删除临时文件，不替换旧目标；继续处理下一首曲目。
8. 不得对 `resource/bgms/` 根目录执行批量删除。

**为什么必须有 SHA-256**：文件大小相同只代表长度相同，不能证明内容相同。当前本机曲库规模原文记载约 47.2 MB，逐文件 SHA-256 校验的开销可控，正确性优先于省略哈希。

**旧文件与目录扫描**：

- 原方案要求不删除旧命名文件，这一点保留。
- 但旧文件不能继续作为新曲库候选。成功导出新名称后，将旧文件移动至 `.archive/`；同时 `bgm_directory_rotation.py` 增加 manifest 规范文件优先和 `music_id` 去重的防御逻辑。
- 当前扫描只遍历 `resource/bgms/` 根目录的一层；`.archive/` 不递归扫描。即使未来扫描器变更，manifest 规范文件优先仍要防止重复候选。

### 7.7 manifest 和索引发布顺序

manifest 由完整索引与实际可用项目备份生成，而不是只包含本次新扫描到的曲目。

建议顺序：

1. 收集有效候选，完成索引合并。
2. 导出/校验音频；成功后记录最终 `project_audio_path`。
3. 将完整合并索引写入唯一临时 JSONL，校验每行 JSON 和 `music_id` 唯一性，再 `os.replace()`。
4. 基于索引与实际可用文件生成 `bgm_info.json`，只包含实际文件存在且非空的规范路径；写临时 JSON，校验为数组后 `os.replace()`。
5. 清理成功作业的临时文件；回滚快照按保留策略处理，不应在发布失败前删除。

多个文件不能形成真正的原子事务，因此作业失败后不能宣称全量回滚。必须保证下一次幂等执行能够重新核对文件、修复索引/manifest，并在结果中明确报告失败阶段。

### 7.8 manifest 字段

保持现有数组结构和主要字段：

```json
[
  {
    "name": "旅途的风景",
    "music_id": "7553871402870491155",
    "mood": ["calm", "soft", "travel"],
    "duration_ms": 190766,
    "category_name": "会员热榜",
    "file_path": "resource/bgms/7553871402870491155_旅途的风景.mp3",
    "jianying_cache_relative_path": "Cache/music/db0778c27c2b63b997cb0d494ee0b64e.mp3",
    "source_draft": "AutoVideo_console-196a6f10979c",
    "harvested_at": "2026-12-21T10:23:55+08:00"
  }
]
```

字段要求：

- `file_path` 必须是当前规范文件的仓库相对 POSIX 路径，不能写绝对路径。
- `music_id` 必须唯一。
- `duration_ms = duration_us // 1000`；时长未知则为 `0`，不伪造数据。
- `jianying_cache_relative_path` 只能写合法缓存相对路径；没有有效缓存时可以为空，但本地备份仍可保留。
- `mood` 沿用索引已有标签。
- 不在 manifest 写入完整 `raw_material`。

---

## 8. 计数和终态判定

### 8.1 计数定义

| 字段 | 唯一含义 |
|---|---|
| `drafts_total` | 被确认是草稿或因权限问题无法确认的候选草稿目录数 |
| `drafts_ok` | JSON 读取成功且结构可处理的草稿数 |
| `drafts_failed` | 读取拒绝、JSON 损坏等草稿级错误数 |
| `music_records` | 所有可读草稿中 `type == "music"` 的原始记录数（去重前） |
| `unique_tracks` | 通过 `music_id`、路径和缓存/本地备份校验后的唯一曲目数 |
| `new_tracks` | 合并索引后新增的 `music_id` 数量 |
| `updated_tracks` | 本次命中既有索引且机械字段被刷新或确认的 `music_id` 数量；不等同于文件重新复制数量 |
| `exported_new` | 新创建项目音频文件数量 |
| `exported_updated` | 已有规范文件内容不一致并成功替换的数量 |
| `skipped_existing` | 已有规范文件哈希一致，或缓存不可用但本地备份可用的数量 |
| `failed_items` | 单曲导出不可用、复制失败或校验失败的数量 |
| `index_invalid_lines` | 读取旧 JSONL 时跳过的损坏行数 |
| `library_total` | 写盘后的有效索引唯一曲目数 |
| `manifest_total` | `bgm_info.json` 中规范曲目数 |
| `total_bytes` | `resource/bgms/` 根目录规范音频总字节数；归档目录不计入 |
| `issues_total` | 完整 issue 数；接口返回可能被截断 |

### 8.2 最终状态唯一判定规则

| 结果情况 | 最终状态 | 说明 |
|---|---|---|
| 草稿根目录不存在/不可读，索引或 manifest 无法写入等致命错误 | `failed` | 作业没有完成可信发布 |
| 所有候选草稿都读取失败，且没有可用的既有索引/本地备份可维持曲库 | `failed` | 没有可用处理结果 |
| 至少有一份草稿读取成功，且存在草稿级错误或单曲级失败，但仍有可用曲目并成功写入清单 | `partial` | 部分成功，必须展示错误详情 |
| 没有草稿级/曲目级错误，允许存在普通 warning | `completed` | 正常完成 |
| 没有新发现 BGM，但草稿扫描正常、既有曲库仍可用且 manifest 刷新成功 | `completed` | 结果显示“本次未新增”，不是失败 |
| 没有任何 BGM，且没有既有曲库；扫描本身正常 | `completed` | 显示“未发现可收割的 BGM”，提示加入时间线并保存草稿 |
| 所有候选均无法导出、也没有可用本地备份 | `failed` | 不得用 `completed` 掩盖曲库不可用 |
| 有可用本地备份，只有剪映缓存已清理的 warning | `completed` | 该曲目不算失败 |

### 8.3 进度模型

阶段百分比建议：

| 阶段 | 百分比范围 | 计算方式 |
|---|---:|---|
| `queued` | 0% | 尚未开始 |
| `scanning_drafts` | 0–20% | 已扫描草稿数 / 草稿总数 |
| `validating_tracks` | 20–35% | 已处理 music 记录数 / music 记录总数 |
| `exporting_audio` | 35–90% | 已处理索引条目数 / 本次待核验条目数 |
| `refreshing_manifest` | 90–98% | 写索引、写 manifest、统计文件 |
| `done` | 100% | 作业达到终态 |

规则：

- `percent` 必须单调不减，不能因进入下一阶段重新从 0 开始。
- 总数未知时 `indeterminate: true`，不展示虚假的精确百分比。
- 0 条候选时跳过除零计算，直接推进到 manifest 阶段或完成阶段。
- 阶段和计数由后端产生，前端只显示，不重新计算业务进度。

---

## 9. Monitor 前端设计

### 9.1 顶栏按钮位置

当前顶栏已有「更新剪映内容」按钮及 `#jianyingSyncStatus`。本功能不能假设它们不存在，也不能把「更新剪映内容」移入/移出原位置。

推荐结构：

- 保留 `h1`、`#btnSyncJianyingContent`、`#jianyingSyncStatus`、`#threadInput`、`#chip`、`#counts`、`#meta` 的当前顺序。
- 将创建任务、节点图视图、BGM 收割、主题按钮整理到 `.topbar-actions`，或在现有 DOM 最小改动下只在创建任务链接前加入 `#btnHarvestBgm`。
- `.topbar-actions` 使用 `display:flex; align-items:center; gap:10px; margin-left:auto;`，避免现有创建任务链接 `margin-left:auto` 与新增按钮互相抢占布局。
- 不改变 `#topbar` 高度 52px；窄屏下按当前媒体查询策略缩减非核心 `#meta`/`#counts`，不得隐藏 BGM 按钮。

按钮：

```html
<button class="btn" id="btnHarvestBgm" type="button"
        title="扫描剪映草稿中的 BGM 并备份到项目曲库；只读剪映草稿和缓存">
  背景音乐收割
</button>
```

### 9.2 左下方面板

在 `#left` 中 `#history` 之后新增 `#bgmHarvestPanel`。原方案 DOM 可以沿用，但建议补充 `aria-valuetext` 和 issue 总数：

```html
<section id="bgmHarvestPanel" aria-label="背景音乐收割状态">
  <div class="bgm-head">
    <h2>背景音乐收割</h2>
    <span id="bgmHarvestBadge" class="st" role="status" aria-live="polite">尚未运行</span>
    <span id="bgmHarvestStage" class="hint"></span>
  </div>
  <div id="bgmHarvestProgress" class="bgm-progress" role="progressbar"
       aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"
       aria-valuetext="尚未运行">
    <div id="bgmHarvestBar" class="bgm-bar"></div>
  </div>
  <div id="bgmHarvestCurrent" class="bgm-line"></div>
  <div id="bgmHarvestCounts" class="bgm-line"></div>
  <ul id="bgmHarvestIssues" class="bgm-issues"></ul>
  <div id="bgmHarvestResult" class="bgm-result"></div>
</section>
```

布局规则：

- `#history` 保持 `flex:1 1 auto; min-height:0`。
- `#bgmHarvestPanel` 使用 `flex:0 0 auto; max-height:200px; overflow:auto`。
- 空闲态约 30–40px，仅显示标题、徽标和上次结果摘要。
- 运行态/终态展开显示进度条、当前阶段、当前曲目、计数、异常和最终结果。
- 异常列表内部滚动，建议最多渲染 100 条；默认显示前 5 条，其余在面板内部滚动。
- 所有颜色沿用当前 CSS 变量：`--border`、`--muted`、`--st-run`、`--st-done`、`--st-wait`、`--st-fail`、`--err-text` 等。
- 不改变历史表格、节点区、主题切换和现有剪映同步细节面板。

### 9.3 前端模块职责

新增 `web/static/bgm_harvest.mjs`：

- 前端 phase 转换。
- 后端 `status` / `stage` 到中文 badge 与阶段文案的映射。
- 进度百分比、当前曲目、计数和结果摘要格式化。
- issue 安全展示（只使用后端已脱敏 DTO）。
- 终态判断与错误恢复。
- 不使用 DOM、`fetch` 或浏览器全局对象，保证 Node 可以直接单测。

修改 `web/static/workflow_console.mjs`：

```js
CONSOLE_API_PATHS.harvestBgm
CONSOLE_API_PATHS.harvestBgmStatus(jobId)
CONSOLE_API_PATHS.harvestBgmLatest
```

具体路径必须统一从常量生成，禁止 `monitor.html` 内到处手写 URL。

### 9.4 轮询和恢复

- 点击后立即把按钮置为 disabled，显示「收割中…」。
- `postJson()` 复用现有 CSRF helper。
- 新建/接管成功后保存 `job_id`，使用递归 `setTimeout` 轮询，不用可能堆叠请求的固定 `setInterval`。
- 正常间隔约 800ms；连续网络错误退避到 1.5s、3s、5s；恢复后回到正常间隔。
- 同一时刻最多一个 status GET 请求；旧请求未完成时不得再发下一次。
- 收到 `completed`/`partial`/`failed` 后清理定时器、恢复按钮、渲染最终结果。
- 页面加载时必须请求 `/latest`；若有 running 作业则接管；若是终态则展示；无作业则 idle。
- 服务重启导致 `404` 时停止轮询，清理无效的 localStorage job id，提示重新点击收割；文件已落盘部分可通过幂等重跑修复。
- 页面卸载时清理定时器和未完成 fetch；不得关闭 SSE `EventSource`。
- 页面不可见时可以把轮询放宽至 2 秒，但回到前台后立即刷新一次状态。

### 9.5 页面状态示例

**运行中**：

```text
背景音乐收割    [导出音频]
[████████████░░░░░░░░] 62%
当前状态：正在导出 4/12 · Payphone（自由进行曲）
草稿：4/6 可读（失败 2） · 唯一曲目：12
导出新增：8 · 更新：0 · 跳过：0 · 失败：0
异常：AutoVideo_console-96a6a21a878d：草稿读取被拒绝（可能被占用或权限不足）
```

**完成**：

```text
背景音乐收割    [已完成] 100%
本次新增 8 首 · 更新 4 首 · 跳过 13 首 · 失败 0 首
曲库共 21 首；音频总量 47.2 MB；清单已刷新
```

**部分成功**：

```text
背景音乐收割    [部分成功] 100%
本次新增 0 首 · 更新 12 首 · 跳过 21 首 · 失败 0 首
草稿 4/6 可读，2 份读取失败；其他可用曲目已处理
```

**空结果**：

```text
背景音乐收割    [已完成] 100%
未发现可收割的 BGM。
请确认已在剪映中点击「＋」加入时间线并保存草稿；仅搜索或收藏不会写入草稿。
```

---

## 10. 文件改动清单

| 文件 | 操作 | 改动范围 | 说明 |
|---|---|---|---|
| `jy_common/jianying_bgm_harvest.py` | 新增 | 扫描、字段校验、路径安全、去重、索引合并、原子导出、归档、manifest、进度回调 | 唯一业务核心；纯 Python，不依赖 FastAPI |
| `scripts/harvest_jianying_music.py` | 修改 | CLI 解析保留，内部调用共享核心 | 保留所有现有参数、退出码、默认不复制音频的语义 |
| `scripts/backup_bgm_audio.py` | 修改 | `_safe_name`、`_backup`、`main()` 调用共享核心 | 保留 `BGMDIR_RELPATH`、`_safe_name` 兼容导出和 `--force` |
| `web/bgm_harvest_service.py` | 新增 | 单飞、作业表、后台线程、状态快照、异常兜底 | 不包含 BGM 业务算法 |
| `web/api_console.py` | 修改 | 新增 3 个 API 路由、请求体校验、状态码映射 | 复用既有 Origin/CSRF helper |
| `web/static/bgm_harvest.mjs` | 新增 | 前端纯状态逻辑和格式化 | 无 DOM/fetch 依赖 |
| `web/static/workflow_console.mjs` | 修改 | 新增 3 个 API path helper | 保持现有 API path 集中管理方式 |
| `web/monitor.html` | 修改 | 顶栏按钮、左下方 panel、轮询/恢复/渲染 | 不改 SSE/历史/节点业务逻辑 |
| `storyline_capabilities/bgm_directory_rotation.py` | 小幅修改 | manifest 规范文件优先、同 `music_id` 去重 | 原方案写“明确不改”，但代码核验显示旧文件会成为重复候选；此项是为保证收割结果正确所必需的最小下游修复 |
| `tests/unit/test_jianying_bgm_harvest_core.py` | 新增 | 核心算法和路径安全测试 | 单测临时目录，不访问真实剪映目录 |
| `tests/unit/test_backup_bgm_audio.py` | 新增 | 备份 CLI、缓存失效、坏行、原子导出和归档 | 当前没有专门备份脚本测试 |
| `tests/unit/test_api_bgm_harvest.py` | 新增 | API、安全、单飞、恢复和异常映射 | 使用 FastAPI TestClient 和 monkeypatch |
| `tests/unit/test_monitor_bgm_harvest_ui.py` | 新增 | HTML 静态锚点和 API path 接线 | 可选但建议保留 |
| `web/tests/bgm_harvest.test.mjs` | 新增 | 前端 reducer、状态显示和进度计算 | Node 内直接运行 |
| `tests/unit/test_harvest_jianying_music.py` | 回归 | 现有 CLI 测试 | 不删除、不降低断言 |
| `tests/unit/test_jianying_music_library.py` | 回归 | `project_audio_path` 与索引路径解析 | 确保持久备份回退仍有效 |
| `tests/unit/test_bgm_directory_rotation.py` | 扩展 | 同 music_id 只产生一个候选 | 保留当前目录实时扫描行为 |

**不应改动**：`monitor_fastapi.py`（router 已挂载）、`web/api_workflow.py`（只读监控职责）、`web/jianying_content_service.py`、工作流节点、模板、任何剪映草稿/缓存和任务输出。

---

## 11. 设计与执行步骤

### 阶段 0：实施前基线和本机数据快照

**目标**：避免把原文中的本机数字当作当前事实，并保证后续回滚。

步骤：

1. 拉取实施时 `main` 最新代码，记录 commit SHA 和 `git status --short`。
2. 复核下文涉及的代码文件，确认本方案的关键结论没有被新提交改变。
3. 在本机读取原方案引用的 `resource/bgms/剪映背景音乐收割未识别问题排查记录.md`；若文件不存在，记录“原始排查记录缺失”，不得推测其内容。
4. 只读复测 `config.JIANYING_DRAFT_ROOT`、`JY_USER_DATA_DIR`、草稿数量、权限拒绝草稿、`materials.audios`、索引数量、manifest 数量、音频文件数量和总字节数。
5. 记录可读草稿数、拒绝访问数、music 原始记录数、唯一曲目数、现有索引数、现有 manifest 数、项目音频数和总字节数。
6. 在实施代码前备份：
   - `runtime/jianying_music_library.local.jsonl`（若存在）；
   - `resource/bgms/bgm_info.json`（若存在）；
   - 后续确定会被覆盖的现有 mp3 文件。
7. 确认磁盘可用空间满足至少一份音频临时副本和回滚快照。

**阶段验收**：有当前 commit、运行环境路径、草稿扫描统计和本地回滚快照；所有未读到的信息标记为待确认。

### 阶段 1：新增共享核心模块

新增 `jy_common/jianying_bgm_harvest.py`，建议拆分为以下函数（名称可按项目风格调整，但职责不得混在单个大函数中）：

```python
resolve_harvest_paths(...)
scan_draft_directories(...)
read_draft_content(...)
extract_music_candidates(...)
validate_music_id(...)
resolve_cache_source(...)
load_music_index(...)
merge_music_index(...)
safe_music_filename(...)
resolve_existing_project_backup(...)
sha256_file(...)
export_audio_atomically(...)
archive_legacy_audio(...)
build_bgm_manifest(...)
write_jsonl_atomically(...)
write_json_atomically(...)
run_bgm_harvest(..., progress_callback=None)
```

执行细节：

1. 配置解析统一使用 `config.JIANYING_DRAFT_ROOT`、`jianying_user_data_dir()`、`resolve_music_library_path()`。
2. 路径安全校验先于任何文件读取/写入。
3. 草稿逐个扫描；每份草稿的读取/JSON 结构异常单独记录，不影响其他草稿。
4. 有效 `music` 候选按 `music_id` 去重；后出现的有效素材覆盖前者。
5. 合并索引保留人工标签和原有 `project_audio_path`。
6. 对每个音乐条目先检查本地备份，再检查剪映缓存，按 §7.6 处理。
7. 音频写入唯一 `.part` 文件并执行大小+SHA-256 校验；通过后才替换最终目标。
8. 同名变更的旧文件移动到 `.archive/`，不得从磁盘删除。
9. 索引和 manifest 都使用唯一临时文件，不复用固定 `.tmp` 文件名，避免并发任务互相覆盖临时文件。
10. 对所有写盘路径使用跨进程文件锁；锁文件内容记录 PID/作业 ID，锁释放必须在 `finally` 完成。
11. 进度回调必须是可选参数；CLI 不传 callback 时正常运行。

**阶段验收**：核心模块可单独通过临时目录测试，不需要启动 FastAPI，也不读取真实本机剪映目录。

### 阶段 2：重构两个 CLI 包装

#### `scripts/harvest_jianying_music.py`

保留：

- `--draft-dir`（`nargs="+"`）
- `--index`
- `--dry-run`
- `--mood`
- `--genre`
- `--tempo`
- `--notes`
- `--default`
- `--backup-to-bgms`

必须保持：

- 不传 `--backup-to-bgms` 时只写 JSONL 索引，不复制音频。
- `--dry-run` 不写任何文件。
- 没有有效候选时返回 `2`。
- 成功登记返回 `0`。
- 后到有效候选覆盖前者；人工标签默认保留。
- `--backup-to-bgms` 才执行共享核心的备份流程。
- 保留现有 CLI 输出中的关键统计语义，避免依赖输出文本的脚本失效。

#### `scripts/backup_bgm_audio.py`

保留：

- `--index`
- `--force`
- `BGMDIR_RELPATH`
- `_safe_name()` 兼容包装
- `_backup(index_path, bgm_dir, force)` 兼容入口（如有外部引用，继续可调用）

修复：

- JSONL 坏行不能使整次备份中断。
- 单曲复制失败只记录失败并继续处理其他曲目；最后返回明确非零退出码或结构化失败摘要，具体 CLI 退出码由现有使用方核验后冻结。
- 缓存失效时使用有效 `project_audio_path` 本地备份。
- `--force` 仍然强制校验并重拷，不得被 Web 默认幂等策略吞掉。
- 音频复制改为临时文件 + 哈希校验 + 原子替换。

**阶段验收**：当前 `tests/unit/test_harvest_jianying_music.py` 全部通过；新增 `test_backup_bgm_audio.py` 覆盖备份脚本行为。

### 阶段 3：新增 Web 作业服务

新增 `web/bgm_harvest_service.py`。

必须实现：

1. `start_or_attach()`：检查 active job；有则返回已有 job；没有则创建 job 并启动后台线程。
2. `get_job(job_id)`：返回深拷贝快照；未知 ID 返回空值。
3. `latest_job()`：返回最近一次 job 快照；没有则返回空值。
4. `_run_job()`：调用共享核心并把 callback 事件转换为 job snapshot。
5. `_finish_job()`：设置 `finished_at`、终态、最终结果，并释放 active 状态。
6. 所有线程共享状态修改使用锁保护。
7. 线程异常统一捕获；错误写入稳定 `code` 和固定中文 `message`，堆栈只进入服务日志。
8. 作业列表限制为最近 20 个且超过 24 小时的终态允许淘汰；运行中不可淘汰。
9. `issues` 和 `new_files` 只在 API DTO 组装时截断，核心仍保留准确计数。
10. Web 单飞与核心跨进程锁都必须存在：前者负责 UI 接管，后者防止 CLI/Web 并发写盘。

**阶段验收**：用单元测试替换核心 runner，验证单飞、并发调用、异常、线程启动失败、终态清理和快照一致性。

### 阶段 4：新增 API 路由

在 `web/api_console.py` 增加：

- `POST /bgm/harvest`
- `GET /bgm/harvest/{job_id}`
- `GET /bgm/harvest/latest`

执行要求：

1. POST 入口复用 `_verify_same_origin()` 和 `_enforce_csrf()`。
2. 空 body 和 `{}` 均可接受；非对象 JSON、额外字段、目录参数均返回 400。
3. POST 新建返回 202；接管返回 200；二者都返回同一快照契约要求的 job 基本字段。
4. GET 接口只读，调用 `_verify_same_origin()`，不需要 CSRF token。
5. GET 未知 job 返回 404；latest 无记录返回 `{ "ok": true, "job": null }`。
6. 对外响应必须经过白名单 DTO 构建；不允许 `model_dump()`/`dict()` 直接输出核心对象。
7. 统一错误映射：参数 400、Origin/CSRF 403、job 404、内部异常 500；作业执行阶段错误由 job status 返回，不把后台失败伪装成 API 调用失败。
8. 不改 `monitor_fastapi.py`，因为 console router 已挂载。

**阶段验收**：新增 API 安全测试全部通过；响应中不出现盘符、用户名、`raw_material`、异常堆栈。

### 阶段 5：前端纯逻辑和 Monitor 接线

1. 新增 `web/static/bgm_harvest.mjs`，先单独实现并测试 reducer/formatter。
2. 修改 `web/static/workflow_console.mjs` 的 API 路径常量。
3. 在 `web/monitor.html` 按 §9.1 加按钮，按 §9.2 加面板。
4. 复用已有 `postJson()`，不重复实现 CSRF token 获取。
5. 实现 POST 接管、GET 状态轮询和 latest 恢复。
6. 只更新 BGM panel 内 DOM；不调用 `location.reload()`，不触碰 SSE 和历史任务逻辑。
7. 页面离开时清理轮询；终态清理 timer；网络失败退避。
8. 深色/浅色主题均复用现有变量；小窗口不遮挡历史操作区。
9. 为异常列表使用 `textContent` 创建节点，不拼接不可信 HTML，避免草稿名称或素材名导致 HTML 注入。

**阶段验收**：Node 单测通过；静态 UI 测试存在按钮、状态面板和 3 个 API path；浏览器验收没有 SSE/历史/节点回归。

### 阶段 6：下游目录扫描去重

修改 `storyline_capabilities/bgm_directory_rotation.py`：

1. 继续以磁盘实时扫描为基础，不引入静态硬编码曲目表。
2. 解析 `bgm_info.json`，建立 `music_id -> 规范 file_path` 映射。
3. 当多个文件名前缀具有相同 `music_id` 且 manifest 指定规范文件时，只纳入 manifest 指定文件。
4. 对缺少 manifest 记录的文件，按 `music_id` 做一次稳定去重；不能让同一个 ID 生成多个 candidate。
5. 保持既有候选字段契约：`bgm_id`、`music_id`、`file_name`、`music_name`、`path`、`cache_path`、`mood`、`duration_ms`、`tempo`、`category_name`、`default_volume`。
6. 保持空目录、空文件、manifest 损坏等既有 fail-soft 行为。

**阶段验收**：既有 `test_bgm_directory_rotation.py` 全部通过；新增同 ID 多文件场景只返回一个候选且选中 manifest 指定文件。

### 阶段 7：集成回归和实机验收

按 §12 执行全链路测试；在真实 Windows 剪映环境验证访问拒绝、缓存失效、曲名变化、重复点击、页面刷新、SSE 共存和下游选曲。

---

## 12. 验证方法与测试矩阵

### 12.1 核心模块 pytest

使用临时目录构造草稿和缓存，不依赖本机真实剪映路径。

1. **草稿发现**：直接草稿、一级子目录草稿、`AutoVideo_*`、`en_branch_*`、无 `draft_content.json` 的普通目录。
2. **根目录失败**：根目录不存在、根目录拒绝访问、枚举过程 OSError，均产生清晰的 fatal 状态。
3. **草稿访问失败**：模拟 `PermissionError`；该草稿进入 issue，其他草稿继续执行。
4. **草稿 JSON 失败**：坏 JSON、错误编码、顶层不是对象、`materials` 不是对象、`audios` 不是列表。
5. **素材筛选**：`music` 保留；`extract_music` 与其他 type 排除；缺少 `music_id`、缺失 path、缓存为空、缓存权限拒绝都有正确 warning/error。
6. **路径边界**：源缓存位于 `Cache/music` 内通过；`../` 越界、绝对路径越界、符号链接指向外部文件均拒绝；目标路径不能越出 `resource/bgms`。
7. **ID 与文件名**：路径分隔符、控制字符、超长 ID、Windows 保留设备名、非法曲名字符、超长曲名和空名称。
8. **去重**：同草稿重复 ID、跨草稿重复 ID、后到有效覆盖、后到无效不能覆盖有效。
9. **人工标签**：既有 mood/genre/tempo/notes/is_default 等字段保留；显式 CLI 覆盖生效。
10. **索引路径**：`--index` 优先，`JY_MUSIC_LIBRARY_PATH` 次之，默认 runtime 最后；CLI、Web、loader 使用相同路径。
11. **坏 JSONL 行**：坏行跳过，统计 `index_invalid_lines`，其他有效记录不丢失。
12. **旧备份回退**：缓存失效但 `project_audio_path` 有效，manifest 保留该曲目；曲名变更仍能找到旧路径。
13. **哈希幂等**：大小相同且 SHA-256 相同则跳过；大小相同但 SHA 不同必须替换；大小不同必须替换。
14. **原子导出**：模拟复制中断、校验不一致、`os.replace` 失败；最终目标旧文件不被破坏，临时 `.part` 文件清理。
15. **旧文件归档**：同 ID 改名后新文件进入根目录，旧文件进入 `.archive/`；旧文件字节不变且不进入 manifest。
16. **manifest**：只包含有效规范文件；`music_id` 唯一；`file_path` 为仓库相对 POSIX 路径。
17. **零候选**：无 music、只有 extract_music、所有草稿正常但无曲目时能正常完成；已有曲库不能因本次零候选被清空。
18. **进度**：阶段顺序正确、percent 单调不减、total 为 0 不除零、异常不使进度倒退。
19. **脱敏**：API DTO 不返回 raw_material、绝对路径、用户名、盘符或堆栈。
20. **跨进程锁**：两个独立进程同时请求写入时串行执行，不产生互相覆盖的固定临时文件。

### 12.2 CLI 回归

必须运行既有 `tests/unit/test_harvest_jianying_music.py`，保持以下原始契约：

- 单草稿可收割。
- 多草稿去重。
- dry-run 不写盘。
- 重跑保留人工标签。
- 自动 mood 推导与 CLI 覆盖有效。
- 坏 JSON 与缓存缺失跳过。
- 源草稿与缓存内容不变。
- 默认不复制任何 mp3。
- 现有索引坏行被清理。
- 无有效候选返回码 `2`。

新增 `tests/unit/test_backup_bgm_audio.py`：

- 缓存有效的新拷、同内容跳过、同大小异内容更新、不同大小更新。
- `--force` 强制重拷。
- 缓存失效但项目本地备份有效时保留 manifest。
- 曲名变化时使用有效旧备份路径，并在新文件发布成功后归档旧文件。
- 一条坏 JSONL 行不阻断其他记录。
- 单曲复制失败继续处理其他曲目，最终退出码符合冻结后的 CLI 契约。
- `.part` 清理、旧目标保护、manifest 和索引原子替换。

### 12.3 API 测试

新增 `tests/unit/test_api_bgm_harvest.py`：

1. 不带 Origin 的本机脚本调用沿用当前豁免。
2. 跨源 Origin 返回 403。
3. 有 Origin 但缺少/错误 CSRF token 返回 403。
4. 空请求体和 `{}` 可启动；数组、字符串和额外路径参数返回 400。
5. 首次 POST 返回 202 和 job_id。
6. running 状态再次 POST 返回 200、相同 job_id、`already_running: true`，核心 runner 只执行一次。
7. job GET 返回完整快照；未知 job 返回 404。
8. latest 无记录返回 `job: null`；有 running/terminal job 时返回正确快照。
9. 后台抛异常时 job 进入 failed；不能永久停在 running。
10. `issues`/`new_files` 超过上限时截断标记准确。
11. API 响应不包含绝对路径、raw_material 和堆栈。
12. 作业运行时不阻塞 `/api/workflow/*` 的 SSE 请求。

### 12.4 前端 Node 测试

新增 `web/tests/bgm_harvest.test.mjs`：

1. 初始 idle。
2. 点击后 starting，按钮 disabled。
3. POST 202 → running；POST 200 已有 job → 接管同 job。
4. 同页面重复点击被忽略。
5. 进度文案和百分比阶段映射正确。
6. completed/partial/failed 分别映射正确 badge 和按钮状态。
7. 0 条曲目和 indeterminate 进度不会显示 NaN。
8. issue 列表和摘要格式正确。
9. 网络错误退避；404 清除陈旧 job id；成功恢复后终止退避。
10. 终态清除 timer；页面卸载清理轮询。
11. 模块不依赖 DOM、fetch 和 window，可直接由 Node import。

### 12.5 浏览器/Windows 实机验收

1. 打开当前 Monitor 页面，确认顶栏新增按钮；原「更新剪映内容」按钮、状态提示、thread 输入框、连接状态、创建任务、节点图和主题控件顺序/样式不回归。
2. 确认左下方出现 BGM panel；空闲态紧凑，不挤压历史表格。
3. 点击按钮后立即 disabled；按顺序显示扫描、校验、导出、刷新清单阶段。
4. 打开剪映并保持某份草稿处于占用状态，再执行收割；验证是否真实产生 `PermissionError`/`OSError`。如果没有产生，记录真实 Windows 行为，不得把“打开剪映必然拒绝读取”当作结论。
5. 对一个不可读草稿，检查异常列表明确展示草稿目录名和可读原因；其他草稿继续处理。
6. 对坏 JSON、缺失缓存、空缓存、非法路径、缺失 ID 等样本逐项验证对应 issue。
7. 首次执行后核对索引条数、manifest 条数、规范 mp3 数量和总大小。
8. 对本次新建/替换音频，比较源缓存与目标音频的 SHA-256。
9. 重复点击重新收割，验证 `exported_new` 不重复增长，哈希相同的文件进入 `skipped_existing`。
10. 手动改动某个目标文件内容但保持字节数不变，再执行收割，验证 SHA-256 不同会触发更新。
11. 模拟剪映清理 `Cache/music` 中已备份曲目的缓存，再执行收割，验证 `project_audio_path` 能维持曲目和 manifest。
12. 修改某曲目的曲名但保持 `music_id`，验证新文件正常发布、旧文件归档、目录轮换只产生一个候选。
13. 执行期间刷新页面，确认 `/latest` 接管当前作业或显示终态。
14. 执行期间在第二个标签页点击，确认同一 job_id，不启动第二个核心任务。
15. 收割期间订阅一个工作流，确认 SSE 连接没有断开、节点状态没有重置、历史列表没有清空。
16. 服务重启后访问旧 job_id，确认 404 文案可理解；重新点击后可通过幂等逻辑修复/完成。
17. 深色/浅色主题、窄窗口和小高度窗口测试；没有横向溢出，panel 不遮挡历史操作。
18. 收割结束后调用 `scan_bgm_directory()`，确认新曲目出现、同 ID 不重复、manifest 元数据一致。
19. 调用 `load_jianying_music_library()`，确认 `project_audio_path` 存在时缓存被清理也仍可用。
20. 收割前后比较所有源 `draft_content.json` 和 `Cache/music` 文件的 SHA-256，确认完全不变。

### 12.6 推荐执行命令

以下命令以 Windows PowerShell、仓库根目录为当前目录为前提。新增测试文件实现后再运行完整命令。

**Python 定向测试**：

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/unit/test_harvest_jianying_music.py `
  tests/unit/test_jianying_music_library.py `
  tests/unit/test_bgm_directory_rotation.py `
  tests/unit/test_jianying_bgm_harvest_core.py `
  tests/unit/test_backup_bgm_audio.py `
  tests/unit/test_api_bgm_harvest.py `
  tests/unit/test_monitor_bgm_harvest_ui.py -q
```

**前端 Node 测试**：

```powershell
node --test `
  web/tests/bgm_harvest.test.mjs `
  web/tests/workflow_console.test.mjs `
  web/tests/workflow_monitor.test.mjs
```

**代码格式与差异检查**：

```powershell
.\.venv\Scripts\python.exe -m ruff check `
  jy_common/jianying_bgm_harvest.py `
  scripts/harvest_jianying_music.py `
  scripts/backup_bgm_audio.py `
  web/bgm_harvest_service.py `
  web/api_console.py `
  storyline_capabilities/bgm_directory_rotation.py

git diff --check
git status --short
```

项目 `pyproject.toml` 要求 Python `>=3.12,<3.15`。不要为了执行本方案临时升级/降级环境；测试使用项目现有 `.venv`。

---

## 13. 验收标准

### 13.1 功能验收

- [ ] 顶栏有「背景音乐收割」按钮，原有同步按钮、状态提示和其他控件无布局回归。
- [ ] 左侧底部有收割状态面板，空闲/运行/终态均正确显示。
- [ ] 点击后异步执行，页面不 reload、不重连 SSE。
- [ ] 刷新页面可通过 `/latest` 恢复最近作业。
- [ ] 同时点击或多个标签页点击只接管同一个运行中 job。

### 13.2 数据验收

- [ ] 只扫描草稿 `materials.audios[type=music]`。
- [ ] `extract_music` 不作为 BGM。
- [ ] 同一 `music_id` 全流程只有一条逻辑记录和一个下游候选。
- [ ] 人工标签保留。
- [ ] 缓存失效时，`project_audio_path` 有效则本地备份和 manifest 保留。
- [ ] manifest 只包含存在且非空的规范文件。
- [ ] 哈希相同才算幂等跳过；同大小但内容不同必须更新。

### 13.3 文件安全验收

- [ ] 源 `draft_content.json` 字节不变。
- [ ] 源 `Cache/music` 字节不变。
- [ ] 非白名单缓存路径被拒绝。
- [ ] 非法 `music_id` 无法越界写文件。
- [ ] 所有导出目标路径均位于 `resource/bgms/` 内。
- [ ] 音频以 `.part` 写入，校验成功后才替换最终文件。
- [ ] 旧命名文件被归档而不是删除。
- [ ] 索引、manifest 和将被覆盖的 mp3 有可用回滚副本。

### 13.4 兼容性验收

- [ ] `test_harvest_jianying_music.py` 全部通过。
- [ ] `test_jianying_music_library.py` 全部通过。
- [ ] `test_bgm_directory_rotation.py` 原测试全部通过并新增同 ID 去重测试。
- [ ] 新增备份核心/API/UI/Node 测试全部通过。
- [ ] `--dry-run` 不写盘。
- [ ] `--backup-to-bgms` 才触发音频复制。
- [ ] CLI 无有效候选仍按现有契约返回 `2`。

---

## 14. 风险、缓解与回退方案

### 14.1 风险矩阵

| 风险 | 影响 | 缓解措施 |
|---|---|---|
| 剪映占用草稿或系统权限拒绝 | 部分草稿无法读取 | 逐草稿 issue；其他草稿继续；关闭剪映或修复 ACL 后幂等重试 |
| 草稿路径异常/恶意路径 | 读取无关文件 | 源路径必须位于 `Cache/music`，解析后再次做根目录包含检查 |
| music_id 异常 | 目标路径越界 | ID 字符集/长度白名单；目标 resolve 包含校验 |
| 大文件复制耗时 | 作业时间增长 | 后台线程、逐曲进度、非阻塞轮询 |
| 同大小不同音频 | 错误跳过旧文件 | 同大小再做 SHA-256 |
| 进程在写入中途退出 | 音频或 JSON 文件不完整 | 临时文件 + 原子替换；下次可重跑修复 |
| manifest 和索引短暂不一致 | 下游元数据暂时不一致 | 固定写入顺序、备份旧状态、重跑修复，不声称跨文件原子事务 |
| 曲名变化产生重复文件 | 下游重复候选 | 旧文件归档 + 目录轮换按 ID 去重 |
| Web 和 CLI 并发 | 文件覆盖/丢失更新 | 共享核心跨进程锁；Web 单飞锁 |
| 多 uvicorn worker | 不同进程作业状态不共享 | v1 明确单 worker；未来迁移共享 job 存储前禁止多 worker |
| 轮询与 SSE 同时存在 | 页面状态竞争 | 单独 timer 和 DOM 区域，不接触 SSE 对象 |
| 本机曲库文件被 Git 忽略 | 远端无法回滚资源 | 实施前本机快照；Git 回滚代码不能代替数据备份 |

### 14.2 执行前必须备份的数据

建议至少备份到仓库外的本机目录，例如：

```text
runtime/bgm_harvest_backups/<timestamp>/
  jianying_music_library.local.jsonl
  bgm_info.json
  replaced_audio/
```

其中：

- JSONL 和 `bgm_info.json` 有则复制一份。
- 只有即将被替换的 mp3 才需要复制到 `replaced_audio/`。
- 新增 mp3 不需要预先备份，但必须记录文件名和 SHA-256。
- 备份目录不得放进 Git 提交；`.gitignore` 已忽略 runtime 本机数据，但仍需检查 `git status`。

### 14.3 代码回退

出现以下任一情况应停止上线：路径越界校验失败、源文件被修改、原有 CLI 测试失败、manifest 丢失有效曲目、下游同 ID 重复、SSE 被中断。

回退步骤：

1. 停止 Monitor 服务，避免后台继续写盘。
2. 使用阶段 0 的快照恢复 `runtime/jianying_music_library.local.jsonl` 和 `resource/bgms/bgm_info.json`。
3. 对被替换的 mp3，从 `replaced_audio/` 恢复原文件。
4. 对本次新增 mp3 不执行自动批量删除；先依据作业结果和 SHA-256 清单确认是否由本次产生，再由操作员决定是否清理。
5. 回退代码到实施前 commit，检查 `git status --short`。
6. 重启 Monitor，执行既有 CLI、曲库加载器和目录轮换测试。

### 14.4 数据回退与代码回退必须分开

`resource/` 与 `runtime/jianying_music_library.local.jsonl` 不进入 Git，Git reset/revert 不能恢复这些本机数据。必须使用阶段 0 的文件快照恢复数据；不能把“代码回退成功”表述为“曲库数据也已回退”。

---

## 15. 待确认项与实施门禁

以下事项当前不能从远端仓库充分确认：

| 编号 | 待确认内容 | 确认方法 | 未确认时默认处理 |
|---|---|---|---|
| Q-01 | 原排查记录 `resource/bgms/剪映背景音乐收割未识别问题排查记录.md` 的实际内容和 §3/§4/§6/§8 原始证据 | 在实施机本地读取该文件；核对原始截图/日志 | 只采用本方案可从代码验证的内容；原文现场结论标“待复测” |
| Q-02 | 草稿根目录当前实际层级是否始终为一级目录 | 在实施机只读枚举目录；抽样确认 `draft_content.json` | v1 只扫描根目录和一级子目录；更深层不递归 |
| Q-03 | 剪映 `materials.audios[].path` 是否可能是相对路径，及其实际相对基准 | 检查至少 3 份真实 `draft_content.json` 的 path 样本 | 相对路径按 `JY_USER_DATA_DIR` 解析，必须通过 `Cache/music` 包含校验，否则拒绝 |
| Q-04 | `music_id` 的完整字符集与最大长度 | 汇总真实素材样本，不只使用文档中的 19 位数字样本 | 使用保守字符集白名单，未匹配项跳过并报告；不自动转义后继续写盘 |
| Q-05 | 打开剪映时是否稳定造成 `PermissionError` | Windows 实机对同一草稿执行未打开/已打开对照测试 | 错误文案使用“文件读取被拒绝（可能被占用或权限不足）”，不直接断言必为剪映占用 |
| Q-06 | 原文中的本机数量是否仍成立 | 实施机重新扫描索引、manifest 和音频目录 | 全部以新实测值为准，不沿用 4/2/12/21/47.2 MB |
| Q-07 | 本机现有同 ID 多命名文件数量 | 对 `resource/bgms/*.mp3` 按 ID 前缀分组 | 先只报告，不自动清理；归档操作由本次受控任务执行 |
| Q-08 | 实际 Monitor 是否以单 worker 启动 | 核对 `start_production.ps1` 和运行进程命令行 | 不能确认单 worker 时，先阻止开放按钮，或先实现共享 job 状态 |

### 15.1 实施门禁

满足以下条件后才可进入 UI 开发：

- [ ] P0 路径安全策略和单测已经完成。
- [ ] 音频原子导出、SHA-256 幂等和 `project_audio_path` 回退已完成。
- [ ] 曲名变化不会在下游生成重复候选。
- [ ] CLI 兼容测试通过。
- [ ] 本机快照和原始排查记录状态已确认。

满足以下条件后才可开放按钮给日常使用：

- [ ] API 的 CSRF、单飞、异常 DTO 和恢复机制通过测试。
- [ ] 前端 Node 测试和浏览器实机验收通过。
- [ ] SSE 共存、刷新恢复、服务重启和多标签页场景通过。
- [ ] 源草稿与剪映缓存 SHA-256 前后完全一致。
- [ ] 下游曲库加载与目录轮换没有重复候选。

---

## 16. 最终执行顺序

按以下顺序执行，不建议跳过阶段或先做前端后补安全：

1. **基线复核与备份**：确认最新 commit、现场路径、目录层级和曲库快照；读取原排查记录或标记缺失。
2. **共享核心与路径安全**：实现草稿扫描、素材校验、路径包含检查、ID 白名单、索引合并和结构化 issue。
3. **原子导出与回退**：实现 SHA-256 幂等、临时文件发布、project_audio_path 兜底和旧文件归档。
4. **CLI 兼容改造**：让两个脚本只保留参数/输出/退出码包装，先跑完原有 CLI 测试。
5. **下游去重**：修改目录轮换，确保同一 music_id 只有一个规范候选。
6. **Web 作业服务**：实现单飞、线程、job 快照、状态映射、跨进程写入锁。
7. **Console API**：实现 POST/GET/status/latest 和安全 DTO；完成 API 测试。
8. **前端纯逻辑**：实现 `bgm_harvest.mjs` 并跑 Node 测试。
9. **Monitor UI 接线**：在当前顶栏结构中加按钮，在左栏追加 panel，完成轮询和恢复；不修改 SSE。
10. **全量回归**：运行 Python、Node、静态检查和 git diff 检查。
11. **Windows 实机验收**：验证真实权限拒绝、缓存清理、同大小异内容、曲名变更、重复点击、多标签页、刷新恢复、SSE 共存。
12. **记录实施结果**：更新实际 commit、测试结果、实测草稿/曲库统计、SHA-256 校验和遗留待确认项；只有实测通过后才能将状态改为“已完成”。

---

## 17. 当前审查结论

截至审查基线 `8fff72aba62d7cefe44c0a43bf416edccc8ce09a`：

- 原方案的需求拆分、接口方向、共享核心方向、UI 布局方向和主要测试清单可以保留。
- BGM 收割按钮、状态面板、API、作业服务和共享核心尚未在仓库代码中实现。
- 当前备份脚本的音频复制并非原子写；路径安全、哈希幂等、旧路径回退和同 ID 下游去重尚未达到本方案要求。
- 原方案本机实测基线和被引用的 `resource/bgms` 排查记录无法从当前远端仓库复核，实施前必须在实际运行机器重新确认。
- **建议结论：按本重构方案实施；P0 路径边界与 P1 文件发布/回退/去重问题完成前，不开放 Monitor 的 BGM 收割按钮。**
