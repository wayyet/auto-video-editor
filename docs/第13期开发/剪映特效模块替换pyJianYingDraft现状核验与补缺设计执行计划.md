# 剪映特效模块替换 pyJianYingDraft：现状核验与补缺设计执行计划

| 项 | 内容 |
|---|---|
| 项目 / 仓库 | kuaishou（自动剪辑视频）/ `github.com/wayyet/auto-video-editor` |
| 分支与基线 | `main`，HEAD `01b8bf2`，工作区干净。按你的要求**直接使用当前分支基线，没有重新拉取** |
| 编写日期 | 2026-12-03（初稿 2026-12-01；2026-12-02 重新核对；2026-12-03 按你的决策修订并重跑全部核对） |
| 遵循的约定 | 全部中文输出（`/chinese-outcome`）；写文件前先出《写文件计划》，等你回复后才落盘（这是 `/confirm-me` 的确认约定；该技能设置为只能由你手动触发，我无法调用它，所以按同样的步骤手工做了确认） |
| 本文性质 | 设计与执行计划（文档）。**本轮没有修改仓库任何文件，也没有提交（commit）** |
| 证据标签 | 【代码】读源码得到；【实测】在沙箱里真实运行得到；【推断】由证据推出、没有直接运行；【未验证】必须用剪映真机或外部资源才能确认 |

---

## 0. 先说清三件事（前提与假设）

1. **我对"历史对话"的理解（推断，你没有逐字确认，请纠正）**：你说的"视频剪辑项目设计文档"那段对话，我对应到项目记忆里的任务——在 `main` 里找出**转场、视频特效、AI 转场、字幕、花字、动画、贴纸素材、文字气泡**对应的工作流节点和功能模块，用开源库 `github.com/GuanYixuan/pyJianYingDraft`（下文简称"SDK"，一个用 Python 生成剪映草稿的库）替换，并写一份中文名的设计与执行计划 MD。
2. **附件位置**：对话里提到的《auto-video-editor_vs_pyJianYingDraft_剪映草稿特效分析与执行计划.md》在上传目录里没有，我在仓库 `docs/第10期开发/auto-video-editor_vs_pyJianYingDraft_剪映草稿特效分析与执行计划.md` 找到同名文件并作为参照。该文档的审查快照是 commit `fa6768ff7d201b211196c2fc97f12d1594919c8a`（2026-11-21）；从那个快照到 HEAD `01b8bf2` 之间，`main` 又新增了 27 个提交（含 2026-11-22 的 SDK 链转正），所以**本文所有代码位置都按 HEAD `01b8bf2` 重新核对过**（附录 B 有自动核对记录）。
3. **前提已变**：替换工作在 `main` 上**已经基本做完**（2026-11-22 的"SDK 链转正与 legacy 退役"，记录见 `docs/第10期开发/SDK链转正与legacy退役_执行记录_20261122.md`）。所以本文不再写"从零替换"，而是写"核验现状 + 补缺口"。

---

## 1. 结论先行

**一句话**：你列的功能里，转场、视频特效、字幕、花字、文字动画已经完整走 SDK；视频动画、文字气泡、贴纸"编译端就绪但产物端缺失"；AI 转场按设计不走 SDK（作为普通视频片段）。真正要做的是补 **6 个缺口（G1–G6）**，其中 4 项涉及产品取舍，你已回复决策 **D1=A、D2=B、D3=A、D4=B**（见 §11）；2 项（G2、G6）是纯加固，直接做。

### 1.1 九行现状（你列的 8 项，"动画"拆成文字/视频两行）

| 你列的功能 | 现状 | 对应缺口 |
|---|---|---|
| 转场 | 已走 SDK | G1、G2 |
| 视频特效 | 已走 SDK | G1、G2 |
| AI 转场 | 按设计不走 SDK（作为普通视频片段） | G1、G6 |
| 字幕 | 已走 SDK | — |
| 花字 | 已走 SDK，门禁严格，目前只有 1 个已验证花字 | S1 |
| 动画·文字 | 已走 SDK，只发射 1 个入场动画 | S1 |
| 动画·视频 | 仅编译端就绪，发射端写死为空 | G3 |
| 贴纸素材 | 已走 SDK，但资源库 4 条全是占位 | G5、S4 |
| 文字气泡 | 仅编译端就绪，没有发射、没有加载、没有数据 | G4 |

### 1.2 六个缺口

| 编号 | 一句话 | 类型 | 优先级 | 决策 |
|---|---|---|---|---|
| G1 | AI 转场片段两侧仍会再叠原生转场，视频特效也可能挂到 AI 片段上；既有文档没定策略 | 策略缺口（开启 AI 转场后才暴露） | P1 | D1 = A（已定） |
| G2 | 编译产生的降级记录，QA 只看得见"文字动画"一类；其余只在"素材桶为空"时才报 | 可观测性缺口 | P1 | 无需决策 |
| G3 | 视频动画发射端写死为空；SDK 又不限制动画时长（实测出现负起点） | 功能缺口 + 防护缺口 | P2 | D2 = B（已定） |
| G4 | 文字气泡只有 spec 字段和编译分支（资源库文件存在但 `bubbles` 为空），没有发射、没有加载、没有数据 | 功能缺口 | P2 | D3 = A（已定） |
| G5 | 贴纸库全占位；回填后"每条字幕都贴"（实测 10 条字幕 → 10 个贴纸） | 功能缺口 + 体验缺口 | P2 | D4 = B（已定：保持现状，不改代码） |
| G6 | AI 转场产物只校验时长/宽高/帧率，不校验编码/像素格式/容器（实测 VP9/WebM 通过） | 预防性加固 | P2 | 无需决策 |

次要项 S1–S4（文本动画池与重叠守卫、开场钩子重放、文档与代码不一致、贴纸降级计数口径漂移）见 §7。

### 1.3 你需要做的事

- 4 个决策你已回复：D1=A、D2=B、D3=A、D4=B。§8 的阶段已按这组决策排好：阶段 3（贴纸）取消，其余阶段照做。
- 之后按 §8 分阶段落地。**落地是另一轮工作**：本轮只交付设计与执行计划，不改代码。
- 剪映里实际渲染效果我在沙箱里验证不了（没有剪映客户端），§9 给了操作员（你）实机验收清单。

### 1.4 术语速查（后文反复用到）

- **DraftBuildSpec（草稿构建说明）**：各效果节点（node_09/10/11…）不再直接改草稿，只把"要加什么效果"写进草稿目录里的一个 JSON 旁路文件 `.autovideo_draft_build_spec.json`（中文稿、英文稿各一份）；最后由 node_11 里的 `compile_and_publish_draft` 一次性用 SDK 编译出草稿。
- **sidecar（旁路文件）**：放在主文件旁边的辅助文件，这里就是上面那个 spec JSON。
- **fail-closed（失败即关闭）**：出错就报错停下，不悄悄跳过。与之相对的 **降级（degrade）**：某条效果的资源不可用时，跳过这一条并记录原因，其余照常。
- **QA gate（交付前质检闸门）**：`join_before_delivery` 节点对 9 类"必需功能"逐类判 `passed / failed / degraded / not_applicable`，必需类别处于 failed/degraded 就阻断交付。
- **required（必需）**：用户在创建台勾选的"本次交付必须有"的功能；默认值见 `draft_ops/draft_integrity.py:912`。

---

## 2. 范围、方法与环境

### 2.1 范围

- 在范围内：你列的 8 项功能在 `main` 上的节点、模块、SDK 调用、资源库、QA 判定的**现状核验**，以及缺口的设计与执行计划。
- 不在范围内：剪映客户端渲染验证（沙箱没有剪映）；真实调用 AI 转场 Provider（需要付费 Key 与批准）；任何代码修改。

### 2.2 方法

1. 读源码并为每个结论记录 `文件:行号` 锚点（HEAD `01b8bf2`）。
2. 沙箱里真实运行 SDK 和仓库函数，做 6 组实验 E1–E6（§5；复现脚本在附录 A）。
3. 运行仓库相关单元测试。
4. 与既有设计文档交叉核对（`docs/第10期开发/`、`docs/第六期开发/`）。

### 2.3 环境与证据边界

| 项 | 值 |
|---|---|
| 沙箱系统 | Linux（不是你的 Windows 本机） |
| Python / 关键库 | Python 3.13.18；pydantic 2.13.5；pytest 9.1.1 |
| SDK | vendored（把第三方源码直接拷进仓库）pyJianYingDraft 0.3.1，commit `1e228479dda361e312e85f6037002346cf6dca9a`，路径 `vendor/pyJianYingDraft/sdk/pyJianYingDraft` |
| 仓库单测 | 17 个相关测试文件，**298 passed**（沙箱两次实测耗时 6.24s 和 8.26s，随机器负载浮动，以通过数为准；命令见 §8.0）；仓库 `pyproject.toml:48` 已设置 `addopts = "-q --strict-markers"`，所以命令里不要再加 `-q` |
| 仓库状态 | 全程只读：每次运行后 `git status --short` 都是 0 行 |
| 拉取记录 | 为查提交历史，早期执行过一次 `git fetch --depth=80 origin main`；HEAD 仍是 `01b8bf2`，没有换基线 |
| 剪映渲染 | 全部【未验证】（沙箱没有剪映 5.9.0.11632） |

---

## 3. 现状核验：功能 → 节点/模块 → SDK → 门禁 → QA

下面两张表回答"每个功能现在由谁决定、谁编译、凭什么会被拦、谁来质检"。行号都是 HEAD `01b8bf2` 的位置。

### 3.1 谁决定、写到哪

| 功能 | 决策/发射（文件 函数:行） | 写入的 spec 段 | 资源来源 |
|---|---|---|---|
| 转场 | `nodes/node_09_inject_fx.py` `_plan_fx_into`:202 → `_emit_fx_spec`:353 | `spec.transitions`（`TransitionSpec`，`jianying_sdk/spec.py:55`） | `templates/fx_template.json`（语义→转场池）、`templates/fx_resource_library.json`；兼容表 `templates/sdk_resource_compatibility.json` |
| 视频特效 | 同上 | `spec.video_effects`（`VideoEffectSpec`，`jianying_sdk/spec.py:68`） | `fx_template.json` 白名单 18 项，兼容表中全部 supported |
| AI 转场 | 生成：`nodes/storyline/node_generate_ai_transition.py`；插入时间线：`nodes/storyline/node_plan_timeline_ai_transition.py` `_materialize`:120 | `timeline.clips[].role="ai_transition"`（`TimelineClipSpec`，`jianying_sdk/spec.py:30`；编译前由 `jianying_sdk/timeline_extractor.py`:421-424 识别） | Provider（`STORYLINE_AI_TRANSITION_PROVIDER`，需要批准，见 G1/G6） |
| 字幕 | `nodes/node_08_add_subtitles.py`（中文）、`nodes/node_08b_add_subtitles_en.py`（英文） | `spec.subtitles`（`SubtitleSpec`，`jianying_sdk/spec.py:89`） | TTS / 翻译产物 |
| 花字 | `nodes/node_10_inject_text_fx.py` `apply_text_fx`:167 → `_emit_text_decoration_spec`:232；选取 `nodes/_text_flower.py` `select_text_flower`:131 | `spec.text_decorations[].text_effect`（`TextDecorationSpec`，`jianying_sdk/spec.py:129`） | `templates/text_flower_resource_library.json`（1 条：互动立体） |
| 文字动画 | 同 node_10：`_select_text_animations`:137、`_pick_intro_animation`:72 | `spec.text_decorations[].animations`（**只有 1 条入场 `in`**） | `templates/text_resource_library.json`（intro 78 条，已实证 2 条） |
| 视频动画 | `nodes/node_09_inject_fx.py:408` 写死 `video_animations=[]` | `spec.video_animations`（`VideoAnimationSpec`，`jianying_sdk/spec.py:78`）恒为空 | 无池配置 |
| 贴纸 | `nodes/node_11_inject_sticker.py` `_plan_stickers_for_spec`:44 → `_emit_sticker_spec`:100 | `spec.stickers`（`StickerSpec`，`jianying_sdk/spec.py:138`） | `templates/sticker_template.json`（4 条，全占位） |
| 文字气泡 | **无发射节点** | `spec.text_decorations[].text_bubble`（`jianying_sdk/spec.py:134`）从未被写入 | `templates/text_bubble_resource_library.json`（`bubbles: []`，且没有任何代码加载它） |

### 3.2 谁编译、怎么拦、谁质检

| 功能 | 编译函数 | SDK 调用 | 门禁（不满足就降级跳过并记录） | QA 类别 |
|---|---|---|---|---|
| 转场 | `_build_transitions`（`jianying_sdk/compiler.py:402`） | `left_seg.add_transition(member, duration=)`:451，挂在**前一段** | `resolve_transition(..., require_supported=True)`:427；边界越界守卫:421；SDK 对同段重复添加抛 ValueError → 降级 `sdk_rejected`:452-456 | `transitions`（默认 required，`draft_ops/draft_integrity.py:935`） |
| 视频特效 | `_build_video_effects`:462 | `segment.add_effect(member, params)`:489；强度钳制 0–100:488 | `resolve_video_effect(..., require_supported=True)`:479 | `video_effects`（不 required；只有"模糊特效/绑定孤儿"类问题） |
| AI 转场 | `_build_clips`:156（普通 `VideoSegment`） | 普通视频段，**不是** `TransitionType` | 无（见 G6） | 不单独计入（见 G1 联动） |
| 字幕 | `_build_subtitles`:293 | `jy.TextSegment(...)` | 时长 ≤ 0 跳过:306 | `subtitles_zh` / `subtitles_en`（默认 required） |
| 花字 | `_apply_text_decorations`:324，花字门禁:370-378 | `segment.add_effect(effect_id)`:377 | `effect_id == resource_id`，且验证状态 ∈ {`cache_verified`, `client_preview_verified`}，且兼容表为 `supported` | `draft_integrity` 类"花字结构"（`check_text_flowers`，`draft_ops/draft_integrity.py:179`） |
| 文字动画 | 同上:354-368 | `segment.add_animation(member, duration)`:364 | `resolve_text_animation(..., require_supported=True)`:355；入场/出场先于循环 | `text_animation`（默认 required，`draft_ops/draft_integrity.py:936`） |
| 视频动画 | `_build_video_animations`:494 | `segment.add_animation(member, duration)`:520 | `resolve_video_animation(..., require_supported=False)`:511（**不要求 supported，也不限制时长**） | 无 |
| 贴纸 | `_build_stickers`:534 | `jy.StickerSegment(resource_id, Timerange)`:565，落独立 sticker 轨 | `is_19_digit_resource_id`:551；时长 > 0:559 | `stickers`（默认**不** required，`draft_ops/draft_integrity.py:937`） |
| 文字气泡 | `_apply_text_decorations` 气泡门禁:386-398 | `segment.add_bubble(effect_id, resource_id)`:390 | 验证状态 ∈ {`cache_verified`, `client_preview_verified`}，否则降级 `unverified` | 无 |

