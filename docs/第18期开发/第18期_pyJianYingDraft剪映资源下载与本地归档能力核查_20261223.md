# 第18期 pyJianYingDraft 剪映资源下载与本地归档能力核查报告

> 核查日期：2026-12-23
> 核查对象：**GitHub 上游 `https://github.com/GuanYixuan/pyJianYingDraft`**（main 分支 HEAD `1e228479dda361e312e85f6037002346cf6dca9a` / 0.3.1，2026-10-14），并对照项目内 `vendor/pyJianYingDraft`（上游原样 vendor + 第17期 3 处项目补丁）及配套 `scripts/`、`jy_common/`、`jianying_sdk/`、`web/`、`config.py`、`templates/`、`resource/`
> 核查方法：**仅静态代码核查**（上游文件树与源码全量拉取、import/关键词盘点、类/函数与注释定位），不执行下载、不运行剪映客户端、不实现新功能
> 关联背景：第18期「更新文字/花字/动画」后自动把资源包保存到项目 `resource/` 的需求；本报告回答现有实现的能力边界

---

## 1. 明确结论

**不支持。**

GitHub 上游 `GuanYixuan/pyJianYingDraft` **没有内置**「从剪映程序直接下载并把字幕花字 / 字幕动画资源包保存到本地资源目录」的能力。它只负责**静态元数据 + 草稿 JSON 生成/导出**；资源包下载由剪映客户端在打开草稿时按需自行完成，上游 `README.md:49` 明确写道「剪映在打开草稿时会尝试自动下载未缓存的动画/特效/转场等，但有可能会超时，表现为『xx加载失败』」。

项目侧 `vendor/pyJianYingDraft` 在第17期对 `animation.py`、`text_segment.py`、`_script_file_segments.py` 打了 3 处补丁，补齐了花字/动画的原生草稿字段（含 `path`、`md5`、`effect_id` 双 ID 等），但同样**不包含任何下载逻辑**：补丁中的 `path` 来自外部适配器或从真实草稿样本推断，默认空串，注释明确「剪映自己在打开草稿、按需下载资源时才会回填真实路径，不要求流水线预先伪造」（`vendor/pyJianYingDraft/sdk/pyJianYingDraft/animation.py`）。

项目侧已落地的第18期归档能力（`jy_common/jianying_resource_archive.py::archive_resources`）**只是把剪映已下载的本机缓存复制到项目 `resource/`**，明确「不调用剪映客户端、不访问剪映数据库」（`web/jianying_resource_archive_service.py:3-5`、`web/api_console.py:1201`），因此也不构成「自动从剪映程序下载」能力。

| 层次 | 是否支持「从剪映程序直接下载」 | 是否支持「本地保存资源包」 | 说明 |
|---|---|---|---|
| GitHub 上游 `1e22847`（0.3.1） | 不支持 | 不支持（只写 `draft_content.json`） | 设计上把下载交给剪映客户端 |
| 项目 `vendor/` 第17期补丁 | 不支持 | 不支持（仅补草稿字段位） | `path` 默认空串，不伪造 |
| 项目第18期缓存归档 | 不支持 | **部分支持**（复制已下载缓存 → `resource/`） | 缓存不存在则 `source_missing` 跳过 |

---

## 2. GitHub 上游仓库核查证据

| 核查项 | 实测结果 | 结论 |
|---|---|---|
| 分支与版本 | `main` 最新提交 `1e228479dda3`（2026-10-14，Chore: Bump version to 0.3.1）；仓库共 84 个 blob（含 `tests/`、`tools/`、`readme_assets/`） | 与本地 `vendor/pyJianYingDraft/sdk/PROVENANCE.md` 锁定的 `1e22847` 完全一致，上游此后无新提交 |
| 运行时依赖（`requirements.txt`） | `pymediainfo`、`imageio`、`uiautomation>=2` | 无 `requests`/`httpx`/`aiohttp` 等 HTTP 客户端 |
| 全量 import 盘点（全部 `.py`） | `shutil` 仅出现于 `draft_folder.py:4`（建/删/复制草稿目录）、`jianying_controller.py:4`（移动导出视频）、`tools/build_dist.py:7`；`urllib.parse.quote` 仅出现于 `tools/generate_pypi_readme.py:8` | 无 `urllib.request`、`http.client`、`socket`、`ftplib`、任何联网实现 |
| 全量关键词检索（`download`/`Cache/`/`artistEffect`/`.zip`/`资源包`/`下载`） | `README.md:49`、`pypi_readme.md:50` 的「剪映在打开草稿时会尝试自动下载…」；`assets/draft_meta_info.json:4` 的 `"draft_cloud_last_action_download": false` | 无下载代码、无缓存目录常量、无资源包解压/落盘逻辑 |
| 本地 vendor 差异比对 | 与上游 `pyJianYingDraft/` 相比仅 3 个文件不同：`animation.py`、`text_segment.py`、`_script_file_segments.py`（均为第17期项目补丁） | 补丁只扩展草稿字段与 speed 引用登记，未引入下载或归档能力 |

