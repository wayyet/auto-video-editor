"""LangGraph 工作流状态(对照附件 1.1 节)。

字段命名与 draft_content.json 内部字段(canvas_config / materials.videos /
tracks)不冲突——前者是 LangGraph 状态,后者是剪映草稿文件内部结构,二者层
级不同。

Week 4 改动:
- ``status_log`` / ``error_log`` 加自定义 reducer(append-only + 去重),
  解决 fan-in 时"两分支同时写同一字段"的并发冲突,同时兼容既有节点
  ``{**state, "status_log": [...full_list]}`` 写法。

Week 5 改动:
- 新增 ``en_audio_path`` / ``final_video_path`` / ``heartbeat_id`` 字段
  (Week 5 计划 §1.1)。节点必须 ``.get(key, default)`` 读取,防止旧
  checkpoint resume 时 KeyError。

Phase 5(阶段一/二)改动(对照 docs/integration/video-agent-kit集成
auto-video-editor设计执行计划.md 第六节):
- 新增 ``assembly_*`` 系列字段,贯穿 assembly_discover_and_probe →
  assembly_build_timeline → assembly_validate_render_qc →
  assembly_repair_loop → assembly_write_report 6 节点的产物路径与
  质检状态。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired, Optional

from typing_extensions import TypedDict


# 加密状态取值,与 DraftStatus.value 一一对应
EncryptionStatus = Literal["plaintext", "encrypted", "not_found"]

# 写入策略取值,与 VersionStrategy.value 一一对应
StrategyChoice = Literal["strategy_a_version_lock", "strategy_b_oneway_write"]

# 封面比例取值(Week 4 新增)
CoverRatio = Literal["9:16", "16:9", "4:3"]


# ---------------------------------------------------------------------------
# Week 4:append-only reducer,解决 fan-in 时"两分支同时写同一字段"的并发冲突
# ---------------------------------------------------------------------------
def _append_unique(existing: list[str] | None, new: list[str] | None) -> list[str]:
    """Append-only reducer。

    支持两种返回风格(Week 3 既有节点 + Week 4 新节点):
    - 节点返回 delta ``["new_tag"]`` → 直接 append
    - 节点返回 full-list ``[...existing, "new_tag"]`` → 检测前缀,只 append tail

    去重:若 tail 的所有元素已在 existing 中,则不 append(避免双写)。
    """
    existing = list(existing or [])
    new = list(new or [])
    if not new:
        return existing
    # 检测 full-list 模式:new 的前缀等于 existing
    if len(new) >= len(existing) and new[: len(existing)] == existing:
        tail = new[len(existing):]
    else:
        tail = new
    if not tail:
        return existing
    # 去重
    seen = set(existing)
    out = list(existing)
    for item in tail:
        if item not in seen:
            out.append(item)
            seen.add(item)
    return out


# ---------------------------------------------------------------------------
# Phase 4:``last-wins`` reducer(plan_v4 §5 阶段 0 / LangGraph 并发问题)
# ---------------------------------------------------------------------------
# 多个 storyline 节点可能在同一 tick 写同一 ``storyline_*`` 字段(例如 fan-in 到
# plan_timeline_pro 的多个上游都想 ``append_status_tag``),LastValue channel 默认
# 不允许多次写并抛 ``InvalidUpdateError``。本 reducer 取最后一次写入,沿用 LangGraph
# 标准「默认无 reducer 字段只能写一次」的语义但放宽到「last-wins」。
def _last_wins(existing: Any, new: Any) -> Any:
    """``existing`` / ``new`` 都可能是 None;取最后一次非空值。

    与 Week 4 的 ``_append_unique``(append-only + 去重)不同,本 reducer 不累积,
    符合 Path 字段「最终以最后写入者为准」的语义。
    """
    if new is None:
        return existing
    return new


# ---------------------------------------------------------------------------
# Week 4 新增:字幕段结构(节点 8 写 zh,节点 16 补 en)
# ---------------------------------------------------------------------------
class SubtitleSegment(TypedDict, total=False):
    """一行字幕段。start_ms / end_ms 使用毫秒,便于节点 16 写 SRT。"""

    index: int
    start_ms: int
    end_ms: int
    text_zh: str
    text_en: NotRequired[Optional[str]]


# ---------------------------------------------------------------------------
# Week 4 新增:封面资源结构(节点 14 写 zh_path+text_bbox,节点 15 补 en_path)
# ---------------------------------------------------------------------------
class CoverAsset(TypedDict, total=False):
    ratio: CoverRatio
    zh_path: str
    en_path: NotRequired[Optional[str]]
    text_bbox: NotRequired[dict]  # {"x","y","w","h","font_path","font_size"}


class WorkflowState(TypedDict, total=False):
    # ===== Week 2 已有字段(保留不动)=====
    # 全局
    session_id: str
    # 主视频 = 第一个源视频(向后兼容字段,类型保持 str 不变)
    video_input_path: str
    # 本次流水线的**全部**源视频(多视频导入用)。单一事实源:
    # ``nodes/storyline/_common.py::resolve_video_input_paths`` 优先读它,
    # 缺失时回退 ``video_input_path``(老 checkpoint / 老 initial_state 兼容)。
    video_input_paths: NotRequired[list[str]]

    # 步骤 4(阶段3 auto-only 收敛后唯一保留的旧人工步骤字段:
    # node_05_generate_draft 兜底读取仍依赖)
    shot_plan: Optional[dict]

    # 步骤 5(依赖阶段 B 的加密/版本状态)
    draft_path: Optional[str]
    draft_encryption_status: Optional[EncryptionStatus]
    draft_version_strategy: Optional[StrategyChoice]

    # 通用
    # Week 4:加 reducer,允许 fan-in 双分支同时写(append 语义,Week 3 既有测试兼容)
    error_log: Annotated[list[str], _append_unique]

    # ===== Week 3 新增字段(对应原文档 3.2 节)=====
    snapshot2_path: str               # 步骤7产出快照②路径,供后续英文分支 Week 4+ 使用
    # 2026-11-12 noop 治理阶段5批1:reorder_notified / bgm_notified(关卡①②
    # "已通知"审计位)已移除 —— 全仓无任何读取方,幂等由 LangGraph resume 语义保证。
    retry_counts: dict[str, int]      # 护栏节点重试计数,键如 "node_07"
    # Week 4:加 reducer,允许 fan-in 双分支同时写
    status_log: Annotated[list[str], _append_unique]
    # 2026-11-12 noop 治理阶段5批2:volume_adjusted(node_13 审计布尔)已移除
    # —— 全仓零读取方,执行结果由 status_log 标签留痕。
    # 节点 13 写:实际写入的 audio_fades 条目(原生形态;此前未声明被运行时静默丢弃,
    # 阶段 5 修复声明)。
    audio_fade_targets: NotRequired[list[dict]]
    _draft_dir_override: str          # 内部:节点 5 wrapper 用,从 state 读 draft_dir(测试用)

    # ===== 2026-11-06 阶段 1:剪映草稿发布注册(人工关卡与剪映草稿导入计划)=====
    # 节点 5 发布成功后:正式草稿目录(JIANYING_DRAFT_ROOT/AutoVideo_<tid>);
    # 后续节点/snapshot②/英文分支 fork 经 _draft_dir_override 跟随同一份权威草稿。
    # 2026-11-12 阶段5批3:draft_published_dir / draft_publish_error 审计重复
    # 字段移除 —— 延续机制读 _draft_dir_override,失败原因在 error_log + 事件。

    # ===== Week 4 新增字段(对应原文档 3.1 节)=====
    # DEPRECATED(2026-11-08 B1 ASR 移除):新流程不再产生 ASR 段,节点 8 取缺省
    # 不写、节点 16a 兼容读取(``state.get("asr_segments_zh") or []`` 空则跳过)。
    # 声明仅为旧 checkpoint / 旧 state 兼容保留,存量任务过期后再删。
    asr_segments_zh: list[SubtitleSegment]
    asr_segments_zh_written: bool      # DEPRECATED(同上):新流程不再写入

    # 英文分支:从 snapshot② 复制独立草稿副本的目录路径
    draft_dir_en_branch: NotRequired[Optional[str]]
    # 2026-11-17 P0(英文分支配音隔离):英文分支音频策略版本,node_fork 写。
    # "v2" = 本次运行的英文分支已按新策略清理中文配音轨与链产孤儿配音素材,
    # node_12 镜像过滤与 QA 语言隔离检查仅对 v2 生效;缺失/其它值 = legacy
    # (历史目录或旧 checkpoint),三方保持旧行为,不追溯改写历史任务草稿。
    en_branch_audio_policy_version: NotRequired[Optional[str]]

    # 封面资产列表(节点 14 写 zh_path+text_bbox,节点 15 补 en_path)
    covers: NotRequired[list[CoverAsset]]
    # 2026-11-17 P2(封面标题真翻译):node_15 写 —— real/stub/degraded。
    # stub/degraded 时全部 en_path=None 降级,不生成伪英文标题(修订计划 §5.6)。
    cover_translation_status: NotRequired[str]

    # 翻译产物(节点 16 写)
    subtitle_segments_en: NotRequired[list[SubtitleSegment]]
    subtitle_srt_path: NotRequired[Optional[str]]

    # ===== 2026-11-17 P1(英文字幕真实翻译)=====
    # 节点 16a 写:real=真实 LLM 翻译;stub=Mock 桩(不冒充成功);skipped=无源段。
    # stub/非 real 时 node_08b 不写正式英文字幕、node_17 不合成英文 TTS(fail-closed),
    # 交付 QA 的 subtitles_en / voiceover_en 据此阻断。
    subtitle_translation_status: NotRequired[str]
    # 翻译器身份(mcode-cli/claude-cli/gate/mock)—— 与 source_fingerprint、
    # prompt_version 共同构成 marker 复用判定(修订计划 §5.5),换模型/改提示词
    # 后旧 marker 失效重翻。
    subtitle_translator_id: NotRequired[str]
    subtitle_translation_fingerprint: NotRequired[str]

    # ===== 2026-11-09 阶段 1(效果缺失修复):中文字幕原生落草稿 =====
    # 节点 8 写:中文旁白逐句字幕段(形状复用 SubtitleSegment;时间取自当前草稿
    # 视频段反推的组区间)。node_16a 英文翻译以此为准源(替代已废弃的
    # asr_segments_zh,见阶段 2);无旁白时不写(空输入跳过是常态)。
    subtitle_segments_zh: NotRequired[list[SubtitleSegment]]
    # 节点 8 的 subtitle_scout 成功时写(此前键未声明,会被 graph 运行时静默丢弃;
    # 显式声明后 scout 报告才真正可在 state 存活,08b 及 QA 可消费)。
    subtitle_scout_report: NotRequired[Optional[dict]]

    # 2026-11-12 noop 治理阶段5批1:checkpoint3_triggered(关卡③ 触发审计位)
    # 已移除 —— 全仓无读取方,关卡③ 触发事实由 status_log / interrupt payload 留痕。
    # 2026-11-15 第六期:关卡③ 整体删除,下批 layout/preview/evidence 四键随
    # 节点与 qc 链一并移除(见下)。

    # 2026-11-12 noop 治理阶段5批4:en_dub_audio_path(Week 4 兼容双写,
    # 与 en_audio_path 恒等值)已移除 —— en_audio_path 为唯一路径字段。

    # ===== 2026-11-09 阶段 2(效果缺失修复):TTS/配音可观测字段 =====
    # 节点 8 写:中文配音落草稿摘要(provider/stub 数/写入数/失败数),
    # 状态卡与交付 QA 据此区分真实 provider 与静音 Stub。
    voiceover_summary: NotRequired[Optional[dict]]
    # 节点 17 写:英文 TTS 失败原因(成功为 None 或 empty_text 说明)。
    # 2026-11-12 阶段5批4:tts_run_id 审计短码已移除(零读取方)。
    tts_issue: NotRequired[Optional[str]]

    # 2026-11-12 noop 治理阶段5批2:fx_summary(node_09)/ text_fx_summary
    # (node_10)审计摘要已移除 —— 全仓零读取方,注入结果以草稿原生条目 +
    # status_log 为准(sticker_summary 有 QA 消费者,保留)。

    # ===== 2026-11-09 阶段 4(效果缺失修复):花字动画/贴纸可观测字段 =====
    # 节点 11 写:{zh: {...}, en: {...}}。匹配数/原生写入数/占位降级数。
    sticker_summary: NotRequired[Optional[dict]]

    # ===== 2026-11-13 第四期阶段 3:开场钩子 =====
    # 可选:控制台 / 命令行显式传入的开场大字标题;node_09b 消费。缺省(None)
    # 时节点回落「第 1 条字幕文本切句」自动取标题(见 jy_common/hook_title.py)。
    hook_title: NotRequired[Optional[str]]

    # ===== 2026-11-09 阶段 5(效果缺失修复):关卡② 审计与音量可观测字段 =====
    # 节点 12 恢复时写:人工修改后草稿 SHA-256(zh 权威稿 + en 镜像前快照)。
    bgm_manual_draft_sha: NotRequired[Optional[dict]]

    # 汇合节点 QA 闸门结果(join_before_delivery 写)
    # 2026-11-07 阶段 4:结构化 QA 报告(draft_ops.draft_integrity.build_join_qa_report
    # 的产物 + 节点级汇总)。2026-11-12 阶段5批3:顶层字符串版 join_qa_issues 因
    # 零消费者移除,同内容字符串视图保留在报告内(join_qa_report.error_texts)。
    join_qa_report: NotRequired[Optional[dict]]

    # ===== 2026-11-09 阶段 6(效果缺失修复):required-feature gate =====
    # 创建台表单显式声明的必需功能(9 类布尔;缺省时由
    # draft_ops.draft_integrity.resolve_required_features 按运行时能力推导)。
    # required 类别在 QA 中处于 failed/degraded → 阻断路由,不允许静默 END。
    required_features: NotRequired[Optional[dict]]
    # delivery QA 修复循环计数(delivery_qa_repair 唯一写入者,无需 reducer):
    # repair 重跑幂等修复节点后回 join 复检;仍失败则终止为 run.failed。
    delivery_qa_retry_count: NotRequired[int]
    # 交付 QA repair 的分支级编译回执(2026-11-23 修复 R-04/R-05:repair 必须
    # 消费 compile_and_publish_draft 的返回并留痕,attempted ≠ compiled)。
    # 形如 {"zh": {"status": "...", "note": "...", "fingerprint": "..."},
    #       "en": {...}};最终通过与否仍由 join 复检报告决定。
    delivery_qa_compile: NotRequired[dict]
    # 2026-12-24(console-504dca0ee0f4):按类别的修复尝试计数(独立于全局
    # delivery_qa_retry_count)与 voiceover_zh 段级修复回执(retried/recovered/
    # still_failed/skipped,只含段 ID 与失败类型,不含旁白原文)。
    delivery_qa_repair_attempts: NotRequired[dict]
    delivery_qa_voiceover_repair: NotRequired[dict]

    # ===== Week 5 新增字段(对齐第 5 周计划 §1.1 / §4.1)=====
    # 节点 17 写,验收脚本读。Week 5 仍是 stub,产出 en_dub.wav 占位空 wav。
    en_audio_path: NotRequired[Optional[str]]
    # node_17a 合成结果;node_17 仅在指纹与音频文件均有效时复用。
    en_tts_synth: NotRequired[Optional[dict]]
    # 占位字段 — Week 5 暂不实写,阶段五 acceptance_check.py 读。
    final_video_path: NotRequired[Optional[str]]
    # build_graph() 启动时生成(uuid),各节点需要时读(Week 5 计划 §4.1)。
    heartbeat_id: NotRequired[Optional[str]]

    # ===== 2026-11-15 第六期:Layout 检测四键已随关卡③整体删除 =====
    # 曾有 layout_issues / layout_issues_detected(node_16a 写,route_after_translate
    # 与 checkpoint3 读)、preview_video_path / subtitle_qc_evidence_frames
    # (16a qc 链写,关卡恢复面板读)—— 唯一消费方关卡③ 删除后全链下线,
    # 四键一并移除;旧 checkpoint 残留值加载不受影响(TypedDict 容忍多余键)。

    # ===== Phase 1 新增:FireRed-OpenStoryline 集成字段(plan §7.2)=====
    # 全部 NotRequired,旧 checkpoint resume 兼容
    # FireRed session ID(= job_id + "-storyline",由 Adapter 注入 X-Storyline-Session-Id 头)
    storyline_session_id: NotRequired[Optional[str]]
    # MCP 传输方式(开发期 stdio / 生产期 streamable-http)
    storyline_transport: NotRequired[Literal["stdio", "streamable-http"]]
    # list_tools() 缓存的 tool name(防上游静默升级;phase 0 inventory 锁定基线)
    storyline_tools_snapshot: NotRequired[list[str]]
    # Canonical Timeline(经 Pydantic 校验,直接喂 mapper.canonical_to_draft)
    storyline_plan: NotRequired[Optional[dict]]
    # FireRed artifact 索引(只存 id + summary + hash + version,不存完整 JSON)
    storyline_artifacts: NotRequired[list[dict]]
    # 错误码(ADR-007 5 类之一)
    storyline_error_code: NotRequired[Optional[str]]
    # outputs/{job_id}/ 路径(用于幂等键命中后直接读 draft_content.json)
    storyline_outputs_root: NotRequired[Optional[str]]
    # Phase 3 复用 Skill(默认空)
    reuse_skill_name: NotRequired[Optional[str]]

    # ===== Phase 4 新增:auto-mode 19 节点图字段(plan_v4 §3.2)=====
    # 全部 NotRequired,旧 checkpoint resume 兼容;统一通过 state.get() 读以防
    # 老 checkpoint 缺字段。状态日志统一用 status_log / error_log(Week 4 reducer
    # 已支持 fan-in 去重),不允许 storyline_status_log / storyline_error_log。
    # 注:本计划与上面 storyline_plan / storyline_artifacts / storyline_error_code
    # / storyline_outputs_root 已在 Phase 1 落地,本阶段不在此列重复定义。
    # ``Annotated[..., _last_wins]`` 让 fan-in(plan_timeline_pro 5 个上游)能
    # 在同一 tick 写入同一字段而不抛 ``InvalidUpdateError``,取最后一次非空值。
    # TypedDict(total=False) 把所有键视为 Optional(NotRequired 语义);带
    # ``_last_wins`` reducer 的字段允许多源并发写,不带的仍走 LastValue 默认
    # (例如 ``storyline_qa_retry_count`` 是 qa_gate 唯一写入者)。
    storyline_media_artifact: Annotated[Optional[str], _last_wins]            # load_media
    storyline_shots_artifact: Annotated[Optional[str], _last_wins]            # split_shots
    storyline_understanding_artifact: Annotated[Optional[str], _last_wins]    # understand_clips
    storyline_filtered_clips: Annotated[Optional[str], _last_wins]            # filter_clips
    storyline_groups_artifact: Annotated[Optional[str], _last_wins]           # group_clips
    # 2026-11-12 noop 治理阶段1:文案模板推荐(generate_script 的前置业务节点)。
    # STR 节点写脚本模板推荐 artifact(script_template_plan.json)路径;
    # generate_script 读取并注入 prompt。旧 checkpoint 缺该键时按"无模板"降级。
    storyline_script_template_artifact: Annotated[Optional[str], _last_wins]  # script_template_recommendation
    storyline_script_artifact: Annotated[Optional[str], _last_wins]           # generate_script
    storyline_voiceover_artifact: Annotated[Optional[str], _last_wins]        # generate_voiceover
    storyline_bgm_selection: Annotated[Optional[dict], _last_wins]            # select_bgm: 本机曲库选择结果(bgm_ref/beats/method/stub/voiceover_total_ms
    # + 云音乐元数据 music_id/music_name/cache_path/asset_available;云音乐模式下
    # canonical audio.bgm_ref=None,真实音轨由 node_05 自动铺入,JY_AUTO_BGM 开关)
    storyline_bgm_selection_artifact: Annotated[Optional[str], _last_wins]    # select_bgm: 落盘产物路径(2026-12-21 新增,与 storyline_bgm_selection 内容一致,便于事后排查)
    storyline_transition_plan: Annotated[Optional[dict], _last_wins]          # recommend_transition
    storyline_text_style_plan: Annotated[Optional[dict], _last_wins]          # recommend_text
    storyline_timeline_plan: Annotated[Optional[str], _last_wins]             # plan_timeline_pro / join
    storyline_asr_artifact: Annotated[Optional[str], _last_wins]              # DEPRECATED(2026-11-08 B1):local_asr 节点已删,仅旧 checkpoint 兼容
    storyline_rough_cut_artifact: Annotated[Optional[str], _last_wins]        # DEPRECATED(2026-11-08 B1):speech_rough_cut 节点已删,仅旧 checkpoint 兼容
    storyline_ai_transition_artifact: Annotated[Optional[str], _last_wins]    # generate_ai_transition(2026-11-12 阶段2 起真实生成;未授权/未配 Provider 时显式降级)
    # 2026-11-12 noop 治理阶段2:本次任务的第三方付费生成授权(env
    # STORYLINE_AI_TRANSITION_APPROVED 或本字段任一为 true;阶段6 创建台 UI
    # 接确认控件)。未批准时 0 次 Provider 外呼,只写估算。
    ai_transition_approved: NotRequired[bool]
    # 用户对 AI 转场的自然语言要求(创建台输入;generate_ai_transition .get 容错读,
    # 2026-11-12 边治理阶段6 补声明,无行为变化)
    ai_transition_user_request: NotRequired[str]
    storyline_web_topic_artifact: Annotated[Optional[str], _last_wins]        # search_web_topic(条件)
    # 第14期 Phase 3:登录人工关卡的已提交通过记录(I-07)。全部 NotRequired,
    # 旧 checkpoint 缺字段时读侧一律 .get() 兼容,不隐式当作认证成功。
    # 只存可序列化审计数据(verdict/platform chain hash/session 脱敏 id/时间),
    # **不存**浏览器对象/Cookie/Lock/PID 以外的进程句柄。
    login_gate: NotRequired[Optional[dict]]
    # 第14期 Rev.2:search→gate 有界再入标记(由 search 节点按 verify_human_gate
    # 细分错误写入;graph._route_after_search_web_topic 读取)。NotRequired,
    # 旧 checkpoint 缺字段时 .get 默认不回 gate。
    login_gate_reentry: NotRequired[Optional[dict]]
    # 第20期(2026-12-26):操作者**业务授权**记录,与 state.login_gate(本轮会话验证
    # 记录,pass 被下游消费后即失效)分离。人工确认且服务端复核通过时由登录关卡
    # 写入;QA 时长重试重入关卡时,授权范围一致且未过期、并在**新会话**里 fresh
    # preflight 全部 LOGGED_IN 才可复用(免除重复点击,不免除登录验证)。
    # 只存可序列化审计字段(范围指纹/时刻/操作者标签),不存 nonce/Cookie/Token;
    # 旧 checkpoint 缺字段 = 无授权可复用,走原人工确认路径。
    login_gate_approval: NotRequired[Optional[dict]]
    # 第20期:本 Thread 登录关卡累计通过次数(确认通过 / 自动通过 / 授权复用各计 1;
    # 登录关卡是唯一写入者)。仅用于展示与审计,不参与任何放行判断。
    login_gate_pass_count: NotRequired[int]
    # 第20期:工作流轮次与业务重入原因。qa_gate 决定时长重试时写
    # workflow_cycle_id(首轮 = 1,每次重试 +1)与 workflow_reentry_reason
    # (枚举 "qa_duration_retry");登录关卡处理后把 reason 清回 None,确保检索
    # 异常回关卡等其它重入路径不会被误判成 QA 重试。旧 checkpoint 缺字段按
    # 「首轮 / 非业务重入」处理。
    workflow_cycle_id: NotRequired[int]
    workflow_reentry_reason: NotRequired[Optional[str]]
    # 2026-11-20 第九期:reach-mcp 英文检索产物(独立节点,审查修订版 §4.2)。
    # 清除语义(审查 P0-04):_last_wins 对 None 保持旧值,**空字符串 tombstone
    # 才能清除旧引用**;读侧统一经 _read_json_artifact(空值安全返回 None)。
    storyline_web_topic_en_artifact: Annotated[Optional[str], _last_wins]     # search_web_topic_en(英文线,每轮必写)
    # 2026-10 调序新增的独立键(避免与既有键并发写冲突):
    storyline_search_media_artifact: Annotated[Optional[str], _last_wins]     # DEPRECATED(2026-11-10):search_media 节点已删;该键历史上从无读写者(节点实际写 storyline_media_artifact),仅旧 checkpoint 兼容
    storyline_auto_plan: Annotated[Optional[dict], _last_wins]                # storyline_join(不覆盖 storyline_plan)
    storyline_qa_retry_count: NotRequired[int]            # qa_gate 唯一写入者(无需 reducer)
    # 2026-11-12 noop 治理阶段1:qa 路由信号(qa_gate 唯一写入者,LastValue 每次运行
    # 必然刷新)。旧路由读 status_log[-1],但 status_log 走 _append_unique——固定标签
    # 每轮重复会被去重,任何节点在 qa_retry 之后追加新标签(如 PTP 逐轮不同的
    # warning)都会让路由静默跳过重试。路由以本字段为准;旧 checkpoint 缺字段时
    # 回退旧判据(qa_gate.route_after_storyline_qa 内处理)。
    storyline_qa_route_signal: NotRequired[Optional[str]]
    # 第19期 P0-1:qa_gate 双向时长判定结果(actual/target/容差/状态与是否可达)
    storyline_qa_duration_status: NotRequired[Optional[str]]
    storyline_qa_duration_check: NotRequired[Optional[dict]]
    # 第20期:逐轮时长裁决留痕(每轮一条,只保留最近若干条;qa_gate 唯一写入者),
    # 供「重试必须有改善」判定与 UI 对账。旧 checkpoint 缺字段按无历史处理。
    storyline_qa_duration_history: NotRequired[list[dict]]
    # storyline_targets:{ target_duration_ms, ratio, ... },qa_gate 用
    storyline_targets: NotRequired[Optional[dict]]

    # ===== Phase 5 新增:assembly QC 通道(video-agent-kit 移植,ADR-1~5) =====
    # 产物统一落 outputs/<job_id>/assembly/ 下(plan §6),命名照抄 video-edit-assembly
    # 文件契约。所有字段用 _last_wins(同 storyline_*),原因同 §Phase 4 注解。
    # ``assembly_qc_retry_count`` 由 ``assembly_repair_loop`` 与
    # ``assembly_validate_render_qc`` 各自在自己节点的早退/正常路径上整体覆盖
    # 写入(不会在同一 superstep 内并发写两次),故仍无需 reducer。
    assembly_media_artifact: Annotated[Optional[str], _last_wins]            # 素材 manifest media.json(P1-2 起 dict manifest;旧版为摘要 list)
    assembly_transcript_artifact: Annotated[Optional[str], _last_wins]       # DEPRECATED(2026-11-08 B1):不再读写,仅旧 checkpoint 兼容
    assembly_ingest_artifact: Annotated[Optional[str], _last_wins]           # video_ingest 结果(contact sheet)
    assembly_timeline_path: Annotated[Optional[str], _last_wins]             # 组装出的 timeline.json(plan §第七节 7.3)
    assembly_timeline_validation_path: Annotated[Optional[str], _last_wins]  # validate_timeline 输出
    assembly_preview_path: Annotated[Optional[str], _last_wins]              # render_preview 输出的 mp4 路径
    assembly_qc_report_path: Annotated[Optional[str], _last_wins]            # qc_preview 输出
    assembly_report_path: Annotated[Optional[str], _last_wins]               # 最终 report.md
    assembly_qc_status: Annotated[Optional[str], _last_wins]                 # "pass" | "pass_with_warnings" | "escalated"
    assembly_qc_retry_count: NotRequired[int]                                # 修复循环重试计数
    # 2026-11-20 关卡①条件挂起:运行来源标记 —— 本次运行建图时
    # ASSEMBLY_QC_GATE_ENABLED 是否开启。由 storyline_load_media(START 后
    # 第一个节点,且 QC 开/关两态都会执行)写入,随 checkpoint 持久化;关卡①
    # 据此区分「QC 关闭 → 状态缺失属预期」与「QC 启用 → 状态缺失属异常」,
    # 恢复时不必依赖恢复进程当前的环境变量。None = 旧 checkpoint(标记引入
    # 前的运行),关卡① 对其完整保留旧的无条件挂起行为。
    assembly_qc_gate_enabled: NotRequired[Optional[bool]]

    # ===== 第六期 P1(assembly 前移为草稿内容生产链)新增 =====
    # 原始 storyline_plan 的规范化 JSON sha256(canonical_json_sha256 统一口径),
    # discover 节点写入;DraftPatch 的 base_plan_sha256 绑定它(P1-4),基线漂移
    # 时拒绝应用旧 patch。plan 缺失(stub 模式)时为 None。
    assembly_base_plan_sha256: NotRequired[Optional[str]]
    # P1-3 候选级视觉观察产物(visual_observation.json):candidate_id →
    # frames/sheets/observed_flags;build_timeline 选段的第一证据源。
    # assembly_ingest_artifact 保留同路径指向,旧 checkpoint 兼容读。
    assembly_observation_artifact: Annotated[Optional[str], _last_wins]
    # P1-4 候选编辑计划(CanonicalTimeline dict,已剥内部标记,过模型硬门):
    # build_timeline 产出;P1-7 由 generate_draft 消费(本次范围外,先落 state
    # 与磁盘 artifact 供 QC/repair 链使用)。基线 storyline_plan 永不被覆盖。
    assembly_candidate_plan: Annotated[Optional[dict], _last_wins]
    assembly_candidate_plan_path: Annotated[Optional[str], _last_wins]
    assembly_candidate_plan_sha256: NotRequired[Optional[str]]
    # P1-4 DraftPatch(operations + base_plan_sha256 绑定);QC/repair 链对
    # 同一候选计划迭代时经 apply_patch 重放。
    assembly_draft_patch: Annotated[Optional[dict], _last_wins]
    # P1-5 候选 QC:临时草稿隔离目录(outputs/<job>/assembly/qc_draft/,与剪映
    # 草稿库完全隔离)+ 结构化 QC 报告(issues 带 clip_id/segment_id/code 定位)。
    assembly_candidate_draft_dir: Annotated[Optional[str], _last_wins]
    assembly_candidate_qc_report_path: Annotated[Optional[str], _last_wins]
    # P1-6:结构性 error 标记(fail-closed 判据)—— validate 节点按
    # repair_strategies.STRUCTURAL_CODES 计算;达重试上限且该标记为 True 时
    # 路由 assembly_failed → END,不把坏候选交给 generate_draft。
    assembly_structural_error: NotRequired[bool]
    # P1-6 修复历史(repair_history.json):逐轮前后 sha / issue→op 映射 /
    # patch 指纹(同指纹去重)。
    assembly_repair_history_path: Annotated[Optional[str], _last_wins]
    # P1-7 影响链追踪(influence_trace.json):build_timeline 建档并写本节点
    # contribution,write_report 补齐六节点贡献并固化 final_plan_sha256,
    # generate_draft 消费最终计划后回写 mapped_draft_sha256。
    # (P1-6 遗留隐性断点在此补齐:node_build_timeline 此前已返回该路径键,
    # 但 state 未声明,键值不会进入被追踪的 state 通道。)
    assembly_influence_trace_path: Annotated[Optional[str], _last_wins]
    # P1-7 最终批准计划:write_report 对候选计划做模型硬门 + 双重 hash 一致
    # 校验后正式提交(写 final_plan.json + state 三件套);结构性错误被阻断
    # 或候选缺失时不提交 —— generate_draft 读不到 final plan 即回退原始
    # storyline_plan(QC 关姿态)。正式草稿仍由 generate_draft 单一写入。
    assembly_final_plan: Annotated[Optional[dict], _last_wins]
    assembly_final_plan_path: Annotated[Optional[str], _last_wins]
    assembly_final_plan_sha256: NotRequired[Optional[str]]
    # P1 修复(20261117):最终计划真实提交状态("submitted"|"blocked"|
    # "not_available"),write_report 写入;交付卡 assembly.qc 事件优先消费
    # 本次提交结果,不再因事件先于 state 合并而恒显 not_available。
    assembly_final_status: NotRequired[Optional[str]]
    # P2-1 LLM 调用诊断(build_timeline 产出):llm_attempted / llm_client_type
    # (stub|real|none)/ request_status(ok|empty_response|parse_error|
    # schema_mismatch|exception|timeout|not_attempted)/ selection_stats 等 ——
    # 请求状态与选段采纳状态分离,stub 不冒充真实成功;report.md 渲染。
    assembly_llm_diagnostics: NotRequired[Optional[dict]]

    # ===== 9 个 MCP 工具迁移计划 阶段五(§6.5)新增 =====
    # repair loop 的视觉证据汇总(可疑窗口 + 证据帧路径列表),None = 本轮
    # 未跑视觉复核(开关关闭 / QC 无时间戳类 issue / 工具失败降级)。
    assembly_repair_evidence_path: NotRequired[Optional[str]]
    # 2026-11-12 阶段5批3:draft_source_normalized_path 已移除 —— 零读取方;
    # 归一化产物以草稿 materials.videos[].path 与 manifest 幂等键为准。

    # ===== 2026-11-07 阶段 6:最终 MP4 导出(人工关卡与剪映草稿导入计划)=====
    # export_final_video 节点写:"succeeded" | "failed" | "skipped"(开关关闭)
    # | "disabled"(显式禁用)。导出失败必须显式落在这里 —— 不把"草稿文件存在"
    # 当成"成片交付成功"(计划 §8 阶段 6 验收标准)。
    final_export_status: NotRequired[Optional[str]]
    # 导出结构化报告:路径 / sha256 / 媒体探测结果 / 保真度说明 / 失败原因。
    final_export_report: NotRequired[Optional[dict]]