**要点**：

- 流水线里，上表这九类效果的写入通道只有 `compile_and_publish_draft`（`jianying_sdk/pipeline.py:32`）。唯一例外是 node_09b 的开场钩子：它在编译**之后**做原生写入（`graph.py:696-701` 的注释解释了原因），见 S2。音频（音量淡入淡出等，如 `nodes/node_13_adjust_volume.py` 调用 `build_native_audio_fade_material`）不在本文范围，仍是原生写入。
- 所有"资源门禁"都是**降级**语义：单条资源不可用 → 跳过该条并写入 `spec.compile.last_result.degradations`，不会让整条流水线失败。

---

## 4. 数据流与约束

### 4.1 图的尾链（谁在什么时候写 spec、谁在什么时候编译）

来源：`graph.py:660-720`。

```text
中文线：node_08_add_subtitles → node_10_inject_text_fx → node_14_make_covers → node_15_localize_covers_en ┐
英文线：node_08 → fork_draft_for_english_branch → node_16a_translate_and_check                            │
        → node_08b_add_subtitles_en → node_10b_inject_text_fx_en ┐                                         │
        node_16a → node_17a_synthesize_english_tts ──────────────┴→ node_17_inject_english_tts ────────────┤
                                                                                                           ▼
[node_15, node_17] ──(列表边 = AND-join：两线都到才触发一次)──→ node_09_inject_fx（发射转场/视频特效 spec）
  → node_11_inject_sticker（发射贴纸 spec，并在此**统一用 SDK 编译**中英两份草稿）
  → node_09b_inject_opening_hook（编译后原生写入开场钩子）
  → node_12_human_add_bgm → node_13_adjust_volume → join_before_delivery（交付前 QA 闸门）
        ├─ 通过 → END
        ├─ 可自动修复 → delivery_qa_repair → 回到 join_before_delivery 复检
        └─ 无法修复/复检仍失败 → delivery_qa_failed → END（run.failed）
```

注：node_08/08b 发射字幕 spec，node_10/10b 发射文字装饰 spec，所以到 node_09 为止 spec 里已经有字幕和文字装饰。

### 4.2 六条硬约束（设计时不能违反）

| 编号 | 约束 | 依据 |
|---|---|---|
| A | 通过 `DraftFolder.load_template` 导入的轨道/片段（`ImportedMediaSegment`、`ImportedSegment`）**没有** `add_transition / add_effect / add_animation / add_bubble`，不能在已有草稿上"追加"效果，只能按 spec 整体重建 | 【实测】E2 |
| B | AI 转场 MP4 编译为**普通视频片段**（`TimelineClipSpec.role == "ai_transition"`），绝不伪装成 `TransitionType` | 【代码】`jianying_sdk/spec.py:30`；设计文档 `docs/第10期开发/auto-video-editor_pyJianYingDraft_效果模块迁移设计与执行计划.md:30` |
| C | SDK 的转场属于边界**左侧**（前一段）；同段重复添加抛 `ValueError`；末段添加 SDK 不拦 | 【实测】E2；编译器守卫 `jianying_sdk/compiler.py:421` |
| D | SDK 动画互斥规则：已有入场/出场时不能再加组合动画；同类型不能重复；文本的入场/出场必须先于循环 | 【实测】E2 |
| E | 文字气泡与花字在 JSON 里**都落在 `materials.effects`**（SDK 内部列表叫 `filters`，导出时键名是 `effects`），都由文本段的 `extra_material_refs` 引用 | 【实测】E2；`vendor/pyJianYingDraft/sdk/pyJianYingDraft/_script_file_segments.py:109-112` |
| F | 任何**人工添加的高级特征**（关键帧、蒙版、手工文字/贴纸/特效/滤镜轨、多视频轨、未识别的素材引用）会让编译被阻断并保留原草稿（`UnsupportedManualFeatureError`） | 【代码】`jianying_sdk/compiler.py:593-597`；`jianying_sdk/timeline_extractor.py:529-544` |

### 4.3 QA 判定口径（决定了"可见性"类设计只能怎么做）

- 问题严重度只有两级：`SEV_ERROR`、`SEV_WARNING`（`draft_ops/draft_integrity.py:44-45`）。
- 类别判定：`_append_issue`（`draft_ops/draft_integrity.py:1141-1147`）—— error 级 → 该类别 `failed`；warning 级且类别当前是 `passed` → `degraded`。
- 闸门：`gate_failed`（`draft_ops/draft_integrity.py:1351-1354`）= 任一 **required** 类别处于 `failed` 或 `degraded`。
- **推论**：对 required 类别，**任何问题条目（包括 warning）都会阻断交付**。因此"让人看到但不阻断"的信息只能放在类别的 `counts` / `note` 字段里，不能走问题条目。`counts`/`note` 会被带进 `delivery.qa` 事件（`nodes/node_join_before_delivery.py` 的 `_categories_digest`）。
- 默认 required：转场、文字动画、字幕中英文、音量淡入淡出为 True；贴纸、BGM 为 False；配音中英文取决于环境变量 `TTS_BACKEND`（取 `firered` 或 `jianying` 时为 True）（`draft_ops/draft_integrity.py:929-939`，取值逻辑在 `:927-928`）。

### 4.4 失败语义

- 节点发射 spec 失败 → 抛异常，整条任务 fail-closed（不留"缺效果"的草稿）。
- 编译失败 → 保留编译前的草稿快照并写 `error_log`（`nodes/node_11_inject_sticker.py:153-164`）。
- 指纹未变 → 跳过重编译，并且**不回写** `spec.compile`，所以上一次编译回执（含 `counts`、`degradations`）原样保留（`jianying_sdk/pipeline.py:98-103`）。
- QA 修复节点对已判定缺失的构建块用 `force_rebuild=True` 强制重编译（`nodes/node_delivery_qa_repair.py:76`），重编译会抹掉开场钩子，随后由 `_replay_hooks_for_compiled`（`nodes/node_delivery_qa_repair.py:230`）重放。

---

## 5. 实测结果（沙箱，Linux，vendored SDK 0.3.1）

所有实验的复现脚本在附录 A。我在沙箱（Linux）里的运行方式是"在仓库根目录用 `python3 -I`"，你在 Windows PowerShell 下的写法见附录 A；脚本只读仓库、临时文件写系统临时目录。

| 编号 | 实验 | 一句话结果 | 用在 |
|---|---|---|---|
| E1 | SDK 能否在沙箱导入 | 装好固定依赖（pymediainfo、imageio、uiautomation）后可导入 | 证明沙箱能复现 SDK 行为 |
| E2 | SDK 能力与边界 | 见 5.1 | §4.2 约束、G3、G4、G5 |
| E3 | node_09 是否感知 AI 转场片段 | **不感知**：AI 片段两侧边界都被分配了原生转场 | G1 |
| E4 | 贴纸库回填后的行为 | 10 条字幕 → 10 个贴纸 | G5 |
| E5 | AI 转场产物校验接受什么编码 | VP9/WebM 照样通过，返回值里没有编码信息 | G6 |
| E6 | 视频动画元数据统计 | 见 5.2 | G3 |

### 5.1 E2 明细

| 检查项 | 实测结果 |
|---|---|
| 枚举规模 | TransitionType 453、VideoSceneEffectType 1097、VideoCharacterEffectType 240、IntroType 155、OutroType 124、GroupAnimationType 123、TextIntro 145、TextLoopAnim 93、TextOutro 97；与 `templates/sdk_resource_compatibility.json` 的 `sdk_enum_sizes` **完全一致** |
| 转场归属 | 转场素材 id 绑在第 1 段（前段）上，第 2 段上没有 |
| 重复转场 | 同一段再加转场 → `ValueError: 当前片段已有转场, 不能再添加新的转场` |
| 末段转场 | SDK **不拦截**（最后一段也绑上了转场）→ 必须靠编译器守卫 |
| 视频特效强度 | 传入 `[50.0]` → 素材 `adjust_params` 值为 `[0.5, 1.0]`（第 1 个参数 50.0 换算成 0.5，未传的第 2 个参数为 1.0）；传入参数过多 → `ValueError` |
| 视频动画时长 | 入场动画 10 秒加到 4 秒片段：`("in", 0, 10000000)`；出场动画 10 秒加到 3 秒片段：`("out", -7000000, 10000000)`。**SDK 不做任何钳制，出场动画起点变成负数** |
| 视频动画互斥 | 已有入场再加组合动画 → `ValueError`；重复入场 → `ValueError` |
| 文本动画 | 2 秒字幕加入场+出场+循环：入场 (0, 0.5s)、出场 (1.5s, 0.5s)、循环 (0, 1.5s)；0.4 秒字幕加入场+出场：两者都是 (0, 0.4s)，**完全重叠**（SDK 把动画时长钳到片段时长）；循环先于入场 → `ValueError` |
| 气泡与花字 | 气泡 `type: text_shape`（`effect_id` 与 `resource_id` 分开传，无 `source_platform`）；花字 `type: text_effect`（`source_platform: 1`，`effect_id == resource_id`）；二者都在 `materials.effects`，都被文本段引用；JSON 里没有 `materials.filters` 键 |
| 贴纸素材 | 最简 5 键：`id`、`resource_id`、`sticker_id`、`source_platform: 1`、`type: "sticker"` |
| 模板导入 | 导入的视频段 `ImportedMediaSegment`、文本段 `ImportedSegment` 都没有 `add_transition / add_effect / add_animation / add_bubble` |

### 5.2 E3–E6 明细

- **E3**：合成草稿 [主镜头 5s, AI 转场片段 3s, 主镜头 4s]，`_plan_fx_into` 得到 2 个边界、**2 个都分配了原生转场**（边界 0「叠加」、边界 1「色彩溶解」），视频特效挂在第 0 段和第 2 段。注意：实验里 AI 片段的素材名是合成的 `ai_tr_clip_0001_clip_0002`，生产命名是 `transition_NNNN`（`nodes/storyline/node_plan_timeline_ai_transition.py:230`）；`_plan_fx_into` 只看片段位置与时长，不读素材名，结论不受命名影响。
- **E4**：用 4 个 19 位 ID 的临时模板（赞/加油/惊喜/默认）加 10 条字幕：10 条全部命中，计划 10 个贴纸（「默认」8 个、「赞」1 个、「加油」1 个）。原因见 G5。
- **E5**：用 ffmpeg 生成 VP9 编码的 WebM（270×480、30fps、2 秒），`describe_video_file` 正常返回 `duration_ms=2000、width=270、height=480、fps=30.0`；返回字段里没有编码、像素格式、容器信息。
- **E6**：视频动画元数据统计如下。

| 类型 | 总数 | 免费 | VIP | 免费条目的常见默认时长 |
|---|---|---|---|---|
| IntroType（入场） | 155 | 38 | 117 | 0.5 秒（32/38 条） |
| OutroType（出场） | 124 | 21 | 103 | 0.5 秒（13/21 条） |
| GroupAnimationType（组合） | 123 | 107 | 16 | 0.5 秒（107/107 条） |

免费条目全部带 `md5`（剪映本地缓存目录用 `effect_id/md5` 定位资源包）。

### 5.3 仓库单测

17 个相关测试文件 **298 passed**（沙箱两次实测耗时 6.24s 和 8.26s；SDK 阶段 1–7、node_09/09b/10/11、花字、交付 QA、AI 转场抽帧、贴纸回填脚本等；完整命令见 §8.0）。

---

## 6. 缺口设计（G1–G6）

每个缺口按"现象与证据 → 影响 → 设计 → 测试 → 验收与回滚 → 备选（需决策的）"写。"新增(拟)"表示这个文件/函数/配置项现在不存在，是设计里要新建的。

### G1　AI 转场与原生转场/视频特效的叠加策略（策略缺口，对应 D1）

**现象与证据**

- 【代码】`nodes/node_09_inject_fx.py` 和 `jy_common/template_library.py` 里没有任何 `ai_transition` 字样（对这两个文件 grep 核对，忽略大小写）。
- 【代码】`_plan_fx_into`（`nodes/node_09_inject_fx.py:202`）对草稿**全部**视频段之间的边界分配转场；视频特效的挂载位 `_effect_segment_positions`（`nodes/node_09_inject_fx.py:170`）也按**全部**段数计算。
- 【代码】AI 片段由 `_materialize`（`nodes/storyline/node_plan_timeline_ai_transition.py:120`）插在"前一段之后、后一段之前"，片段 id 为 `transition_NNNN`，并带 `ai_transition_pair`（形如 `clip_0001->clip_0003`，`nodes/storyline/node_plan_timeline_ai_transition.py:228-241`）。
- 【代码】转场语义来自相邻 clip 的 `transition_out / transition_in`（`nodes/node_09_inject_fx.py:71` 的 `_boundary_semantics_plan`）；AI clip 没有这两个字段，语义为空，回落 `pool_gentle`。
- 【实测】E3：[主镜头, AI 片段, 主镜头] → 两个边界都分配了原生转场（「叠加」「色彩溶解」）。
- 【代码】触发条件：默认配置**不会**真实生成 AI 片段——需要同时配置 `STORYLINE_AI_TRANSITION_PROVIDER=minimax` 并批准（`STORYLINE_AI_TRANSITION_APPROVED=true`，`config.py:395`、`config.py:398`）；覆盖范围默认 `group_boundaries`（`config.py:405`，只在相邻 group 边界生成，AI 邻接边界只占少数）。所以 G1 是"开启 AI 转场之后才暴露"的潜在缺口。
- 【既有文档口径】三处说法不一致，**没有定论**：
  - `docs/第10期开发/auto-video-editor_pyJianYingDraft_效果模块迁移设计与执行计划.md:573`："AI 转场视频片段之间仍可按需要应用普通原生转场，但这属于两个独立效果，不得互相替代。"
  - `docs/第10期开发/auto-video-editor_效果工作流与_pyJianYingDraft_对比设计执行计划.md:477`：把"评估 AI 转场和原生转场混用策略"列为待办。
  - `docs/第六期开发/auto-video-editor_转场特效直接使用剪映官方资源库_分析与实施计划_20261117.md:83`："AI 转场链 … 与原生转场通道互不干扰"。
  - 所以这是**策略没定**，不是代码 bug，需要你拍板（D1；你已选 A）。