### 2.1 本地 vendor 第17期补丁清单（与上游差异）

| 文件 | 补丁要点 | 是否涉及下载 |
|---|---|---|
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/animation.py` | `Animation.__init__` 增 `metadata` 参数；`export_json` 增 `effect_id`/`md5`/`category_id`/`category_name`/`path`/`trailable`/`visible`/`has_virtual`/`matting_backwards` 字段；`material_type` 文本动画由 `"sticker"` 校准为空串；`SegmentAnimations.export_json` 条目 `id` 改为 `"{动画组id}:{类型}"` | 否。`path` 默认空串，注释明确由剪映打开草稿时按需下载并回填 |
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/text_segment.py` | `TextEffect` 支持 `effect_id`/`resource_id` 双 ID 与 26 字段原生 `text_effect` 导出；`add_effect`/`add_animation` 增 `metadata` 参数；`request_id` 不伪造 | 否。`path` 由 `jianying_sdk/text_effect_adapter` 按 `<artistEffect cache_root>/<effect_id>/<md5>` 给出，仅引用已存在缓存 |
| `vendor/pyJianYingDraft/sdk/pyJianYingDraft/_script_file_segments.py` | 贴纸段、文本段补登记 `materials.speeds`，避免发布前引用校验判悬空 | 否 |

---

## 3. 相关文件路径及类/函数名称（花字与字幕动画）

> 行号以 GitHub 上游 `1e22847` 为准；标注「项目补丁」者为本地 `vendor/pyJianYingDraft/sdk/pyJianYingDraft/` 中的扩展。

| 文件路径（相对上游仓库根 / 项目根） | 类 / 函数 | 与花字/字幕动画相关的实际能力 |
|---|---|---|
| `pyJianYingDraft/metadata/text_intro.py`、`text_outro.py`、`text_loop.py` | `TextIntro`（145）、`TextOutro`（97）、`TextLoopAnim`（93） | 字幕入场/出场/循环动画**静态元数据**（`AnimationMeta(title, is_vip, duration, resource_id, effect_id, md5)`） |
| `pyJianYingDraft/metadata/effect_meta.py` | `AnimationMeta`（`:115-133`）、`EffectMeta`（`:51-90`）、`EffectEnum.from_name`（`:95-112`） | 元数据容器与按名查找；无下载/落盘方法 |
| `pyJianYingDraft/animation.py` | `Animation`（`:14-57`）、`Text_animation`（`:77-93`）、`SegmentAnimations`（`:95-140`）、`add_animation`、`export_json` | 把动画 ID 写入草稿 `materials.animations`；上游 `:56` 注释「不导出path和request_id」；项目补丁增 `path`/`md5` 等字段位 |
| `pyJianYingDraft/text_segment.py` | `TextEffect`（`:203-210`）、`TextBubble`（`:178-201`）、`TextSegment.add_effect`（`:374-382`）、`add_bubble`（`:363-372`）、`add_animation`（`:328-361`）、`export_material`（`:384-457`） | 把花字/气泡 `effect_id`/`resource_id` 写入草稿素材与 `content.styles[0].effectStyle`；`:200` 注释「不导出path和request_id」；`:421` 字体 `"path": "D:"` 与 `:426` 花字 `"path": "C:"` 均注释「并不会真正在此处放置字体/素材文件」；项目补丁改为 26 字段原生导出、`request_id` 不伪造 |
| `pyJianYingDraft/_script_file_template.py` | `inspect_material`（`:334-351`）；另见 `draft_folder.py::DraftFolder.inspect_material`（`:105-119`） | 从**已有草稿**打印贴纸/气泡/花字的 `resource_id`；只读 `print`，不下载、不保存 |
| `pyJianYingDraft/script_file.py` | `ScriptFile.dumps`（`:109-135`）、`dump`（`:137-140`）、`save`（`:142-150`） | **唯一落盘行为**：写 `draft_content.json` 草稿文件 |
| `pyJianYingDraft/draft_folder.py` | `DraftFolder.create_draft`（`:73-103`）、`load_template`、`duplicate_as_template` | 复制 `assets/draft_meta_info.json` 建草稿目录、加载/复制已有草稿；`shutil.copy` 仅用于模板 JSON 与草稿文件夹 |
| `pyJianYingDraft/jianying_controller.py` | `JianyingController.export_draft`（`:66-190`） | 唯一与剪映程序交互处：`uiautomation` 点击导出按钮导出视频（仅剪映 ≤6），完成后 `shutil.move` 移动成片；与资源下载无关 |
| `README.md` | 功能支持表（`:49`、`:65`、`:67-69`）、`提取素材元数据`（`:132`、`:186-195`） | 明确「剪映打开草稿时自动下载未缓存资源」「未缓存字体需要二次打开草稿」；示例靠人工从模板提取 `resource_id` |

