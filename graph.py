"""StateGraph 装配(auto-only 单流水线拓扑;2026-11-04 单流水线架构收敛 阶段3)。

完整图拓扑(2026-11-04 起,human 模式与 OpenStoryline Web 前置已删除):
  START
    → storyline_load_media          (19 节点确定性图入口,自动导入素材)
    → generate_draft
    → [ASSEMBLY_QC_GATE_ENABLED=True 时插入 6 节点 QC 通道]
        assembly_discover_and_probe
        → assembly_visual_observe
        → assembly_build_timeline
        → assembly_validate_render_qc      🔁 条件边(route_after_assembly_qc):
            ├─→ assembly_repair_loop       (未达标且 retry < MAX)
            │     ↻ assembly_validate_render_qc
            └─→ assembly_write_report      (达标 / retry 达上限 → 软降级)
        → node_06_human_reorder            ⏸ interrupt("①") 仅 QC 降级(escalated)时挂起;
                                              QC 正常/关闭自动通过(2026-11-20 条件挂起)
      [ASSEMBLY_QC_GATE_ENABLED=False 时:generate_draft 直接到 node_06_human_reorder]
    → node_07_speed_fit                🔁 条件边(route_after_speed_fit):
      ├─→ node_08_add_subtitles  (达标;节点本体已产出 snapshot2 并写 state)
      ├─→ node_07_speed_fit      (未达标,retry_counts < MAX_RETRY)
      └─→ escalate_guardrail_failure → END  (重试超限)
    → node_08_add_subtitles            (字幕主干兼容节点;B1 ASR 移除后不再转写语音)
    ├─→ [中文线] node_10_inject_text_fx
    │              → node_14_make_covers
    │              → node_15_localize_covers_en ──────────────┐
    └─→ [英文线] fork_draft_for_english_branch                  │
                   → node_16a_translate_and_check  (无源字幕时正常 skip)
                     ├→ node_08b_add_subtitles_en → node_10b_inject_text_fx_en ─┐
                     └→ node_17a_synthesize_english_tts(只合成,不碰草稿) ────────┤
                                                                    [10b,17a] → node_17_inject_english_tts ─┤
                                                                ▼
    ⇒ node_09_inject_fx              (汇合屏障:node_15 与 node_17 都完成才触发)
    → node_11_inject_sticker         (尾链 09/11/09b/12/13 同时作用于中英两份草稿;SDK 编译汇合点)
    → node_09b_inject_opening_hook   (开场钩子:前 3 秒免费开场特效 + 大字标题;编译后落稿,2026-11-22 后移)
    → node_12_human_add_bgm          ⏸ interrupt("②")
    → node_13_adjust_volume
    → join_before_delivery           (交付 QA 闸门 + required-feature gate,单前驱)
    → 🔁 条件边(route_after_join_qa,阶段 6):
      ├─→ END                         (gate 通过)
      ├─→ delivery_qa_repair         (gate 失败未修复:重跑幂等修复节点 → 回 join 复检)
      └─→ delivery_qa_failed         (复检仍失败:raise → run.failed,不静默 END)

2026-11-04 单流水线架构收敛(阶段3,见《单流水线架构设计与分阶段执行计划
评审修订版》§6 阶段3 / R-03 / R-10 / R-11):
- ``STORYLINE_MODE`` 固定为 ``auto``(config.py import 时校验,传其他值直接报错);
  human 模式 5 节点(checkpoint0_storyline_plan / import_video / get_storyboard_plan /
  launch_openstoryline / open_preview)与 ``nodes/storyline/fusion.py`` 融合层整体删除。
- 图入口重接:``START → storyline_load_media``,不再经过 OpenStoryline Web
  探测 / 打开预览(旧 Web 生命周期由删除前的 start_production.ps1 管)。
- ``clean_cache`` 节点删除(R-10):唯一触发入口 ``POST /api/system/clean-cache``
  已随旧聊天运行时(阶段2)删除,缓存清理能力如需保留另做独立 CLI 设计。
- 保留:关卡①②(interrupt + resume,``agent_gate resume`` / 直接 CLI
  ``scripts/resume_workflow.py`` 放行)、assembly QC 六节点、speed-fit
  guardrail、中英双语线、列表 fan-in 汇合、交付前 QA。
  (历史注:当时为关卡①②③;关卡③已于 2026-11-15 整体删除,见文末;
  关卡①自 2026-11-20 起改为条件挂起 —— 仅 assembly QC 降级时挂起复核,
  编号与恢复契约不变,见文末。)

2026-10 调序(保留,见《auto-video-editor节点调序与全量工作流设计执行计划》):
- 英文线补 ``node_08b_add_subtitles_en`` / ``node_10b_inject_text_fx_en``;
- ``node_09/11/12/13`` 全部推迟到 ``node_17`` 之后(列表型 fan-in 保证先后);
- K3=B(历史:关卡③已于 2026-11-15 删除,``node_10b`` 曾普通直连 17;现与 17a 列表汇合);K2=B:尾链四节点内部同时处理中英草稿;
- ``node_08 → fork`` 显式依赖:16a 的翻译源 = node_08 写出的中文字幕段
  ``subtitle_segments_zh``(``asr_segments_zh`` 仅作旧 checkpoint 兼容兜底,
  2026-11-08 B1 ASR 移除后新流程不再产出);
- 人工关卡剩 ①②;③已于 2026-11-15 整体删除。

2026-11 节点调序(见《节点流程顺序评估与调序设计执行计划》):
- ``node_17a_synthesize_english_tts``:英文配音合成前移,由 16a 触发,与 08b / 15
  同超步并行;``node_17`` 只写草稿,``[10b, 17a] → 17`` 列表屏障;
- ``prewarm_subtitle_scout``:字幕侦察前移,由 split_shots 触发,与 understand_clips
  并行;``[filter_clips, prewarm_subtitle_scout] → group_clips`` 列表屏障。QA 重试
  经条件边直达 group_clips,不经此屏障,预备节点在回路上游只跑一次。

2026-10 接入原"不可达节点"(保留,见《不可达节点接入LangGraph设计与执行计划》):
- ``storyline_search_web_topic``:2026-11-14 依赖约简阶段5 起改为
  ``storyline_group_clips`` **并行 fan-out** 触发(与模板推荐同时),经
  ``[模板推荐, 检索]→generate_script`` 双源屏障汇入;节点每轮必跑 —— 检索开关
  关闭或 ``build_web_topic_query`` 构造不出非空检索词时节点内部软跳过(不发
  网络请求)。不再是 load_media 后的死胡同旁支,也不再是条件路由分支。
- ``storyline_generate_ai_transition`` 单源边挂 ``recommend_transition`` 之后
  (2026-11-14 依赖约简阶段1;历史:2026-11-12 边治理阶段3 曾为屏障 [GC, RTR]);
  ``plan_timeline_ai_transition`` 屏障 [PTP, GAT] 后接管 qa_gate 的屏障位
  (``STORYLINE_ENABLE_AI_TRANSITION``,默认开,**建图时读取**,改开关要重启进程)。
- ⚠️ 屏障规则(D10):**每轮并非必跑**的节点绝不能放进任何 fan-in 屏障 ——
  qa 重试回路不会重跑它们的上游,屏障永远凑不齐,图会静默 END。
  (历史:web_topic 曾是条件触发节点受此约束;2026-11-14 依赖约简阶段5 起它
  每轮必跑、内部软跳过,已可进入 ``[STR, WT]→GS`` 屏障。)
  AI 转场两节点每轮必跑(建图时按开关决定接不接),可以进屏障。
  (``storyline_local_asr`` / ``storyline_speech_rough_cut`` 曾是条件旁支,
  2026-11-08 B1 ASR 移除已整体删除,``split_shots`` 改为静态直连 ``understand_clips``。)
- qa 重试路由以 ``storyline_qa_route_signal``(qa_gate 每次必写)为准;仅旧 checkpoint
  缺该字段时才回退读 ``status_log`` 末条(qa_gate.py)。

Week 5 关键改动(历史记录):
- ``node_16_translate_subtitles`` 曾拆为 ``node_16a_translate_and_check`` +
  ``node_checkpoint3_layout_review``,条件边 ``route_after_translate`` 据
  ``layout_issues_detected`` 二选一走向(历史)。
- 关卡①/②/③ payload ``checkpoint`` 字段统一为 ``"①"/"②"/"③"``(旧值保留在
  ``legacy_id`` 字段,``agent_gate resume`` / ``scripts/resume_workflow.py`` 按它匹配)。

2026-11-15 关卡③整体删除(第六期,执行记录见 docs/第六期开发):
- ``node_checkpoint3_layout_review`` 节点、``route_after_translate`` 条件边、
  16a 布局检测 qc 链(subtitle_build/render/qc 编排)与 ``layout_issues`` /
  ``layout_issues_detected`` / ``preview_video_path`` /
  ``subtitle_qc_evidence_frames`` 四个 state 键一并删除;
  ``node_10b_inject_text_fx_en`` 改普通直连 ``node_17_inject_english_tts``
  (node_15/node_17 列表 fan-in 汇入 node_09 的语义不变)。
- 产品行为变化:英文字幕布局自动检测随本次决策移除(能力层
  ``subtitle_build/render/qc`` 保留,另有消费方);人工关卡剩 ①/②;
  SCHEMA_VERSION 8→9(拓扑变更,前端布局缓存失效)。

汇合:node_15 与 node_17 通过 ``add_edge([...], "node_09_inject_fx")`` 单次调用汇入,
LangGraph fan-in 自动等齐两条分支后才触发尾链首节点;``join_before_delivery`` 只做交付前 QA。

关卡①/②/③ 使用 ``langgraph.types.interrupt``,需要 checkpointer。
PostgreSQL 统一改造后(checkpointer 统一为 PostgreSQL,方案 §4.1 / §4.2):
- 生产:``get_checkpointer()`` → ``AsyncPostgresSaver``(唯一持久化后端);
- 单测:``make_checkpointer("memory")`` → ``InMemorySaver``;
- ``build_graph()`` **不再**自动兜底创建 saver —— 未注入就明确报错,
  避免"悄悄退化成无持久化"导致挂起任务查不到(方案 §8 风险表)。
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from typing import Optional

from langgraph.graph import END

from config import (
    NODE_07_MAX_RETRY,
    resolve_draft_dir,
)
from monitoring.heartbeat_writer import start_heartbeat

# pre-flight 依赖只在用户显式打开时才 import,避免现有测试多走依赖链
PreflightConfig = None  # type: ignore[assignment]
PreflightError = None   # type: ignore[assignment]
from nodes.node_05_generate_draft import generate_initial_jianying_draft
from nodes.node_06_human_reorder import human_reorder
from nodes.node_07_speed_fit import route_after_speed_fit, speed_fit
from nodes.node_08_add_subtitles import add_subtitles
from nodes.node_08b_add_subtitles_en import add_subtitles_en
from nodes.node_09_inject_fx import inject_fx
from nodes.node_09b_inject_opening_hook import inject_opening_hook
from nodes.node_10_inject_text_fx import inject_text_fx, inject_text_fx_en
from nodes.node_11_inject_sticker import inject_sticker
from nodes.node_12_human_add_bgm import human_add_bgm
from nodes.node_13_adjust_volume import adjust_volume
from nodes.node_14_make_covers import node_14_make_covers
from nodes.node_15_localize_covers_en import node_15_localize_covers_en
from nodes.node_16a_translate_and_check import node_16a_translate_and_check
from nodes.node_17_inject_english_tts import node_17_inject_english_tts
from nodes.node_17a_synthesize_english_tts import node_17a_synthesize_english_tts
from nodes.node_delivery_qa_repair import delivery_qa_failed, delivery_qa_repair
from nodes.node_fork_english_branch import fork_draft_for_english_branch
from nodes.node_join_before_delivery import join_before_delivery
from nodes.prewarm_subtitle_scout import prewarm_subtitle_scout_node
from state import WorkflowState

# ---------------------------------------------------------------------------
# Phase 5:assembly QC 通道节点(plan §七 / ADR-1~5 / §十 阶段四)
# ---------------------------------------------------------------------------
# 6 个新节点:discover → visual_observe → build_timeline → validate/render/qc
# → repair_loop (条件) → write_report。所有节点都注册到图中,但当
# ``ASSEMBLY_QC_GATE_ENABLED=false`` 时不接边,等价于改动前状态。
from nodes.assembly import (
    assembly_visual_observe_node,
    assembly_build_timeline_node,
    assembly_discover_and_probe_node,
    assembly_repair_loop_node,
    assembly_validate_render_qc_node,
    assembly_write_report_node,
    route_after_assembly_qc,
)

# ---------------------------------------------------------------------------
# auto 链 qa_gate / join_storyline(plan_v4 §2.2)
# ---------------------------------------------------------------------------
from nodes.storyline import (
    qa_gate as _qa_gate_mod,
    join_storyline as _join_storyline_mod,
)
from nodes.storyline.node_load_media import storyline_load_media_node
from nodes.storyline.node_login_gate import storyline_login_gate_node
from nodes.storyline.node_search_web_topic import storyline_search_web_topic_node
from nodes.storyline.node_search_web_topic_en import (
    storyline_search_web_topic_en_node,
)
from nodes.storyline.node_split_shots import storyline_split_shots_node
from nodes.storyline.node_generate_ai_transition import (
    storyline_generate_ai_transition_node,
)
from nodes.storyline.node_understand_clips import storyline_understand_clips_node
from nodes.storyline.node_filter_clips import storyline_filter_clips_node
from nodes.storyline.node_group_clips import storyline_group_clips_node
from nodes.storyline.node_generate_script import storyline_generate_script_node
from nodes.storyline.node_script_template_recommendation import (
    storyline_script_template_recommendation_node,
)
from nodes.storyline.node_generate_voiceover import (
    storyline_generate_voiceover_node,
)
from nodes.storyline.node_select_bgm import storyline_select_bgm_node
from nodes.storyline.node_recommend_transition import (
    storyline_recommend_transition_node,
)
from nodes.storyline.node_recommend_text import storyline_recommend_text_node
from nodes.storyline.node_plan_timeline_pro import (
    storyline_plan_timeline_pro_node,
)
from nodes.storyline.node_plan_timeline_ai_transition import (
    storyline_plan_timeline_ai_transition_node,
)
from nodes.storyline._common import target_duration_ms
from storyline_capabilities.ai_transition_client import is_ai_transition_enabled


# ---------------------------------------------------------------------------
# storyline_join 之后的条件路由(auto-only;Week 5 起 generator 的兜底语义保留;
# 2026-11-15 第六期 P1-1:assembly 六节点前移到 storyline_join 与 generate_draft
# 之间 —— QC 开启时成功流量先进 assembly 链做候选计划 QC,由
# assembly_write_report 交棒 generate_draft)
# ---------------------------------------------------------------------------
def _route_after_storyline_join(state: WorkflowState) -> str:
    """storyline_join 之后的条件路由(只在 QC 两种姿态之间选路,没有 END 出口)。

    - ``ASSEMBLY_QC_GATE_ENABLED=True`` → ``assembly_discover_and_probe``
      (assembly 六节点先完成候选编辑计划的 QC/修复,再交棒 generate_draft)
    - ``False`` → ``generate_draft``(应急直连,QC 关闭姿态)

    join 恒写出真值 ``storyline_plan``(时间线文件缺失 / 空值 / 损坏 → 占位时间线;
    合约非法 → 仍写出原值,交 node_05 校验),所以不存在"无 plan 走 END"的分支;
    clips=0 的空时间线由 node_05 的空 storyline fail-closed 拦截。

    运行时读 ``config.ASSEMBLY_QC_GATE_ENABLED``(属性访问,单测
    monkeypatch 生效;与 _build_state_graph 内接线块的读法一致)。
    """
    import config as _config

    if _config.ASSEMBLY_QC_GATE_ENABLED:
        return "assembly_discover_and_probe"
    return "generate_draft"


# ---------------------------------------------------------------------------
# 第14期 Rev.2(2026-12-12)登录关卡 / 中文检索条件路由 + join 屏障
# ---------------------------------------------------------------------------
def _route_after_login_gate(state: WorkflowState) -> str:
    """login_gate 出口显式枚举(§4.7 路由表,不写"除 cancel 外都继续")。

    - pass / off-noop → search_web_topic;
    - cancelled → END(run outcome=cancelled,由事件层落库);
    - configuration_error → 显式失败终点 END(failed);
    - waiting_human / session_unavailable / blocked_retryable → 节点内部保持
      interrupt,理论上不会正常 return;若真 return(异常兜底)也不得进搜索,
      回 gate 继续等待,绝不静默放行。
    """
    rec = state.get("login_gate") if isinstance(state.get("login_gate"), dict) else {}
    verdict = str(rec.get("verdict") or "")
    if verdict == "cancelled":
        return "__end__"
    if verdict == "configuration_error":
        return "__end__"
    if verdict == "pass":
        return "storyline_search_web_topic"
    # off 模式 / 无记录:gate no-op,搜索节点走旧技术预检兼容路径,可进入检索。
    # 生产 required/auto_on_fail 模式下,等待态由节点内 interrupt 保持,不会
    # 以 "waiting verdict" 正常 return;若真出现 unavailable 等待态,则回 gate
    # 继续等待,不得静默放行进入检索。
    import config as _cfg

    if str(getattr(_cfg, "STORYLINE_LOGIN_HUMAN_GATE", "required")) == "off":
        return "storyline_search_web_topic"
    # 非 off 模式却没有终态 verdict = 异常兜底:回关卡继续等待,绝不静默放行。
    return "storyline_login_gate"


def _route_after_search_web_topic(state: WorkflowState) -> str:
    """search 出口:可恢复 gate 异常有界回 gate;其它终态经 join 汇入文案。"""
    marker = state.get("login_gate_reentry") if isinstance(
        state.get("login_gate_reentry"), dict
    ) else {}
    if bool(marker.get("required")):
        return "storyline_login_gate"
    return "storyline_web_topic_join"


def _storyline_web_topic_join_node(state: WorkflowState) -> dict:
    """中文检索最终完成信号(join barrier 源)。

    只做屏障汇聚与留痕,不重复执行检索、不写产物;search 的 gate 未通过/
    cancel/config error 分支由条件路由拦下,不会到达本节点。
    """
    from nodes.storyline._common import append_status_tag

    return {"status_log": append_status_tag(state, "storyline_web_topic_join_done")}


# ---------------------------------------------------------------------------
# (2026-11-14 依赖约简阶段5)``_storyline_route_after_template_rec`` 条件路由
# 已删除:web_topic 节点改为每轮必跑(开关关闭/检索词为空时节点内部软跳过,
# 只落 skipped 标签、不发网络请求),与模板推荐并行 fan-out 后经
# ``[STR, WT]→GS`` 双源屏障汇入文案。历史:2026-11-12 noop 治理阶段1 曾把
# 检索条件路由挂到模板推荐出口(更早挂 group_clips)—— 条件路由改为并行屏障
# 后「路由放行 ⇒ 节点能构造检索词」的一致性约束由节点内部的同一 builder 自检。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# (2026-11-15 第六期)``route_after_translate`` 条件路由已随关卡③整体删除:
# 曾挂在 node_10b_inject_text_fx_en 之后,按 ``layout_issues_detected`` 二选一
# 走向 ``node_checkpoint3_layout_review``(③,interrupt)/ ``node_17_inject_english_tts``
# (旁路)。关卡③节点、16a 布局检测 qc 链一并删除后,10b 改普通直连 node_17
# (node_15/node_17 列表 fan-in 汇入 node_09 的语义不变,见下方英文线接线处)。
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 阶段 6 条件边(效果缺失修复):交付 QA required-feature gate 阻断路由
# ---------------------------------------------------------------------------
def route_after_join_qa(state: WorkflowState) -> str:
    """join_before_delivery 之后的条件路由(计划 §8 阶段 6 任务 4)。

    - gate 未失败(required 类别全 passed/not_applicable)→ END;
    - gate 失败且尚未修复过 → ``delivery_qa_repair``(重跑幂等修复节点,
      回边到 join 复检);
    - gate 失败且修复过仍失败 → ``delivery_qa_failed``(raise → run.failed,
      不允许静默 END)。

    判据读 ``join_qa_report.gate_failed``(join 节点写,见
    :func:`draft_ops.draft_integrity.build_qa_categories`),与
    ``delivery_qa_retry_count``(repair 唯一写入者)。
    """
    report = state.get("join_qa_report") or {}
    if not report.get("gate_failed"):
        return END
    if not state.get("delivery_qa_retry_count"):
        return "delivery_qa_repair"
    return "delivery_qa_failed"


# ---------------------------------------------------------------------------
# 升级节点:节点 7 重试超限后的终止点
# ---------------------------------------------------------------------------
def escalate_guardrail_failure(state: WorkflowState) -> dict:
    """节点 7 连续 NODE_07_MAX_RETRY 次重试仍未达标时的兜底:写 error_log + 终止。

    P1(决定 1 选 B):目标时长读 ``state.storyline_targets.target_duration_ms``
    (创建台可调,缺省 35s),文案随目标动态化,不再写死 "35s"。
    """
    target_s = target_duration_ms(state) / 1000
    errors = list(state.get("error_log", []) or []) + [
        f"[node_07] 护栏节点连续 {NODE_07_MAX_RETRY} 次重试仍未将总时长压到 {target_s:g}s 以内,流程升级",
    ]
    log = list(state.get("status_log", []) or []) + ["guardrail_failed"]
    return {**state, "error_log": errors, "status_log": log}


# ---------------------------------------------------------------------------
# (2026-11-14 依赖约简阶段4)bridge_snapshot2 桥接节点已删除:快照②生产移入
# speed_fit 节点本体(放行路径直写 state.snapshot2_path),路由函数只返回标签,
# 条件边 mapping 直连 node_08_add_subtitles。历史:条件边不能返回 state,曾靠
# 本节点调 get_snapshot2_path 从磁盘重定位快照并写 state。
# ---------------------------------------------------------------------------
# Week 5:Postgres checkpointer asynccontextmanager
# ---------------------------------------------------------------------------
import contextlib


@contextlib.asynccontextmanager
async def get_checkpointer():
    """Week 5 计划 §4.6:Postgres checkpointer 的异步 context manager。

    用法(生产 main 入口):
        async with get_checkpointer() as saver:
            graph = build_graph(checkpointer=saver)
            await graph.ainvoke(state, config)

    关键步骤:
    1. ``AsyncPostgresSaver.from_conn_string(uri)`` — uri 来自统一 DSN 解析层
    2. ``await saver.setup()`` — 首次使用建表(checkpoints / checkpoint_blobs /
       checkpoint_writes),幂等
    3. yield saver 供 build_graph 使用
    4. context manager 退出时 saver 自行清理

    Raises:
        RuntimeError: 未安装 ``langgraph-checkpoint-postgres``;或
            ``APP_ENV=production`` 且设置了 ``AGENT_GATE_POSTGRES_URI``
            (统一解析层 B-T4 生产防护)。
    """
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    except ImportError as e:
        raise RuntimeError(
            "Postgres checkpointer 需要 langgraph-checkpoint-postgres 包,"
            "请先 pip install langgraph-checkpoint-postgres psycopg[binary,pool]"
        ) from e

    # B-T2(环境变量传播链路优化):改用统一 DSN 解析层,与 agent_gate worker
    # 共用同一套优先级与空值回退 —— 两条 LangGraph 路径不再可能因解析规则
    # 不同而连到不同数据库(执行设计 §4.3 的 P0;原 ``os.environ.get`` 自有
    # 解析与空值检查一并删除)。
    from db.postgres_config import resolve_postgres_target

    uri = resolve_postgres_target().uri

    # ⚠️ 必须先设 JSONB 的 dumps:本机库编码是 SQL_ASCII,psycopg3 默认
    # ``ensure_ascii=True`` 会把中文写成 ``\uXXXX``,PG 无法把它翻译成 SQL_ASCII
    # ⇒ ``UntranslatableCharacter``。这是**进程级全局**设置,LangGraph saver
    # 内部用的 ``Jsonb(...)`` 也吃这一套(方案 §3.2 A5)。
    from db.connection import configure_json_dumps

    configure_json_dumps()

    # AsyncPostgresSaver.from_conn_string 返回一个 AsyncContextManager(可作 async with)
    # 但我们要让外层直接 yield saver,需要在内部 __aenter__ 拿到实例
    saver_cm = AsyncPostgresSaver.from_conn_string(uri)
    async with saver_cm as saver:
        # 首次使用建表(幂等);Week 5 计划 §3.3 "破坏性变更应急" 文档明示
        await saver.setup()
        yield saver


# ---------------------------------------------------------------------------
# thread_id 归一(方案 §3.2 A2 / §3.1 M2)
# ---------------------------------------------------------------------------
def normalize_thread_id(thread_id: object) -> str:
    """把 thread_id 归一成 ``str``;**拒绝 bytes**。

    为什么必须拒绝 bytes
    ------------------
    ``langgraph.checkpoint.postgres`` 的 saver 把
    ``config["configurable"]["thread_id"]`` **原样透传**给 psycopg3
    (``langgraph/checkpoint/postgres/__init__.py`` 的 ``put`` / ``aput``)。
    psycopg3 把 Python ``bytes`` 写进 ``TEXT`` 列时,会存成 ``\\x<hex>`` 字面量。

    结果:同一个逻辑线程被分裂成**两套 thread_id** ——
    文本版(``video-wiring-001``)与 hex 版(``\\x766964656f...``)。
    查 ``WHERE thread_id = 'xxx'`` 会漏掉续跑的那一半,挂起任务查不到、续跑断链。

    本机实测(2026-10-29):``video-wiring-001`` 40 条(step -1→38)+
    ``\\x766964656f2d776172696e672d303031`` 22 条(step 39→60),正好接续。

    Raises:
        TypeError: thread_id 不是 ``str``(尤其是 bytes)。
        ValueError: thread_id 为空 / 只有空白。
    """
    if isinstance(thread_id, (bytes, bytearray, memoryview)):
        raise TypeError(
            "thread_id 必须是 str,不能是 bytes —— psycopg3 会把 bytes 写进 TEXT 列成 "
            f"\\x<hex> 字面量,导致同一逻辑线程分裂成两套 thread_id"
            f"(got {type(thread_id).__name__})"
        )
    if not isinstance(thread_id, str):
        raise TypeError(
            f"thread_id 必须是 str(got {type(thread_id).__name__})"
        )
    value = thread_id.strip()
    if not value:
        raise ValueError("thread_id 不能为空")
    return value


# ---------------------------------------------------------------------------
# 图构建
# ---------------------------------------------------------------------------
def build_graph(
    checkpointer=None,
    *,
    thread_id: str = "default",
    start_heartbeat_thread: bool = True,
    run_preflight: bool = False,
    preflight_config: Optional["PreflightConfig"] = None,
):
    """装配 17 节点 + 1 升级节点 + 1 桥接节点的完整图。

    Args:
        checkpointer: 已构造的 checkpointer。**必填** —— 为 ``None`` 时直接抛
            ``RuntimeError``,不再自动兜底(方案 §4.2)。
            生产用 ``get_checkpointer()``(AsyncPostgresSaver),
            单测用 ``make_checkpointer("memory")``(InMemorySaver)。
        thread_id: 工作流线程 ID;必须是 ``str``(见 ``normalize_thread_id``)。
        start_heartbeat_thread: 是否同时启动心跳写线程(默认 True)。
            单测可传 False 避免 IO。
        run_preflight: 是否在 compile 前执行 pre-flight 自检(默认 False,
            保持现有 84 条测试零改动)。主入口 ``scripts/run_workflow.py``
            应设为 True。
        preflight_config: 传入自定义 ``PreflightConfig``;None 时使用
            ``PreflightConfig.from_env()``。仅 ``run_preflight=True`` 时生效。

    Returns:
        CompiledStateGraph 实例。

    Raises:
        RuntimeError: 未注入 checkpointer。
        PreflightError: pre-flight 任一步骤失败时抛出。
        TypeError / ValueError: thread_id 不是合法的 str。
    """
    if run_preflight:
        # 延迟 import,确保 84 条现有测试不会因 preflight 模块失败而崩
        from runtime.preflight import (
            PreflightConfig as _PC,
            PreflightError as _PE,
            run_preflight as _run_preflight,
        )

        # 让模块级 hint 跟着实际导入同步,便于类型检查
        global PreflightConfig, PreflightError
        PreflightConfig = _PC  # type: ignore[assignment]
        PreflightError = _PE   # type: ignore[assignment]

        cfg = preflight_config or _PC.from_env()
        result = _run_preflight(cfg)
        if not result.ok:
            failed = result.first_failure()
            assert failed is not None  # ok=False 时 first_failure 必非空
            raise _PE(
                f"pre-flight 在 step={failed.step!r} 失败: {failed.error}"
            )

    # thread_id 归一(方案 §3.2 A2):必须是 str,否则 saver 会写出 \\x<hex> 版。
    thread_id = normalize_thread_id(thread_id)

    if checkpointer is None:
        raise RuntimeError(
            "build_graph() 必须显式注入 checkpointer"
            "(生产用 graph.get_checkpointer(),单测用 make_checkpointer('memory'))"
            "—— 不再自动兜底,避免悄悄退化成无持久化。"
        )

    if start_heartbeat_thread:
        try:
            start_heartbeat()
        except Exception:  # noqa: BLE001 — 心跳失败不应阻塞图编译
            pass

    g = _build_state_graph()
    return g.compile(checkpointer=checkpointer)


def _build_state_graph():
    """构造 StateGraph 拓扑(不 compile,便于单测替换 checkpointer)。

    auto-only(2026-11-04 阶段3):``START`` 直达 ``storyline_load_media``,
    human 模式 5 节点与 fusion 融合层已删除(见模块 docstring)。
    """
    from langgraph.graph import START, StateGraph

    g = StateGraph(WorkflowState)

    # ---- 节点 5(用 wrapper 注入 draft_dir)----
    def generate_draft_wrapped(state):
        """节点 5 wrapper — Week 3 测试支持。

        行为:
        - 若 state["draft_path"] 指向已存在的 draft_content.json(测试 fixture 已预置),
          跳过实际写入,直接返回现有 state(保持原有 draft_path / encryption_status / strategy)
        - 否则按默认 draft_dir 生成草稿(生产路径)
        """
        existing = state.get("draft_path")
        if existing and Path(existing).exists():
            # 测试 fixture 已预置 draft — 不重写,直接通过
            return state
        draft_dir = resolve_draft_dir(state)
        return generate_initial_jianying_draft(state, draft_dir)

    g.add_node("generate_draft", generate_draft_wrapped)

    # ---- 关卡① + 护栏 + 关卡② (Week 3) ----
    g.add_node("node_06_human_reorder", human_reorder)
    g.add_node("node_07_speed_fit", speed_fit)
    g.add_node("escalate_guardrail_failure", escalate_guardrail_failure)
    g.add_node("node_08_add_subtitles", add_subtitles)
    g.add_node("node_09_inject_fx", inject_fx)
    g.add_node("node_09b_inject_opening_hook", inject_opening_hook)
    g.add_node("node_10_inject_text_fx", inject_text_fx)
    g.add_node("node_10b_inject_text_fx_en", inject_text_fx_en)
    g.add_node("node_11_inject_sticker", inject_sticker)
    g.add_node("node_12_human_add_bgm", human_add_bgm)
    g.add_node("node_13_adjust_volume", adjust_volume)

    # ---- Phase 5:assembly QC 通道(plan §七 / §十 阶段四)----
    # ADR-3:默认 ASSEMBLY_QC_GATE_ENABLED=True → 6 节点全部接进图;
    # 设为 False 时只 add_node 不接边,等价于改动前状态,human-mode 关卡①
    # 不会突然被打破。
    g.add_node("assembly_discover_and_probe", assembly_discover_and_probe_node)
    g.add_node("assembly_visual_observe", assembly_visual_observe_node)
    g.add_node("assembly_build_timeline", assembly_build_timeline_node)
    g.add_node("assembly_validate_render_qc", assembly_validate_render_qc_node)
    g.add_node("assembly_repair_loop", assembly_repair_loop_node)
    g.add_node("assembly_write_report", assembly_write_report_node)

    # ---- Week 4 节点 + Week 5 拆分(7 个)----
    g.add_node("fork_draft_for_english_branch", fork_draft_for_english_branch)
    g.add_node("node_14_make_covers", node_14_make_covers)
    g.add_node("node_15_localize_covers_en", node_15_localize_covers_en)
    g.add_node("node_16a_translate_and_check", node_16a_translate_and_check)
    g.add_node("node_08b_add_subtitles_en", add_subtitles_en)
    g.add_node("node_17_inject_english_tts", node_17_inject_english_tts)
    g.add_node("node_17a_synthesize_english_tts", node_17a_synthesize_english_tts)
    g.add_node("join_before_delivery", join_before_delivery)
    # 2026-11-09 阶段 6(效果缺失修复):required-feature gate 阻断路由两节点
    g.add_node("delivery_qa_repair", delivery_qa_repair)
    g.add_node("delivery_qa_failed", delivery_qa_failed)

    # ---- auto 链 17 节点 + qa_gate + join_storyline(plan_v4 §2.2 / §2.3)----
    # (2026-11-10:storyline_search_media「检索素材」节点已整体移除;
    #  2026-11-12 边治理阶段5:storyline_render_video 节点已整体移除)
    g.add_node("storyline_load_media", storyline_load_media_node)
    # 检索节点:2026-11-14 依赖约简阶段5 起每轮必跑(与模板推荐并行 fan-out,
    # 开关关/无检索词时节点内部软跳过);历史:2026-11-10 前置化阶段3 条件前置、
    # 2026-11-12 noop 治理阶段1 条件路由挂模板推荐出口 —— 均已随并行化删除
    # 第14期 Phase 3:登录人工关卡节点(中文检索前置门禁)。off 模式 no-op,
    # 其它模式挂 checkpoint="login_gate";只替换 GC→WT 入边,不动 STR/英文并行。
    g.add_node("storyline_login_gate", storyline_login_gate_node)
    g.add_node("storyline_search_web_topic", storyline_search_web_topic_node)
    # Rev.2:中文检索 join 屏障源(gate 未通过/取消/配置错误不得到达)
    g.add_node("storyline_web_topic_join", _storyline_web_topic_join_node)
    # 英文线检索节点(2026-11-20 第九期):reach-mcp 海外检索,独立开关/产物/
    # 缓存;每轮必跑(开关关/Mock 翻译器 → 节点内部写 skipped 产物,零网络)
    g.add_node(
        "storyline_search_web_topic_en", storyline_search_web_topic_en_node
    )
    g.add_node("storyline_split_shots", storyline_split_shots_node)
    # 2026-10 已接入:与 plan_timeline_pro 并排(RTR→GAT 单源边,二者汇入 [PTP, GAT]→PTAT 屏障;建图时按开关接边)
    g.add_node(
        "storyline_generate_ai_transition",
        storyline_generate_ai_transition_node,
    )
    g.add_node("storyline_understand_clips", storyline_understand_clips_node)
    g.add_node("storyline_filter_clips", storyline_filter_clips_node)
    g.add_node("prewarm_subtitle_scout", prewarm_subtitle_scout_node)
    g.add_node("storyline_group_clips", storyline_group_clips_node)
    g.add_node("storyline_generate_script", storyline_generate_script_node)
    g.add_node(
        "storyline_script_template_recommendation",
        storyline_script_template_recommendation_node,
    )
    g.add_node("storyline_generate_voiceover", storyline_generate_voiceover_node)
    g.add_node("storyline_select_bgm", storyline_select_bgm_node)
    g.add_node("storyline_recommend_transition", storyline_recommend_transition_node)
    g.add_node("storyline_recommend_text", storyline_recommend_text_node)
    g.add_node("storyline_plan_timeline_pro", storyline_plan_timeline_pro_node)
    # 2026-10 已接入:plan_timeline_pro + generate_ai_transition 之后、qa_gate 之前
    g.add_node(
        "storyline_plan_timeline_ai_transition",
        storyline_plan_timeline_ai_transition_node,
    )
    g.add_node("storyline_qa_gate", _qa_gate_mod.storyline_qa_gate_node)
    g.add_node("storyline_join", _join_storyline_mod.storyline_join_node)

    # ---- 边 ----
    # auto-only 入口(2026-11-04 阶段3):START 直达 auto 链首,
    # 不再经过 OpenStoryline Web 探测(launch_openstoryline)/ 打开预览(open_preview)。
    # 前置条件(素材路径 / 输出目录 / 配置)由入口层负责:
    # - 直接 CLI:scripts/run_workflow.py(--initial-state-json / 默认素材回退)
    # - Agent 路径:agent_gate worker(run_start / drive,safe_media_path 白名单)
    g.add_edge(START, "storyline_load_media")

    # ---- 阶段 7 拓扑收尾 + Phase 5 assembly QC 通道边(plan §八 / ADR-3)----
    # 2026-11-15 第六期 P1-1(assembly 前移,设计文档 §2.1):六节点的入口改挂
    # ``storyline_join`` 成功条件路由(见 ``_route_after_storyline_join``),
    # 出口 ``assembly_write_report`` 交棒 ``generate_draft`` —— assembly 在草稿
    # 生成**之前**完成候选编辑计划的 QC/修复;``generate_draft`` 仍是唯一正式
    # 草稿写入者,生成后直连 ``node_06_human_reorder``(两态均保留)。
    # 2026-11-20 关卡①条件挂起:node_06 节点内部按 QC 状态自动通过或挂起
    # 复核(仅 escalated 挂起),本图拓扑不变。
    # ``ASSEMBLY_QC_GATE_ENABLED=False``(应急关闭):``storyline_join`` 条件路由
    # 直接 → ``generate_draft``,add_node 注册的 6 个 assembly 节点不接边,
    # 不参与执行(plan §11 验收项"应急关闭生效")。
    #
    # 运行时读 ``config.ASSEMBLY_QC_GATE_ENABLED``,不走模块顶层 import 的本地
    # 绑定(单测用 ``monkeypatch.setattr(config, "ASSEMBLY_QC_GATE_ENABLED", ...)``
    # 才能生效)。
    import config as _config
    if _config.ASSEMBLY_QC_GATE_ENABLED:
        # 6 节点按设计文档 §2.1 接边 + 条件路由;入口边不再挂 generate_draft。
        g.add_edge("assembly_discover_and_probe", "assembly_visual_observe")
        g.add_edge("assembly_visual_observe", "assembly_build_timeline")
        g.add_edge("assembly_build_timeline", "assembly_validate_render_qc")
        g.add_conditional_edges(
            "assembly_validate_render_qc",
            route_after_assembly_qc,
            {
                "assembly_repair_loop": "assembly_repair_loop",
                "assembly_write_report": "assembly_write_report",
                # P1-6 fail-closed(设计文档 §4.4):结构性 error 达重试上限
                # → 终止,不把坏候选交给 generate_draft / 关卡①
                "assembly_failed": END,
            },
        )
        g.add_edge("assembly_repair_loop", "assembly_validate_render_qc")
        g.add_edge("assembly_write_report", "generate_draft")

    # generate_draft → node_06_human_reorder 两态均直连(普通边;节点内部按
    # QC 状态自动通过或挂起复核。QC 开:由 assembly_write_report 交棒进来;
    # QC 关:storyline_join 直连进来)
    g.add_edge("generate_draft", "node_06_human_reorder")

    g.add_edge("node_06_human_reorder", "node_07_speed_fit")

    # 节点 7 条件边:达标直连节点 8(2026-11-14 依赖约简阶段4:快照②由 speed_fit
    # 节点本体在放行路径写入 state.snapshot2_path,bridge_snapshot2 桥接节点已删,
    # 路由函数纯路由无文件副作用);未达标自循环或升级
    g.add_conditional_edges(
        "node_07_speed_fit",
        route_after_speed_fit,
        {
            "node_08_add_subtitles": "node_08_add_subtitles",
            "node_07_speed_fit": "node_07_speed_fit",
            "escalate_guardrail_failure": "escalate_guardrail_failure",
        },
    )
    g.add_edge("escalate_guardrail_failure", END)

    # ---- 2026-10 调序:中文线 08 → 10 → 14 → 15;英文线 fork → 16a → 08b → 10b → 17
    #      (2026-11-15 关卡③删除前为 10b → [③] → 17);
    #      两线汇合后才跑尾链 09 → 11 → 12(②) → 13 → join_before_delivery(QA)→ END ----
    # 中文线
    g.add_edge("node_08_add_subtitles", "node_10_inject_text_fx")
    g.add_edge("node_10_inject_text_fx", "node_14_make_covers")
    # 英文检索产物 → 封面英文标题翻译参考(第九期 §6.4):**两源屏障**(列表
    # 形式才是 AND-join;多条独立普通边会让目标节点每条边各执行一次 —— 已被
    # 黄金轨迹实测证伪后改正)。node_14 与 en 节点都每轮必跑,进屏障不踩 D10。
    g.add_edge(
        ["node_14_make_covers", "storyline_search_web_topic_en"],
        "node_15_localize_covers_en",
    )

    # 英文线:16a 的翻译源 = node_08 写出的 subtitle_segments_zh,08 → fork 是真实数据依赖
    g.add_edge("node_08_add_subtitles", "fork_draft_for_english_branch")
    # 英文检索产物 → 字幕翻译参考(第九期 §6.4):两源屏障(理由同 node_15)
    g.add_edge(
        ["fork_draft_for_english_branch", "storyline_search_web_topic_en"],
        "node_16a_translate_and_check",
    )
    g.add_edge("node_16a_translate_and_check", "node_08b_add_subtitles_en")
    # 英文配音拆分后,10b 与 17a 在列表屏障汇合,node_17 只负责写草稿。
    g.add_edge("node_08b_add_subtitles_en", "node_10b_inject_text_fx_en")
    g.add_edge("node_16a_translate_and_check", "node_17a_synthesize_english_tts")
    g.add_edge(
        ["node_10b_inject_text_fx_en", "node_17a_synthesize_english_tts"],
        "node_17_inject_english_tts",
    )

    # 汇合 + 尾链起点:列表语法 → 中文线(15)与英文线(17)都到才触发 node_09,只触发一次
    g.add_edge(
        ["node_15_localize_covers_en", "node_17_inject_english_tts"],
        "node_09_inject_fx",
    )
    # 尾链(K2=B:节点内部同时处理中文主草稿与英文分支草稿)
    # 09b(开场钩子)2026-11-22 移到 node_11(SDK 编译)之后:钩子是原生写入、
    # 无 spec 发射,若在编译前落稿会被提取器判 manual_text_track 阻断编译、
    # 白名单放行又会被 SDK 重建静默丢弃;编译后落稿则原样保留(与 node_12/13
    # 同层)。原"node_11 跳过 hook-title- 前缀文字"前提不复存在(贴纸已落完)。
    g.add_edge("node_09_inject_fx", "node_11_inject_sticker")
    g.add_edge("node_11_inject_sticker", "node_09b_inject_opening_hook")
    g.add_edge("node_09b_inject_opening_hook", "node_12_human_add_bgm")
    g.add_edge("node_12_human_add_bgm", "node_13_adjust_volume")
    # 交付前 QA 闸门:单前驱,不再承担 fan-in
    g.add_edge("node_13_adjust_volume", "join_before_delivery")

    # join → 条件路由(阶段 6:required-feature gate)→ END / 定向修复 / 失败终止
    # gate 未失败 → END;失败未修复 → repair(回边 join 复检);复检仍失败 →
    # delivery_qa_failed(raise → run.failed)。
    g.add_conditional_edges(
        "join_before_delivery",
        route_after_join_qa,
        {
            END: END,
            "delivery_qa_repair": "delivery_qa_repair",
            "delivery_qa_failed": "delivery_qa_failed",
        },
    )
    g.add_edge("delivery_qa_repair", "join_before_delivery")
    g.add_edge("delivery_qa_failed", END)

    # ---- auto 链 17 节点图边(plan_v4 §2.2 / §5 阶段 0)----
    # 起点:START 已直连 storyline_load_media(2026-11-04 阶段3)。

    # LM 后主干 → split_shots;字幕侦察预热由 split_shots 旁路触发,与视频理解并行。
    # 检索仍在 group_clips 之后并行 fan-out。
    g.add_edge("storyline_load_media", "storyline_split_shots")

    # 2026-11-08 B1 ASR 移除:原条件路由(_storyline_route_after_split_shots,含
    # local_asr 旁支)删除,改为确定性主边 —— 无论素材有无音轨都进入视觉理解主链。
    g.add_edge("storyline_split_shots", "storyline_understand_clips")
    g.add_edge("storyline_split_shots", "prewarm_subtitle_scout")

    # understand_clips → filter_clips → group_clips(主线)
    g.add_edge("storyline_understand_clips", "storyline_filter_clips")
    g.add_edge(
        ["storyline_filter_clips", "prewarm_subtitle_scout"],
        "storyline_group_clips",
    )

    # group_clips 出路(2026-11-14 依赖约简阶段5 起:A/B 两路并行 fan-out):
    #   A) storyline_script_template_recommendation(主链前置节点)
    #   A')storyline_search_web_topic —— 与模板推荐**并行**触发(第5期计划 §9:
    #      检索构造 query 只读 targets/overall/groups[].theme,不读模板产物,
    #      两能力间无数据依赖)。节点每轮必跑:开关关闭或检索词为空时内部
    #      软跳过(只落 skipped 标签,不发网络请求),因此可以进入必需屏障
    #      而不踩 D10(历史:2026-11-10 前置化阶段3 曾以条件路由表达"检索
    #      可选性";2026-11-12 noop 治理阶段1 条件路由改挂模板推荐出口 ——
    #      两者都已随并行化删除,检索词仍由 ``build_web_topic_query`` 自动构造)。
    #   A'')generate_script —— 双源屏障 [STR, WT],等模板推荐与检索节点都完成。
    #      (历史:条件路由时代曾担心"两条独立单源边让 GS 每轮跑两次 LLM" ——
    #      屏障 list 形式等齐所有来源才触发一次,不存在该竞态。)
    #   B) recommend_transition:2026-11-14 依赖约简阶段1 起为 SB→RTR 单源边
    #      (历史:2026-11-12 阶段1 曾改 [GC, SB] 双源屏障,修 GC→RTR 独立单源边
    #      在 BGM 缺席时提前触发的病;现 SB→RTR 唯一入边,病根随唯一入边消除,
    #      GC 源由 SB 祖先链传递保证)。
    #   C) plan_timeline_pro:不再直接依赖 GC —— 2026-11-14 约简后 PTP 屏障
    #      只含 [RTR, TXT],GC 由 RTR 祖先链传递保证。
    g.add_edge("storyline_group_clips", "storyline_script_template_recommendation")
    # 第14期 Rev.2:login_gate 条件出口(pass→检索 / cancel·config→END /
    # 等待态回 gate),显式枚举不静默放行。屏障源已改为 web_topic_join。
    g.add_edge("storyline_group_clips", "storyline_login_gate")
    g.add_conditional_edges(
        "storyline_login_gate",
        _route_after_login_gate,
        {
            "storyline_search_web_topic": "storyline_search_web_topic",
            "storyline_login_gate": "storyline_login_gate",
            "__end__": END,
        },
    )
    # search 条件出口:GATE_EXPIRED / 可恢复 GATE_NOT_PASSED 有界回 gate;
    # 正常 / 软失败经 join 汇入文案(屏障只触发一次)。
    g.add_conditional_edges(
        "storyline_search_web_topic",
        _route_after_search_web_topic,
        {
            "storyline_login_gate": "storyline_login_gate",
            "storyline_web_topic_join": "storyline_web_topic_join",
        },
    )
    # 英文线(2026-11-20 第九期,审查修订版 §6.4):与中文检索**并行**启动,
    # **不进** [STR, WT]→GS 双源屏障 —— 延迟隔离:英文搜索的等待时间不拖慢
    # 文案生成(错误隔离由节点内 fail-closed 保证);消费者(node_15 封面标题 /
    # node_16a 字幕翻译)以**两源屏障**形式有界等待英文产物(预算=英文节点
    # 自身 timeout;正常情况下英文检索在流水线中段早已完成,不新增等待)。
    g.add_edge("storyline_group_clips", "storyline_search_web_topic_en")
    # [STR, WT] 双源屏障 → 文案:模板推荐与检索分支每轮都会到达,屏障必凑齐;
    # QA 重试轮两者都在回路内(qa → GC → A/A'),不会静默 END。
    # Rev.2:屏障源由 search_web_topic 改为 web_topic_join —— gate 未通过/
    # cancel/config error 被条件路由拦下,不会凑齐屏障触发文案生成。
    g.add_edge(
        [
            "storyline_script_template_recommendation",
            "storyline_web_topic_join",
        ],
        "storyline_generate_script",
    )

    # generate_script 之后并行 fan-out(plan §2.2 §3;2026-11-12 起模板推荐已前置,
    # 从这里移除,改为上方 group_clips → 模板推荐前置):
    #   A) generate_voiceover
    #   B) recommend_text
    # select_bgm 不再单源直挂(边治理阶段1):原 GS→SB / GV→SB 两条独立单源边是
    # 「任一来源完成即触发」,GS 完成时 SB 提前跑一次、GV 完成后再跑一次
    # (黄金轨迹实测每轮 2 次),两次写同一 storyline_bgm_selection 互相覆盖。
    g.add_edge("storyline_generate_script", "storyline_generate_voiceover")
    g.add_edge("storyline_generate_script", "storyline_recommend_text")

    # select_bgm 单源边(2026-11-14 依赖约简阶段1,第5期计划 §4.1:传递性约简):
    # GV 已经由 GS→GV 普通边等待 GS,等 GV 即传递保证文案 Artifact 已写出,
    # 原 [GS, GV] 双源屏障中的 GS 源属重复约束,删除。保留 GV 源是必要的:
    # 2026-11-13 边审计任务B 起 SB 真实消费配音 —— 聚合 storyline_voiceover_artifact
    # 各段 duration 传给 select_bgm 做配乐时长覆盖偏好
    # (node_select_bgm._read_voiceover_total_ms);配音缺失/失败按 0 容缺省,
    # 不阻断 BGM。单源边不会重现 2026-11-12 屏障化之前的重复触发病 ——
    # 那个病根是同一目标存在多条独立单源边("任一来源完成即触发"),
    # 约简后 SB 只剩这一条入边,每轮恰触发一次。
    g.add_edge("storyline_generate_voiceover", "storyline_select_bgm")

    # recommend_transition 单源边(2026-11-14 依赖约简阶段1,第5期计划 §4.2):
    # SB 的祖先链已包含 GC(FC→GC→STR→GS→GV→SB),等 SB 即传递保证
    # storyline_groups_artifact 与 storyline_bgm_selection(RTR 的全部真实输入,
    # node_recommend_transition.py)就绪,原 [GC, SB] 双源屏障的 GC 源属重复
    # 约束,删除。历史上(2026-11-12 阶段1 之前)GC→RTR / SB→RTR 两条独立
    # 单源边曾导致 RTR 每轮 3 次 —— 现病根已随"目标唯一入边"消除。
    g.add_edge("storyline_select_bgm", "storyline_recommend_transition")

    # 所有 PTP 上游都到 plan_timeline_pro(plan §2.2):
    # 2026-11-14 依赖约简阶段1(第5期计划 §4.3):六源屏障缩为 [RTR, TXT] 两源。
    #   - RTR 一条链保证 groups、script、voiceover、BGM selection、transition
    #     plan 以及上游 media 链就绪(传递链 RTR←SB←GV←GS←STR←GC←FC←UC←SS←LM,
    #     RTR 自己还读取 BGM selection 与 transition plan);
    #   - TXT 单独保证 text_style_plan 就绪(TXT 是 GS 之后的独立 fan-out
    #     分支,RTR 链不含它 —— 这是不能只等 RTR 的唯一理由);
    #   - 不把 web topic 加进这个屏障:它已在 [STR, WT]→GS 屏障里,经 GS→…→RTR
    #     链保证先于 PTP;PTP 也不直接读取检索产物。(历史:WT 曾是条件节点,放进
    #     屏障会触发 D10 静默 END;现已每轮必跑。)
    # 2026-10-20 修 D10:**SS(split_shots)被移出这个 barrier**(历史教训,
    #   保留作防回归记录):qa_gate 超时重试会回到 storyline_group_clips 重跑,
    #   SS 在重试点**上游**、不会重跑。barrier 渠道在首次触发后被清空,第二轮
    #   只有回路内节点会重新写入,SS 的名字永远补不回来 → PTP 再也不触发 →
    #   图在 recommend_transition 处**静默 END**(next=[]),worker 还报
    #   "completed"。SS 在 SS→understand_clips→filter_clips→GC 这条链上,
    #   GC 完成即蕴含 SS 完成。同理适用于一切"重试点上游"节点。
    #   (历史:2026-11-12 边治理阶段2 曾扩为 6 源 [GC,GS,GV,SB,RTR,TXT];
    #   2026-11-14 约简 —— 被删 4 源都在 RTR 祖先链上,重复等待不增加正确性。)
    g.add_edge(
        [
            "storyline_recommend_transition",
            "storyline_recommend_text",
        ],
        "storyline_plan_timeline_pro",
    )

    # 2026-10 AI 转场两节点(设计文档 §3.2:PTP/GAT → PTAT → qa 闸门)。
    #   - generate_ai_transition(GAT):单源边 RTR(2026-11-14 依赖约简阶段1,
    #     第5期计划 §4.4;历史:2026-11-12 边治理阶段3 曾为屏障 [GC, RTR])。
    #     GAT 只读 storyline_groups_artifact 与 storyline_transition_plan
    #     (作 hints 参考,node_generate_ai_transition.py),不读文案/配音/BGM
    #     —— RTR 完成即传递保证 groups(GC→…→SB→RTR 链)与 transition_plan
    #     (RTR 自产)就绪,GC 源属重复约束。单源边无重复触发风险:GAT 只有
    #     这一条入边。
    #   - plan_timeline_ai_transition(PTAT):屏障 [PTP, GAT],紧跟其后 ——
    #     两份输入来自互相独立的分支,不能约成单源。
    #   - qa_gate 只等最终时间线(阶段2 精简):AI 开时即 PTAT,qa 校验的就是
    #     含 AI 转场的最终时间线。
    # 开关在**建图时**读取(与 ASSEMBLY_QC_GATE_ENABLED 同类):
    #   关 → 不接这两个节点,拓扑与接入前完全一致;开 → 两个节点**每轮必跑**,
    #   所以放进屏障不会踩 D10(它们不是"有时跑有时不跑"的条件分支)。
    #   默认姿态(阶段3 固化):接线开关默认开 + 双门禁 fail-closed
    #   (STORYLINE_AI_TRANSITION_PROVIDER 默认空 / APPROVED 默认 false)→
    #   默认生产路径 0 次 Provider 外呼、不产生占位转场。
    # 两个节点内部都包了 try/except,失败只写 error_log,仍然正常返回 → 屏障照常凑齐。
    _plan_for_qa = "storyline_plan_timeline_pro"
    if is_ai_transition_enabled():
        g.add_edge(
            "storyline_recommend_transition",
            "storyline_generate_ai_transition",
        )
        g.add_edge(
            ["storyline_plan_timeline_pro", "storyline_generate_ai_transition"],
            "storyline_plan_timeline_ai_transition",
        )
        _plan_for_qa = "storyline_plan_timeline_ai_transition"

    # qa_gate 只等最终时间线节点(2026-11-12 边治理阶段2,设计文档 §5.7):
    # QA 实际只读取 storyline_timeline_plan 并校验 Canonical Timeline(qa_gate.py),
    # 不直接读 transition_plan / text_style_plan;PTP 已在上方屏障等待 RTR/TXT,
    # QA 再等它们属重复依赖 —— 精简为单源(AI 开=PTAT,关=PTP)。
    g.add_edge(_plan_for_qa, "storyline_qa_gate")

    # qa_gate 条件边:retry→ group_clips;通过 / 失败→ join(边治理阶段5:
    # render_video 预览旁支已整体删除 —— 子图交付物是 Canonical Timeline)
    g.add_conditional_edges(
        "storyline_qa_gate",
        _qa_gate_mod.route_after_storyline_qa,
        {
            "storyline_group_clips": "storyline_group_clips",
            "storyline_join": "storyline_join",
        },
    )

    # join → assembly 前置通道(QC 开)/ generate_draft(QC 关)条件边
    # (2026-11-15 第六期 P1-1:QC 开时成功流量先进 assembly 链;
    # 边核验 R2 第二步:删除 END 出口 —— join 恒写出真值 plan,该出口在设计上是死分支)
    if _config.ASSEMBLY_QC_GATE_ENABLED:
        g.add_conditional_edges(
            "storyline_join",
            _route_after_storyline_join,
            {
                "assembly_discover_and_probe": "assembly_discover_and_probe",
                "generate_draft": "generate_draft",
            },
        )
    else:
        g.add_conditional_edges(
            "storyline_join",
            _route_after_storyline_join,
            {"generate_draft": "generate_draft"},
        )

    # 兼容默认 graph 入边(notebook / 旧脚本可能直接 invoke 但不在测试范围)
    return g


# ---------------------------------------------------------------------------
# Week 5 辅助:生成/读取 heartbeat_id(节点需要时通过 state.get 读)
# ---------------------------------------------------------------------------
def new_heartbeat_id() -> str:
    """生成一个新的 heartbeat_id(Week 5 计划 §4.1)。"""
    return uuid.uuid4().hex