**影响**【推断】

AI 片段的首帧取自前一段末帧附近、末帧取自后一段首帧附近（抽帧 `extract_frame` 的 `position="end"` 会回退一帧，`storyline_capabilities/ai_transition_media.py:47-72`），本意是"无缝衔接"。在它两侧再叠位移/缩放类原生转场（`pool_slide`、`pool_zoom`、`pool_whip`），会在本应无缝的地方出现可见位移；同时原生转场时长按相邻两段较短者钳制（`jianying_sdk/compiler.py:437-442`），AI 片段通常很短，转场会占掉它很大比例。具体观感【未验证】，需剪映渲染。

**设计（你已选定方案 A：AI 邻接边界不挂原生转场，AI 片段不挂视频特效，QA 把 AI 转场计入"转场已达成"）**

1. `nodes/node_09_inject_fx.py`
   - 新增 `_ai_segment_flags(segments, draft, state) -> list[bool]`，与 `segments`（已按时间排序的视频段）逐段对齐：
     - 计划来源与 `_boundary_semantics_plan`（:71）同款：先 `effective_canonical_plan(state)`，若来源是 `PLAN_SOURCE_FINAL_INVALID` 则回落 `state.get("storyline_plan")`（两者本文件 :47-51 已导入）；
     - `ai_clip_ids = {str(c["clip_id"]) for c in plan["clips"] if isinstance(c, dict) and c.get("ai_transition_pair")}`；
     - 段的 clip_id 沿用 `_emit_fx_spec`（:353）内 `_clip_id_of` 的规则：素材 `material_name` 优先，退回段 `id`；legacy 原生草稿里 `material_name` 就是 `clip_id`（`storyline/mapper.py:99`）；
     - 计划缺失/不可用 → 返回全 `False`（行为与现状一致，不报错）。
   - `_plan_fx_into`（:202）新增可选参数 `ai_flags: Sequence[bool] | None = None`：
     - 转场：边界 i 若 `ai_flags[i] or ai_flags[i + 1]` → 跳过，`summary["transitions_skipped_ai"] += 1`；
     - 视频特效：先取非 AI 段下标 `main_idx = [k for k, f in enumerate(ai_flags) if not f]`，在 `len(main_idx)` 上套用原公式 `_effect_segment_positions`，再映射回 `main_idx`；
     - 开场加强（`opening_boost`，边界 0 强制 whip）：边界 0 若 AI 邻接 → 不生效，`summary["opening_boost_skipped_ai"] = True` 并追加 warning；
     - all-cut 保底（:261-267，全部硬切时边界 0 回退 fade）：改为作用于**第一个非 AI 邻接边界**；不存在这样的边界则不触发（此时由下面第 2 条的 QA 联动保证 required 转场被 AI 片段满足）。
   - `inject_fx`（:416）在调用 `_plan_fx_into` 前计算 `ai_flags` 并传入；新增的 summary 键写进 `status_log` 标签（如 `node_09_fx_ai_skipped:<条数>`）。
   - 开关：`config.py` 新增(拟) `FX_SKIP_AI_ADJACENT: bool`，环境变量同名，默认 `true`，写法与 `STORYLINE_ENABLE_AI_TRANSITION`（`config.py:383`）相同；设为 `0` / `false` = 恢复现状。
2. `nodes/node_join_before_delivery.py`（**必须同做**，否则 required 转场会被误判失败）
   - 现状：`transitions == 0 and "transitions" not in skip_missing` 就报"转场缺失"（`nodes/node_join_before_delivery.py:105-109`）。若 AI 邻接边界被全部跳过且没有别的边界（例如只有 2 个主镜头 + 1 个 AI 片段），原生转场为 0，必需转场会被误判为缺失。
   - `_tail_chain_structured`（:76）新增参数 `ai_transition_count: int = 0`，判定改为 `transitions + ai_transition_count == 0`。
   - `ai_transition_count` 由 `join_before_delivery` 从 spec sidecar 取：`draft_ops/draft_integrity.py` 的 `_load_compiled_spec`（:1001）读 spec，数 `spec.timeline.clips` 中 `role == "ai_transition"` 的条数；读取失败按 0。
3. `draft_ops/draft_integrity.py` `build_qa_categories`（:1104）的转场块（:1257-1269）：`counts` 增加 `{"native": n, "ai": m}`（走 G2 的 counts 通道，不改状态）。

**测试**

新增(拟) `tests/unit/test_node_09_ai_adjacent.py`，并扩 `tests/unit/test_node_join_before_delivery.py`：

1. [主, AI, 主] → 0 条转场，`transitions_skipped_ai == 2`；
2. [主, 主, AI, 主, 主] → 只有边界 0、3 有转场；
3. 视频特效挂载位不落在 AI 片段上；
4. 计划缺失 → 与现状一致（回归）；
5. 开场加强 + 边界 0 AI 邻接 → `opening_boost_skipped_ai == True`；
6. QA：required 转场 + 只有 AI 转场（原生 0）→ `transitions` 类别 `passed`，`counts == {"native": 0, "ai": 1}`；
7. `FX_SKIP_AI_ADJACENT=false` → 与现状一致。

**验收与回滚**

- 验收：上述单测通过；`tests/unit/test_node_09_inject_fx.py` 回归全绿；实机检查 AI 片段两侧没有原生转场（§9 C-1）。
- 回滚：环境变量 `FX_SKIP_AI_ADJACENT=0`（PowerShell：`$env:FX_SKIP_AI_ADJACENT = "0"`，重启服务生效）；或 `git revert` 对应提交。
- 工作量：node_09 约 +40 行；join 约 +15 行；draft_integrity 约 +5 行；测试约 +120 行。

**备选（供 D1）**：A 如上；B 只禁止 AI 片段挂视频特效，转场保持现状（约 +15 行，不需要 QA 联动）；C 保持现状（0 代码），把"AI 片段两侧叠原生转场"写进运维文档作为已知行为。

**已决策：D1 = A**（AI 片段两侧不挂原生转场、AI 片段不挂视频特效、QA 把 AI 转场计入"转场已达成"），按上面的设计做，排在 §8 阶段 2。

---

### G2　编译降级记录对 QA 不可见（可观测性缺口，无需决策）

**现象与证据**

- 【代码】编译时每个降级条目带 `kind`：`transition`、`video_effect`、`video_animation`、`sticker`、`text_decoration`、`text_animation`、`text_flower`、`text_bubble`（`jianying_sdk/compiler.py:324-399`、`:402-571`）；汇总在 `compile_spec`（`jianying_sdk/compiler.py:606`、`:653-659`），回执在 `jianying_sdk/pipeline.py:139-151` 构造，由 `_record_compile_result`（`jianying_sdk/pipeline.py:152` 调用、`:157-165` 定义）写入 `spec.compile.last_result`。
- 【代码】QA 只读取 `kind == "text_animation"` 这一种（`draft_ops/draft_integrity.py:1041` 的 `_text_animation_state_from_spec`，`:1271-1300` 的使用）。
- 【代码】转场只在素材桶为空时才报"缺失"（`nodes/node_join_before_delivery.py:105-109`）；个别边界降级（如抽中兼容表里状态为 `unsupported_missing_in_sdk` 的 2 个转场，降级原因记为 `unsupported_missing_in_sdk_or_unverified`；SDK 拒绝，原因以 `sdk_rejected` 开头；边界越界，原因 `boundary_out_of_range`）完全不可见。视频特效类别没有任何编译计数；贴纸的编译期降级 `placeholder_or_invalid_resource_id` 也不可见。
- 【约束】§4.3：required 类别里的任何问题条目都会阻断交付，所以不能用问题条目表达"可见但不阻断"。
- 【影响】运维看不到"计划 10 个转场、实际应用 7 个"这类部分失败，只能手工翻 spec JSON。

**设计**

1. `draft_ops/draft_integrity.py` 新增(拟) `_compile_digest(draft_dir: str | None) -> dict | None`：用 `_load_compiled_spec`（:1001）取 spec（仅编译成功态返回），读 `spec.compile.last_result`，返回

   ```python
   {
       "applied": {"transitions": n, "video_effects": n, "video_animations": n,
                   "stickers": n, "text_decorations": n},          # 来自 last_result["counts"] 的 *_applied
       "planned": {"transitions": len(spec.transitions), "video_effects": len(spec.video_effects),
                   "video_animations": len(spec.video_animations), "stickers": len(spec.stickers)},
       "degraded_by_kind": {"transition": 2, "sticker": 1},          # 来自 last_result["degradations"] 按 kind 计数
   }
   ```

2. `build_qa_categories`（:1104）在 `transitions`（:1257-1269）、`stickers`（:1302-1325）两个现有块里，以及新增的 `video_effects` 小块里，把对应键并入 `categories[key]["counts"]`；有降级时写 `note = "编译降级 N 项（详见 spec.compile.last_result.degradations）"`。**不调用 `_append_issue`、不改 `status`、不改 `gate_failed`**。`text_animation` 已有同类 counts（`:1286-1291`），保持不变。

**测试**（新增(拟) `tests/unit/test_qa_compile_degradation_visibility.py`）

1. spec sidecar 里 `last_result.status = "compiled"`、`degradations = [{"kind": "transition", ...}]` → `transitions` 类别 `status` 不变，`counts` 含降级数，`note` 出现；
2. required 转场 + 部分降级 → `gate_failed` 仍为 `False`；
3. 无 spec / 编译未成功 → 与现状一致（`_compile_digest` 返回 `None`）。

**验收与回滚**：新增单测通过；`tests/unit/test_draft_integrity.py`、`tests/unit/test_node_join_before_delivery.py` 回归全绿；`delivery.qa` 事件的 `categories` 摘要里出现新增 counts。回滚 = `git revert`（只加字段，没有状态迁移）。工作量：约 +60 行，测试约 +80 行。

---

### G3　视频动画：发射端缺失 + SDK 不限制时长（功能缺口 + 防护缺口，对应 D2）

**现象与证据**

- 【代码】发射端写死为空：`nodes/node_09_inject_fx.py:408` 是 `video_animations=[]`，注释写"视频动画池待操作员 GUI 实证（编译机制已就绪）"。
- 【代码】编译端已就绪：`_build_video_animations`（`jianying_sdk/compiler.py:494`）；资源解析 `resolve_video_animation(..., require_supported=False)`（:511）——与文字动画的 `require_supported=True` 不同，不要求兼容表 supported；时长原样透传（:520-523，`int(anim.duration_us) if anim.duration_us else None`）。
- 【实测】E2：SDK 不钳制，出场动画 10 秒加到 3 秒片段 → 起点 −7000000（负数）。将来发射端启用而没有防护，可能产出非法草稿。
- 【代码】`templates/fx_template.json` 的顶层键里没有视频动画池（只有 `transition_semantic_map`、`transition_pools`、`video_effects`、`transition_excluded` 等）。
- 【实测】E6：入场 155（免费 38）、出场 124（免费 21）、组合 123（免费 107），免费条目常见默认时长 0.5 秒，全部带 `md5`。

**设计（分两步；第 1 步无决策依赖）**

- **G3a 编译端防护（建议随阶段 1 做）**：`_build_video_animations`（`jianying_sdk/compiler.py:494`）现在只拿到 `seg_by_clip_id`，需要同时传入 `clip_by_id`（取 `target_duration_us`）。三条钳制：
  1. `duration = min(请求时长 或 SDK 默认时长, 片段时长)`；
  2. 同一片段已应用入场（`in`）时，出场（`out`）时长 ≤ `片段时长 − 入场时长`；
  3. 结果 ≤ 0 → 降级 `{"kind": "video_animation", "reason": "exceeds_segment"}`，不调用 SDK。
  测试：扩 `tests/unit/test_jianying_sdk_phase5.py`——出场 10 秒/片段 3 秒 → 被钳到 ≤ 3 秒且起点 ≥ 0。
- **G3b 发射端（D2 = B，已定）**：`nodes/node_09_inject_fx.py` 新增(拟) `_plan_video_animations(segments, ai_flags, template_lib, job_id)`：
  - 只给**非 AI 的主镜头**挂入场动画，位置建议"首段 + 每个 group 的首段"（避免满屏动画）；
  - 资源来自 `templates/fx_template.json` 新增(拟)段 `video_animations`，按 `sha256(job_id|段下标)` 确定性轮换（与转场池同款），只用免费且带 `md5` 的条目；
  - 资源验证状态沿用文字动画口径：只有 `verified=true`（只能由剪映 GUI 实证授予）的条目才会被发射端选用（对照 `nodes/node_10_inject_text_fx.py` 的 `_intro_usable`）；
  - `_emit_fx_spec`（:353）把结果交给 `replace_spec_sections(video_animations=...)`，替换 :408 的空列表。
  - 剪映 5.9.0.11632 里能否正常渲染这些动画【未验证】，必须先由操作员实证（§9 C-4）。

**备选（供 D2）**：A 只做 G3a 防护，不启用发射（视觉零变化、风险最低，为以后铺路）；B G3a + G3b（需你先实证 ≥ 3 个免费入场动画）；C 都不做（接受视频动画永远为空）。

**已决策：D2 = B**（G3a 防护 + G3b 发射入场动画）。G3a 随 §8 阶段 1 做，G3b 是 §8 阶段 5；G3b 的前提是你先在剪映里实证至少 3 个免费入场动画（§9 C-4）——没有实证条目时发射端什么都不挂，视频动画仍为空，不会产出未验证的资源。

**验收与回滚**：G3a 单测通过且 `tests/unit/test_jianying_sdk_phase5.py` 全绿；G3b 另需实机验收（§9 C-4）。回滚：G3a `git revert`；G3b 池里 `verified=false` 即停用，无需改代码。

---

