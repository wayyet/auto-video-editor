# 第18期 pyJianYingDraft 资源下载与本地归档能力：复核报告与修复执行方案

> **文档类型**：源码复核、架构边界澄清与修复执行计划  
> **编写日期**：2026-12-23  
> **原始核查文档**：[第18期_pyJianYingDraft剪映资源下载与本地归档能力核查_20261223.md](https://github.com/wayyet/auto-video-editor/blob/main/docs/第18期开发/第18期_pyJianYingDraft剪映资源下载与本地归档能力核查_20261223.md)  
> **源码基线**：`wayyet/auto-video-editor`，`main`，HEAD `cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7`  
> **上游 SDK 基线**：`GuanYixuan/pyJianYingDraft`，`main`，HEAD `1e228479dda361e312e85f6037002346cf6dca9a`，版本 `0.3.1`  
> **核查方式**：GitHub 当前源码、目录树、配置、调用链、项目测试用例和已有证据文档静态交叉核验。未在本轮执行下载、未运行剪映客户端、未在本机运行测试。  
> **执行边界**：本文件是修复设计与执行计划，不代表代码已修改或测试已通过。本轮不向 GitHub 写入任何内容。

---

## 0. 执行结论

### 0.1 核心结论

**`pyJianYingDraft` 本身不负责从剪映云端下载资源，也不负责把剪映客户端缓存归档到项目目录。**它主要提供资源静态元数据、草稿数据结构和 JSON 序列化/导出能力。上游 README 明确说明：剪映客户端打开草稿时会尝试下载未缓存的动画、特效、转场等资源，但可能超时；未缓存字体也可能需要再次打开草稿。这里的下载行为属于剪映客户端，不属于 SDK 的 Python 下载实现。

项目当前已经具有三类不同的资源处理能力，不能把它们合并描述成“自动下载并归档”：

| 能力层 | 当前实现 | 当前边界 |
|---|---|---|
| 剪映客户端资源下载 | 剪映 GUI 打开草稿、选择/预览资源时由客户端尝试下载 | 项目没有证据表明已实现通用的剪映云端资源下载 API 或自动下载器；实际触发方式仍需按客户端版本实测 |
| 剪映缓存 → 项目归档 | `flower`、`animation` 两类可从剪映已有缓存复制到项目 `resource/` | 缓存缺失会跳过；归档器不负责触发客户端下载 |
| 已归档资源 → 工作流可用性探测 | `jy_common/resource_cache.py` 先检查项目归档根，再回退剪映缓存根，并校验 manifest | “工作流能找到归档副本”不等于“剪映客户端缓存目录已经存在”，两个使用场景必须区分 |
| BGM 缓存 → 项目保存 | 从剪映草稿引用的 `Cache/music` 提取曲目，再导出到 `resource/bgms/` | 依赖剪映客户端已经产生本地音乐缓存；不是云端下载器 |
| 字体资源证据 | `jianying_sdk/font_cache.py` 校验人工采样 manifest 和文件 SHA-256 | 当前查到的是客户端缓存证据守卫，不是 `resource/fonts/` 下载/归档实现 |

### 0.2 本次复核确认的高优先级问题

1. **字体归档能力描述不准确**：原文将 `resource/fonts/`、`font_info.json` 描述为项目已支持的剪映字体缓存归档；当前仓库可确认的是 `assets/fonts/` 项目渲染字体目录，以及独立的 `JIANYING_FONT_CACHE_ROOT` / `JIANYING_FONT_CACHE_MANIFEST` 客户端证据校验。没有找到把剪映字体缓存复制到 `resource/fonts/` 的实现。应更正为“人工采样 + manifest 校验；项目归档待设计/待确认”。
2. **花字缓存解析与草稿 path 构造存在路径语义不一致**：花字可用性判断允许从项目归档根 `resource/artistEffect/...` 读取；但 `text_effect_adapter.resolve_flower_metadata()` 构造草稿 `path` 时，仍使用 `JIANYING_ARTIST_EFFECT_CACHE_ROOT/...`。若原剪映缓存已不存在、只有项目归档副本，选取门禁可能判定资源 ready，而写进草稿的 path 仍指向原缓存根。是否会被剪映客户端自动纠正，需要实机确认；代码路径不一致本身已确认。
3. **vendor 来源台账过期**：`PROVENANCE.md` 的补丁台账仍标记“无修改”，但当前 vendor 下至少三个文件与锁定的上游 commit 内容不同，且包含第17期项目补丁。需要补登记、差异说明和测试映射。
4. **归档候选发现和归档复制使用的缓存根口径不一致**：可选动画候选收集器使用双根 resolver，项目归档根可令候选判为 ready；后续 `archive_resources()` 却只把原剪映缓存根当源目录，不从项目归档根取源。仅有项目归档副本时，仍可能得到 `source_missing`。现有测试也确认删除原缓存后再次归档会返回 partial，而不是直接按现有归档副本判 unchanged。
5. **资源种类覆盖范围远小于原文列举的 SDK 类型**：实际归档候选解析器只扫描文本轨道引用的 `text_effect` 花字素材和 `material_animations` 动画素材；不处理文字气泡、贴纸、转场、视频特效、滤镜、音频场景音等。原文的资源类型盘点是 SDK/草稿结构层能力，不应被理解为归档服务已支持。

### 0.3 当前版本事实

- 当前 `main` HEAD 为 `cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7`。提交内容新增 `web/static/jianying_resource_update.html` 独立资源更新页面，并将入口放入 `web/monitor.html`。
- 当前页面可触发内容计算、草稿资源归档和 BGM 收割等既有作业；**页面独立化并不等于新增了剪映云资源下载能力**。
- HEAD 提交说明写明“跳过测试（按用户同步约定）”。因此本次不能声称该提交测试通过。本轮也仅做了静态核对，必须在实施阶段执行测试和剪映 GUI 验收。

---

## 1. 原核查文档目标、执行流程与已有修复内容梳理

### 1.1 原文档目标

原文档要回答的是：在第18期“更新文字/花字/动画后，将资源包保存至项目本地 `resource/`”需求下，`pyJianYingDraft` 上游、项目 vendor 补丁和项目周边代码，分别具有什么能力；哪些资源可以被 SDK 引用；哪些资源已有本地缓存归档能力；哪些还缺少下载、缓存识别和归档实现。

该目标方向正确。关键在于拆分以下四个不能互相替代的概念：

1. **资源元数据存在**：SDK 或模板库知道 `effect_id`、`resource_id`、`md5`、资源名称等字段。
2. **剪映客户端缓存存在**：剪映的本地缓存目录里有真实资源文件。
3. **GUI 实证可用**：在指定剪映版本中能够显示、预览、保存并重新打开，不出现丢失或替代效果。
4. **项目归档存在**：资源文件已经复制到项目 `resource/`，并有 manifest/注册表记录。

四个状态不能简化为一个 `verified` 或 `ready`。元数据存在不代表资源已下载；文件存在不代表可以渲染；项目归档存在也不代表剪映客户端缓存位置存在。

### 1.2 原文档的核查流程

原文档采用以下主流程，整体应保留：

1. **核查上游仓库**：确认 `GuanYixuan/pyJianYingDraft` 的分支、版本和 commit；检查依赖、全部 Python 源码中的 import、下载关键词、缓存路径、解压和落盘逻辑。
2. **核查本地 vendor**：与上游锁定 commit 对照，列出项目补丁及其功能，确认补丁是否引入下载或归档能力。
3. **核查 SDK 资源接口**：梳理花字、文字动画、气泡、转场、视频特效、滤镜、贴纸、字体、音频资源等元数据和草稿 JSON 写入接口。
4. **核查 SDK 的文件写入边界**：区分草稿 JSON 保存、导出视频与资源包文件落盘。
5. **核查项目周边实现**：检查资源库构建、GUI 实证收割、缓存 manifest、资源归档、注册表、BGM 备份、字体证据守卫及 API/前端入口。
6. **形成能力矩阵**：逐种资源区分 SDK 元数据支持、草稿引用支持、客户端缓存现状、项目归档现状和待扩展内容。
7. **给出结论**：若要真正做到“自动下载缺失资源并归档”，必须补上客户端下载触发/执行、缓存发现和 manifest 识别、项目归档/注册表三部分，而不是仅修改 SDK JSON 字段。

### 1.3 原文档列出的项目侧已有修复/能力

| 模块 | 原文档列出的实现 | 当前复核结论 |
|---|---|---|
| vendor SDK 第17期补丁 | `animation.py`、`text_segment.py`、`_script_file_segments.py` 三个文件 | 已确认三文件与上游不同；补丁是草稿字段和引用登记，不是下载器 |
| 资源库构建 | `scripts/build_resource_library.py` | 负责从 SDK 元数据构建 JSON 资源库/兼容数据，不等于下载资源包 |
| 动画 GUI 实证收割 | `scripts/harvest_text_fx.py` | 支持小批次草稿生成、manifest 查看和受控回填 `verified`；核心实证动作仍依赖人工操作剪映 GUI |
| 花字/动画归档 | `jy_common/jianying_resource_archive.py` | 已实现缓存复制、manifest 校验、注册表和事务恢复；仅 `flower`、`animation` 两类 |
| 资源缓存解析 | `jy_common/resource_cache.py` | 支持项目归档根优先、剪映缓存根回退的双根查找 |
| 缓存 manifest | `jy_common/cache_manifest.py` | 支持目录安全检查、身份校验、文件清单与哈希验证 |
| 归档 API/作业 | `web/jianying_resource_archive_service.py`、`web/jianying_resource_archive_jobs.py`、`web/api_console.py` | 支持任务级草稿扫描、异步归档作业和轮询；不调用剪映客户端 |
| BGM 收割/备份 | `jy_common/jianying_bgm_harvest.py`、`scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py` | 已实现剪映本机音乐缓存解析、复制到项目 `resource/bgms/`、清单/索引更新；不负责下载 |
| 字体证据守卫 | `jianying_sdk/font_cache.py`、`assets/fonts/README.md` | 支持人工采样 manifest 的 SHA-256 校验；未确认存在剪映字体缓存向 `resource/fonts/` 的归档器 |
| 资源更新独立页面 | `web/static/jianying_resource_update.html`、`web/monitor.html` | 当前 `main` 已有独立页面和入口；调用现有计算、归档、BGM API，不代表自动下载能力已实现 |

---

## 2. 源码交叉核验结果

### 2.1 上游 `pyJianYingDraft`：原文档的核心判断成立

**已核实**：原文档锁定的上游 commit `1e228479dda361e312e85f6037002346cf6dca9a` 与当前上游 `main` HEAD 一致；版本为 `0.3.1`。上游 README 的功能边界说明与原文档的结论一致：打开草稿时，剪映客户端会尝试下载未缓存的动画、特效、转场等；该过程可能超时，字体也可能需要再次打开草稿。

从模块职责看：

- `pyJianYingDraft/metadata/`：提供资源枚举和静态元数据，如 `AnimationMeta`、`EffectMeta`、`TransitionType`、`FontType` 等。
- `pyJianYingDraft/animation.py`：将动画资源身份写入草稿素材结构。
- `pyJianYingDraft/text_segment.py`：构建文字、花字、气泡和文字动画相关草稿数据。
- `pyJianYingDraft/script_file.py`：`dump()` / `save()` 保存草稿 JSON。
- `pyJianYingDraft/draft_folder.py`：创建、复制和管理剪映草稿目录。
- `pyJianYingDraft/jianying_controller.py`：通过 UI Automation 与剪映交互导出视频；不能据此推导它具有云资源包下载能力。

原文档列出的依赖 `pymediainfo`、`imageio`、`uiautomation>=2` 及无通用 HTTP 下载客户端的判断，与该 SDK 的职责和源码边界相符。需要注意：这是“当前上游源码没有资源下载实现”的静态结论，不等于证明剪映客户端不会在打开草稿时自行下载。

**修复依据**：上游 README 的下载说明、`animation.py` / `text_segment.py` 的草稿序列化职责，以及 `script_file.py` 的 JSON 保存行为。不要把 SDK 元数据枚举数量或 JSON 中的 `path` 字段当作下载能力。

### 2.2 vendor 第17期补丁：功能描述基本准确，来源台账不完整

本次逐文件比较确认以下三份本地文件与上游 `1e22847` 对应文件内容不同：

| 本地文件 | 已确认的项目扩展 | 是否新增资源下载 |
|---|---|---|
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/animation.py` | `Animation` 增加 `metadata`；导出 `effect_id`、`md5`、分类字段、`path`、`trailable`、`visible`、`has_virtual`、`matting_backwards` 等字段；动画 ID 按组 ID 与动画类型组合 | 否 |
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/text_segment.py` | `TextEffect` 增加 `effect_id` / `resource_id` 双 ID 与 `metadata`；按真实 GUI 样本导出原生花字字段；`add_effect()` / `add_animation()` 可接收 metadata；不伪造客户端 `request_id` | 否 |
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/_script_file_segments.py` | 对贴纸段、文本段引用的 `speed.global_id` 补登记 `materials.speeds`，避免引用校验误报悬空 | 否 |

关键边界：

- 动画适配器 `jianying_sdk/text_animation_adapter.py` 将动画 `path` 固定为空串；依据项目留存的真实草稿样本，剪映客户端打开草稿后按需下载并回填路径。
- 花字适配器 `jianying_sdk/text_effect_adapter.py` 需要构造花字 `path`，并使用 `JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>`；该模块不下载、不复制，也不检查路径上的文件是否存在。
- `_script_file_segments.py` 的 speed 引用登记属于草稿结构完整性修复，不涉及资源文件。

**必须修复的文档台账问题**：`vendor/pyJianYingDraft/sdk/PROVENANCE.md` 的“本地补丁台账”目前只有“2026-11-21（无）原样引入，零修改”，与当前三个文件的差异不一致。建议保留“初次引入时原样复制”的历史记录，再追加第17期补丁记录，不要覆盖历史来源信息。

> 本次确认了原文档列出的三个差异文件；未将“vendor 目录所有文件均已逐个 diff”作为已完成结论。后续升级 SDK 时仍应运行全目录差异检查。

### 2.3 花字/动画归档核心：已有真实复制能力，但只处理两类

文件：`jy_common/jianying_resource_archive.py`

当前代码关键定义：

```python
KIND_SUBDIRS = {
    "flower": "artistEffect",
    "animation": "effect",
}
```

当前资源注册表 key 也限定为 `flower` / `animation` 两类；registry validator 要求 `kind` 属于 `KIND_SUBDIRS`，并校验项目相对路径形状：

```text
resource/artistEffect/<effect_id>/<md5>
resource/effect/<effect_id>/<md5>
```

`archive_resources()` 当前流程：

1. 创建项目资源根目录，获取 OS 级跨进程锁。
2. 在锁内恢复未完成事务，读取并校验注册表。
3. 对候选按 key 去重，发现 `resource_id` 冲突时拒绝该候选。
4. 校验 `effect_id`、`md5`、`resource_id` 和 association 状态。
5. 根据 `kind` 选择原剪映缓存根：花字读取 `JIANYING_ARTIST_EFFECT_CACHE_ROOT`，动画读取 `JIANYING_CACHE_ROOT`。
6. 读取 `<cache_root>/<effect_id>/<md5>`，生成安全 manifest；缓存不存在或为空时跳过/失败。
7. 将文件复制到 `.staging`，对暂存副本重新计算 manifest，并再次检查源目录未变化。
8. 将旧目录备份到事务目录，安装暂存目录，更新 transaction journal。
9. 原子更新 `resource_registry.json`，再生成派生的 `resource_registry.md`。
10. 清理暂存目录并返回 added / updated / unchanged / skipped / failed 等结构化计数。

已存在的安全保护包括：

- `.sync.lock` OS 级互斥；
- `.staging/` 与 `.transactions/`；
- journal、崩溃恢复、更新前备份和回滚；
- 源路径 containment 检查，拒绝符号链接、重解析点和特殊文件；
- 源/目标 manifest 一致性和 SHA-256 校验；
- 注册表禁止本机绝对路径、字幕原文和敏感路径字段；
- `gui_verified` 初始为 `unknown`，归档动作不擅自授予 GUI 验证状态。

**结论**：这是一个“剪映本机缓存 → 项目长期资源目录”的归档器，不是“剪映云端 → 本机缓存”的下载器。

### 2.4 候选扫描：当前只识别花字与文字动画的文本轨引用

文件：`jy_common/jianying_resource_candidates.py`

`parse_draft_resource_candidates()` 当前扫描范围：

- `materials.effects[]` 中 `type == "text_effect"` 的花字素材；
- `materials.material_animations[]` 中的动画素材；
- `materials.texts[]` 中的文字样式；
- `tracks[]` 中 `type == "text"` 的轨道，以及其 segment 的 `extra_material_refs`。

它会区分以下证据，而不是用一个 bool 直接判定：

- 材料是否存在；
- 文本段是否引用该材料；
- 引用是否唯一；
- `effect_id`、`resource_id`、`md5` 是否一致；
- 花字 `effectStyle` 与材料身份是否匹配；
- 是否存在悬空引用、重复材料 ID、重复 ref、歧义引用、身份冲突或草稿扫描期间变更。

孤立素材会放入 `orphans`，默认不归档。重复 ref 或同身份重复材料可附带非阻断提示；身份冲突、样式不一致和不明确引用会被阻断。

**当前不扫描/不归档**：`text_shape` 气泡、贴纸、转场、视频画面/人物特效、滤镜、音频场景音/音色/声音成曲等。不能因 SDK 存在这些枚举或 API，就认为候选扫描和归档模块已支持它们。

### 2.5 归档服务：草稿分支与资源池候选是两条不同路径

文件：`web/jianying_resource_archive_service.py`

`run_archive()` 当前先从任务上下文取得中英文草稿目录，只读取 `draft_content.json`，再调用候选解析器并合并候选。若草稿读取失败或扫描期间发生变化，记入 `draft_branch_incomplete`，使最终完成度变为 partial。

可选的资源池路径 `_collect_pool_ready_animation_candidates()` 有明确限制：

- 配置 `AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS`（环境变量 `ARCHIVE_POOL_READY_ANIMATIONS`）默认关闭；
- 只读 `templates/text_resource_library.json` 的 `intro` 段；
- 只取 `verified == true` 且未禁用的条目；
- 要求 `effect_id`、`md5`、`resource_id` 有效；
- 使用 `resolve_effect_cache_dir("animation", ...)`，即先查项目归档根，再回退剪映缓存根；
- 不包括 `outro`、`loop`，也不是全部动画资源池。

原文档没有把“可选、默认关闭、仅 intro”这组边界作为能力矩阵中的单独限制突出，修复方案必须补上。

### 2.6 双根缓存解析：工作流可读取归档副本，但不能等同于客户端缓存

文件：`jy_common/resource_cache.py`

当前映射：

```python
ARCHIVE_SUBDIRS = {
    "flower": "artistEffect",
    "animation": "effect",
}
```

`candidate_cache_roots()` 的优先顺序是：

1. 项目归档根：`AUTO_VIDEO_RESOURCE_ROOT/artistEffect` 或 `AUTO_VIDEO_RESOURCE_ROOT/effect`；
2. 原剪映缓存根：`JIANYING_ARTIST_EFFECT_CACHE_ROOT` 或 `JIANYING_CACHE_ROOT`。

`resolve_effect_cache_dir()` 会校验目录安全性和可选 manifest 摘要；`inspect_effect_cache()` 会以不含绝对路径的结构记录 archive/cache 两个根的状态。

这套双根机制用于工作流检查“可读取的资源包是否存在”，但并未将归档副本安装/复制回剪映的客户端缓存目录。

### 2.7 已确认的缓存路径语义冲突：需要单独修复/验证

调用链：

1. `nodes/_text_flower.py::flower_entry_inspection()` 调用 `inspect_effect_cache("flower", ...)`。因此只有项目归档根存在且 manifest 匹配时，花字状态也可能被判为 `ready`。
2. `nodes/_text_flower.py::select_text_flower()` 在状态 ready 后发出 `ResourceRef`，其 `verification` 被规范化为 `cache_verified`。
3. `jianying_sdk/compiler.py` 编译花字时调用 `text_effect_adapter.resolve_flower_metadata()`。
4. `jianying_sdk/text_effect_adapter.py` 通过 `JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>` 构造 `path`，而不是沿用 `inspect_effect_cache()` 返回的真实命中路径。

所以，若项目资源归档副本存在、原剪映缓存路径不存在，前置状态检查和草稿 `path` 的来源可能不一致。

**已确认的是代码口径不一致；尚未确认的是剪映客户端最终是否会根据 `effect_id` 自动修复这个 path 并成功加载。** 该结果必须通过剪映 GUI 实验确定，不能仅凭 Python 单测断言渲染必然失败或成功。

推荐修复原则：把 `archive_ready` 与 `client_cache_ready` 分开。若草稿字段必须指向剪映客户端缓存路径，则只有客户端缓存文件真实存在时才允许直接发射该 path；若希望“仅有项目归档副本也可使用”，应设计单独的受控恢复/安装流程，将归档副本安全恢复到客户端缓存位置，并重新生成/验证 manifest。不要未经 GUI 验证就把项目 `resource/` 路径直接写进剪映草稿。

### 2.8 归档输入源与双根解析器口径不一致

`_collect_pool_ready_animation_candidates()` 使用双根 `resolve_effect_cache_dir()`，项目归档根存在时也可认定候选 ready；但 `archive_resources()` 随后只从原剪映缓存根构造 `source_leaf`。因此可能出现：

- 资源池候选发现阶段：`ready`；
- 归档复制阶段：原剪映缓存目录不存在，得到 `source_missing`；
- 项目归档根中实际已经存在资源包，却没有作为归档阶段的“已归档”来源处理。

项目测试 `test_run_archive_source_missing_skips_and_keeps_registry` 明确验证：先成功归档，再删除原剪映缓存目录，再次归档会出现 `skipped=1`、`completion=partial`，已有 registry 条目保留。这个测试说明当前行为是“源缓存缺失则跳过”，而不是“发现归档副本后认定 unchanged”。

这不一定是实现错误——归档动作可被定义为只从客户端缓存导入。但它与双根 resolver 的“archive 优先”语义容易让调用方误解，必须在 API/状态/UI 中明确区分：本次新增归档、已有归档不变、客户端源缓存缺失、仅归档副本存在。

### 2.9 API 与作业：已提供异步归档入口，但 job 状态是进程内状态

文件：`web/api_console.py`、`web/jianying_resource_archive_jobs.py`

归档接口：

- `POST /api/console/jianying-content/archive`：请求体只允许 `thread_id`，执行同源校验和 CSRF 校验；任务不存在返回 404，冲突/忙碌返回 409，启动后返回 202。
- `GET /api/console/jianying-content/archive/latest`：读取最近一次作业。
- `GET /api/console/jianying-content/archive/{job_id}`：查询任务状态。

服务注释明确：不修改草稿、不自动授予 `verified`、不调用剪映客户端；归档作业与只读计算作业使用独立作业表。

`web/jianying_resource_archive_jobs.py` 中的 `_JOBS`、`_JOB_ORDER` 和 `_ACTIVE_JOB_ID` 是进程内内存对象，最多保留 20 个 job 记录，且同一时间只允许一个活动归档任务。相同 `thread_id` 可 attach 当前活动任务，不同任务并发会返回 busy/409。**服务进程重启后，job 查询快照不会持久保留**；归档事务 journal 的恢复能力与 job 记录持久性是两件事。

### 2.10 BGM：已有缓存收割与项目备份，不是下载器

文件：`jy_common/jianying_bgm_harvest.py`

- `extract_music_candidates()` 读取草稿 `materials.audios` 中 `type == "music"` 的条目。
- `resolve_cache_source()` 要求音频文件真实位于剪映用户目录下的 `Cache/music` 允许范围，并拒绝符号链接、路径越界、非普通文件和空文件。
- `backup_music_to_project()` 根据已生成的索引，把音频原子复制到项目 `resource/bgms/`，生成 manifest/索引并创建回滚快照。
- `scripts/harvest_jianying_music.py` 负责收割；`scripts/backup_bgm_audio.py` 负责备份。

因此，BGM 能力属于“读取剪映草稿引用 + 备份已存在的本机音乐缓存”，并未证明项目能主动从剪映云端下载 BGM。

### 2.11 字体：原文档需要更正

当前仓库存在两套不同含义的目录/配置：

1. `assets/fonts/`：项目自带字体目录，供项目节点进行字幕/视频渲染；`assets/fonts/README.md` 明确说明，文件由运维提供。它不是剪映客户端字体缓存目录。
2. `JIANYING_FONT_CACHE_ROOT` + `JIANYING_FONT_CACHE_MANIFEST`：操作员在剪映 GUI 手动下载字体后，定位真实缓存文件并生成 manifest；`jianying_sdk/font_cache.py` 按 resource ID、相对路径与 SHA-256 校验。通过 `font_resource_status()` 返回 `verified`，才允许消费层挂载。

本次没有在当前 `main` 找到以下实现：

- 剪映字体缓存向 `resource/fonts/<name>/` 的复制器；
- `font_info.json` 的生成或同步服务；
- 与花字/动画归档相同的字体注册表 kind 和归档事务；
- 自动触发剪映下载字体的接口。

因此，原文档“项目已支持字体本地保存与证据守卫”应更正为：**项目已支持字体客户端缓存证据守卫；独立的项目长期归档能力尚未确认/未实现。**

### 2.12 `scripts/download_resources.ps1`：确实有下载脚本，但用途不同

当前仓库存在 `scripts/download_resources.ps1`，它下载 OpenStoryline 的 `models.zip` 和 `resource.zip`，将模型解压到 `.storyline/models/`，将资源解压到仓库 `resource/`，并下载若干 Web UI 图标。

它不是剪映客户端资源下载脚本，不处理 `artistEffect` 或 `Cache/effect` 的资源身份、manifest 和 GUI 验证。原文档没有指出这一同名“下载脚本”容易造成的歧义，应补充说明。

**待确认风险**：该脚本会把 `resource.zip` 解压到仓库根 `resource/`，而剪映归档也使用该根目录。必须先检查该 zip 实际目录清单和部署顺序，确认不会覆盖 `artistEffect/`、`effect/`、`resource_registry.json`、`.staging/` 或 `.transactions/`；本次没有取得 zip 文件内容，不能断言一定冲突。

### 2.13 当前前端入口

当前 `main` 已新增：

- `web/static/jianying_resource_update.html`：独立的“剪映资源更新”页面；
- `web/monitor.html` 顶栏的 `#btnJianyingResourceUpdate`：在新标签打开独立页，并携带 `thread_id`；
- 页面使用 CSRF token、任务上下文和既有 API；计算结果还可通过 `BroadcastChannel` 通知监控页更新快照。

当前页面属于操作入口与任务状态展示，不应在 UI 标签、帮助文本或测试命名中误写成“剪映资源自动下载”。

---

## 3. 原文档完整性、一致性和正确性审查

### 3.1 问题优先级定义

- **P1（高）**：会造成核心功能判断错误、资源误用、错误的修复方向或运行时功能风险，需要优先处理。
- **P2（中）**：影响能力边界、资源扩展、任务恢复、运维安全或测试覆盖，需要在本期方案落地前处理。
- **P3（低）**：证据表述、统计口径、维护流程或文档可追溯性问题，不直接阻断现有花字/动画归档。

### 3.2 问题清单

| 优先级 | 原文档问题/缺口 | 当前代码依据 | 影响范围 | 建议修复 |
|---|---|---|---|---|
| P1 | 将字体 `resource/fonts/` 与 `font_info.json` 描述为项目已落地归档能力 | 当前可确认的是 `assets/fonts/` 和 `font_cache.py` 的人工 manifest 校验，没有字体 archive service | 资源规划、能力验收、后续自动下载设计 | 更正文档能力矩阵；先定义字体源缓存、文件格式、resource ID、安装路径和归档 schema，再单独实现；未实现前标记“证据守卫已支持、项目归档待实现” |
| P1 | 花字 ready 门禁与最终草稿 path 来源不一致 | `_text_flower.py` 双根检查 archive/cache；`text_effect_adapter.py` 只按 `JIANYING_ARTIST_EFFECT_CACHE_ROOT` 构造 path | 只有项目归档副本、原客户端缓存缺失时，花字可能写入指向不存在路径的草稿字段 | 把 `archive_ready` 与 `client_cache_ready` 分开；明确是否需要恢复到客户端缓存；为 path 构造补实际存在性/来源约束，并做 GUI 实测 |
| P1 | vendor 补丁已改，但 `PROVENANCE.md` 仍记为零补丁 | 三个 vendor 文件和上游同 SHA 版本内容不同 | SDK 升级审计、回归测试、故障定位 | 追加第17期补丁记录，列出字段级 diff、原因、关联样本和回归测试；升级时禁止覆盖本地补丁 |
| P2 | 双根候选发现与归档复制使用不同源根 | pool collector 用 `resolve_effect_cache_dir()`；archive core 只从 legacy cache root 取源；已有 source-missing 测试覆盖 | 只有归档副本存在时的二次归档/资源池归档结果不直观 | 明确归档操作的源定义；对归档目标已存在且 manifest 匹配的情况返回 `unchanged` 或明确“客户端源缺失但归档完整”，不要把两个语义混成 `source_missing` |
| P2 | 资源类型清单与当前 archiver 覆盖范围没有充分分栏 | candidate parser 仅识别 `text_effect`、`material_animations` 与 text track refs；`KIND_SUBDIRS` 仅两项 | 容易误以为气泡、贴纸、转场、特效等已经可归档 | 在表中分别标注 SDK 支持、草稿解析、缓存根、归档、GUI 验证；每新增 kind 都要经过证据和测试，不可只增加 enum |
| P2 | 未突出 pool-ready 动画归档的开关及范围 | `AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS` 默认 false；collector 仅 `intro` | 用户可能预期一次归档会收集 intro/outro/loop 全部动画 | 明确默认关闭；`intro` only；扩展 outro/loop 前补充数据模型和测试 |
| P2 | 没有把 job 内存状态易失性写进运维边界 | `_JOBS`、`_JOB_ORDER` 是模块全局内存对象 | 服务重启后前端无法继续查询旧 job id；可能被误解为历史任务持久化 | 文档标明进程重启后 job 快照丢失；需要跨重启追踪时，另行将 job 状态持久化到数据库/文件，不要把归档 journal 当成 job history |
| P2 | 未说明 `scripts/download_resources.ps1` 与剪映下载无关 | 脚本下载 OpenStoryline 模型包/资源包，并解压到仓库 `resource/` | 容易误用脚本；可能与剪映项目资源根产生文件覆盖风险 | 说明用途；检查 zip 清单并定义部署顺序/冲突保护；不得将其作为剪映资源下载方案 |
| P2 | 没有突出下载触发仍依赖 GUI 实验，且未证明一种通用触发操作 | `harvest_text_fx.py` 明确要求小批次试验，不能假设一次打开大量资源就全部下载 | 批量下载/归档自动化需求可能无法按想象运行 | 保留小批次人工规程；先逐个确定打开、滚动、选中、预览、保存等操作对缓存生成的影响，再决定能否自动化 |
| P2 | “归档完成”状态的判断可能掩盖部分跳过 | archive result 区分 `completion`、`has_warnings`、`blocking_issue_count`、`skipped`、`failed` | UI 若只展示 `status=completed_with_warnings` 或单一成功徽标，用户可能以为所有资源已归档 | 前端显示完整计数和 issue code；将 complete/partial、warnings、skipped 分开展示 |
| P3 | 文档引用大量上游行号，但项目已有本地补丁和当前 `main` 演进 | 上游与本地 vendor 文件行数、内容不同；`main` 已新增资源更新页面 | 后续阅读者容易按旧行号定位错误代码 | 以仓库路径、函数名、commit SHA 为主，行号仅作当前 HEAD 辅助定位；每次重构记录基线 SHA |
| P3 | 资源元数据数量可能被误读为“可下载资源数” | Metadata enum 和 GUI 实证库/缓存 manifest 是不同来源 | 统计和验收口径失真 | 将数量标成 SDK 枚举条数、模板库条数、verified 条数、cache-ready 条数、归档条数，分别统计 |
| P3 | 原文档为静态核查，未执行下载、剪映或测试；最新提交说明亦跳过测试 | 本轮静态核对；最新 commit message 明确跳过测试 | 无法证明真实资源包可加载和 GUI 最终效果 | 新方案增加 Python 单测、API 测试、前端测试和剪映 GUI 验收；测试结果由执行人留档 |

### 3.3 对原文档结论的逐项判定

| 原文档主要结论 | 判定 | 修订说明 |
|---|---|---|
| 上游 `pyJianYingDraft` 不提供剪映资源包下载 | **正确** | 保留；限定为该 Python SDK 不实现下载，剪映客户端打开草稿仍可能自动下载 |
| vendor 第17期三个补丁不包含下载逻辑 | **正确** | 三个补丁均为草稿字段/引用登记；但 `PROVENANCE.md` 台账需要补录 |
| 第18期 `archive_resources` 只是复制已存在剪映缓存 | **正确** | 进一步补充：当前核心归档仅 `flower`、`animation` 两种 kind，源目录是原客户端缓存根 |
| 归档模块“不访问剪映数据库、不调用剪映客户端” | **正确** | 服务模块和 API 注释均有明确约束 |
| BGM 项目支持缓存到 `resource/bgms/` | **正确** | 属于独立的 `Cache/music` 收割/导出流程，不是远端下载 |
| 字体已经支持 `resource/fonts/` 本地归档 | **不准确** | 当前证据仅支持 `JIANYING_FONT_CACHE_ROOT` 的 manifest/SHA 验证；`assets/fonts/` 是项目渲染字体。字体项目归档需要另行实现或补充新证据 |
| 除花字/动画/BGM/字体以外，其他资源均未归档 | **大体正确但表达过宽** | 本报告只确认本次查到的资源归档路径；不能据此证明仓库任何其他功能都不存在资源保存，需按具体资源类型和目录核查 |
| 上游 SDK 只保存草稿 JSON 和导出视频 | **基本正确** | `DraftFolder` 还会创建/复制草稿文件夹；需避免把“草稿目录管理”误写为资源包归档 |
| `scripts/download_resources.ps1` 不属于剪映资源下载 | **原文遗漏** | 当前仓库存在该脚本，但下载的是 OpenStoryline 模型和通用资源 zip |
| resource pool 自动归档覆盖所有动画池 | **不成立** | 当前可选 collector 仅 verified、enabled、cache-ready 的 `intro`，且开关默认关闭 |

---

## 4. 根因分析

### 4.1 资源状态模型被混用

原始设计和部分调用链都使用“缓存可用”描述多种不同状态：

- 项目归档中存在资源包；
- 剪映客户端缓存中存在资源包；
- manifest 与当前内容相符；
- GUI 已验证该资源可预览/渲染。

这些状态之间存在依赖，但不是等价关系。尤其是项目归档路径不一定能被剪映客户端直接读取，不能因为 archive root 有文件就认定 client cache ready。

### 4.2 下载、发现、验证和归档的职责没有形成统一协议

当前代码分别承担：

- SDK：元数据和草稿序列化；
- 剪映客户端：实际下载（当前由 GUI/客户端自行完成）；
- `resource_cache`：发现项目归档或客户端缓存；
- `cache_manifest`：校验文件集合与身份；
- `jianying_resource_candidates`：从草稿引用关系找候选；
- `jianying_resource_archive`：从客户端缓存复制到项目归档；
- `font_cache`：人工证据守卫；
- BGM harvest：另一套专用路径和事务。

这些模块没有共同的资源类型描述协议，也没有统一定义每类资源的 `client_cache_root`、`archive_subdir`、identity、manifest、GUI evidence 和 restore 策略，导致 `KIND_SUBDIRS`、`ARCHIVE_SUBDIRS`、候选解析、资源适配器各自维护部分映射。

### 4.3 工作流资源读取策略与剪映草稿 path 策略分离

工作流 resolver 按项目归档优先解析；部分草稿适配器仍直接拼接剪映缓存根。没有单一的“资源来源解析结果”贯穿选取、编译、归档和验证，所以可能出现“状态 ready，但导出路径未命中实际文件”的情况。

### 4.4 GUI 自动下载触发缺乏经过验证的自动化契约

`harvest_text_fx.py` 明确要求先以小批次实验，观察打开草稿、选择段、打开动画面板、预览、保存、重新打开等步骤中哪些会触发缓存下载。说明当前项目尚未确立“一个 API/一条 GUI 操作即可可靠下载所有资源”的契约。直接编写通用 HTTP 下载器也没有可靠的 URL、签名、版本、许可和服务端协议依据。

### 4.5 vendor 演进没有同步更新来源台账

vendor 文件已修改，但 `PROVENANCE.md` 未同步记录 patch。若后续直接从上游覆盖目录，项目已验证过的草稿字段修复可能丢失，形成重复故障。

---

## 5. 修复目标与明确不做的事情

### 5.1 修复目标

1. 明确区分客户端缓存、项目归档、GUI 实证、元数据可用四种证据。
2. 保证花字/动画编译时使用的资源 path 与实际通过门禁的缓存位置一致。
3. 使归档重复执行的结果可解释：新增、更新、已存在不变、仅有归档副本、客户端源缺失、身份冲突、内容不安全等状态不混淆。
4. 保留当前 `flower` / `animation` 归档的安全事务机制，不以大规模重写破坏已存在数据。
5. 更新 vendor 来源台账，建立 patch 与测试的一一对应关系。
6. 将资源类型清单变成分阶段支持矩阵；任何新资源类型只有在身份、缓存根、manifest、解析器、归档、GUI 证据和回滚均具备时才标记为支持。
7. 补足自动化验证和剪映客户端真实验证；未有证据的资源保持 fail-closed，不伪造 verified。
8. 保留当前独立资源更新页面、API 和现有 BGM/字体处理边界，避免将不同作业合并成一个不透明流程。

### 5.2 本期明确不做

- 不逆向或伪造剪映未公开的云端下载 URL、签名参数或接口。
- 不把 SDK enum 存在直接视为资源可下载或可用。
- 不在没有真实 GUI 证据时批量将模板库条目标记为 `verified`。
- 不把剪映客户端缓存目录、项目 `resource/` 归档目录和 `assets/fonts/` 项目渲染字体目录合并。
- 不删除原剪映缓存；项目归档和 manifest 验证稳定前不清理源目录。
- 不直接扩展 `KIND_SUBDIRS` 到所有 SDK 资源类型；先分类型完成证据和数据模型设计。
- 不把 `scripts/download_resources.ps1` 当作剪映资源下载脚本。

---

## 6. 目标架构与状态契约

### 6.1 资源状态至少拆为五项

| 状态字段 | 定义 | 允许的证据 | 不能代表什么 |
|---|---|---|---|
| `metadata_present` | SDK 或资源库存在资源身份元数据 | SDK enum / 模板库条目 | 不代表客户端下载或可渲染 |
| `client_cache_state` | 剪映用户数据目录中存在可安全读取的缓存包 | 实际目录、manifest、SHA-256 | 不代表项目已归档，也不自动代表 GUI verified |
| `archive_state` | 项目 `resource/` 中有可校验副本 | project archive manifest、registry、文件 hash | 不代表剪映客户端 cache path 已存在 |
| `gui_verified` | 指定剪映版本下完成预览、保存、重开验证 | 截图、剪映版本、资源身份、验证日期、结果记录 | 不代表未来版本永远兼容 |
| `resource_usable` | 当前消费场景是否允许使用 | 对该场景所需状态的组合门禁 | 不应作为无来源说明的全局布尔字段 |

建议消费场景分别定义：

- **写入剪映草稿**：需要 SDK 兼容性 + 有效身份 + 剪映客户端可识别的字段/path 语义；花字还需确认 path 存在与客户端自动补全行为。
- **项目资源备份**：需要可信源目录 + 安全 manifest + 原子复制 + registry。
- **工作流重用归档资源**：需要 archive manifest + 资源身份 + 当前模板/兼容表许可；不得自动授予 GUI verified。
- **客户端重新加载**：需要受控 restore/install 回客户端缓存，或者由客户端自行下载并完成验证；仅有项目归档不够。

### 6.2 路径模型

现有已核实路径：

| kind | 剪映客户端缓存源 | 项目归档目标 | 当前归档支持 |
|---|---|---|---|
| `flower` | `JIANYING_ARTIST_EFFECT_CACHE_ROOT/<effect_id>/<md5>`，默认配置指向用户目录下 `Cache/artistEffect` | `AUTO_VIDEO_RESOURCE_ROOT/artistEffect/<effect_id>/<md5>`，默认仓库 `resource/artistEffect/...` | 已支持 |
| `animation` | `JIANYING_CACHE_ROOT/<effect_id>/<md5>`，默认指向用户目录下 `Cache/effect` | `AUTO_VIDEO_RESOURCE_ROOT/effect/<effect_id>/<md5>`，默认仓库 `resource/effect/...` | 已支持 |
| `bgm` | 剪映用户目录下 `Cache/music` 中的音频文件，草稿 `materials.audios` 提供 path | `resource/bgms/` | 由独立 BGM 模块支持 |
| `font` | 真实位置由操作员从剪映客户端实机采样确定，根目录由 `JIANYING_FONT_CACHE_ROOT` 配置 | **当前未确认** | 仅有证据守卫，不应标为项目归档已支持 |

注意：路径中的 `<effect_id>`、`<md5>` 必须来自资源身份，不得由资源名称拼接或推测。真实剪映缓存目录结构如有版本差异，应按实际客户端版本采样，不得照搬其他 kind 的目录。

### 6.3 建议的职责分层

```text
SDK metadata / templates
          │
          ▼
Resource Identity + Compatibility Gate
          │
          ├──────────────► Draft Candidate Parser
          │                         │
          │                         ▼
          │                 Archive Candidate DTO
          │                         │
          ▼                         ▼
Client Cache Resolver       Project Archive Service
          │                         │
          ▼                         ▼
Client Cache Manifest       Staging + Transaction Journal
          │                         │
          ├──────────────┐          ▼
          │              │    resource_registry.json
          ▼              │          │
GUI Evidence / QA        │          ▼
          │              │    resource_registry.md
          ▼              │
Resource Usability Gate ◄┘
          │
          ▼
Draft Compiler / Restore-to-Client operation
```

建议后续引入统一资源类型定义（名称仅为设计建议，尚未实现）：每个 kind 应声明 `identity_fields`、`client_cache_root` 解析策略、`archive_subdir`、manifest 规范、候选提取器、GUI 证据要求、恢复策略和对应测试。不要只在两个映射字典里增加字符串就宣称类型完成支持。

---

## 7. 设计与执行步骤

> 推荐按阶段实施。每个阶段先完成代码和测试，再进入下一阶段。阶段 1–4 是修复当前 `flower` / `animation` 核心链路；其他资源种类采用后续增量接入。

### 阶段 0：冻结核查基线与证据

**目标**：使每次复核都能对应唯一代码版本，避免把 `main` 最新状态和上游 SDK 状态混为一谈。

执行步骤：

1. 记录仓库 HEAD：`cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7`；实施时如果 `main` 已前进，重新记录新的 SHA 并重新复核相关文件。
2. 记录上游 SDK commit：`1e228479dda361e312e85f6037002346cf6dca9a`。
3. 归档原始核查文档、当前 vendor 三处差异、真实草稿证据目录、相关模板资源库和测试运行日志。
4. 生成 vendor 源码差异清单；不只比较原文档列出的三个文件，后续升级时必须对 `vendor/pyJianYingDraft/sdk/pyJianYingDraft/` 做完整 diff。
5. 更新 `vendor/pyJianYingDraft/sdk/PROVENANCE.md`，追加第17期 patch 日期、文件、原因、字段差异、依据样本和测试文件。

**验收**：能从文档追溯上游 commit、本地 patch、实机证据、回归测试和当前项目 commit。

### 阶段 1：修复花字缓存状态与 path 一致性

**目标**：不允许门禁判定为 ready 的资源最终输出一个与命中缓存位置不一致的 path。

涉及文件：

- `jy_common/resource_cache.py`
- `nodes/_text_flower.py`
- `jianying_sdk/text_effect_adapter.py`
- `jianying_sdk/compiler.py`
- `tests/unit/test_resource_cache_resolver.py`
- 新增/扩展花字 adapter 与 compiler 测试（具体文件名按现有测试组织确定）

执行步骤：

1. 将“项目归档可用”和“剪映客户端缓存可用”分开建模，不要让单个 `ready` 同时代表两个含义。
2. 在 `flower_entry_inspection()` 的审计结果中保留缓存来源 `archive` / `cache`，并对消费端明确返回对应路径能力；当前响应不得泄露绝对路径到外部 DTO 或日志。
3. 在 `resolve_flower_metadata()` 中禁止无条件按 `JIANYING_ARTIST_EFFECT_CACHE_ROOT` 拼接并输出一个未经验证的路径。由调用链明确传入经过校验的 client cache path，或在客户端缓存缺失时阻止写入并降级。
4. 若产品要求“只有项目归档资源也能在剪映中使用”，新增单独的 `restore_to_client_cache` 受控操作：验证 archive manifest、检查目标路径 containment/链接、暂存复制、校验 hash、原子替换、写入恢复记录；严禁把 archive 路径直接冒充 client cache path。
5. 只有完成剪映 GUI 验收后，才决定“剪映客户端能否接受 project archive 路径”。在此之前默认不接受这一假设。
6. 事件和 API 仅记录 `cache_source` / `client_cache_state` / `archive_state` 等状态，不返回本机绝对路径。

**必须增加的回归用例**：

- archive root 存在、client cache root 缺失：当前不应错误生成指向缺失路径的花字 `path`。
- client cache root 存在且 manifest 匹配：编译生成的 path 与真实命中路径一致。
- archive 和 client cache 都存在但内容摘要不同：按明确优先级阻断或选取可信来源，不可静默混用。
- cache 路径包含符号链接/重解析点/目录越界：保持 fail-closed。
- cache 缺失：花字按既有非破坏降级策略不进入 spec，不影响字幕和其他装饰。

### 阶段 2：明确归档“源缓存”和“已有归档副本”的语义

**目标**：让重复归档、缓存缺失、目标已存在和资源包变化的结果可解释，不产生错误的部分失败。

涉及文件：

- `jy_common/jianying_resource_archive.py`
- `jy_common/resource_cache.py`
- `web/jianying_resource_archive_service.py`
- `tests/unit/test_jianying_resource_archive.py`
- `tests/unit/test_jianying_resource_archive_service.py`

执行步骤：

1. 先定义归档接口语义：
   - 输入源是“剪映客户端缓存”，输出是“项目归档”；
   - 目标已存在且 registry/manifest 匹配时，应能表示“已归档且不变”；
   - 目标存在但 registry 缺失或内容不匹配时，必须进入显式修复/冲突策略；
   - 客户端源缓存缺失但目标归档完整时，不应把结果误导为“项目没有资源”。
2. 在 `archive_resources()` 中增加目标目录/registry 的核验分支，区分“目标可验证、源缓存已丢失”和“目标不存在、源缓存缺失”。
3. 不允许直接把项目 `resource/` 目标路径再次当成源路径传入当前复制流程。源目录与目标目录必须经过 canonical path 比较，禁止自拷贝和递归覆盖。
4. 对已有 registry 但 archive 目录缺失、archive 目录存在但 registry 缺失、registry SHA 与文件不匹配等场景分别定义 issue code 和恢复策略。
5. 对 pool-ready 候选统一源策略：要么限定必须存在 client cache；要么在已归档且摘要匹配时将其计为 unchanged。配置/UI 必须显示实际口径。
6. 保留现有 OS 锁、staging、journal、原子 registry 替换和恢复逻辑，不用简单 `copytree()` 替换安全事务。

**验收**：现有新增、更新、幂等、源缺失、目标损坏、registry 损坏、事务恢复用例全部覆盖；同一资源重复归档不会反复产生误报。

### 阶段 3：补全归档任务与 API 的可观测性

**目标**：UI 能区分归档结果和客户端资源状态，且服务重启后不会给用户造成错误的任务持久化预期。

涉及文件：

- `web/jianying_resource_archive_jobs.py`
- `web/jianying_resource_archive_service.py`
- `web/api_console.py`
- `web/static/jianying_resource_update.html`
- `web/static/jianying_resource_archive.mjs`
- `web/tests/jianying_resource_archive.test.mjs`
- `tests/unit/test_api_jianying_resource_archive.py`

执行步骤：

1. 归档结果分别展示候选数、归档新增、归档更新、未变化、源缺失跳过、失败、阻断问题数及 issue code。
2. `completion=partial` 必须清晰显示，不可只根据 legacy `status=completed_with_warnings` 文案显示“已完成”。
3. 对“仅 archive 存在”和“client cache 存在”展示不同状态，给出下一步提示（例如需在剪映 GUI 打开草稿触发缓存下载）。
4. 在页面帮助说明中明确：归档作业不调用剪映客户端、不主动下载资源。
5. 说明 job 轮询记录保存在当前服务进程内；如果要求服务重启后恢复 job 状态，需单独设计持久化 job store。现有事务 journal 只负责归档文件提交恢复，不等于 job 历史库。
6. 保持 `thread_id` 校验、同源/CSRF 门禁、额外字段拒绝和 202/404/409 行为。

### 阶段 4：补齐 GUI 实证收割闭环

**目标**：建立可复现的剪映客户端资源下载触发方式和资源可用性证据，不依赖猜测。

现有工具：`scripts/harvest_text_fx.py`。

保留原有约束：**不采用一份草稿堆放大量资源、打开一次就假设全部下载完成的做法**。先用小批次（建议按现有工具文档的 `--count 3` 方式）试验。

操作流程：

1. 查看待验证池：

   ```powershell
   python scripts/harvest_text_fx.py list
   ```

2. 生成小批次收割草稿；仅在确认需要注册到剪映草稿库时增加 `--publish`：

   ```powershell
   python scripts/harvest_text_fx.py gen --count 3 --start-idx 0 --publish
   ```

3. 在目标剪映版本中打开生成的草稿，逐条选择文字段，检查动画面板是否显示目标动画名。
4. 逐条播放动画区间，检查是否出现资源丢失徽章、静止替代、闪烁、加载失败提示或弹窗。
5. 保存并关闭草稿，再重新打开并重复预览；记录剪映版本、系统环境、资源名称、`effect_id`、`resource_id`、`md5`、结果和截图路径。
6. 对已触发下载的资源生成 manifest：

   ```powershell
   python scripts/harvest_text_fx.py manifest --effect-id <effect_id> --md5 <32位md5>
   ```

7. 先对验证 JSON 做 dry-run：

   ```powershell
   python scripts/harvest_text_fx.py apply-verification --results <results.json> --dry-run
   ```

8. 审核 identity、证据路径、截图、剪映版本和 manifest 后，再执行正式回填（去掉 `--dry-run`）：

   ```powershell
   python scripts/harvest_text_fx.py apply-verification --results <results.json>
   ```

9. 回填脚本只能接受身份精确匹配的实证结果；失败状态应按 `download_failed`、`vip_denied`、`client_incompatible`、`resource_unavailable`、`render_failed` 等分类记录，不能统一伪装成 verified。

**GUI 验收表**：

| 检查项 | 通过标准 | 证据 |
|---|---|---|
| 资源身份 | 名称、effect_id、resource_id、md5 与待验证条目一致 | manifest / harvest_plan |
| 缓存落盘 | 剪映缓存目录生成真实文件，目录结构与采样记录一致 | 路径相对关系、文件数、SHA-256 |
| 客户端面板 | 对应资源名称可见，无“加载失败”或丢失标志 | 截图/录屏 |
| 实际预览 | 时间线播放效果与目标资源相符 | 预览截图/录屏 |
| 保存与重开 | 保存关闭后重开仍能正常预览 | 第二轮截图 |
| 验证登记 | manifest hash 与本机文件一致；验证人、日期、客户端版本可追溯 | verification JSON |

### 阶段 5：资源类型按证据增量扩展

**目标**：每种资源都有明确的身份、缓存路径、候选解析和归档规则。

建议顺序：

1. 先完成当前 `flower`、`animation`（含 intro/outro/loop 的边界定义）；
2. 再评估 `text_shape` 文字气泡；
3. 再评估贴纸、转场、视频画面/人物特效、滤镜；
4. 再评估音频场景音、音色、声音成曲；
5. 最后评估字体的项目归档和恢复。

每新增一种 kind，必须完成：

- 草稿真实样本：字段结构、引用链、身份字段；
- SDK 元数据到草稿字段的兼容关系；
- 剪映客户端缓存目录真实采样；
- 文件格式、文件集合、manifest 和 SHA-256 规则；
- 候选解析器与 orphan/ambiguous/ref 冲突处理；
- 归档目录、registry schema、key 校验和路径安全；
- 资源被消费时的可用性门禁；
- GUI 下载、预览、保存、重开验证；
- API/前端状态和错误码；
- 单测、API 测试、事务失败和回滚用例。

禁止只修改以下一个或两个常量就宣布新 kind 完成：

- `jy_common/jianying_resource_archive.py::KIND_SUBDIRS`
- `jy_common/resource_cache.py::ARCHIVE_SUBDIRS`

注册表 key regex、registry validator、candidate parser、source root resolver、manifest、UI、回滚、测试都必须同步更新。

### 阶段 6：字体归档另立方案，不与字体证据守卫混做

当前 `font_cache.py` 只验证人工采样 manifest；`assets/fonts/` 是项目级字体目录。需要归档剪映字体时，先实机确认：

1. 字体缓存的实际文件格式（单文件、目录或多文件包）；
2. 一个 `resource_id` 是否会对应多个文件；
3. 多个字体版本/字重/地区包是否共享 ID；
4. 剪映重启、更新、重新下载后路径是否变化；
5. 是否可以仅靠文件复制在另一台机器/另一剪映版本恢复；
6. 字体许可是否允许项目内部归档与再分发；
7. 剪映草稿里的字体 path 字段是客户端 path、字体注册信息还是其他标识。

完成这些实证后，再决定要不要创建 `resource/fonts/` 和独立 `font_registry`。不得直接将 `assets/fonts/` 改名或复制过去冒充剪映缓存归档。

### 阶段 7：OpenStoryline 通用资源 zip 与剪映资源目录隔离

涉及：`scripts/download_resources.ps1`。

执行步骤：

1. 在执行脚本前检查 `resource.zip` 文件清单，记录顶层目录和实际会覆盖的文件。
2. 将 OpenStoryline 模型/资源的部署目标与剪映项目归档目标拆分，建议不同子目录或独立配置根；具体路径需先核对 OpenStoryline 运行时读取规则，不能直接改变路径。
3. 若必须共用仓库 `resource/`，则下载脚本需先进行冲突检测；发现 `artistEffect/`、`effect/`、注册表、事务目录时不得 `-Force` 覆盖。
4. 增加部署测试：已有剪映资源和 registry 时运行下载前置检查，必须不删除/覆盖剪映归档文件。

### 阶段 8：全链路测试与发布验收

在代码完成后按第8节执行单测、API、前端、剪映 GUI 实验和回滚演练。发布说明记录实际测试命令、结果、环境和 GUI 证据，不允许把静态审查结论写成实机验证结果。

---

## 8. 验证方法与验收标准

### 8.1 当前已有相关测试

以下文件在当前 `main` 目录树中存在，建议纳入本修复回归：

| 测试文件 | 主要覆盖范围 |
|---|---|
| `tests/unit/test_cache_manifest.py` | manifest 生成、身份和文件安全校验 |
| `tests/unit/test_jianying_resource_candidates.py` | 草稿候选关联、重复引用、歧义、orphan、样式一致性 |
| `tests/unit/test_jianying_resource_archive.py` | 归档事务、registry、幂等、冲突、回滚/恢复 |
| `tests/unit/test_jianying_resource_archive_service.py` | 中英文草稿合并、缓存缺失、草稿扫描变化、部分完成状态 |
| `tests/unit/test_api_jianying_resource_archive.py` | CSRF、同源、请求校验、异步 job、并发 409、轮询和 latest |
| `tests/unit/test_resource_cache_resolver.py` | archive-first / legacy fallback、manifest 校验和花字/动画门禁 |
| `tests/unit/test_font_cache.py` | 字体证据状态、manifest schema、SHA-256、路径越界 |
| `tests/unit/test_jianying_bgm_harvest_core.py` | BGM 缓存路径和备份核心 |
| `tests/unit/test_api_bgm_harvest.py` | BGM 收割 API |
| `web/tests/jianying_resource_archive.test.mjs` | 前端归档状态视图和交互逻辑 |
| `web/tests/bgm_harvest.test.mjs` | BGM 前端状态机 |

当前 `main` 最新提交说明“跳过测试”；以上为测试文件存在和内容用途核对，不代表本次已运行或通过。

### 8.2 Python 回归建议命令

在仓库根目录、项目虚拟环境已正确安装依赖后执行：

```powershell
pytest -q `
  tests/unit/test_cache_manifest.py `
  tests/unit/test_jianying_resource_candidates.py `
  tests/unit/test_jianying_resource_archive.py `
  tests/unit/test_jianying_resource_archive_service.py `
  tests/unit/test_api_jianying_resource_archive.py `
  tests/unit/test_resource_cache_resolver.py `
  tests/unit/test_font_cache.py `
  tests/unit/test_jianying_bgm_harvest_core.py `
  tests/unit/test_api_bgm_harvest.py
```

如果项目测试配置需要额外环境变量或 PostgreSQL 服务，应按仓库 `pyproject.toml`、测试 fixture 和实际 CI 配置准备；未核实的环境值不在本方案中臆造。

### 8.3 新增回归测试要求

至少应新增以下断言：

1. 花字 archive-only 与 client-cache-only 两种场景输出不同状态。
2. 花字编译 path 必须与实际命中的 client cache path 一致；缺失时按预期 fail-closed 或触发显式 restore。
3. archive target 存在、registry 匹配、legacy cache 不存在时，按设计返回明确“已归档/源缓存缺失”结果，不得误报项目资源不存在。
4. archive target 与 registry 摘要不匹配时不得静默视为 unchanged。
5. pool-ready 资源仅 intro 的限制、默认关闭和启用后的筛选结果有测试。
6. text bubble、sticker、transition、video effect、filter、audio effect 等当前不支持的类型，不得误进入 flower/animation 归档器。
7. job 服务重启场景要么明确返回 job 不存在，要么按新设计恢复持久状态；前端不得无限等待旧 job。
8. 事务过程中源文件发生变化、暂存 hash 不一致、registry 写失败时，旧文件和 registry 可恢复。
9. `resource.zip` 文件清单检测不覆盖剪映归档目录和 registry。
10. vendor 三个补丁字段输出和 speed 引用登记均有回归用例，且 `PROVENANCE.md` 与代码差异一致。

### 8.4 剪映 GUI 验收

必须在目标剪映版本中执行。至少记录：

- 剪映版本号、操作系统版本、用户数据目录口径；
- 资源名称、kind、effect_id、resource_id、md5；
- 触发下载前缓存状态；
- 打开草稿、选择素材、打开对应面板、预览、保存、关闭、重新打开的步骤；
- 下载后缓存文件清单与 SHA-256；
- 归档后项目目录的 manifest 与 registry；
- 使用“仅归档副本”而没有 client cache 的场景重新打开草稿的结果；
- 使用“client cache 存在且 archive 已归档”的场景重复编译和打开结果。

通过标准：无资源丢失提示；目标资源在剪映面板可见；实际预览效果正确；保存并重开仍正确；缓存与项目归档 manifest 匹配；系统未擅自把未实证资源写成 verified。

### 8.5 API 验收

归档 API 当前契约：

```text
POST /api/console/jianying-content/archive
GET  /api/console/jianying-content/archive/latest
GET  /api/console/jianying-content/archive/{job_id}
```

POST 请求体只允许：

```json
{"thread_id":"<有效 thread_id>"}
```

浏览器写请求需要同源校验和 `X-CSRF-Token`。验证以下情况：

- 无效 JSON、额外字段、空 thread_id：400；
- 不同源或缺失/错误 CSRF token：403；
- 不存在的任务：404；
- 同任务活动 job：attach 当前 job；
- 不同任务同时启动：409；
- 成功启动：202，随后可经 job_id 轮询；
- 服务重启：旧 job 是否可读符合明确的持久化契约；当前实现是内存 job 表，不应假设跨重启存在。

### 8.6 验收门槛

下列条件全部满足才能把本期描述为“资源下载与本地归档链路完成”：

- [ ] 下载触发方式由目标剪映版本 GUI 实测确认，或有正式、稳定、获准使用的公开 API 依据。
- [ ] 所有支持资源类型的 client cache path 和归档 path 已实机确认。
- [ ] `metadata_present`、`client_cache_state`、`archive_state`、`gui_verified` 分开呈现。
- [ ] 花字编译 path 与实际缓存来源一致。
- [ ] 归档幂等、缺源、损坏、冲突、事务恢复和回滚测试通过。
- [ ] API 和前端能显示 partial、skipped 和 issue details。
- [ ] vendor patch provenance 台账已更新。
- [ ] GUI 预览、保存、重开验收证据齐全。
- [ ] BGM、字体和 OpenStoryline resource zip 的边界与剪映归档路径没有混淆。

---

## 9. 风险分析与回退方案

### 9.1 风险清单

| 风险 | 影响 | 预防措施 |
|---|---|---|
| 客户端缓存与项目归档目录混用 | 草稿 path 指向不存在文件；剪映无法加载资源 | 拆分状态、路径来源和 restore 过程；path 必须有存在性和来源证据 |
| 资源身份不完整或 MD5 错误 | 错归档、覆盖其他版本、污染 registry | `effect_id` + 32 位 MD5 校验；身份冲突 fail-closed；不猜测字段 |
| GUI 未真正下载资源 | 归档空目录或不完整包；误标 verified | 先 GUI 预览/保存/重开，再 manifest；没有证据不回填 verified |
| 剪映版本变化 | 缓存结构或 JSON schema 变化 | 证据记录客户端版本；升级后抽样重验；vendor 固定 commit |
| 归档过程中程序崩溃 | staging、目标目录和 registry 不一致 | 保留 journal、锁、备份和启动恢复；不手动删除事务目录 |
| BGM/剪映资源/OpenStoryline zip 共用 `resource/` | 文件覆盖或资源混淆 | 检查 zip 清单，建立目录冲突保护；必要时拆分资源根 |
| API 服务重启 | job 状态轮询丢失 | 明确 job 是内存状态；需要跨重启恢复时新增持久化 job store |
| 新增 kind 时只改映射常量 | registry key、扫描、manifest、回滚不一致 | 新 kind 按完整支持清单验收，不做局部字符串扩展 |

### 9.2 归档前备份

任何会修改项目归档或资源库的实施操作前，至少备份：

- `resource/resource_registry.json`（若存在）；
- `resource/resource_registry.md`（若存在）；
- 相关 `templates/*resource_library*.json`；
- 相关 manifest / GUI verification JSON；
- 待更新的 vendor 文件及 `vendor/pyJianYingDraft/sdk/PROVENANCE.md`。

不要把 `resource/.staging/` 或 `resource/.transactions/` 当作普通垃圾目录删除。事务恢复状态不明时，应先由归档恢复逻辑或专门诊断步骤确认。

### 9.3 回退原则

1. **代码回退**：只回退本期修改的文件或回到实施前 commit；不要用上游整个 SDK 目录覆盖 vendor，因为这会丢失三个已确认的本地补丁。
2. **注册表回退**：在确认没有活动归档事务后，恢复备份的 `resource_registry.json` 和对应资源目录；保持 JSON 与实际文件 manifest 一致。
3. **资源目录回退**：更新已有资源时优先使用事务目录中的旧版本备份；禁止直接删除当前目标后再复制旧版。
4. **字体回退**：撤销字体证据 manifest 或环境配置时，相关字体门禁应回到 fail-closed；不要把项目 `assets/fonts/` 文件复制到剪映 cache root 伪装客户端资源。
5. **BGM 回退**：使用 BGM 模块建立的 rollback snapshot 恢复索引/manifest 和被替换音频，不要删除原剪映 `Cache/music` 源文件。
6. **客户端缓存**：不在本期自动清理或覆盖剪映原缓存；新增 restore 操作必须提供独立 dry-run 和目标文件备份。
7. **前端回退**：可回退 `web/monitor.html` 的资源更新入口及 `web/static/jianying_resource_update.html`，但不要同时删除后端归档 API，除非调用方和运行版本已确认不再引用。

### 9.4 回退后验证

- `resource_registry.json` 可正常加载，所有条目的 path 指向实际目录；
- 对照 manifest 重算 SHA-256；
- 既有模板库 `verified` 状态未被归档操作改写；
- 原始草稿 SHA-256 未变化；
- 花字/动画可用性重新按当前 cache root 和 manifest 门禁计算；
- BGM 索引和 manifest 一致；
- 归档 API 对任务状态返回清晰，不存在遗留活动 job。

---

## 10. 资源类型完整能力矩阵（保留并修订原文档盘点）

> 下表保留原核查文档的主要资源类别、SDK 接口和数量信息，并将“SDK 元数据/草稿引用支持”与“项目下载/归档”拆开。数量来自原核查文档所盘点的静态元数据或项目资源库，不代表缓存文件数量、GUI verified 数量或可下载成功数量；实施前应从当前 commit 的资源库 JSON 和 SDK 枚举重新统计。

| 分类 | 资源类型及原文档接口/枚举 | 用途与草稿身份 | SDK/草稿支持 | 当前项目本地保存情况 | 扩展要求 |
|---|---|---|---|---|---|
| 文字装饰 | 花字 `text_effect`：`text_segment.py::TextEffect`、`TextSegment.add_effect` | `effect_id`、`resource_id`、`md5`；引用存在于 `materials.effects`，文字样式中存在 `effectStyle` | 支持原生草稿字段；项目 adapter 构造 26 字段左右的原生素材结构 | 已支持剪映 `Cache/artistEffect` → `resource/artistEffect` 归档 | 修复 archive/client path 一致性；下载触发依赖剪映客户端/GUI 实证 |
| 文字装饰 | 文字动画 `text_intro` / `text_outro` / `text_loop`：`TextIntro`、`TextOutro`、`TextLoopAnim` | `effect_id`、`resource_id`、`md5`；写入 `materials.material_animations[].animations[]` 并由文本段 refs 引用 | SDK 与项目 compiler 支持文字动画草稿字段；当前 pool-ready 归档仅可选 `intro` | 已支持 `Cache/effect` → `resource/effect`；不代表所有 intro/outro/loop 都已验证 | 明确 `intro/outro/loop` 范围；将 outro/loop 纳入候选和 GUI 实证后再启用 |
| 文字装饰 | 文字气泡 `text_shape`：`TextBubble`、`TextSegment.add_bubble` | `materials.effects` 中 `type=text_shape`，含 effect/resource identity | SDK 支持写入气泡草稿结构；项目 `TEXT_BUBBLE_ENABLED` 默认关闭 | 当前候选解析器只过滤 `text_effect`，无气泡缓存归档 kind；气泡资源库在原文档中被标为 0 条，需当前核实 | 先采集真实 ID、缓存路径和 GUI 样本；再增加 parser/cache/registry/manifest |
| 文字装饰 | 字体 `metadata/font_meta.py::FontType`（原文档盘点 798 条） | `content.styles[0].font` 中包含 resource ID/path 等信息 | SDK 有字体元数据与草稿字段 | `font_cache.py` 仅验证人工采样 manifest/SHA；`assets/fonts/` 是项目渲染字体目录；未确认 `resource/fonts/` 归档 | 独立完成字体缓存目录、文件包结构、许可、manifest 和 restore 设计 |
| 视频效果 | 转场 `TransitionType`、`TransitionMeta`、`VideoSegment.add_transition`（原文档盘点 453 条 SDK 元数据；项目 FX 库原文档称 433 条） | 草稿 `transitions` 中有 `resource_id`、`effect_id`、`md5` 等字段 | SDK 支持元数据和草稿写入 | 无当前通用缓存识别、候选解析和归档 kind | 获取真实缓存位置、引用关系、资源包结构后扩展 |
| 视频效果 | 视频画面/人物特效 `VideoSceneEffectType` / `VideoCharacterEffectType`、`VideoSegment.add_effect`（原文档盘点 1097 / 240 条） | 草稿 `materials.effects` / `video_effects` 等材料结构 | SDK 支持元数据和参数序列化 | 无当前通用缓存归档实现 | 需分别识别场景/人物效果 schema 和缓存根；GUI 实证后接入 |
| 视频效果 | 滤镜 `FilterType`、`VideoSegment.add_filter`（原文档盘点 1052 条） | `materials.filters`，含 resource/effect identity 和强度等参数 | SDK 支持元数据和草稿写入 | 无当前滤镜资源归档 | 需确认滤镜是否独立资源包或共享 effect 缓存，不能推断 |
| 贴纸 | `StickerSegment`、`_script_file_template.py::inspect_material` | 草稿 `materials.stickers`，按 `resource_id` 引用 | 部分支持：可构造引用、可从既有草稿提取 ID；SDK 无完整贴纸元数据枚举 | 有 `templates/sticker_template.json` 等回填工具；未接入当前 flower/animation archive parser | 实机回填 ID 池，确定缓存路径、manifest、kind 和引用链 |
| 音频 | BGM `AudioMaterial`、`AudioSegment` | `materials.audios` 中 `type=music`、`music_id`、`path` | SDK 支持本地音频/草稿结构；无云音乐下载枚举 | 已支持 `Cache/music` → `resource/bgms/` 备份、索引和 manifest | 明确客户端先行缓存；验证 path allowlist 和备份事务 |
| 音频 | 音频场景音、音色、声音成曲：`AudioSceneEffectType`（85）、`ToneEffectType`（57）、`SpeechToSongType`（6）、`AudioEffect` | 音频效果身份字段，可能位于 `materials.effects` / audio effect 结构 | SDK 有对应枚举/最小草稿写入结构；原文档指出声音成曲在不同剪映版本上的支持差异 | 未确认项目有对应资源库、缓存识别和归档 | 每个类别独立采样，确认是否下载独立包及适配的剪映版本 |
| 基础素材 | 本地视频/图片/音频：`VideoMaterial`、`AudioMaterial`、`ImageMaterial` | 本机文件路径、时长/尺寸等媒体信息 | SDK 支持本地素材读取和草稿时间线构建 | 用户本地文件，不属于剪映云资源包下载归档 | 继续使用现有媒体导入/路径安全逻辑，不纳入云资源 kind |
| 内置参数 | 蒙版、混合模式、色度抠图、背景填充：`MaskType`、`MixModeType`、`Mask`、`Chroma`、`BackgroundFilling` | 草稿中的参数化结构或内置 ID | SDK 支持参数序列化 | 通常不等于独立资源包；当前未识别出需单独下载的缓存归档对象 | 先证明存在独立文件包，再决定是否归档；不要为内置参数创建空 kind |

### 10.1 当前可确认的“剪映缓存 → 项目目录”类型

1. 花字：`resource/artistEffect/<effect_id>/<md5>`。
2. 文字动画：`resource/effect/<effect_id>/<md5>`。
3. BGM：`resource/bgms/`（使用专用索引和 manifest，不走花字/动画 registry）。
4. 字体：仅确认客户端缓存证据 manifest 的校验；项目目录归档尚未确认。

### 10.2 资源类型支持的必要条件

一种资源只有同时具备以下信息，才能标记为“项目已支持归档”：

- 真实草稿材料字段和引用关系；
- 稳定的 identity 字段和版本策略；
- 剪映客户端缓存根、相对目录及文件集合；
- 安全 manifest 和 SHA-256 验证；
- 项目 archive path 和 registry schema；
- 源/目标冲突、重复、更新和回滚策略；
- GUI 下载、预览、保存、重开证据；
- parser、service、API、UI 和测试完整覆盖。

---

## 11. 关键文件索引与证据链接

> 以下链接均指向本次核查基线 `cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7` 所对应的文件路径；如需追踪历史变化，应将 `main` 替换为对应 commit SHA。

### 11.1 上游 SDK

- [上游 `GuanYixuan/pyJianYingDraft`](https://github.com/GuanYixuan/pyJianYingDraft/tree/1e228479dda361e312e85f6037002346cf6dca9a)
- [上游 README](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/README.md)
- [上游 requirements.txt](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/requirements.txt)
- [上游 animation.py](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/pyJianYingDraft/animation.py)
- [上游 text_segment.py](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/pyJianYingDraft/text_segment.py)
- [上游 script_file.py](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/pyJianYingDraft/script_file.py)
- [上游 draft_folder.py](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/pyJianYingDraft/draft_folder.py)
- [上游 jianying_controller.py](https://github.com/GuanYixuan/pyJianYingDraft/blob/1e228479dda361e312e85f6037002346cf6dca9a/pyJianYingDraft/jianying_controller.py)

### 11.2 项目 SDK、资源缓存和归档

- [`vendor/pyJianYingDraft/sdk/PROVENANCE.md`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/vendor/pyJianYingDraft/sdk/PROVENANCE.md)
- [vendor animation.py](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/vendor/pyJianYingDraft/sdk/pyJianYingDraft/animation.py)
- [vendor text_segment.py](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/vendor/pyJianYingDraft/sdk/pyJianYingDraft/text_segment.py)
- [vendor _script_file_segments.py](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/vendor/pyJianYingDraft/sdk/pyJianYingDraft/_script_file_segments.py)
- [`jy_common/jianying_resource_archive.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jy_common/jianying_resource_archive.py)
- [`jy_common/jianying_resource_candidates.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jy_common/jianying_resource_candidates.py)
- [`jy_common/resource_cache.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jy_common/resource_cache.py)
- [`jy_common/cache_manifest.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jy_common/cache_manifest.py)
- [`web/jianying_resource_archive_service.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/web/jianying_resource_archive_service.py)
- [`web/jianying_resource_archive_jobs.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/web/jianying_resource_archive_jobs.py)
- [`web/api_console.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/web/api_console.py)

### 11.3 SDK 适配、GUI 实证和字体

- [`jianying_sdk/resource_registry.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jianying_sdk/resource_registry.py)
- [`jianying_sdk/compiler.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jianying_sdk/compiler.py)
- [`jianying_sdk/text_effect_adapter.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jianying_sdk/text_effect_adapter.py)
- [`jianying_sdk/text_animation_adapter.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jianying_sdk/text_animation_adapter.py)
- [`jianying_sdk/font_cache.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jianying_sdk/font_cache.py)
- [`assets/fonts/README.md`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/assets/fonts/README.md)
- [`scripts/harvest_text_fx.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/scripts/harvest_text_fx.py)
- [`scripts/build_resource_library.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/scripts/build_resource_library.py)
- [`scripts/download_resources.ps1`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/scripts/download_resources.ps1)

### 11.4 BGM 与前端

- [`jy_common/jianying_bgm_harvest.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/jy_common/jianying_bgm_harvest.py)
- [`scripts/harvest_jianying_music.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/scripts/harvest_jianying_music.py)
- [`scripts/backup_bgm_audio.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/scripts/backup_bgm_audio.py)
- [`web/static/jianying_resource_update.html`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/web/static/jianying_resource_update.html)
- [`web/monitor.html`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/web/monitor.html)

### 11.5 配置与测试

- [`config.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/config.py)
- [`tests/unit/test_jianying_resource_archive.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_jianying_resource_archive.py)
- [`tests/unit/test_jianying_resource_archive_service.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_jianying_resource_archive_service.py)
- [`tests/unit/test_jianying_resource_candidates.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_jianying_resource_candidates.py)
- [`tests/unit/test_resource_cache_resolver.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_resource_cache_resolver.py)
- [`tests/unit/test_api_jianying_resource_archive.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_api_jianying_resource_archive.py)
- [`tests/unit/test_font_cache.py`](https://github.com/wayyet/auto-video-editor/blob/cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7/tests/unit/test_font_cache.py)

---

## 12. 待确认事项（不得在实现前假定）

| 编号 | 待确认内容 | 为什么不能直接推断 | 确认方式 |
|---|---|---|---|
| T-01 | 目标剪映客户端版本打开草稿后，哪些具体 GUI 操作会触发花字/动画下载 | README 说明客户端会尝试下载，但触发时机不保证 | 按阶段4小批次逐项做 GUI 实验 |
| T-02 | 只有 `resource/artistEffect` 项目归档副本、没有原 `Cache/artistEffect` 时，剪映能否正确加载花字 | compiler adapter 仍写 legacy cache path | 构造 archive-only 测试草稿并在剪映中预览、保存、重开 |
| T-03 | 动画包在不同剪映版本中的缓存根、目录结构、文件数是否恒定 | 当前配置和样本只覆盖已采样版本 | 多版本缓存采样和 manifest 对比 |
| T-04 | `text_shape` 文字气泡真实缓存路径及是否与花字共用 `artistEffect` | 当前归档 kind/parser 未处理气泡 | 手工应用气泡并记录草稿、缓存文件清单 |
| T-05 | 贴纸、转场、视频特效、滤镜和音频特效是否各有独立缓存根 | SDK 有枚举不意味着存在独立文件包 | 每种资源分别做下载前后目录差异和 GUI 预览 |
| T-06 | 剪映字体缓存具体文件结构和跨机器恢复条件 | 目前 manifest 路径由人工采样决定，未发现项目归档实现 | 记录真实文件格式、授权、版本、恢复测试 |
| T-07 | OpenStoryline `resource.zip` 内具体目录和覆盖范围 | 当前只核对到脚本 URL 和解压目标，没有 zip 内容 | 下载/取包后仅列目录，不覆盖现有 `resource/`，再确定隔离方式 |
| T-08 | job 状态是否需要跨 Web 服务重启持久化 | 当前 job 表为进程内对象，未发现持久化实现 | 明确产品要求；若需要，设计数据库/文件持久化并测试恢复 |
| T-09 | 原文档中各资源枚举数量在 `cb6ea4e` 是否仍完全一致 | 本次未对每个元数据 enum 重新跑计数脚本 | 运行资源库构建和统计脚本，记录 SHA 与输出 |
| T-10 | 当前资源库中 `text_bubble_resource_library.json` 是否仍为空、贴纸库实际 verified 数量 | 原文档数字来自其核查时点 | 按当前 `main` 对应 JSON 统计并与 GUI 证据对照 |

---

## 13. 最终执行建议与交付定义

推荐采用以下顺序，先解决已有链路正确性，再扩大资源类型：

1. 更新 `PROVENANCE.md`，保全 vendor 第17期三处补丁；
2. 修复花字 archive/client cache 状态与 path 的一致性；
3. 明确 archive-only 场景下重复归档的结果语义；
4. 完善 API/独立页面对 archive/client/GUI 状态的展示；
5. 使用 `harvest_text_fx.py` 完成小批次 GUI 下载/实证闭环；
6. 完成 Python/API/前端回归测试和剪映实机预览/重开验证；
7. 再逐类评估文字气泡、贴纸、转场、视频特效、滤镜、音频特效和字体归档。

本期交付应分为三种状态，不应混用：

- **代码已实现**：对应函数、API、配置和测试已经提交；
- **自动化测试通过**：记录实际执行命令、环境和通过结果；
- **剪映 GUI 已实证**：记录剪映版本、资源 identity、预览/保存/重开截图和缓存 manifest。

仅完成第一项，不能对外宣称“自动下载及归档链路已完整可用”。

---

## 附录 A：本次复核证据摘要

| 证据 | 本次观察结果 | 证据性质 |
|---|---|---|
| 仓库 HEAD | `cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7` | GitHub `main` ref/commit 元数据 |
| 上游 SDK HEAD | `1e228479dda361e312e85f6037002346cf6dca9a` | GitHub 上游 `main` ref |
| vendor diff | 已比较原文档列出的三个文件，均与上游文件不同 | 两边源码文本对照 |
| archive kind | 只有 `flower`、`animation` | `KIND_SUBDIRS`、registry key regex 和 validator |
| resource resolver | archive root 优先，legacy cache root 回退 | `candidate_cache_roots()`、`resolve_effect_cache_dir()` |
| candidate parser | `text_effect` + `material_animations` + text track refs | `parse_draft_resource_candidates()` |
| archive API | POST 只接收 `thread_id`，CSRF/同源校验，异步 202 | `web/api_console.py` |
| archive job | 内存 `_JOBS`，单活动 job | `web/jianying_resource_archive_jobs.py` |
| BGM | 限定 `Cache/music`，项目备份到 `resource/bgms/` | `jy_common/jianying_bgm_harvest.py` |
| 字体 | 人工 evidence manifest + SHA-256 验证；没有确认 project archive | `assets/fonts/README.md`、`jianying_sdk/font_cache.py` |
| 通用下载脚本 | 下载 OpenStoryline zip，解压 `resource.zip` 到仓库 `resource/` | `scripts/download_resources.ps1` |
| 测试状态 | 最新提交说明跳过测试；本次未运行测试 | commit message + 本次静态核查范围 |