### 3.1 上游支持的资源类型（仅元数据/草稿引用层）

- 字幕花字（`text_effect`）、文字气泡（`text_shape`）
- 字幕入场/出场/循环动画（`in` / `out` / `loop`），以及视频入场/出场/组合动画（`in` / `out` / `group`）
- 贴纸、转场、视频画面/人物特效、滤镜、字体、蒙版、混合模式、音频场景音/音色/声音成曲

### 3.2 本地保存行为

- 仅保存**草稿 JSON**（`draft_content.json`、`draft_meta_info.json`）与 `JianyingController` 导出的成片视频；
- **不会**创建/写入 `Cache/artistEffect`、`Cache/effect` 或项目 `resource/` 下的任何资源包文件；
- 不会读取剪映数据库、不会调用剪映云端接口、不会触发剪映客户端下载。

---

## 4. 缺失能力与代码依据

1. **无网络下载实现**：上游 `requirements.txt` 仅 `pymediainfo` / `imageio` / `uiautomation>=2`；全部 `.py` import 中无任何 HTTP/Socket 客户端；全仓库关键词 `download` 仅命中 README 说明与 `assets/draft_meta_info.json:4` 的 `"draft_cloud_last_action_download": false`。
2. **显式把下载交给剪映客户端**：`README.md:49` 说明「剪映在打开草稿时会尝试自动下载未缓存的动画/特效/转场等，但有可能会超时，表现为『xx加载失败』」；`README.md:65` 说明「未缓存的字体需要二次打开草稿」；上游 `animation.py:56` 注释「不导出path和request_id」。
3. **不伪造资源路径/追踪字段**：
   - 上游 `animation.py:56`「不导出path和request_id」；项目补丁 `animation.py`「path 固定空串……剪映自己在打开草稿、按需下载资源时才会回填真实路径，不要求流水线预先伪造」；
   - 上游 `text_segment.py:200`「不导出path和request_id」（气泡）；`:421` 字体 `"path": "D:"`、`:426` 花字 `"path": "C:"` 均注明不放真实素材文件；项目补丁 `text_segment.py`「`request_id` 属客户端追踪字段，不伪造」；
   - 上游 `video_segment.py:240,297,339`、`audio_segment.py:67-73` 同样只导出 `effect_id`/`resource_id`，不导出 `path`/`request_id`。
4. **无本地资源目录/注册表管理**：上游 `script_file.py:137-150` 的 `dump()`/`save()` 只写草稿 JSON；`draft_folder.py` 仅管理草稿目录；`PROVENANCE.md` 记录该目录是上游 `1e22847` 原样 vendor，功能清单见上游 `README.md`（无资源下载条目）。
5. **无「触发剪映下载」的 UI 自动化**：`jianying_controller.py:66-190` 的 `export_draft` 只点击「导出」按钮并等待成片，不点击/加载任何素材面板、不等待资源缓存落盘。

---

## 5. 项目周边易混淆代码（均非 pyJianYingDraft 模块能力）