### G4　文字气泡：没有发射、没有加载、没有数据（功能缺口，对应 D3）

**现象与证据**

- 【代码】Python 代码里（排除 `tests`、`docs`、`vendor`、`.venv`），`bubble` 只出现在 `jianying_sdk/spec.py:134`（字段）、`jianying_sdk/compiler.py:386-398`（编译分支）和 `jianying_sdk/compiler.py:297`（一句注释）；没有任何节点写入它。测试里提到 `bubble` 的只有 `tests/unit/test_jianying_sdk_phase4.py`。
- 【代码】资源库 `templates/text_bubble_resource_library.json`：`"bubbles": []`、`"_reverse_engineering_pending": true`，且没有任何 Python 代码引用这个文件名（只有 `README.md` 与 `docs/` 下的设计文档提到它）；`load_resource_libraries`（`jy_common/template_library.py:330`）只有 `fx_template / fx_resource / text_resource / text_flower_resource` 四个参数。
- 【代码】编译门禁已就绪：验证状态 ∈ {`cache_verified`, `client_preview_verified`} 才 `add_bubble(effect_id, resource_id)`（`jianying_sdk/compiler.py:389-390`），否则降级 `unverified`；单测在 `tests/unit/test_jianying_sdk_phase4.py`。
- 【实测】E2：气泡的 `effect_id` 与 `resource_id` 是**两个不同的 ID**，必须分别记录。

**设计（D3 = A，已定）**

1. **数据（操作员）**：按 `templates/text_bubble_resource_library.json` 里 `_reverse_engineering_steps` 的 5 步，在剪映 5.9.0.11632 里给文本手工挂气泡 → 保存 → diff 草稿 → 提取 `effect_id` 与 `resource_id` → 回填 `bubbles[]`（含 `name / effect_id / resource_id / verification / 剪映版本 / 验证草稿 id`）。至少采 3 条不同样式。**禁止猜 ID**（库文件 `_comment` 明确禁止）。
2. **加载**：`jy_common/template_library.py:330` 的 `load_resource_libraries` 新增第 5 个可选参数 `text_bubble_resource`，`TemplateLibrary` 新增(拟) `list_text_bubbles()`（仿 `text_flower_resource` 的接入方式；不传 = 空库，已有调用不变）。
3. **选取**：新增(拟) `nodes/_text_bubble.py`，仿 `nodes/_text_flower.py`（`flower_entry_status`:40、`_pick_flower`:70、`select_text_flower`:131）；确定性轮换 seed = `sha256(job_id|"text_bubble_pool")`，中英文草稿选同一个。
4. **发射**：`nodes/node_10_inject_text_fx.py` 的 `_emit_text_decoration_spec`（:232）给 `TextDecorationSpec` 增加 `text_bubble=ResourceRef(effect_id, resource_id, name, verification=<库条目的真实验证状态>)`。**不要照搬花字处写死的 `verification="cache_verified"`**（`nodes/node_10_inject_text_fx.py:276-281`）——气泡的编译门禁恰恰靠这个字段拦截未验证资源。
5. **开关**：`config.py` 新增(拟) `TEXT_BUBBLE_ENABLED: bool`，默认 `false`，写法同 `TEXT_FLOWER_ENABLED`（`config.py:515`）；库为空或没有可用条目时恒不发射（不报错）。
6. **与花字的关系**：实测二者都落在 `materials.effects`，同一文本段可同时挂载；叠加后的渲染效果【未验证】，建议默认**互斥**（启用气泡时跳过花字），实机验证通过后再放开。
7. **QA**：不新增类别；气泡降级通过 G2 的 counts/note 可见。

**测试**：新增(拟) `tests/unit/test_node_text_bubble.py`（选取、轮换、验证状态过滤、开关）；扩 `tests/unit/test_node_10_inject_text_fx.py`（发射的 `text_bubble` 字段与验证状态透传）。

**备选（供 D3）**：A 立项做全套、默认关闭（你采集数据的同时，代码部分用假库并行做单测）；B 暂缓，只在 backlog 登记（0 改动）；C 删除 spec/编译器里的气泡死代码（`jianying_sdk/spec.py:134`、`jianying_sdk/compiler.py:386-398`）。

**已决策：D3 = A**（文字气泡立项做、默认关闭）。排在 §8 阶段 4；前提是你先采集至少 3 条气泡 ID（§9 C-3），采集期间代码部分用假库并行写单测。

**验收与回滚**：单测通过；实机验收见 §9 C-3。回滚：`TEXT_BUBBLE_ENABLED=false` 即停用；或 `git revert`。

---

### G5　贴纸：库全是占位，回填后"每条字幕都贴"（功能缺口 + 体验缺口，对应 D4）

**现象与证据**

- 【代码】`templates/sticker_template.json` 4 条全是占位（`PLACEHOLDER_STICKER_THUMBS_UP / FIGHT / SURPRISE / DEFAULT`，对应 赞/加油/惊喜/默认），`_reverse_engineering_pending: true`；兼容表 `sticker` 类 4 条全是 `unsupported_placeholder`。
- 【代码】控制台守卫：`web/api_console.py:159` 的 `_sticker_library_ready`（要求 `_reverse_engineering_pending` 为假且 `sticker_by_keyword` 全部值是 19 位数字）；`web/api_console.py:350` 在库未就绪时拒绝 `required_features.stickers`。
- 【代码】node_11 对**每条**字幕调用 `resolve_sticker_resource_id(display_text)`（`nodes/node_11_inject_sticker.py:72`）；解析器先按关键词（长键优先）子串匹配（`jy_common/sticker_resolver.py:47-49`），**未命中时回落到"默认"**（`jy_common/sticker_resolver.py:52`）。
- 【实测】E4：回填后 10 条字幕 → 10 个贴纸（「默认」8、「赞」1、「加油」1）。
- 【代码】贴纸时长 = 字幕时长（`nodes/node_11_inject_sticker.py:93`）；`StickerSpec`（`jianying_sdk/spec.py:138`）没有位置/缩放字段，而 SDK 的 `StickerSegment` 支持 `clip_settings`（`vendor/pyJianYingDraft/sdk/pyJianYingDraft/video_segment.py:732`；`ClipSettings` 字段 `alpha / rotation / scale_x / scale_y / transform_x / transform_y` 等见 `vendor/pyJianYingDraft/sdk/pyJianYingDraft/segment.py:127`）。所以现在贴纸只能默认居中【推断】，可能遮挡人物或字幕【未验证】。

**设计（这是 D4 的 A 方案。你选了 B，所以本节设计不落地，只作为将来改选 A 时的参考）**

1. **频控**（`nodes/node_11_inject_sticker.py` 的 `_plan_stickers_for_spec`:44，纯计算）：
   - `config.py` 新增(拟) 3 个配置（写法同 `config.py:383`）：`STICKER_MAX_COUNT`（单条成片最多几个，推荐起点 8）、`STICKER_MIN_GAP_S`（相邻贴纸最小间隔秒，推荐起点 6）、`STICKER_DEFAULT_FALLBACK`（未命中关键词是否回落"默认"，推荐 `false`）。**这些数字只是起点**，要用实机观感调整。
   - `resolve_sticker_resource_id`（`jy_common/sticker_resolver.py:23`）新增参数 `allow_default: bool = True`（默认保持旧行为），node_11 传 `allow_default=STICKER_DEFAULT_FALLBACK`。
   - 规划顺序：按字幕时间序，命中关键词 → 距上一个已选贴纸 ≥ `STICKER_MIN_GAP_S` → 已选总数 < `STICKER_MAX_COUNT`，才收入。
   - 贴纸时长：`min(字幕时长, 2.0 秒)`；字幕短于 0.8 秒的跳过（避免一闪而过）。两个数字同为推荐起点。
   - 零命中兜底：仅当 `required_features.stickers` 为真且最终 0 个时，在第 1 条非钩子字幕处放 1 个"默认"贴纸（避免 required 却 0 个 → QA failed）；非 required 不兜底。
2. **位置**：`StickerSpec` 新增可选字段 `clip_settings: dict | None`（键 `transform_x / transform_y / scale_x / scale_y`），`_build_stickers`（`jianying_sdk/compiler.py:534`）构造 `jy.StickerSegment(..., clip_settings=jy.ClipSettings(**clip_settings))`。默认放画面右上方、缩小到约一半（SDK 位移单位是"半个画布"，`transform_x / transform_y` 取正向值），避开底部字幕区；具体数值【未验证】，需实机调。
3. **回填流程（操作员，不写代码）**：见 §9 C-5，命令格式（先 dry-run，不带 `--apply` 只列条目不写文件）：

   ```powershell
   .\.venv\Scripts\python.exe scripts\backfill_sticker_library.py --draft-dir "<样本草稿目录>" --map "<贴纸素材名1>=赞" --map "<贴纸素材名2>=加油" --map "<贴纸素材名3>=惊喜" --map "<贴纸素材名4>=默认"
   ```

   `--map` 的格式是"贴纸素材名=模板关键词"，可重复多次，关键词里必须含"默认"；运行前要先**完全退出剪映**；确认条目无误后在命令末尾加 `--apply` 才会写 `templates/sticker_template.json`。
4. **联动**：修复 QA 读取贴纸降级计数的口径漂移（见 S4）。

**测试**：扩 `tests/unit/test_node_11_inject_sticker.py`（间隔/上限/默认回落关闭/零命中兜底）、`tests/unit/test_jianying_sdk_phase6.py`（`clip_settings` 透传）。

**备选（供 D4）**：A 关键词命中 + 频控 + required 零命中兜底 1 个（需操作员先回填真实贴纸 ID）；B 保持"每条字幕都贴"（0 代码，回填后贴纸会泛滥）；C 暂不启用贴纸（保持占位，`required_features.stickers` 继续不可勾选，0 代码）。

**已决策：D4 = B**（保持"每条字幕都贴"，0 代码）。所以上面的"设计""测试"不会落地，§8 的阶段 3 随之取消；保留它们是为了你将来改选 A 时能直接照做。选 B 的后果：

- 不回填真实贴纸 ID，就不会出现贴纸：占位值会被 node_11 拦截，不进入草稿，计入 `degraded_placeholder` 并记一条告警（`nodes/node_11_inject_sticker.py:77-85`）。
- 一旦回填，**每个任务**的**每条**字幕都会贴一个贴纸（E4 实测 10 条字幕 → 10 个贴纸），没有频控；开场大字标题（`hook-title-` 开头）除外（`nodes/node_11_inject_sticker.py:68-69`）。
- 贴纸没有开关：`config.py` 里没有贴纸相关的配置项，node_11 是固定接在流程里的节点（`graph.py:700-701`）。`required_features.stickers`（默认 `False`，`draft_ops/draft_integrity.py:937`）只决定 QA 把不把贴纸当必需类别，不决定贴不贴。想停用，只能把 `templates/sticker_template.json` 还原成占位值（还原后 node_11 又会拦截它们）。

**验收与回滚**（仅 A 方案适用，B 方案没有改动，无需验收）：单测通过；实机验收见 §9 C-5。回滚：`STICKER_DEFAULT_FALLBACK` 设回 `true` 且 `STICKER_MAX_COUNT` 设很大 = 近似旧行为；或 `git revert`。

---

### G6　AI 转场产物没有做编码/像素格式/容器校验（预防性加固，无需决策）

**现象与证据**

- 【代码】`describe_video_file`（`storyline_capabilities/ai_transition_media.py:92`）调用 `ffprobe -show_format -show_streams`，但只返回 `duration_ms / width / height / fps / sha256`；调用点是 MiniMax Provider 的复检（`storyline_capabilities/ai_transition_provider.py:246-254`）。
- 【实测】E5：VP9 编码的 WebM 照样通过，返回值里没有任何编码信息。
- 【代码】AI 片段按约束 B 编译成普通 `VideoSegment`，由剪映直接读取该文件；对容器/编码的兼容要求在剪映 5.9.0.11632 上是否宽松【未验证】。

**设计**

1. `describe_video_file` 额外返回 `codec_name`、`pix_fmt`、`format_name`（容器）、`has_audio`（是否有音频流）——这些字段 ffprobe 已经在同一次调用里给出（`storyline_capabilities/ai_transition_media.py:99-107` 的 ffprobe 调用，参数 `-show_format -show_streams` 在 `:102`），**不增加外部调用**。
2. 新增(拟) `check_jianying_compatible(info: dict) -> list[str]`（返回不兼容原因，空列表 = 通过），规则放常量里便于调整：`codec_name == "h264"`、`pix_fmt == "yuv420p"`、`format_name` 含 `mp4`、`0 < fps <= 60`、宽高均 > 0。这是我选的保守集合【推断】；HEVC 等是否稳定【未验证】。
3. 新增(拟) `transcode_to_h264_mp4(src, dst, *, timeout=120.0)`：命令等价于 `ffmpeg -y -v error -i <src> -c:v libx264 -pix_fmt yuv420p -preset veryfast -movflags +faststart -c:a aac <dst>`（`-preset veryfast` 与项目约定一致；有音轨时统一转成 AAC，这是 mp4 容器通用的音频编码；没有音轨时 `-c:a aac` 不生效）。
4. 接入点：`storyline_capabilities/ai_transition_provider.py:246-254`，`describe_video_file` 之后依次：校验 → 不通过则转码一次 → 复检 → 仍不通过则抛 `RuntimeError`。该异常会被 `:256-259` 捕获成 `PROVIDER_STATUS_FAILED`，节点层按**现有语义**把该 pair 降级为硬切（不会让任务失败）。
5. 可选：担心旧缓存里存着不合规文件，可在 `build_pair_cache_key`（`storyline_capabilities/ai_transition_media.py:189`）的 payload 里加入常量 `MEDIA_RULES_VERSION`，规则变化时旧缓存自动失效。

**测试**：扩 `tests/unit/test_ai_transition_frame_extraction.py`（现有 describe 测试在 :75-98；新增：H.264/yuv420p/mp4 通过，VP9/WebM 报不兼容，转码后通过）；扩 `tests/unit/test_ai_transition_provider.py`（复检失败 → `FAILED`）。

**验收与回滚**：单测通过；回滚 `git revert`。新增检查最坏结果只是某个 pair 降级为硬切，不会让任务失败。工作量：约 +70 行，测试约 +80 行。

---

## 7. 次要问题（S1–S4）