| 路径 / 入口 | 实际职责 | 是否下载/保存资源包 |
|---|---|---|
| `scripts/build_resource_library.py` | AST 扫描 `vendor/pyJianYingDraft/metadata` 生成 `templates/text_resource_library.json`、`fx_resource_library.json` | 纯元数据 JSON |
| `scripts/harvest_text_fx.py` | 生成小批次草稿 + manifest + 回填 `verified` | 靠人工在剪映 GUI 触发下载 |
| `jy_common/jianying_resource_archive.py::archive_resources`、`web/api_console.py::POST /api/console/jianying-content/archive`、`web/jianying_resource_archive_service.py` | 第18期已落地：把剪映**已下载的本机缓存**复制到项目 `resource/artistEffect\|effect/<effect_id>/<md5>`，同步 `resource/resource_registry.json`/`.md` | **仅复制缓存**；`web/jianying_resource_archive_service.py:3-5`、`web/api_console.py:1201` 明确「不调用剪映客户端、不访问剪映数据库」；缓存缺失报 `source_missing` 跳过 |
| `config.py:682-683`、`:716-719`、`:769-772`、`:778-781` | 缓存根与项目归档根：`JIANYING_FONT_CACHE_ROOT`、`JIANYING_CACHE_ROOT`=`Cache/effect`、`JIANYING_ARTIST_EFFECT_CACHE_ROOT`=`Cache/artistEffect`、`AUTO_VIDEO_RESOURCE_ROOT`=`resource/` | 配置定义，非下载逻辑 |
| `jy_common/resource_cache.py`、`jy_common/cache_manifest.py` | 统一缓存路径解析（`ARCHIVE_SUBDIRS={"flower":"artistEffect","animation":"effect"}`，先归档根后剪映缓存根）、逐文件 SHA-256 manifest 与安全扫描 | 校验与解析，非下载逻辑 |

因此，若目标是「自动从剪映程序下载缺失的花字/动画资源包并归档到 `resource/`」，现有代码只覆盖了后半段（缓存→项目目录归档），**前半段（触发/执行下载）完全缺失**。

---

## 6. 除花字和动画外，剪映中可下载并保存到本地项目的资源类型

> 按资源类型分类；**不重复花字与各类动画（含文字动画与视频入场/出场/组合动画）**。「模块支持」指 `pyJianYingDraft` 自身能力；「本地下载与保存现状」指项目侧「剪映缓存 → `resource/`」的落地状态。