### S1　文字动画池很窄；将来扩池要先加"入场+出场不重叠"守卫（不是现状缺陷）

- 【代码】每个任务只选 **1 个**入场动画（`nodes/node_10_inject_text_fx.py` 的 `_pick_intro_animation`:72：在 intro 的 VIP 行里按 `sha256(job_id|"text_intro_pool")` 定起点轮转，只取"已实证（`verified=true`）且本地缓存目录 `Cache/effect/<effect_id>/<md5>` 存在"的条目，守卫见同文件 `_intro_usable`:59）；中英文草稿用同一个；`inject_text_fx_en`（:341）也只用 intro 池。
- 【实测】库统计（`templates/text_resource_library.json`）：intro 78 条（78 条 VIP，已实证 **2** 条：兔子弹跳、逐字旋入）、loop 52 条（0 条已实证）、outro 46 条（0 条已实证）。兼容表里这三类全部 `supported`（SDK 能编译），但"剪映里能渲染"只对已实证条目成立。
- 【推断】所以目前跨任务的文字动画多样性最多只有 2 种。
- 【实测】E2：SDK 把动画时长钳到字幕时长；0.4 秒字幕若同时有入场和出场，两者都是 (0, 0.4 秒)，完全重叠。现状不发射出场/循环，所以不会出现。
- **建议**：① 现在不改代码；② 扩池靠操作员用 `scripts/harvest_text_fx.py` 做 GUI 实证（§9 C-6）；③ 将来启用出场/循环时，先在 `_emit_text_decoration_spec`（`nodes/node_10_inject_text_fx.py:232`）加守卫：入场时长 + 出场时长 > 字幕时长 → 不发射出场。

### S2　开场钩子（node_09b）是"编译后原生写入"，靠重放兜底（长期登记项，本轮不动）

- 【代码】node_09b 在 node_11 编译**之后**运行，因为 SDK 整体重建会抹掉原生写入（`graph.py:696-701` 注释）。原生写入函数：`build_native_video_effect_material`（`nodes/node_09b_inject_opening_hook.py:219`）、`build_native_text_animation_material`（`nodes/node_09b_inject_opening_hook.py:266`）；重放入口 `replay_hook_for_draft`（`nodes/node_09b_inject_opening_hook.py:306`）。
- 【代码】QA 修复节点用 `force_rebuild=True` 重编译会抹掉钩子，随后 `_replay_hooks_for_compiled`（`nodes/node_delivery_qa_repair.py:230`）重放；编译时的提取器用"五重豁免"识别我方钩子标题段（`jianying_sdk/timeline_extractor.py:248` 的 `_is_our_hook_title_segment`），避免它被当成人工文字轨而阻断（约束 F）。
- **风险**：这是"效果只走 SDK"原则的唯一例外；任何新增的重编译入口都必须记得重放钩子，否则钩子会静默丢失。
- **建议**：本轮不动。长期方案是把钩子并入 spec（新增"钩子标题 + 钩子特效"段），让 SDK 一并编译。

### S3　文字说明与代码不一致（4 处，只改注释/说明文字）

| # | 位置 | 现状文字 | 实际 |
|---|---|---|---|
| 1 | `jianying_sdk/spec.py:114`（`ResourceRef` 文档字符串） | "带四态验证状态" | `verification` 有 **6 个**取值（`structure_verified / cache_verified / license_verified / client_preview_verified / degraded / unsupported`） |
| 2 | `jianying_sdk/compiler.py:586`（`compile_spec` 文档字符串） | 写"NotImplementedError：尚未交付编译段的构建块" | 全 `jianying_sdk` 目录里没有任何地方抛这个异常，是过期说明 |
| 3 | `draft_ops/draft_integrity.py:1046`（`_text_animation_state_from_spec` 文档字符串） | "动画素材落 `materials.animations`" | 实测 JSON 键名是 `material_animations`（E2） |
| 4 | `templates/text_bubble_resource_library.json` 的 `_comment` 与 `_reverse_engineering_steps` 第 5 步 | 写"验证状态四态" | 同第 1 项，实际 6 个取值 |

### S4　贴纸降级计数的口径漂移（QA 读不到 node_11 的降级数）

- 【代码】node_11 把摘要写成**按标签嵌套**的字典：`sticker_summary = {"zh": {...}, "en": {...}}`（`nodes/node_11_inject_sticker.py:131-139`、`:182`），每个摘要的键是 `texts_scanned / matched / written / degraded_placeholder / no_segment`（单测 `tests/unit/test_node_11_inject_sticker.py:86-88` 断言了这个形状）。
- 【代码】QA 却是 `state.get("sticker_summary")` 之后直接取**顶层** `.get("degraded")`（`draft_ops/draft_integrity.py:1304-1305`）。顶层只有 `zh` / `en`，没有 `degraded` 键 → 恒为 0。
- 【影响】必需贴纸被占位 ID 拦截时，本应走 warning 分支（提示"按 `_reverse_engineering_steps` 实机回填"，`draft_ops/draft_integrity.py:1314-1320`），实际走了 error 分支（"必需贴纸但草稿无任何贴纸"，`draft_ops/draft_integrity.py:1322`）：类别状态从 `degraded` 变成 `failed`，回填提示丢失。实际影响有限——贴纸默认不是 required，且控制台在库未就绪时拒绝勾选必需贴纸（`web/api_console.py:350`）——但口径应该修正。
- **修复**：QA 改读 `sum(s.get("degraded_placeholder", 0) for s in sticker_summary.values() if isinstance(s, dict))`，同时保留对旧的扁平 `degraded` 键的兼容；扩 `tests/unit/test_draft_integrity.py` 覆盖（目前 `tests` 目录里只有 `tests/unit/test_node_11_inject_sticker.py` 引用 `sticker_summary`，QA 一侧没有测试）。

---

## 8. 执行计划

### 8.0 开工前：基线与测试

- 基线：当前 `main` @ `01b8bf2`，不重新拉取；落地时在该基线上开工作分支（名称自拟）。
- 提交约定：每个阶段独立提交，便于回滚；按文件逐个 `git add <文件>`，**不用** `git add -A`。
- 基线测试（PowerShell，在仓库根目录；沙箱 Linux 实测 `298 passed`（耗时 6–9 秒），你本机以通过数为准，通过数不一致要先查原因再开工）：

```powershell
$tests = @(
  "tests\unit\test_jianying_sdk_phase1.py",
  "tests\unit\test_jianying_sdk_phase2.py",
  "tests\unit\test_jianying_sdk_phase3.py",
  "tests\unit\test_jianying_sdk_phase4.py",
  "tests\unit\test_jianying_sdk_phase5.py",
  "tests\unit\test_jianying_sdk_phase6.py",
  "tests\unit\test_jianying_sdk_phase7.py",
  "tests\unit\test_node_09_inject_fx.py",
  "tests\unit\test_node_09b_inject_opening_hook.py",
  "tests\unit\test_node_10_inject_text_fx.py",
  "tests\unit\test_node_11_inject_sticker.py",
  "tests\unit\test_node_text_flower.py",
  "tests\unit\test_node_join_before_delivery.py",
  "tests\unit\test_draft_integrity.py",
  "tests\unit\test_node_delivery_qa_repair.py",
  "tests\unit\test_ai_transition_frame_extraction.py",
  "tests\unit\test_backfill_sticker_library.py"
)
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider @tests
```

（`pyproject.toml:48` 已有 `addopts = "-q --strict-markers"`，所以命令里不要再写 `-q`；`@tests` 是 PowerShell 的数组展开，把 17 个文件当 17 个参数传入。）

- 每个阶段的验收命令都是同一条，只是在 `@tests` 后面追加该阶段新增的测试文件。

### 8.1 阶段总览

| 阶段 | 内容 | 依赖 | 优先级 | 估算改动量（含测试，【推断】粗估） |
|---|---|---|---|---|
| 1 | G2 QA 可见性 + G6 AI 媒体校验 + G3a 视频动画钳制 + S3 文字修正 + S4 贴纸计数口径 | 无决策依赖 | P1 | 约 +400 行 |
| 2 | G1 AI 邻接策略（含 QA 联动） | D1 = A（已定） | P1 | 约 +180 行 |
| 3 | ~~G5 贴纸频控 + 位置 + 回填~~ **已取消**（D4 = B，保持现状，见 §8.4） | — | — | 0 |
| 4 | G4 文字气泡 | D3 = A（已定）+ 你采集气泡 ID | P2 | 约 +260 行 |
| 5 | G3b 视频动画发射 | D2 = B（已定）+ 你实证动画 | P2 | 约 +170 行 |
| 6 | 实机验收与回归（你） | 阶段 1、2、4、5 完成 | — | — |

按已定决策，合计约 +1,010 行（400 + 180 + 260 + 170，含测试，【推断】粗估）。阶段编号保持不变，所以阶段 3 在表里是"已取消"，不重新编号。

关于 `COMPILER_VERSION`（`jianying_sdk/compiler.py:39`，注释 `:38` 要求"契约变更须 bump"）：会改变编译产物的阶段（阶段 5 的视频动画；原本也会改的阶段 3 贴纸 `clip_settings` 已随 D4 = B 取消）完成时把它从 `pyjy-adapter-v1` 升到 `pyjy-adapter-v2`，并同步 `jianying_sdk/spec.py:203` 的默认值；代码里只有这两处出现该字符串（迁移设计文档 `docs/第10期开发/auto-video-editor_pyJianYingDraft_效果模块迁移设计与执行计划.md:375` 的 JSON 示例里也写了它，属说明文字），`tests` 目录没有硬编码。注意**指纹不含编译器版本**（`jianying_sdk/fingerprint.py` 的 `_FINGERPRINT_FIELDS` 只含 spec 内容），所以对"已经编译过"的同一份 spec，新逻辑要靠 `force_rebuild=True` 或 spec 内容变化才会重新编译；新任务不受影响。

### 8.2 阶段 1：无决策依赖的加固

目标：补可观测性与防护，**不改变任何成片的视觉效果**。

| 任务 | 改动（文件 → 位置） | 新增/扩展测试 |
|---|---|---|
| 1.1 G2 QA 可见 | `draft_ops/draft_integrity.py`：新增 `_compile_digest`；`build_qa_categories`（:1104）的转场块、贴纸块并入 counts/note，新增 `video_effects` 小块 | 新增(拟) `tests/unit/test_qa_compile_degradation_visibility.py` |
| 1.2 G6 AI 媒体校验 | `storyline_capabilities/ai_transition_media.py`：`describe_video_file`（:92）扩字段，新增 `check_jianying_compatible`、`transcode_to_h264_mp4`；`storyline_capabilities/ai_transition_provider.py:246-254` 接入 | 扩 `tests/unit/test_ai_transition_frame_extraction.py`、`tests/unit/test_ai_transition_provider.py` |
| 1.3 G3a 视频动画钳制 | `jianying_sdk/compiler.py`：`_build_video_animations`（:494）加三条钳制（需同时传入 `clip_by_id`） | 扩 `tests/unit/test_jianying_sdk_phase5.py` |
| 1.4 S3 文字修正 | `jianying_sdk/spec.py:114`、`jianying_sdk/compiler.py:586`、`draft_ops/draft_integrity.py:1046`、`templates/text_bubble_resource_library.json` | 无（只改说明文字） |
| 1.5 S4 贴纸计数口径 | `draft_ops/draft_integrity.py:1304-1305` | 扩 `tests/unit/test_draft_integrity.py` |

验收：`@tests` 全绿 + 新增/扩展的测试全绿；`git diff --stat` 只出现上表列出的文件；spec 结构（`jianying_sdk/spec.py`）没有字段变化。

回滚：每个任务单独提交，按提交 `git revert`。

### 8.3 阶段 2：G1 AI 邻接策略（D1 = A，已定）

- 做 §6 G1 的全部三处改动（node_09、join、draft_integrity counts），新增 `FX_SKIP_AI_ADJACENT`。
- 验收：`@tests` + `tests\unit\test_node_09_ai_adjacent.py`（新增(拟)）全绿；实机 §9 C-1。
- 回滚：`$env:FX_SKIP_AI_ADJACENT = "0"` 后重启服务；或 `git revert`。

### 8.4 阶段 3：G5 贴纸（已取消：D4 = B）

你选了"保持每条字幕都贴"，本阶段**没有任何代码改动**，所以没有测试、验收和回滚。

- 现状不变：占位贴纸 ID 被 node_11 拦截，不进草稿（`nodes/node_11_inject_sticker.py:77-85`）。
- 想要贴纸，只需你回填真实 ID（§9 C-5，可选）。回填后每条字幕都会贴一个贴纸，没有频控也没有开关，风险见 §10 R11。
- S4（QA 读取贴纸降级计数的口径修正）不受影响，仍在阶段 1 做。
- 以后想改成"关键词命中 + 频控"，按 §6 G5 的设计做（约 +200 行），届时恢复本阶段。

### 8.5 阶段 4：G4 文字气泡（D3 = A，已定；需要你先采集气泡 ID）

| 任务 | 改动 |
|---|---|
| 4.1 加载 | `jy_common/template_library.py:330` 的 `load_resource_libraries` 新增可选参数 `text_bubble_resource`；`TemplateLibrary` 新增 `list_text_bubbles()` |
| 4.2 选取 | 新增(拟) `nodes/_text_bubble.py`（仿 `nodes/_text_flower.py`） |
| 4.3 发射 | `nodes/node_10_inject_text_fx.py` 的 `_emit_text_decoration_spec`（:232）写 `text_bubble`，验证状态取库条目真实值 |
| 4.4 开关 | `config.py` 新增 `TEXT_BUBBLE_ENABLED`（默认 `false`） |
| 4.5 采集（你） | §9 C-3 |

- 测试：新增(拟) `tests\unit\test_node_text_bubble.py`；扩 `tests\unit\test_node_10_inject_text_fx.py`。
- 验收：`@tests` 全绿；实机 §9 C-3。
- 回滚：`TEXT_BUBBLE_ENABLED=false`；或 `git revert`。

### 8.6 阶段 5：G3b 视频动画发射（D2 = B，已定；需要你先实证）

| 任务 | 改动 |
|---|---|
| 5.1 池 | `templates/fx_template.json` 新增段 `video_animations`（只放免费、带 md5 的条目，`verified` 默认 `false`） |
| 5.2 发射 | `nodes/node_09_inject_fx.py` 新增 `_plan_video_animations`；`_emit_fx_spec`（:353）替换 :408 的空列表；bump `COMPILER_VERSION` |
| 5.3 实证（你） | §9 C-4：实证通过的条目才把 `verified` 改为 `true` |

- 测试：新增(拟) `tests\unit\test_node_09_video_animations.py`；扩 `tests\unit\test_jianying_sdk_phase5.py`。
- 验收：`@tests` 全绿；实机 §9 C-4。
- 回滚：池里条目 `verified=false` 即停用，无需改代码；或 `git revert`。

---

## 9. 操作员（你）实机核验清单

沙箱没有剪映，下面这些只能在你的 Windows 本机做。每条给出"做什么 → 看什么 → 合格标准"。

| 编号 | 对应 | 做什么 | 合格标准 |
|---|---|---|---|
| C-0 | 全部 | 在剪映里确认版本是项目锁定的 5.9.0.11632（portable 版）；每次跑脚本写草稿前**完全退出剪映**（`JY_WRITE_FAIL_ON_JIANYING_RUNNING` 默认 `True`，剪映在跑会拒绝写入，见 `config.py:1001`） | 版本号一致；脚本不因"剪映在运行"被拒 |
| C-1 | G1 | 配置 AI 转场（PowerShell，设置后重启服务）：`$env:STORYLINE_AI_TRANSITION_PROVIDER = "minimax"`、`$env:STORYLINE_AI_TRANSITION_APPROVED = "true"`、`$env:MINIMAX_API_KEY = "<你的 Key>"`；用小额度（`STORYLINE_AI_TRANSITION_MAX_PAIRS` 默认 8，可调小）跑一个有 ≥2 个 group 的任务；在剪映里打开生成的草稿 | D1 = A：AI 片段左右两侧时间线上**没有**转场标记，AI 片段上**没有**特效条；其他边界转场正常 |
| C-2 | G2 | 无需剪映：跑一个任务，看交付 QA 事件 `delivery.qa` 的类别摘要 | 转场/视频特效/贴纸类别带有"计划数/应用数/降级数"，且类别状态没有因此变化 |
| C-3 | G4 | 按 `templates/text_bubble_resource_library.json` 里 `_reverse_engineering_steps` 的 5 步采集：备份草稿 `draft_content.json` → 在剪映里给任一文本挂一个目标气泡 → 保存关闭 → diff 找出新增气泡素材 → 记录 `effect_id` 与 `resource_id`（**两者不同，分别记录**）→ 回填 `bubbles[]` 并填验证状态/剪映版本/验证草稿 id。至少 3 条不同样式。之后开 `TEXT_BUBBLE_ENABLED` 跑一个任务 | 剪映里气泡显示正常、不遮挡文字；与花字同时挂载的效果另行记录（默认互斥） |
| C-4 | G3b | 先在剪映里手工给一个片段加"免费、0.5 秒"的入场动画，确认能正常播放；再用 SDK 生成同一动画的草稿（参照 `scripts/canary_video_effect.py` 的做法写一个新增(拟)的 `scripts/canary_video_animation.py`：对源草稿做副本，只注入 1 个资源到 1 个片段，便于目检）；至少实证 3 个免费入场动画 | 动画正常播放、起止时间合理；合格的才把池里 `verified` 改为 `true` |
| C-5（可选） | G5 | 可选：D4 = B 不改贴纸代码，只有你想启用贴纸时才做；回填后每条字幕都会贴一个贴纸（见 §10 R11）。按 `templates/sticker_template.json` 里 `_reverse_engineering_steps` 的思路准备样本：在剪映 5.9.0.11632 里新建项目，各加 1 个"赞/加油/惊喜/默认"风格的云端贴纸，保存草稿；**完全退出剪映**；先 dry-run：`.\.venv\Scripts\python.exe scripts\backfill_sticker_library.py --draft-dir "<样本草稿目录>" --map "<贴纸素材名1>=赞" --map "<贴纸素材名2>=加油" --map "<贴纸素材名3>=惊喜" --map "<贴纸素材名4>=默认"`，确认列出的条目无误后在命令末尾加 `--apply`（脚本会把 `_reverse_engineering_pending` 置为 `false`）；再跑一个任务看贴纸数量、位置、是否遮挡 | `templates/sticker_template.json` 里 4 个值都是 19 位数字；贴纸能在剪映里正常显示；数量 = 每条字幕一个（方案 B 没有频控），是否可接受由你判断 |
| C-6 | S1 | 扩充文字动画已验证条目：完整命令与结果文件格式见本表后的"C-6 命令" | 每个通过目检的条目 `verified=true`；缓存目录 `Cache/effect/<effect_id>/<md5>` 存在 |
| C-7 | 全部 | 阶段全部完成后跑一次完整任务（含中英文两份草稿） | 交付 QA 无 failed/degraded 的必需类别；两份草稿在剪映里都能打开且效果正常 |

**C-6 命令**（PowerShell，在仓库根目录执行；`gen` 加 `--publish` 之前必须先完全退出剪映，否则脚本拒绝发布）：

```powershell
# 1) 看池里每条动画的验证状态概览
.\.venv\Scripts\python.exe scripts\harvest_text_fx.py list
# 2) 生成 3 个条目的小批次收割草稿(不加 --publish 就不会发布到剪映草稿库)
.\.venv\Scripts\python.exe scripts\harvest_text_fx.py gen --count 3
# 3) 在剪映里逐个目检后,把结果写成 JSON 数组文件(格式见下),先预演
.\.venv\Scripts\python.exe scripts\harvest_text_fx.py apply-verification --results "<结果JSON文件的完整路径>" --dry-run
# 4) 预演输出无误后,去掉 --dry-run 正式回填
.\.venv\Scripts\python.exe scripts\harvest_text_fx.py apply-verification --results "<结果JSON文件的完整路径>"
```

结果 JSON 是一个数组，每条动画一个对象。`name`、`resource_id`、`effect_id`、`md5` 四项必须和池里该条目**完全一致**（脚本按这四项匹配，对不上就拒绝回填）；通过目检的条目 `status` 写 `verified`，且 `evidence_path`（截图或录屏路径）必填；`jianying_version` 等字段可选：

```json
[
  {
    "name": "<动画名>",
    "resource_id": "<池里的 resource_id>",
    "effect_id": "<池里的 effect_id>",
    "md5": "<池里的 md5>",
    "status": "verified",
    "evidence_path": "<截图或录屏的路径>",
    "jianying_version": "5.9.0.11632"
  }
]
```

没通过目检的条目，`status` 写 `download_failed`、`vip_denied`、`client_incompatible`、`resource_unavailable`、`render_failed` 之一（定义在 `scripts/harvest_text_fx.py` 的 `FAILED_STATUSES`），脚本会撤掉它的 `verified` 标记。

---

## 10. 风险与未验证项

| 编号 | 风险 / 未验证 | 影响 | 缓解 |
|---|---|---|---|
| R1 | 沙箱是 Linux 且没有剪映，所有"剪映里怎么显示"的结论都是【未验证】 | 视觉效果可能与预期不同 | §9 实机清单；每个阶段都有实机验收项 |
| R2 | SDK 生成的最简贴纸/气泡/花字材料结构，在剪映 5.9.0.11632 里是否被完整识别【未验证】 | 贴纸/气泡可能不显示 | 气泡：阶段 4 实机验收，不过就保持 `TEXT_BUBBLE_ENABLED` 关闭；贴纸：回填后按 §9 C-5 目检，不过就还原 `templates/sticker_template.json`（贴纸没有开关，见 R11） |
| R3 | AI 媒体规则白名单（G6：编码、像素格式、容器、帧率范围）是"推荐起点"，没有实机依据 | 可能误拦合规素材（多一次转码，或降级为硬切） | 规则写成常量便于调整（§6 G6）；上线前用小额度任务实机观察 |
| R4 | 视频动画解析不要求兼容表 supported（`jianying_sdk/compiler.py:511`） | 发射端启用后可能选到不可渲染资源 | G3b 只用 `verified=true` 的条目 |
| R5 | AI 转场 Provider 真实调用需要付费 Key 与批准，本轮没有调用 | G1/G6 的真实素材行为【未验证】 | 单测用合成素材；实机验收用小额度任务 |
| R6 | 指纹不含编译器版本 | 已编译过的 spec 不会自动按新逻辑重编译 | `force_rebuild=True` 或 spec 内容变化；新任务不受影响 |
| R7 | Windows 与 Linux 存在差异（路径分隔符、ffmpeg 版本、编码） | 沙箱全绿不等于本机全绿 | 落地前先在本机跑 §8.0 基线 |
| R8 | 开场钩子仍是"编译后原生写入"（S2） | 新增重编译入口时易漏重放 | 任何新增重编译入口必须调用 `_replay_hooks_for_compiled` |
| R9 | 你选的方案 A（G1）改变默认视觉：AI 片段两侧不再有原生转场 | 习惯的成片风格有变化 | `FX_SKIP_AI_ADJACENT=0` 一键恢复 |
| R10 | 我对"历史对话"的对应关系是推断（§0） | 如果理解有偏差，本文范围可能不对 | 你已按本文范围回复了 D1–D4，说明范围大体符合预期【推断】；若仍有偏差，请直接告诉我 |
| R11 | D4 = B：贴纸没有频控，也没有开关（`config.py` 无贴纸配置项，node_11 是固定节点，见 §6 G5） | 回填真实 ID 后，每个任务的每条字幕都会贴一个贴纸，可能泛滥，也可能遮挡人物或字幕【未验证】 | 回填前先备份 `templates/sticker_template.json`；想停用就还原该文件（占位值会被 node_11 拦截）；想要频控就改选 D4 = A（§6 G5，约 +200 行） |

---

## 11. 你的决策（D1–D4）

你已回复：`D1=A D2=B D3=A D4=B`。下面保留各选项方便回看，已选的标了 ✅。D2、D4 和我的推荐不同，§8 已按你的选择排期。

### D1　AI 转场与原生转场怎么共存（G1）

| 选项 | 做什么 | 代价 / 风险 |
|---|---|---|
| **A（推荐）✅ 已选** | AI 片段两侧不挂原生转场，AI 片段不挂视频特效，QA 把 AI 转场计入"转场已达成" | 约 +180 行；开启 AI 转场的成片观感会变（更干净）；可用 `FX_SKIP_AI_ADJACENT=0` 回退 |
| B | 只禁止 AI 片段挂视频特效，转场保持现状 | 约 +40 行；AI 片段两侧仍叠原生转场 |
| C | 保持现状 | 0 代码；位移类转场可能破坏 AI 片段的无缝衔接 |

### D2　视频动画做到哪一步（G3）

| 选项 | 做什么 | 代价 / 风险 |
|---|---|---|
| **A（推荐）** | 只做编译端防护（时长钳制） | 约 +70 行；成片视觉零变化 |
| B ✅ 已选（与推荐不同） | 防护 + 发射端（首段与每个 group 首段加入场动画） | 约 +240 行；你要先实证 ≥ 3 个免费入场动画 |
| C | 都不做 | 0 代码；视频动画永远为空 |

### D3　文字气泡要不要做（G4）

| 选项 | 做什么 | 代价 / 风险 |
|---|---|---|
| **A（推荐）✅ 已选** | 立项做加载 + 选取 + 发射，默认关闭 | 约 +260 行；你要采集 ≥ 3 条气泡 ID（代码可用假库并行开发） |
| B | 暂缓，只登记 backlog | 0 代码；气泡功能继续不可用 |
| C | 删除 spec/编译器里的气泡死代码 | 约 −15 行；以后要做得重新加回 |

### D4　贴纸怎么贴（G5）

| 选项 | 做什么 | 代价 / 风险 |
|---|---|---|
| **A（推荐）** | 关键词命中才贴 + 频控 + required 零命中兜底 1 个 + 可配置位置 | 约 +200 行；你要先回填 4 个真实贴纸 ID |
| B ✅ 已选（与推荐不同） | 保持"每条字幕都贴" | 0 代码；回填后贴纸泛滥遮挡 |
| C | 暂不启用贴纸 | 0 代码；贴纸继续不可用 |

### 你的选择带来的变化（相对"全按推荐"）

- **D2 = B（推荐是 A）**：阶段 5 变成必做（约 +170 行），并且需要你先完成 §9 C-4（实证 ≥ 3 个免费入场动画）。在有实证条目之前，视频动画仍然为空，不影响成片。
- **D4 = B（推荐是 A）**：阶段 3 取消（少约 200 行），§9 C-5 变成可选。回填真实贴纸 ID 之后，每个任务的每条字幕都会贴一个贴纸，没有频控也没有开关（风险见 §10 R11）。

---

## 附录 A：实验脚本（可复现）

三个脚本对应 §5 的实验 E1–E6（E1“装好依赖后 SDK 能在沙箱导入”已包含在 A-1 开头的 `import pyJianYingDraft`）。

**怎么跑**

1. 把下面三个代码块分别另存为 `a1_e2_sdk_capabilities.py`、`a2_e3_node09_ai_adjacent.py`、`a3_e4_e5_e6.py`，放在**仓库外面**的任意目录（别放进仓库，避免弄脏工作区）。
2. 先进入仓库根目录，再运行下面的命令。`-I` 是 Python 的隔离模式：不读当前目录和用户环境里的模块，防止仓库里的同名文件被误导入；`<脚本完整路径>` 换成你另存的文件的完整路径。

```powershell
# 在仓库根目录执行；<脚本完整路径> 换成你另存的 .py 文件的完整路径
.\.venv\Scripts\python.exe -I "<脚本完整路径>"
```

我在沙箱（Linux）里的等价写法是 `python3 -I <脚本完整路径>`。

**前提**：SDK 的三个运行时依赖 `pymediainfo`、`imageio`、`uiautomation` 已在仓库 `requirements.txt` 里固定（装好项目依赖即可）；A-1 和 A-3 还需要 `ffmpeg` 在 PATH 里（它们自己生成测试视频）。三个脚本只读仓库，临时文件写系统临时目录。【实测】在沙箱（Linux）里三个脚本都退出码 0、stderr 为空；Windows 下运行【未验证】。

### A-1　`a1_e2_sdk_capabilities.py`

E1、E2：SDK 能力与边界（转场归属、重复转场、末段转场、特效强度、动画时长与互斥、文本动画、气泡与花字、贴纸素材、模板导入）。