| 分类 | 资源类型 / 名称（上游模块枚举或接口） | 用途 | 包含的文件 / 关联资源（草稿字段、剪映缓存与项目目录） | pyJianYingDraft 模块支持 | 本地下载与保存现状 / 需扩展部分 |
|---|---|---|---|---|---|
| 文字装饰 | **文字气泡** `text_shape`：`text_segment.py::TextBubble`、`TextSegment.add_bubble`（`:363-372`） | 给字幕加气泡框样式 | 草稿 `materials.effects` 中 `type="text_shape"` 的 `effect_id`/`resource_id`；`TextBubble.export_json()`（`:192-201`）明确「不导出 `path` 和 `request_id`」；上游 `_script_file_template.py:340-346` 可打印 ID；项目 `templates/text_bubble_resource_library.json`（`bubbles=0`，待实机回填） | 已支持（草稿引用写入 + 从草稿读 ID） | **需扩展**：无气泡缓存目录与归档 kind；先补实机 ID 池，再扩展 `archive_resources` 的 `kind` |
| 文字装饰 | **字体** `metadata/font_meta.py::FontType`（798 条 `EffectMeta`）；`text_segment.py:418-422` | 字幕/文本字体渲染 | `content.styles[0].font={"id": resource_id, "path":"D:"}`（`:421` 注释「并不会真正在此处放置字体文件」）；项目 `resource/fonts/<名>/*.ttf\|otf` + `font_info.json`；`config.py:682 JIANYING_FONT_CACHE_ROOT`、`jianying_sdk/font_cache.py` 按 `JIANYING_FONT_CACHE_MANIFEST` 逐文件 SHA-256 校验；上游 `README.md:65` 注明未缓存字体需二次打开草稿 | 已支持（枚举 798 条 + 字体 ID 写入） | **项目已支持本地保存与证据守卫**；下载仍靠剪映 UI 触发，需扩展自动触发下载 |
| 视频效果 | **转场** `metadata/transition_meta.py::TransitionType`（453 条）、`TransitionMeta`、`video_segment.py::Transition`（`:300-340`）、`VideoSegment.add_transition`（`:639`） | 视频片段间切换效果 | 草稿 `transitions` 条目含 `resource_id`/`effect_id`/`md5`，`export_json` 注释「不导出path和request_id」（`:339`）；项目 `templates/fx_resource_library.json::transitions`（433 条）、`templates/sdk_resource_compatibility.json::categories.transition` | 已支持（元数据 + 草稿写入） | **需扩展**：`jy_common/resource_cache.py::ARCHIVE_SUBDIRS` 与 `jianying_resource_archive.py::KIND_SUBDIRS` 仅含 `flower`/`animation`，无转场缓存根与归档 |
| 视频效果 | **视频画面特效 / 人物特效** `metadata/video_scene_effect.py::VideoSceneEffectType`（1097 条）、`video_character_effect.py::VideoCharacterEffectType`（240 条）、`video_segment.py::VideoEffect`（`:179-241`）、`VideoSegment.add_effect`（`:533`） | 画面/人物叠加特效 | `EffectMeta(name,is_vip,resource_id,effect_id,md5,params)`；草稿 `materials.effects` 中 `type="video_effect"`/`"face_effect"`，`export_json` 注释「不导出path、request_id和algorithm_artifact_path」（`:240`）；项目 `templates/fx_resource_library.json::video_effects`（462 条 VIP）、交叉表 `video_effect` | 已支持（元数据 + 参数序列化） | **需扩展**：无特效缓存目录、无归档 kind、无 manifest 守卫 |
| 视频效果 | **滤镜** `metadata/filter_meta.py::FilterType`（1052 条）、`video_segment.py::Filter`（`:243-298`）、`VideoSegment.add_filter`（`:575`） | 画面调色滤镜与强度 | `EffectMeta` 含 `resource_id`/`effect_id`/`md5`；草稿 `materials.filters`（`type="filter"`），`export_json` 注释「不导出path和request_id」（`:297`）；上游 `README.md:49` 将滤镜列入剪映打开草稿时自动下载范围 | 已支持（元数据 + 强度写入） | **需扩展**：项目无滤镜资源库、缓存根与归档 |
| 贴纸 | **贴纸** `video_segment.py::StickerSegment`（`:726`）、`_script_file_template.py::inspect_material`（`:336-338`）、`DraftFolder.inspect_material` | 画面装饰贴纸 | 草稿 `materials.stickers`（19 位 `resource_id`）；`templates/sticker_template.json`（`sticker_by_keyword` 占位）；`scripts/backfill_sticker_library.py` 从样本草稿回填；交叉表 `sticker`；模块无贴纸元数据枚举（`backfill_sticker_library.py:5` 注明「pyJianYingDraft 不带贴纸元数据」），上游 README 也只能通过 `inspect_material` 提取 ID | 部分支持（仅按 `resource_id` 写入片段 + 从草稿打印 ID，无枚举） | **需扩展**：贴纸 ID 池回填 + 资源包缓存识别与归档 |
| 音频 | **背景音乐 BGM** `script_material.py::AudioMaterial`、`audio_segment.py::AudioSegment`（无云端枚举） | 剪映云音乐铺轨 | 草稿 `materials.audios[type=="music"]`（`music_id`、`path`）；剪映 `<JY_USER_DATA_DIR>/Cache/music/<hash>.mp3` 与 `.beat`；项目 `resource/bgms/{music_id}_{曲名}.mp3` + `bgm_info.json`、`runtime/jianying_music_library.local.jsonl` 的 `project_audio_path` | 部分支持（仅本地音频路径构造，无云音乐枚举） | **项目已支持缓存→项目持久保存**：`jy_common/jianying_bgm_harvest.py`、`scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py`、`POST /api/console/bgm/harvest`；仅复制已下载缓存，自动触发下载需扩展 |
| 音频 | **音频场景音 / 音色 / 声音成曲** `metadata/audio_scene_effect.py::AudioSceneEffectType`（85）、`tone_effect.py::ToneEffectType`（57）、`speech_to_song.py::SpeechToSongType`（6）、`audio_segment.py::AudioEffect`（`:21-73`）、`AudioSegment.add_effect` | 音频场景音、音色变换、声音成曲 | `EffectMeta` 含 `resource_id`/`effect_id`/`md5`；`AudioEffect.export_json()`（`:67-73`）只导出 `resource_id`、`type="audio_effect"`，无 `path`；上游 `README.md:39,631-633` 注明声音成曲在 5.9 不生效、10.8 生效 | 已支持（元数据 + 最小草稿结构导出） | **需扩展**：项目无对应资源库、缓存目录与归档 |
| 基础素材 | **本地视频 / 图片 / 音频素材** `local_materials.py::VideoMaterial`、`AudioMaterial`、`ImageMaterial` | 时间线基础媒体 | 本地文件路径；`pymediainfo` / `imageio` 探测时长与尺寸 | 已支持（本地文件读取） | 不适用下载归档（由用户本地文件提供） |
| 内置参数 | **蒙版 / 混合模式 / 色度抠图 / 背景填充** `metadata/mask_meta.py::MaskType`（6）、`mix_mode_meta.py::MixModeType`（10）、`video_segment.py::Mask`/`Chroma`/`BackgroundFilling`、`VideoSegment.add_mask`/`set_mix_mode`/`add_chroma`/`add_background_filling` | 画面几何与混合参数 | `MaskMeta`/`EffectMeta` 含 `resource_id`/`effect_id`/`md5`，但实际为内置参数，无独立下载资源包 | 已支持（参数序列化） | 无资源包可下载/保存 |