```python
"""附录 A-1 / E2:vendored pyJianYingDraft 0.3.1 能力与边界实测(只读仓库,临时文件写系统临时目录)。

运行(仓库根目录):python3 -I <本脚本路径>   # Windows(PowerShell):.venv/Scripts/python.exe -I <本脚本路径>
依赖:ffmpeg 在 PATH(脚本自己生成 3 个测试视频)。
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path.cwd()
EXP = Path(tempfile.mkdtemp(prefix="e2_"))
for _i in (1, 2, 3):  # 生成 6 秒 540x960 测试视频
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=30:duration=6",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(EXP / f"clip{_i}.mp4")],
        check=True,
    )
sys.path.insert(0, str(REPO / "vendor" / "pyJianYingDraft" / "sdk"))

import pyJianYingDraft as jy  # noqa: E402
from pyJianYingDraft import (  # noqa: E402
    GroupAnimationType, IntroType, OutroType, TextIntro, TextLoopAnim, TextOutro,
    TransitionType, VideoCharacterEffectType, VideoSceneEffectType,
)

R: dict = {}

# ---- 1. 枚举规模(与阶段0交叉表 sdk_enum_sizes 对账) ----
R["enum_sizes"] = {
    n: len(list(e)) for n, e in {
        "TransitionType": TransitionType,
        "VideoSceneEffectType": VideoSceneEffectType,
        "VideoCharacterEffectType": VideoCharacterEffectType,
        "IntroType": IntroType,
        "OutroType": OutroType,
        "GroupAnimationType": GroupAnimationType,
        "TextIntro": TextIntro,
        "TextLoopAnim": TextLoopAnim,
        "TextOutro": TextOutro,
    }.items()
}
table = json.loads((REPO / "templates" / "sdk_resource_compatibility.json").read_text(encoding="utf-8"))
R["enum_sizes_match_table"] = (R["enum_sizes"] == table["sdk_enum_sizes"])

# ---- 2. 取样资源 ----
tr_member = next(m for m in TransitionType if m.value.is_overlap)
tr_member2 = next(m for m in TransitionType if not m.value.is_overlap)
vfx_member = next(m for m in VideoSceneEffectType if m.value.params)
intro_v = next(iter(IntroType))
outro_v = next(iter(OutroType))
group_v = next(iter(GroupAnimationType))
t_intro = next(iter(TextIntro))
t_outro = next(iter(TextOutro))
t_loop = next(iter(TextLoopAnim))
R["samples"] = {
    "transition": [tr_member.name, tr_member.value.effect_id, tr_member.value.resource_id,
                   tr_member.value.default_duration, tr_member.value.is_overlap],
    "video_effect_params": [p.name for p in vfx_member.value.params][:3],
    "intro_v_default_us": intro_v.value.duration,
    "outro_v_default_us": outro_v.value.duration,
    "text_intro_default_us": t_intro.value.duration,
    "text_outro_default_us": t_outro.value.duration,
}

# ---- 3. 构建草稿 ----
def clip(i):
    return str(EXP / f"clip{i}.mp4")

script = jy.ScriptFile(1080, 1920, 30, maintrack_adsorb=True)
vt = script.append_track(jy.TrackSpec(jy.TrackType.video, name="video_main"))
durs = [5_000_000, 4_000_000, 3_000_000]
starts = [0, 5_000_000, 9_000_000]
segs = []
for i in range(3):
    s = jy.VideoSegment(
        jy.VideoMaterial(clip(i + 1)),
        jy.Timerange(starts[i], durs[i]),
        source_timerange=jy.Timerange(0, durs[i]),
    )
    segs.append(s)

errors: dict = {}

# T1 转场:挂前段;重复添加 / 末段添加行为
segs[0].add_transition(tr_member, duration=500_000)
try:
    segs[0].add_transition(tr_member2, duration=300_000)
    errors["double_transition"] = "无异常(意外)"
except ValueError as e:
    errors["double_transition"] = f"ValueError: {e}"
try:
    segs[2].add_transition(tr_member2, duration=300_000)  # 末段(无后继)
    errors["transition_on_last_segment"] = "SDK 不拦截(编译器 boundary_index 守卫负责)"
except Exception as e:  # noqa: BLE001
    errors["transition_on_last_segment"] = f"{type(e).__name__}: {e}"

# T2 视频特效(强度)
params = [50.0] if vfx_member.value.params else None
segs[1].add_effect(vfx_member, params)
try:
    segs[1].add_effect(vfx_member, [1.0] * (len(vfx_member.value.params) + 2))
    errors["effect_too_many_params"] = "无异常(意外)"
except ValueError as e:
    errors["effect_too_many_params"] = f"ValueError: {e}"

# T3 视频动画:超长不钳制;组合动画互斥;同类型重复
segs[1].add_animation(intro_v, 10_000_000)      # 比片段(4s)还长
segs[2].add_animation(outro_v, 10_000_000)      # 比片段(3s)还长 → start 为负?
try:
    segs[1].add_animation(group_v)
    errors["group_after_intro"] = "无异常(意外)"
except ValueError as e:
    errors["group_after_intro"] = f"ValueError: {e}"
try:
    segs[1].add_animation(intro_v)
    errors["duplicate_intro"] = "无异常(意外)"
except ValueError as e:
    errors["duplicate_intro"] = f"ValueError: {e}"

for s in segs:
    script.add_segment(s, vt)

# T4 文本:入场+出场+循环顺序、短字幕钳制、气泡、花字
tt = script.append_track(jy.TrackSpec(jy.TrackType.text, name="subtitles"))
txt_long = jy.TextSegment("长字幕 A", jy.Timerange(0, 2_000_000))
txt_long.add_animation(t_intro)
txt_long.add_animation(t_outro)
txt_long.add_animation(t_loop)
txt_short = jy.TextSegment("短字幕 B", jy.Timerange(2_000_000, 400_000))
txt_short.add_animation(t_intro)
txt_short.add_animation(t_outro)
txt_deco = jy.TextSegment("气泡花字 C", jy.Timerange(3_000_000, 2_000_000))
txt_deco.add_bubble("111111", "222222")                 # 双 ID 分传(假 ID,仅验结构)
txt_deco.add_effect("7407340226189757733")              # 花字:effect_id==resource_id
try:
    txt_loop_first = jy.TextSegment("循环先加 D", jy.Timerange(6_000_000, 2_000_000))
    txt_loop_first.add_animation(t_loop)
    txt_loop_first.add_animation(t_intro)
    errors["intro_after_loop"] = "无异常(意外)"
except ValueError as e:
    errors["intro_after_loop"] = f"ValueError: {e}"
for t in (txt_long, txt_short, txt_deco):
    script.add_segment(t, tt)

# T5 贴纸
st = script.append_track(jy.TrackSpec(jy.TrackType.sticker, name="stickers"))
script.add_segment(jy.StickerSegment("7400000000000000001", jy.Timerange(0, 1_000_000)), st)

payload = json.loads(script.dumps())
mat = payload["materials"]
R["materials_nonempty_keys"] = {k: len(v) for k, v in mat.items() if isinstance(v, list) and v}
R["track_types"] = [(t["type"], t.get("name"), len(t["segments"])) for t in payload["tracks"]]

vtrack = next(t for t in payload["tracks"] if t["type"] == "video")
trans = mat["transitions"]
R["transition_refs"] = {
    "n_transitions": len(trans),
    "bound_on_seg0": trans[0]["id"] in vtrack["segments"][0]["extra_material_refs"],
    "bound_on_seg1": trans[0]["id"] in vtrack["segments"][1]["extra_material_refs"],
    "n_bound_on_last_seg": sum(1 for t in trans if t["id"] in vtrack["segments"][2]["extra_material_refs"]),
    "transition0_keys": sorted(trans[0].keys()),
    "transition0_duration": trans[0]["duration"],
}
anims = {a["id"]: a for a in mat["material_animations"]}
def seg_anims(seg):
    out = []
    for ref in seg["extra_material_refs"]:
        if ref in anims:
            out += [(x["type"], x["start"], x["duration"]) for x in anims[ref]["animations"]]
    return out
R["video_animation_in_payload"] = {
    "seg1_intro(10s on 4s seg)": seg_anims(vtrack["segments"][1]),
    "seg2_outro(10s on 3s seg)": seg_anims(vtrack["segments"][2]),
}
ttrack = next(t for t in payload["tracks"] if t["type"] == "text")
R["text_animation_in_payload"] = {
    "long_2s(in+out+loop)": seg_anims(ttrack["segments"][0]),
    "short_0.4s(in+out)": seg_anims(ttrack["segments"][1]),
}
effects_bucket = mat.get("effects", [])   # SDK 内部 materials.filters 列表 → JSON 键名 "effects"
R["text_deco_bucket_json_key_effects"] = [
    {k: f.get(k) for k in ("type", "effect_id", "resource_id", "source_platform", "apply_target_type", "value")}
    for f in effects_bucket
]
R["text_deco_refs_bound_on_seg2"] = (
    len(effects_bucket) == 2
    and all(f["id"] in ttrack["segments"][2]["extra_material_refs"] for f in effects_bucket)
)
R["json_key_filters_present"] = "filters" in mat and bool(mat.get("filters"))
R["sticker_material"] = mat["stickers"][0] if mat.get("stickers") else None
R["video_effect_material_keys"] = sorted(mat["video_effects"][0].keys()) if mat.get("video_effects") else None
R["video_effect_values"] = [
    (e.get("name"), [p.get("value") for p in (e.get("adjust_params") or [])]) for e in mat.get("video_effects", [])
]
R["errors"] = errors

# ---- 4. 模板导入轨道能否追加效果(迁移设计文档 §0 约束 A 复核) ----
# 用上面生成的草稿落盘为 draft_content.json,再 load_template 并检查导入轨道段的方法
import shutil
root = EXP / "draft_root"
if root.exists():
    shutil.rmtree(root)
(root / "tpl").mkdir(parents=True)
(root / "tpl" / "draft_content.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
try:
    folder = jy.DraftFolder(str(root))
    tpl = folder.load_template("tpl")
    itrack = tpl.get_imported_track(jy.TrackType.video, index=0)
    iseg = itrack.segments[0]
    ttrack_i = tpl.get_imported_track(jy.TrackType.text, index=0)
    tseg = ttrack_i.segments[0]
    R["template_import"] = {
        "video_imported_track_type": type(itrack).__name__,
        "video_imported_segment_type": type(iseg).__name__,
        "video_seg_public_members": sorted(n for n in dir(iseg) if not n.startswith("_")),
        "video_has_add_transition": hasattr(iseg, "add_transition"),
        "video_has_add_effect": hasattr(iseg, "add_effect"),
        "video_has_add_animation": hasattr(iseg, "add_animation"),
        "text_imported_segment_type": type(tseg).__name__,
        "text_has_add_animation": hasattr(tseg, "add_animation"),
        "text_has_add_bubble": hasattr(tseg, "add_bubble"),
        "track_has_add_segment_for_new_effects": hasattr(tpl, "add_segment"),
    }
except Exception as e:  # noqa: BLE001
    import traceback
    R["template_import"] = {"error": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-600:]}

(EXP / "e2_result.json").write_text(json.dumps(R, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
print(json.dumps(R, ensure_ascii=False, indent=2, default=str))
```

### A-2　`a2_e3_node09_ai_adjacent.py`

E3：node_09 对 AI 转场片段是否感知。

```python
"""附录 A-2 / E3:node_09 对 AI 转场片段是否感知(合成草稿:主镜头 / AI 转场 / 主镜头)。

运行(仓库根目录):python3 -I <本脚本路径>   # Windows(PowerShell):.venv/Scripts/python.exe -I <本脚本路径>
CWD 必须是仓库根(node_09 的模板库路径是 CWD 相对路径)。
"""
import json
import os
import sys
from pathlib import Path

REPO = Path.cwd()
os.chdir(REPO)
sys.path.insert(0, str(REPO))

from jy_common.template_library import load_resource_libraries  # noqa: E402
from nodes.node_09_inject_fx import _plan_fx_into  # noqa: E402

lib = load_resource_libraries(
    fx_template="templates/fx_template.json",
    fx_resource="templates/fx_resource_library.json",
    text_resource="templates/text_resource_library.json",
)


def seg(i, start, dur, mat):
    return {"id": f"seg{i}", "material_id": mat,
            "target_timerange": {"start": start, "duration": dur}}


draft = {
    "materials": {"videos": [
        {"id": "m0", "material_name": "clip_0001"},
        {"id": "m1", "material_name": "ai_tr_clip_0001_clip_0002"},   # AI 转场 MP4(普通视频段)
        {"id": "m2", "material_name": "clip_0002"},
    ]},
    "tracks": [{"type": "video", "id": "tv", "segments": [
        seg(0, 0, 5_000_000, "m0"),
        seg(1, 5_000_000, 3_000_000, "m1"),
        seg(2, 8_000_000, 4_000_000, "m2"),
    ]}],
}

# 语义缺省(None)→ 回落 pool_gentle;node_09 无任何 AI 参数
plan, vfx, warns, summary = _plan_fx_into(draft, lib, [None, None], "demo-job", True)
out = {
    "boundaries": summary["boundaries"],
    "transitions_written": summary["transitions_written"],
    "transition_boundaries": [t["boundary_index"] for t in plan],
    "transition_names": [t["name"] for t in plan],
    "video_effect_segment_indexes": [v["segment_index"] for v in vfx],
    "结论": "AI 转场片段(seg1)两侧边界 0/1 都被分配原生转场" if len(plan) == 2 else "与预期不符,见明细",
}
print(json.dumps(out, ensure_ascii=False, indent=2))
```

### A-3　`a3_e4_e5_e6.py`

E4：贴纸回填后的行为；E5：AI 转场产物校验接受什么编码；E6：视频动画元数据统计。

```python
"""附录 A-3 / E4 贴纸默认兜底回填后的行为 / E5 AI 转场产物校验接受任意编码 / E6 视频动画元数据统计。

运行(仓库根目录):python3 -I <本脚本路径>   # Windows(PowerShell):.venv/Scripts/python.exe -I <本脚本路径>
依赖:ffmpeg 在 PATH(E5 生成一个 VP9/WebM 测试文件)。
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

REPO = Path.cwd()
EXP = Path(tempfile.mkdtemp(prefix="e456_"))
os.chdir(REPO)
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "vendor" / "pyJianYingDraft" / "sdk"))
R = {}

# ---------------- E4:贴纸回填后"每条字幕都贴" ----------------
import nodes.node_11_inject_sticker as n11  # noqa: E402
from jy_common.sticker_resolver import resolve_sticker_resource_id  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="stk_"))
tpl = tmp / "sticker_template.json"
tpl.write_text(json.dumps({"sticker_by_keyword": {
    "赞": "7400000000000000001", "加油": "7400000000000000002",
    "惊喜": "7400000000000000003", "默认": "7400000000000000004",
}}, ensure_ascii=False), encoding="utf-8")
n11.resolve_sticker_resource_id = lambda text: resolve_sticker_resource_id(text, template_path=tpl)

texts = ["今天天气不错", "这个产品真的很好用", "我们来看第二个功能", "价格只要九十九", "加油,继续努力",
         "大家好欢迎来到频道", "接下来是重点", "最后总结一下", "谢谢大家观看", "记得点赞关注"]
subs = [SimpleNamespace(subtitle_id=f"s{i}", text=t, wrap_content=None,
                        start_us=i * 2_000_000, end_us=i * 2_000_000 + 1_800_000)
        for i, t in enumerate(texts)]
plan, warns, summary = n11._plan_stickers_for_spec(subs, "demo")
R["E4_sticker_backfilled_all_subtitles"] = {
    "subtitles": len(subs), "stickers_planned": len(plan), "summary": summary,
    "by_resource": {rid: sum(1 for p in plan if p.resource_id == rid) for rid in sorted({p.resource_id for p in plan})},
}

# ---------------- E5:AI 转场产物校验是否按编码/容器拒绝 ----------------
from storyline_capabilities.ai_transition_media import describe_video_file  # noqa: E402

webm = EXP / "ai_vp9.webm"
cp = subprocess.run(
    ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=270x480:rate=30:duration=2",
     "-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", str(webm)],
    capture_output=True, text=True)
R["E5_webm_generated"] = (cp.returncode == 0 and webm.exists())
if R["E5_webm_generated"]:
    try:
        info = describe_video_file(webm)
        R["E5_describe_video_file_accepts_vp9_webm"] = {k: v for k, v in info.items() if k != "sha256"}
    except Exception as e:  # noqa: BLE001
        R["E5_describe_video_file_accepts_vp9_webm"] = f"拒绝: {type(e).__name__}: {e}"
else:
    R["E5_webm_error"] = cp.stderr[:200]
R["E5_returned_keys_contain_codec"] = False if not R["E5_webm_generated"] else any(
    k in info for k in ("codec_name", "pix_fmt", "format_name"))

# ---------------- E6:视频动画元数据(SDK) ----------------
import pyJianYingDraft as jy  # noqa: E402
from collections import Counter  # noqa: E402

stat = {}
for name, enum in (("IntroType", jy.IntroType), ("OutroType", jy.OutroType), ("GroupAnimationType", jy.GroupAnimationType)):
    members = list(enum)
    free = [m for m in members if not m.value.is_vip]
    dur = Counter(round(m.value.duration / 1e6, 3) for m in free)
    stat[name] = {
        "total": len(members), "free": len(free), "vip": len(members) - len(free),
        "free_duration_s_top3": dur.most_common(3),
        "free_with_md5": sum(1 for m in free if getattr(m.value, "md5", "")),
    }
R["E6_video_animation_meta"] = stat

# 文本动画池验证状态(仓库库文件)
lib = json.loads((REPO / "templates" / "text_resource_library.json").read_text(encoding="utf-8"))
R["E6_text_intro_verified_names"] = [r.get("name") for r in lib["intro"] if r.get("verified")]

print(json.dumps(R, ensure_ascii=False, indent=2, default=str))
```


---

## 附录 B：核对记录

本文里的行号引用、文件路径、配置项、函数名、模板库数字和命令行参数，定稿前都由脚本逐条核对过。核对基线是 `main` 的 HEAD `01b8bf2`；核对前后都用 `git status --short` 确认工作区没有任何改动（输出 0 行）。核对日期 2026-12-03。核对脚本放在仓库之外，不随本文交付。

### B.1 引用核对

方法：给每个引用登记“文件 + 行号范围 + 这几行里必须出现的代码片段”，脚本读出对应行逐条检查；再用正则把本文里所有 `路径:行号` 引用抠出来，检查有没有“文中写了但没登记”的。

| 检查项 | 数量 | 结果 |
|---|---|---|
| 登记的行号锚点 | 152 | 全部通过 |
| 文中显式写出的 `路径:行号` 引用 | 119 | 全部已登记并通过 |
| 文中不带路径的行号引用（形如 `:1141-1147`） | 不限 | 全部已登记并通过（未登记的 0 个） |
| 文中出现的仓库内文件路径 | 48 | 全部存在 |
| 文中出现的“新增(拟)”文件路径 | 6 | 现在不存在，设计里要新建（符合预期） |
| 文中出现的配置项 / 环境变量 | 15 | 全部在仓库里搜得到 |
| 文中出现的“新增(拟)”配置项 | 6 | 现在不存在，设计里要新增（符合预期） |
| 文中出现的函数 / 类 / 字段名 | 132 | 全部在仓库 Python 与模板 JSON 的全文里搜得到（“新增(拟)”的除外） |

说明：函数、类、配置项这几行只证明“名字存在”，不证明它的行为；行为由上面的行号锚点（读出那几行代码）和 §5 的实测来支撑。

### B.2 事实核对（共 38 项，全部通过）

| 编号 | 核对内容 | 结果 |
|---|---|---|
| F01 | 沙箱 Python 版本 | 通过 |
| F02 | pydantic 版本 | 通过 |
| F03 | pytest 版本 | 通过 |
| F04 | SDK 锁定 commit(PROVENANCE.md) | 通过 |
| F04b | SDK 版本 0.3.1(PROVENANCE.md + 兼容表) | 通过 |
| F05 | 兼容表 summary 各类数量 | 通过 |
| F05b | 不被 SDK 支持的 2 个转场名 | 通过 |
| F06 | SDK 枚举规模(兼容表 sdk_enum_sizes = 文档 §5.1) | 通过 |
| F07 | 文字动画库 (总数, VIP, 已实证) | 通过 |
| F07b | 已实证的入场动画名 | 通过 |
| F08 | fx_template: video_effects 条数 / transition_excluded 条数 | 通过 |
| F08b | fx_template 顶层键里没有任何含 animation 的键 | 通过 |
| F08c | 18 个白名单特效在兼容表中全部 supported | 通过 |
| F09 | 贴纸模板: pending=true 且 4 个值全是 PLACEHOLDER | 通过 |
| F10 | 气泡库: bubbles=[] / pending=true / 5 步 / '四态' 出现在 _comment 与第 5 步 | 通过 |
| F11 | 花字库: 1 条 互动立体 且 verified=true | 通过 |
| F12 | pyjy-adapter-v1 在 .py 里的出现位置 | 通过 |
| F12b | pyjy-adapter-v1 全部出现位置(含文档)恰为 3 处,tests 里 0 处 | 通过 |
| F13 | ResourceRef.verification 的取值个数 | 通过 |
| F14 | §8.0 的 $tests 数组条数 / 均存在 | 通过 |
| F14b | $tests 数组无重复 | 通过 |
| F15 | jianying_sdk 里 raise NotImplementedError 的次数 | 通过 |
| F16 | tests 目录里引用 sticker_summary 的文件 | 通过 |
| F17 | config 默认值: MAX_PAIRS=8 / PAIR_SCOPE=group_boundaries / ENABLE_AI_TRANSITION=true / JY_WRITE_FAIL=True | 通过 |
| F18 | harvest_text_fx 子命令含 list/gen/manifest/apply-verification;参数齐全 | 通过 |
| F18b | FAILED_STATUSES 五个取值 | 通过 |
| F19 | backfill_sticker_library 参数 --draft-dir/--map(贴纸名=关键词)/--apply,缺省 dry-run | 通过 |
| F20 | describe_video_file 返回键 | 通过 |
| F21 | bubble 在非测试 Python 里只出现于 spec.py 与 compiler.py(297/387-396) | 通过 |
| F22 | 没有任何 .py 引用 text_bubble_resource_library | 通过 |
| F22b | 只有 README.md 与 docs/ 下文档提到它 | 通过 |
| F23 | node_09 与 template_library 不含 ai_transition(忽略大小写) | 通过 |
| F24 | draft_integrity 的 SEV_ 常量 | 通过 |
| F25 | 基线 HEAD / 分支 / 工作区改动行数 | 通过 |
| F26 | 附件文档的审查快照 fa6768f 写在附件里、存在于本地历史、到 HEAD 相隔 27 个提交 | 通过 |
| F27 | 文中出现的 commit 哈希(上游 SDK 的除外)都存在于本地历史 | 通过 |
| F28 | 贴纸无开关:config.py 无 sticker 字样、node_11 不读环境变量/config、graph 里 node_11 是固定边 | 通过 |
| F29 | node_11:非 19 位 resource_id → degraded_placeholder += 1 后 continue(77-85) | 通过 |

### B.3 运行记录与做不到的事

- 基线测试：§8.0 的 17 个测试文件，沙箱（Linux）两次运行都是 **298 passed**（耗时 6.24s 和 8.26s）；两次运行前后工作区都没有改动。
- 实验脚本（附录 A）：三个脚本在沙箱里用 `python3 -I` 从仓库根目录运行，退出码 0、stderr 为空；重跑后的输出与首次逐字节一致，唯一的差别是 A-1 输出里 SDK 随机生成的素材 `id`（UUID）每次不同。
- 这些核对**证明不了**的事：渲染效果（沙箱里没有剪映）、Windows 下的路径与编码行为、剪映 5.9.0.11632 真机能否打开草稿。这些都放进了 §9 实机清单，由你验收。

---

## 附录 C：改动文件清单预览（按文件汇总）

用途：开工前一眼看清"会动哪些文件"。按你已定的决策（D1=A、D2=B、D3=A、D4=B）编制：阶段 3（贴纸）已取消，所以表里没有阶段 3；阶段 6（实机验收）没有代码改动，所以也不出现在表里。数据来自 §8 各阶段表和 §6 各缺口设计；"新增(拟)"表示这个文件现在不存在。

### C.1 代码、配置与模板

| 文件 | 动作 | 阶段 | 改什么 |
|---|---|---|---|
| `config.py` | 修改 | 2、4 | 新增配置项：`FX_SKIP_AI_ADJACENT`（2）；`TEXT_BUBBLE_ENABLED`（4） |
| `draft_ops/draft_integrity.py` | 修改 | 1、2 | 1：新增 `_compile_digest`、转场/贴纸/视频特效的 counts 与 note、贴纸计数口径、一处说明文字；2：转场块 counts 增加 native / ai |
| `jianying_sdk/compiler.py` | 修改 | 1、5 | 1：视频动画三条钳制、一处说明文字；5：升 `COMPILER_VERSION`（见 §8.1） |
| `jianying_sdk/spec.py` | 修改 | 1、5 | 1：一处说明文字；5：`compiler_version` 默认值与 `COMPILER_VERSION` 同步 |
| `jy_common/template_library.py` | 修改 | 4 | `load_resource_libraries` 新增可选参数 `text_bubble_resource`；`TemplateLibrary` 新增 `list_text_bubbles()` |
| `nodes/_text_bubble.py` | 新增(拟) | 4 | 气泡选取与轮换（仿 `nodes/_text_flower.py`） |
| `nodes/node_09_inject_fx.py` | 修改 | 2、5 | 2：`_ai_segment_flags` 与 `_plan_fx_into` 的 AI 邻接跳过；5：`_plan_video_animations` 与 `_emit_fx_spec` 替换空列表 |
| `nodes/node_10_inject_text_fx.py` | 修改 | 4 | `_emit_text_decoration_spec` 写入 `text_bubble` |
| `nodes/node_join_before_delivery.py` | 修改 | 2 | `_tail_chain_structured` 新增 `ai_transition_count` |
| `storyline_capabilities/ai_transition_media.py` | 修改 | 1 | `describe_video_file` 扩字段；新增 `check_jianying_compatible`、`transcode_to_h264_mp4`；可选 `MEDIA_RULES_VERSION` |
| `storyline_capabilities/ai_transition_provider.py` | 修改 | 1 | 在落盘处接入兼容性检查与转码 |
| `templates/fx_template.json` | 修改 | 5 | 新增 `video_animations` 段（只放免费、带 md5 的条目，`verified` 默认 `false`） |
| `templates/text_bubble_resource_library.json` | 修改 | 1、4 | 1：改一处说明文字；4：你采集后回填真实气泡条目（§9 C-3） |
| `scripts/canary_video_animation.py` | 新增(拟) | 5 | 视频动画实证用的小脚本（参照 `scripts/canary_video_effect.py`，§9 C-4） |

不在表里的一项：你如果想启用贴纸，会用 `scripts/backfill_sticker_library.py` 改写 `templates/sticker_template.json`（§9 C-5，可选）。这是你的操作，不是计划内的代码改动。

### C.2 测试

| 测试文件 | 动作 | 阶段 |
|---|---|---|
| `tests/unit/test_qa_compile_degradation_visibility.py` | 新增(拟) | 1 |
| `tests/unit/test_ai_transition_frame_extraction.py` | 扩充 | 1 |
| `tests/unit/test_ai_transition_provider.py` | 扩充 | 1 |
| `tests/unit/test_jianying_sdk_phase5.py` | 扩充 | 1、5 |
| `tests/unit/test_draft_integrity.py` | 扩充 | 1 |
| `tests/unit/test_node_09_ai_adjacent.py` | 新增(拟) | 2 |
| `tests/unit/test_node_join_before_delivery.py` | 扩充 | 2 |
| `tests/unit/test_node_text_bubble.py` | 新增(拟) | 4 |
| `tests/unit/test_node_10_inject_text_fx.py` | 扩充 | 4 |
| `tests/unit/test_node_09_video_animations.py` | 新增(拟) | 5 |

每个阶段结束都要跑 §8.0 的 17 个基线测试文件（`@tests`）加上该阶段新增或扩充的测试；**新增的测试文件要同步加进 `$tests` 数组**，否则以后回归会漏跑。