### 6.1 边界结论

`pyJianYingDraft` 对上述云端资源均只做到「元数据枚举 + 草稿 JSON 引用写入」，无一下载实现。项目侧真正落地的「剪映缓存 → 本地项目持久保存」只有三类：

1. 花字/动画（第18期 `archive_resources`，`KIND_SUBDIRS={"flower":"artistEffect","animation":"effect"}`）；
2. BGM（`resource/bgms/`）；
3. 字体（`resource/fonts/` + 证据守卫）。

除这三类外，其余资源类型要支持自动下载并归档，需同时补齐三段：

- **触发剪映端下载**（GUI 自动化或客户端缓存探测 + 打开草稿等待缓存落盘）；
- **缓存目录与 manifest 识别**（明确每类资源的剪映缓存根、目录结构与身份字段）；
- **`ARCHIVE_SUBDIRS` / `KIND_SUBDIRS` 及注册表 kind 扩展**（当前 `_REGISTRY_KEY_RE` 硬编码 `^(flower|animation):...`，需同步放宽并补冲突/安全校验）。

---

## 7. 核查依据文件索引

**GitHub 上游 `GuanYixuan/pyJianYingDraft` @ `1e22847`（0.3.1）**

- `README.md`、`pypi_readme.md`、`requirements.txt`、`setup.py`、`demo.py`、`assets/draft_meta_info.json`
- `pyJianYingDraft/`：`__init__.py`、`animation.py`、`text_segment.py`、`script_file.py`、`draft_folder.py`、`jianying_controller.py`、`_script_file_template.py`、`_script_file_segments.py`、`video_segment.py`、`audio_segment.py`、`script_material.py`、`local_materials.py`
- `pyJianYingDraft/metadata/`：`__init__.py`、`effect_meta.py`、`font_meta.py`、`filter_meta.py`、`transition_meta.py`、`text_intro.py`、`text_outro.py`、`text_loop.py`、`video_scene_effect.py`、`video_character_effect.py`、`video_intro.py`、`video_outro.py`、`video_group_animation.py`、`audio_scene_effect.py`、`tone_effect.py`、`speech_to_song.py`、`mask_meta.py`、`mix_mode_meta.py`

**项目侧**

- `vendor/pyJianYingDraft/sdk/PROVENANCE.md`、`vendor/pyJianYingDraft/metadata/`（旧版 AST 扫描源 6 文件）
- `scripts/build_resource_library.py`、`scripts/harvest_text_fx.py`、`scripts/backfill_sticker_library.py`、`scripts/harvest_jianying_music.py`、`scripts/backup_bgm_audio.py`
- `jy_common/jianying_resource_archive.py`、`jy_common/resource_cache.py`、`jy_common/cache_manifest.py`、`jy_common/jianying_bgm_harvest.py`、`jy_common/jianying_music_library.py`
- `jianying_sdk/font_cache.py`、`jianying_sdk/resource_registry.py`、`jianying_sdk/text_effect_adapter.py`、`jianying_sdk/text_animation_adapter.py`
- `web/api_console.py`、`web/jianying_resource_archive_service.py`
- `config.py`、`templates/sdk_resource_compatibility.json`、`templates/fx_resource_library.json`、`templates/text_resource_library.json`、`templates/text_bubble_resource_library.json`、`templates/sticker_template.json`
