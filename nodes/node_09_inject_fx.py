"""节点 9:inject_fx — 转场 + 视频特效**构建计划**发射(对应原文档 4.4 节)。

2026-11-22 SDK 链转正(六段 legacy 链退役):本节点不再直接改写草稿,
只做业务决策并把结果写入 DraftBuildSpec(``transitions`` / ``video_effects``
段);node_11 以 pyJianYingDraft SDK 统一编译重建草稿(SDK 转场挂**前段**)。
视频/音频轨不属于本节点职责,编译时的 timeline 由 node_11 从当前草稿提取。

决策逻辑保持 2026-11-17 池化重写语义(核验报告 §6.4-§6.7):

1. **转场风格池轮换**:语义 → ``fx_template.transition_semantic_map`` → 池 key
   → ``transition_pools`` 池内确定性轮换。轮换 seed = sha256(``job_id|boundary_index|pool_key``)
   —— **不含 zh/en tag、不用 python hash()**,中英两份草稿逐边界选出相同
   转场,跨进程重放稳定。未收录语义统一回退 ``pool_gentle``。
2. **视频特效克制点缀**:白名单只收氛围光效类(fx_template.video_effects),
   挂载位固定公式 ``{0, n-1} ∪ {i∈[1,n-2] 且 i%3==0}``(0-based:首段、尾段、
   第4/7/10…段),特效按**挂载序号**在白名单内轮换;intensity 钳制 [0,1]
   (spec 侧换算为 SDK 口径 0-100);空白名单 fail-closed 不写入。
3. **all-cut 保底**(核验报告 §6.7):``required_features.transitions=True``
   且多镜头且全部边界语义=硬切时,把边界 0 回退 ``fade`` 池。
4. **边界只认草稿**:``max(len(video_segments) - 1, 0)``;只有 1 个 segment
   → ``not_applicable``。
5. **状态拆分**:``ok``(进 spec)/ ``cut``(语义=硬切)/ ``degraded``
   (池缺失/资源未命中,不进 spec)/ ``not_applicable``(无边界)。
6. **开场转场加强**(第八期阶段3,设计文档 §6.3):用户【开场】标记正向要求
   时,边界 0 语义强制 ``whip`` → pool_whip;按**真实草稿边界数**生效,
   单镜头 not_applicable,资源解析失败不记 applied;覆盖先于 all-cut 判定。

失败语义(SDK 链无 legacy 兜底,§13.2 禁静默缺段):模板库缺失/草稿不可读/
spec 写入失败 → 抛异常使任务 fail-closed;资源级逐条降级(单边界/单特效未
解析)仍不阻断其余条目。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Optional, Sequence

import config as _config_module

from draft_ops.draft_integrity import resolve_required_features
from jy_common import effect_rotation
from jy_common.effect_identity import (
    KIND_VIDEO_EFFECTS,
    identity_key,
    is_identity_excluded,
    make_identity,
)
from jy_common.job_identity import resolve_job_id
from jy_common.native_fx import is_19_digit_resource_id
from jy_common.template_library import TemplateLibrary, load_resource_libraries
from jy_common.user_directives import opening_boost_requested, parse_user_directives
from langchain_core.runnables import RunnableConfig
from nodes._draft_io import find_video_track, load_draft
from nodes._dual_draft import ZH, dual_draft_targets, missing_en_note
from nodes.storyline._common import (
    PLAN_SOURCE_FINAL_INVALID,
    effective_canonical_plan,
    extract_user_request,
)
from state import WorkflowState


_DEFAULT_FALLBACK_POOL = "pool_gentle"
_DEFAULT_TRANSITION_DURATION_US = 500_000


def _seg_duration_us(seg: dict) -> int:
    tr = seg.get("target_timerange") or {}
    return int(tr.get("duration", 0) or 0)


def _sorted_video_segments(video_track: dict) -> list[dict]:
    """按 target_timerange.start 升序返回视频段(无计时段保持原顺序)。"""
    segments = list(video_track.get("segments") or [])
    segments.sort(key=lambda s: int((s.get("target_timerange") or {}).get("start", 0) or 0))
    return segments


def _boundary_semantics_plan(state: WorkflowState) -> list[str | None]:
    """提取逐边界的转场语义(建议值;调用方按边界数截断/回落)。

    边界 i(clip i 与 i+1 之间)取 clip i 的 ``transition_out``,缺省再取
    clip i+1 的 ``transition_in`` —— 两端都有值时以 out 为准,避免一个边界
    被两端重复创建(计划任务 2)。返回列表按边界对齐:无语义的边界占位
    ``None``,调用方对 None 回落 pool_gentle。
    """
    # P1-7:优先消费 assembly 最终批准计划(视频轨被 patch 改写后按旧计划
    # 提转场边界会错位);最终计划不可用时回落原始 storyline_plan。
    plan, plan_source, _plan_notes = effective_canonical_plan(state)
    if plan_source == PLAN_SOURCE_FINAL_INVALID:
        plan = state.get("storyline_plan")
    source: list[Any] | None = None
    if isinstance(plan, dict) and plan.get("clips"):
        source = plan["clips"]
    if source is None:
        tp = state.get("storyline_transition_plan")
        if isinstance(tp, dict) and tp.get("items"):
            source = tp["items"]
    if not source:
        return []
    out: list[str | None] = []
    # 边界只有 len(source)-1 个;末条 clip 的 out 不对应任何边界,不产出
    for i in range(len(source) - 1):
        cur = source[i] if isinstance(source[i], dict) else {}
        nxt = source[i + 1] if isinstance(source[i + 1], dict) else {}
        sem = cur.get("transition_out") or nxt.get("transition_in")
        out.append(sem.strip() if isinstance(sem, str) and sem.strip() else None)
    return out


def _ai_segment_flags(segments: list[dict], draft: dict, state: WorkflowState) -> list[bool]:
    """与 ``segments``(已按时间排序)逐段对齐的 AI 片段标记(G1/D1=A)。

    计划来源与 :func:`_boundary_semantics_plan` 同款(最终批准计划优先,
    FINAL_INVALID 回落 storyline_plan);带 ``ai_transition_pair`` 的 clip
    即 AI 片段。段的 clip_id 沿用 :func:`_emit_fx_spec` 内 ``_clip_id_of``
    规则(material_name 优先、退回段 id)。计划缺失/不可用 → 全 False(与现状
    一致,不报错)。
    """
    plan, plan_source, _notes = effective_canonical_plan(state)
    if plan_source == PLAN_SOURCE_FINAL_INVALID:
        plan = state.get("storyline_plan")
    source: list[Any] | None = None
    if isinstance(plan, dict) and plan.get("clips"):
        source = plan["clips"]
    if not source:
        return [False] * len(segments)
    ai_ids = {
        str(c.get("clip_id"))
        for c in source
        if isinstance(c, dict) and c.get("ai_transition_pair")
    }
    if not ai_ids:
        return [False] * len(segments)
    videos_by_id = {
        str(v.get("id")): v
        for v in ((draft.get("materials") or {}).get("videos") or [])
        if isinstance(v, dict)
    }

    def _clip_id_of(seg: dict) -> str:
        mat = videos_by_id.get(str(seg.get("material_id") or ""))
        return str((mat or {}).get("material_name") or "") or str(seg.get("id") or "")

    return [_clip_id_of(seg) in ai_ids for seg in segments]


def _stable_pool_seed(job_id: str, boundary_index: int, pool_key: str) -> int:
    """确定性池轮换 seed(sha256 前 8 位;跨进程稳定)。

    输入**不含** zh/en 日志 tag(双语草稿逐边界同选,核验报告 §4.9),
    也**不用** ``hash()``(str 盐化随机,破坏重放幂等)。
    """
    seed_input = f"{job_id}|{boundary_index}|{pool_key}"
    return int(hashlib.sha256(seed_input.encode("utf-8")).hexdigest()[:8], 16)


def _group_first_segment_indices(
    segments: list[dict], draft: dict, state: WorkflowState
) -> set[int]:
    """视频动画挂载位候选:每个分镜 group 的首段下标(设计 §6 G3b)。

    来源与 :func:`_ai_segment_flags` 同款(最终批准计划优先,FINAL_INVALID 回落
    storyline_plan);按 clip 出现序取每个 ``group_id`` 首次出现的 clip,再经
    ``clip_id``(material_name 优先,退回 seg id)映射到 segment 下标。计划缺失/
    无 group 信息 → 空集,调用方退化为只挂首段(避免满屏动画)。
    """
    plan, plan_source, _notes = effective_canonical_plan(state)
    if plan_source == PLAN_SOURCE_FINAL_INVALID:
        plan = state.get("storyline_plan")
    source: list[Any] | None = None
    if isinstance(plan, dict) and plan.get("clips"):
        source = plan["clips"]
    if not source:
        return set()
    first_clip_ids: set[str] = set()
    seen_groups: set[str] = set()
    for c in source:
        if not isinstance(c, dict):
            continue
        gid = str(c.get("group_id") or "")
        if gid and gid not in seen_groups:
            seen_groups.add(gid)
            first_clip_ids.add(str(c.get("clip_id") or ""))
    if not first_clip_ids:
        return set()
    videos_by_id = {
        str(v.get("id")): v
        for v in ((draft.get("materials") or {}).get("videos") or [])
        if isinstance(v, dict)
    }

    def _clip_id_of(seg: dict) -> str:
        mat = videos_by_id.get(str(seg.get("material_id") or ""))
        return str((mat or {}).get("material_name") or "") or str(seg.get("id") or "")

    return {
        k for k, seg in enumerate(segments) if _clip_id_of(seg) in first_clip_ids
    }


def _usable_video_animations(template_lib: TemplateLibrary) -> list[dict[str, Any]]:
    """动画池 ready 子集:免费 + 带 md5 + kind=in + verified=true(设计 §6 G3b)。

    ``verified`` 只能由剪映 GUI 实证授予(§9 C-4);池内全 false 时返回空列表,
    发射端什么都不挂 —— 不产出未验证资源。
    """
    out: list[dict[str, Any]] = []
    for row in template_lib.video_animation_candidates():
        if row.get("is_vip") or not row.get("md5"):
            continue
        if str(row.get("kind") or "") != "in":
            continue
        if not row.get("verified"):
            continue
        out.append(row)
    return out


def _plan_video_animations(
    segments: list[dict],
    ai_flags: Sequence[bool],
    template_lib: TemplateLibrary,
    job_id: str,
    group_first_indices: set[int] | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """视频入场动画构建计划(**纯计算,不改草稿**;设计 §6 G3b)。

    挂载位 = 首段 + 每个 group 首段(候选交集:仅非 AI 主镜头),确定性轮换
    seed = ``sha256(job_id|段下标)``(与转场池同款,z/en 一致、跨进程稳定)。
    只有池内 ``verified=true`` 的条目被选用;无 ready 条目 → 空计划(不发射)。

    Returns:
        (animations_plan, summary)。条目:segment_index/effect_id/resource_id/
        name/duration_us(kind 恒为 in)。
    """
    flags = list(ai_flags)
    if len(flags) != len(segments):
        flags = [False] * len(segments)
    summary: dict[str, Any] = {
        "video_animations_written": 0,
        "video_animations_failed": 0,
        "video_animations_pool_ready": 0,
        "video_animations_disabled": False,
    }
    ready = _usable_video_animations(template_lib)
    summary["video_animations_pool_ready"] = len(ready)
    if not ready:
        # 池未实证(全 verified=false)→ 发射端不挂,视频动画恒为空
        return [], summary
    positions = {0} | (group_first_indices or set())
    animations: list[dict] = []
    for idx in sorted(p for p in positions if 0 <= p < len(segments)):
        if flags[idx]:
            continue  # 只挂非 AI 主镜头
        seed = _stable_pool_seed(job_id, idx, "video_animation_pool")
        row = ready[seed % len(ready)]
        try:
            duration_us = int(round(float(row.get("duration_s") or 0.0) * 1_000_000))
        except (TypeError, ValueError):
            duration_us = 0
        animations.append({
            "segment_index": idx,
            "kind": "in",
            "effect_id": str(row.get("effect_id") or ""),
            "resource_id": str(row.get("resource_id") or ""),
            "name": str(row.get("name") or ""),
            "duration_us": duration_us or None,
        })
        summary["video_animations_written"] += 1
    return animations, summary


def _resolve_transition_meta(
    template_lib: TemplateLibrary,
    semantic: str | None,
    boundary_index: int,
    job_id: str,
) -> tuple[str, dict | None, str | None]:
    """语义 → (status, 资源元数据, 池 key)。status ∈ {"ok","cut","degraded"}。

    - 语义命中映射表:映射为池 key → 池内确定性轮换取名并按 name 解析资源
      → ok;映射为 None → cut(硬切);池缺失/为空/成员解析失败 → degraded
      (语义被尊重,不静默换池)。
    - 语义缺失或未收录:回退 ``pool_gentle`` 同样轮换(核验报告 §6.5)。
    """
    sem_map = template_lib.transition_semantic_map()
    pool_key: str | None
    if semantic is not None and semantic in sem_map:
        pool_key = sem_map[semantic]
        if pool_key is None:
            return "cut", None, None
    else:
        pool_key = _DEFAULT_FALLBACK_POOL
    members = template_lib.transition_pool(pool_key)
    if not members:
        return "degraded", None, pool_key
    seed = _stable_pool_seed(job_id, boundary_index, pool_key)
    name = members[(boundary_index + seed) % len(members)]
    meta = template_lib.pick_transition_by_name(name)
    if meta is not None and is_19_digit_resource_id(meta.get("resource_id")):
        return "ok", meta, pool_key
    return "degraded", None, pool_key


def _resolve_video_effect_candidates(
    template_lib: TemplateLibrary,
) -> tuple[list[tuple[dict, float]], list[str]]:
    """特效白名单 → [(资源元数据, 钳制后强度)] 保序解析;解析失败名单返回。

    - 每行必须经 ``pick_video_effect_by_name`` 在资源库 **video_effects 段**
      精确命中 + 19 位 ID 校验(核验报告 §4.3:同名转场不会跨段误中);
    - intensity 钳制 [0,1](核验报告 §6.6;spec 侧换算 0-100)。
    """
    resolved: list[tuple[dict, float]] = []
    failed: list[str] = []
    for row in template_lib.video_effect_candidates():
        name = str(row.get("name") or "")
        meta = template_lib.pick_video_effect_by_name(name)
        if meta is None or not is_19_digit_resource_id(meta.get("resource_id")):
            failed.append(name)
            continue
        try:
            value = float(row.get("intensity"))
        except (TypeError, ValueError):
            value = 1.0
        resolved.append((meta, min(max(value, 0.0), 1.0)))
    return resolved, failed


def _effect_segment_positions(n_segments: int) -> set[int]:
    """克制点缀挂载位(0-based;核验报告 §4.10 固定公式)。

    首段、末段,以及中间每第 3 段(0-based i∈[1,n-2] 且 i%3==0 →
    第 4/7/10…段)。n=1 → {0};n=2 → {0,1};n=3 → {0,2};n=7 → {0,3,6}。
    """
    if n_segments <= 0:
        return set()
    selected = {0, n_segments - 1}
    selected.update(i for i in range(1, n_segments - 1) if i % 3 == 0)
    return selected


def _boundary_is_cut(semantic: str | None, sem_map: dict[str, str | None]) -> bool:
    """边界语义是否为显式硬切(在映射表中且映射为 None)。"""
    return semantic is not None and semantic in sem_map and sem_map[semantic] is None


def _all_boundaries_cut(
    semantics: list[str | None],
    sem_map: dict[str, str | None],
    n_boundaries: int,
) -> bool:
    """多镜头草稿是否全部边界都被推荐为硬切(核验报告 §6.7)。"""
    if n_boundaries <= 0:
        return False
    return all(
        _boundary_is_cut(semantics[i] if i < len(semantics) else None, sem_map)
        for i in range(n_boundaries)
    )


def _plan_fx_into(
    draft: dict,
    template_lib: TemplateLibrary,
    semantics: list[str | None],
    job_id: str,
    required_transitions: bool,
    opening_boost: bool = False,
    ai_flags: Sequence[bool] | None = None,
    *,
    exclude_video_effect_identities: set[tuple[str, str, str, str]] | None = None,
    rotation_active: bool = False,
    rotation_strict: bool = True,
    rotation_seed_extra: str = "",
    previous_known: bool | None = None,
) -> tuple[list[dict], list[dict], list[str], dict]:
    """计算一份草稿的转场 + 视频特效构建计划(**纯计算,不改草稿**)。

    中英两份草稿共用这一个实现;两份草稿 fork 自同一份快照②,视频时间轴
    一致,所以两边得到的条数与转场名一致。spec 转场挂载语义为**前段**
    (SDK ``VideoSegment.add_transition`` 约定;旧 legacy 挂后段的行为随
    legacy 链退役)。

    Returns:
        (transitions_plan, video_effects_plan, 告警列表, 汇总 dict)。
        transitions_plan 条目:boundary_index/effect_id/resource_id/name/
        duration_us/is_overlap/opening;video_effects_plan 条目:
        segment_index/effect_id/resource_id/name/value(0-1,emit 时 ×100)。
    """
    warnings: list[str] = []

    video_track = find_video_track(draft)
    segments = _sorted_video_segments(video_track)
    n_boundaries = max(len(segments) - 1, 0)
    # G1(D1=A):ai_flags 逐段对齐;缺省/长度不符 → 全 False(与现状一致)
    flags = list(ai_flags) if ai_flags is not None else []
    if len(flags) != len(segments):
        flags = [False] * len(segments)

    def _boundary_ai(i: int) -> bool:
        """边界 i(段 i↔i+1)是否 AI 邻接。"""
        return bool(flags[i] or flags[i + 1]) if i + 1 < len(flags) else False

    summary: dict[str, Any] = {
        "video_segments": len(segments),
        "boundaries": n_boundaries,
        "transitions_written": 0,
        "transitions_cut": 0,
        "transitions_degraded": 0,
        "transitions_skipped_ai": 0,
        "opening_boost_skipped_ai": False,
        "all_cut_fallback": False,
        "video_effects_written": 0,
        "video_effects_failed": 0,
        "video_effects_empty_whitelist": False,
        "video_effects_rotation_status": (
            "disabled" if not rotation_active else "previous_unknown"
        ),
        "video_effects_candidates_resolved": 0,
        "video_effects_excluded": 0,
        "video_effects_remaining": 0,
        "video_effects_mounts_requested": 0,
        "video_effects_mounts_written": 0,
        "video_effects_mounts_limited_by_rotation": False,
        "video_effects_collision_avoided": False,
        "video_effects_reused_previous": False,
        "video_effects_degraded_reason": None,
        "video_effects_selected_identities": [],
        "not_applicable": n_boundaries == 0,
        # 第八期阶段3:开场加强诊断(资源名/池只进 summary/产物,不进监控事件)
        "opening_boost_requested": bool(opening_boost),
        "opening_boost_applied": False,
        "opening_boost_not_applicable": False,
        "opening_transition_pool": None,
        "opening_transition_name": None,
    }
    if n_boundaries == 0:
        warnings.append(f"只有 {len(segments)} 个视频段,无剪辑边界,转场 not_applicable")

    working_semantics = list(semantics)
    # 第八期阶段3:【开场】正向要求 → 边界 0 强制 whip。按真实边界数生效
    # (P1-03):语义列表为空/偏短先补 None 占位,再覆盖边界 0。
    opening_boost_effective = bool(opening_boost) and n_boundaries > 0
    if opening_boost and n_boundaries == 0:
        summary["opening_boost_not_applicable"] = True
    if opening_boost_effective and _boundary_ai(0):
        # G1:开场边界紧邻 AI 片段 → 不开强制 whip(避免无缝处位移)
        opening_boost_effective = False
        summary["opening_boost_skipped_ai"] = True
        warnings.append("开场加强边界 0 与 AI 片段邻接,跳过(G1)")
    if opening_boost_effective:
        if len(working_semantics) < n_boundaries:
            working_semantics.extend([None] * (n_boundaries - len(working_semantics)))
        working_semantics[0] = "whip"

    # all-cut 保底(核验报告 §6.7):全部边界硬切 + 交付要求转场 → 边界 0 回退 fade。
    if (
        required_transitions
        and _all_boundaries_cut(working_semantics, template_lib.transition_semantic_map(), n_boundaries)
    ):
        # G1:保底只作用于第一个非 AI 邻接边界;全是 AI 邻接则不触发
        fallback_i = next((i for i in range(n_boundaries) if not _boundary_ai(i)), None)
        if fallback_i is not None:
            working_semantics = [
                "fade" if i == fallback_i else s for i, s in enumerate(working_semantics)
            ]
            summary["all_cut_fallback"] = True
            summary["all_cut_fallback_boundary"] = fallback_i

    transitions_plan: list[dict] = []
    for i in range(n_boundaries):
        if _boundary_ai(i):
            # G1:AI 邻接边界(两侧含 AI 片段)不挂原生转场
            summary["transitions_skipped_ai"] += 1
            continue
        semantic = working_semantics[i] if i < len(working_semantics) else None
        status, meta, pool_key = _resolve_transition_meta(
            template_lib, semantic, i, job_id
        )
        if i == 0 and opening_boost_effective:
            summary["opening_transition_pool"] = pool_key
            summary["opening_transition_name"] = (
                str(meta.get("name"))
                if isinstance(meta, dict) and meta.get("name")
                else None
            )
        if status == "cut":
            summary["transitions_cut"] += 1
            continue
        if status != "ok" or meta is None:
            summary["transitions_degraded"] += 1
            warnings.append(
                f"boundary {i + 1} 转场资源未解析"
                f"(semantic={semantic!r}, pool={pool_key!r}),degraded 不进 spec"
            )
            if i == 0 and opening_boost_effective:
                warnings.append(
                    f"opening boost 边界 0 资源未解析(pool={pool_key!r}),"
                    "degraded —— 不记 applied"
                )
            continue

        # 时长钳制:不超过相邻两段的较短者(不足时退资源默认时长)
        neighbor_min = min(_seg_duration_us(segments[i]), _seg_duration_us(segments[i + 1]))
        default_us = int(round(float(meta.get("default_duration_s") or 0.0) * 1_000_000))
        duration_us = (
            min(default_us, neighbor_min)
            if neighbor_min > 0 and default_us > 0
            else (default_us or _DEFAULT_TRANSITION_DURATION_US)
        )
        transitions_plan.append({
            "boundary_index": i,
            "effect_id": str(meta.get("effect_id") or ""),
            "resource_id": str(meta.get("resource_id") or ""),
            "name": str(meta.get("name") or ""),
            "duration_us": int(duration_us),
            "is_overlap": bool(meta.get("is_overlap") or False),
            "opening": bool(i == 0 and opening_boost_effective),
        })
        summary["transitions_written"] += 1
        if i == 0 and opening_boost_effective:
            summary["opening_boost_applied"] = True

    # 视频特效克制点缀:只挂首/尾/中间每第 3 段,按挂载序号轮换白名单
    whitelist_rows = template_lib.video_effect_candidates()
    candidates, failed_names = _resolve_video_effect_candidates(template_lib)
    summary["video_effects_failed"] = len(failed_names)
    if failed_names:
        warnings.append(
            f"视频特效白名单 {failed_names!r} 未在资源库 video_effects 段解析,"
            "degraded 跳过(核验报告 §4.3 分段精确命中)"
        )
    if whitelist_rows and not candidates:
        warnings.append("视频特效白名单全部未解析,degraded 不进 spec")
    if not whitelist_rows:
        summary["video_effects_empty_whitelist"] = True

    video_effects_plan: list[dict] = []
    # G1:特效只挂非 AI 主镜头 —— 先在非 AI 段下标上套固定公式,再映射回原下标
    main_idx = [k for k, f in enumerate(flags) if not f]
    effect_positions = {main_idx[p] for p in _effect_segment_positions(len(main_idx)) if p < len(main_idx)}
    position_list = [k for k in range(len(segments)) if k in effect_positions]

    candidates_with_identity = [
        (
            meta,
            value,
            make_identity(
                KIND_VIDEO_EFFECTS,
                meta.get("effect_id"),
                meta.get("resource_id"),
                meta.get("md5"),
                meta.get("name"),
            ),
        )
        for meta, value in candidates
    ]
    excluded_keys = {
        k
        for k in (exclude_video_effect_identities or set())
        if k and k[0] == KIND_VIDEO_EFFECTS
    }
    remaining = [
        item
        for item in candidates_with_identity
        if not is_identity_excluded(item[2], excluded_keys)
    ]
    summary["video_effects_candidates_resolved"] = len(candidates_with_identity)
    summary["video_effects_excluded"] = len(candidates_with_identity) - len(remaining)
    summary["video_effects_remaining"] = len(remaining)
    summary["video_effects_mounts_requested"] = len(position_list)

    rotation_pool: list[tuple[dict, float, dict]] = []
    if candidates_with_identity:
        if rotation_active and excluded_keys and not remaining:
            if rotation_strict:
                summary["video_effects_rotation_status"] = "no_alternative"
                summary["video_effects_degraded_reason"] = (
                    "no_alternative_after_exclusion"
                )
                warnings.append(
                    "视频特效排除上一份效果后无可用候选"
                    "(no_alternative_after_exclusion),本轮不挂载视频特效"
                )
                return transitions_plan, video_effects_plan, warnings, summary
            summary["video_effects_rotation_status"] = "no_alternative_reused_previous"
            summary["video_effects_degraded_reason"] = "no_alternative_reused_previous"
            summary["video_effects_reused_previous"] = True
            warnings.append(
                "视频特效候选不足,显式复用上一份效果"
                "(no_alternative_reused_previous)"
            )
            rotation_pool = candidates_with_identity
        elif rotation_active:
            rotation_pool = remaining
            if len(position_list) > len(rotation_pool):
                summary["video_effects_mounts_limited_by_rotation"] = True
                warnings.append(
                    f"视频特效轮换候选仅 {len(rotation_pool)} 个,"
                    f"挂载位由 {len(position_list)} 缩减为 {len(rotation_pool)}"
                    "(不绕过排除集循环回已排除效果)"
                )
            if excluded_keys and remaining:
                summary["video_effects_collision_avoided"] = True
                summary["video_effects_rotation_status"] = "rotated"
            elif not previous_known:
                summary["video_effects_rotation_status"] = "previous_unknown"
            else:
                summary["video_effects_rotation_status"] = "rotated"
        else:
            rotation_pool = candidates_with_identity

    if rotation_active and rotation_pool:
        effective_positions = position_list[: len(rotation_pool)]
    else:
        effective_positions = position_list

    mount_seq = 0
    rotation_seed = 0
    if rotation_active:
        seed_input = f"{job_id}|{rotation_seed_extra}|video_effect_pool"
        rotation_seed = int(
            hashlib.sha256(seed_input.encode("utf-8")).hexdigest()[:8], 16
        )
    for k in effective_positions:
        if not rotation_pool:
            break
        if rotation_active:
            meta, value, ident = rotation_pool[
                (rotation_seed + mount_seq) % len(rotation_pool)
            ]
        else:
            meta, value, ident = candidates_with_identity[mount_seq % len(candidates_with_identity)]
        mount_seq += 1
        video_effects_plan.append({
            "segment_index": k,
            "effect_id": str(meta.get("effect_id") or ""),
            "resource_id": str(meta.get("resource_id") or ""),
            "name": str(meta.get("name") or ""),
            "md5": str(meta.get("md5") or ""),
            "value": float(value),
        })
        summary["video_effects_written"] += 1
        summary["video_effects_mounts_written"] += 1
        summary["video_effects_selected_identities"].append(ident)

    return transitions_plan, video_effects_plan, warnings, summary


def _emit_fx_spec(
    draft_dir: Path,
    draft: dict,
    transitions_plan: list[dict],
    video_effects_plan: list[dict],
    log: list[str],
    video_animations_plan: list[dict] | None = None,
) -> None:
    """构建计划 → DraftBuildSpec(直构,不再反解草稿 refs;SDK 编译数据源)。

    ``video_animations_plan``(第13期阶段5 G3b)由 :func:`_plan_video_animations`
    给出 —— 池内无 verified=true 条目时为空,spec 视频动画段即为空(不产出未
    验证资源)。失败直接抛出(SDK 链无 legacy 兜底,§13.2 禁静默缺段)。
    """
    from jianying_sdk.spec import TransitionSpec, VideoAnimationSpec, VideoEffectSpec
    from nodes._draft_build_spec import replace_spec_sections

    materials = draft.get("materials") or {}
    videos_by_id = {
        str(v.get("id")): v
        for v in materials.get("videos") or []
        if isinstance(v, dict) and v.get("id")
    }
    segments = _sorted_video_segments(find_video_track(draft))

    def _clip_id_of(seg: dict) -> str:
        mat = videos_by_id.get(str(seg.get("material_id") or ""))
        return str((mat or {}).get("material_name") or "") or str(seg.get("id") or "")

    transitions = [
        TransitionSpec(
            boundary_index=item["boundary_index"],
            from_clip_id=_clip_id_of(segments[item["boundary_index"]]),
            to_clip_id=_clip_id_of(segments[item["boundary_index"] + 1]),
            effect_id=item["effect_id"],
            resource_id=item["resource_id"],
            name=item["name"],
            duration_us=item["duration_us"],
            is_overlap=item["is_overlap"],
        )
        for item in transitions_plan
    ]
    video_effects = [
        VideoEffectSpec(
            clip_id=_clip_id_of(segments[item["segment_index"]]),
            effect_id=item["effect_id"],
            resource_id=item["resource_id"],
            name=item["name"],
            intensity=float(item["value"]) * 100.0,  # 0-1 → SDK 口径 0-100
            md5=str(item.get("md5") or ""),
        )
        for item in video_effects_plan
    ]
    video_animations = [
        VideoAnimationSpec(
            clip_id=_clip_id_of(segments[item["segment_index"]]),
            kind=item["kind"],
            effect_id=item["effect_id"],
            resource_id=item["resource_id"],
            name=item["name"],
            duration_us=item.get("duration_us"),
        )
        for item in (video_animations_plan or [])
    ]

    replace_spec_sections(
        draft_dir,
        transitions=transitions,
        video_effects=video_effects,
        video_animations=video_animations,
    )
    log.append(
        f"[node_09] 效果构建计划已入 spec:"
        f"transitions={len(transitions)},video_effects={len(video_effects)},"
        f"video_animations={len(video_animations)}"
    )


def inject_fx(state: WorkflowState, config: Optional[RunnableConfig] = None) -> dict:
    """读取草稿 → 消费转场计划 → 发射转场/特效构建计划到 DraftBuildSpec。

    K2=B(2026-10):对**中文主草稿 + 英文分支草稿**各发射一次(见 ``nodes/_dual_draft.py``)。
    两份草稿在同一节点内顺序处理,不跨超步,返回值契约不变(整份 state)。
    本节点不改写草稿(2026-11-22 SDK 链转正);node_11 统一编译。

    轮换 seed 用 ``job_id``,经公共 ``jy_common.job_identity.resolve_job_id``
    解析(LangGraph config.thread_id 权威 → state.session_id 兼容旧 checkpoint →
    剥 ``AutoVideo_`` 前缀的中文草稿目录名兜底)—— 对 zh/en 完全相同,保证双语
    草稿逐边界转场名一致(核验报告 §4.9;与 node_10/10b 字幕动画同一套解析规则,
    2026-11-18 缺陷修复收敛)。
    """
    status_log = list(state.get("status_log", []) or [])
    error_log = list(state.get("error_log", []) or [])

    template_lib = load_resource_libraries(
        fx_template="templates/fx_template.json",
        fx_resource="templates/fx_resource_library.json",
        text_resource="templates/text_resource_library.json",
    )

    if template_lib.is_empty:
        # 模板库缺失:仓库静态文件(CWD 相对)缺失属环境异常 —— 降级通过并响亮
        # 报错(转场/特效零计划;交付 QA 的 transitions required 闸门兜底,不静默)。
        # 集成测试环境合法无模板;生产模板恒在,真缺失时 QA 必然拦下。
        status_log.append("node_09_inject_fx_no_template")
        error_log.append("[node_09] fx 模板库缺失,转场/特效计划零发射(降级通过,QA 闸门兜底)")
        return {**state, "status_log": status_log, "error_log": error_log}

    targets = dual_draft_targets(state)
    if not targets:
        # node_05 早退时草稿不存在(D7,2026-10-20 修):降级跳过,别抛 FileNotFoundError
        # 把整个 worker 带走。
        error_log.append("[node_09] state.draft_path 缺失,跳过转场注入(降级通过)")
        status_log.append("node_09_inject_fx_skipped")
        return {**state, "status_log": status_log, "error_log": error_log}

    # targets 非空 ⇒ draft_path 必存在 ⇒ resolver 不会触发 ValueError;
    # 与 node_10/10b 共用同一套任务 ID 解析(config.thread_id 权威)
    job_id = resolve_job_id(state, config)

    required_transitions = bool(resolve_required_features(state).get("transitions"))

    semantics = _boundary_semantics_plan(state)
    # 第八期阶段3:【开场】标记解析(设计文档 §6.3;fail-closed,未提供 → False)。
    # 状态标签只含固定短语,不含用户文本(「提示词不进监控事件」契约)。
    opening_boost = opening_boost_requested(
        parse_user_directives(extract_user_request(state))
    )
    if opening_boost:
        status_log.append("node_09_inject_fx_opening_boost_requested")
    en_file = Path(state["draft_dir_en_branch"]) / "draft_content.json" if state.get("draft_dir_en_branch") else None

    # G1(D1=A):FX_SKIP_AI_ADJACENT=false 时关闭跳过(恢复现状)
    skip_ai_adjacent = bool(getattr(_config_module, "FX_SKIP_AI_ADJACENT", True))

    # 第18期:跨任务效果轮换 —— 从任务效果决策快照读取排除集(与 node_10/10b
    # 同一份快照);快照缺失时在此创建并开启预留。
    rotation_ctx = None
    snapshot_dir = (
        Path(state["draft_path"]).parent if state.get("draft_path") else None
    )
    if effect_rotation.rotation_enabled() and snapshot_dir is not None:
        with effect_rotation.snapshot_lock(snapshot_dir):
            snapshot = effect_rotation.load_snapshot(snapshot_dir)
            if snapshot is not None and snapshot.get("job_id") != job_id:
                snapshot = None
            if snapshot is None:
                rotation_ctx = effect_rotation.begin_rotation(job_id, state)
                snapshot = effect_rotation.new_snapshot(job_id, rotation_ctx)
                effect_rotation.save_snapshot(snapshot_dir, snapshot)
            else:
                rotation_ctx = (
                    effect_rotation.build_ctx_from_snapshot(snapshot, job_id)
                    or effect_rotation.begin_rotation(job_id, state)
                )
    rotation_active = bool(
        rotation_ctx is not None and getattr(rotation_ctx, "enabled", False)
    )
    excluded_video_keys = (
        rotation_ctx.excluded_keys(KIND_VIDEO_EFFECTS) if rotation_active else set()
    )
    rotation_strict = effect_rotation.rotation_strict()
    collected_video_identities: list[dict[str, Any]] = []
    last_video_summary: dict[str, Any] = {}

    for tag, draft_file in targets:
        draft = load_draft(draft_file)
        ai_flags = (
            _ai_segment_flags(_sorted_video_segments(find_video_track(draft)), draft, state)
            if skip_ai_adjacent else None
        )
        transitions_plan, effects_plan, warnings, summary = _plan_fx_into(
            draft,
            template_lib,
            semantics,
            job_id,
            required_transitions,
            opening_boost=opening_boost,
            ai_flags=ai_flags,
            exclude_video_effect_identities=excluded_video_keys,
            rotation_active=rotation_active,
            rotation_strict=rotation_strict,
            rotation_seed_extra=str(rotation_ctx.scope_version) if rotation_active else "",
            previous_known=rotation_ctx.previous_known if rotation_active else None,
        )
        last_video_summary = summary
        for ident in summary.get("video_effects_selected_identities") or []:
            if isinstance(ident, dict) and identity_key(ident) not in {
                identity_key(x) for x in collected_video_identities
            }:
                collected_video_identities.append(dict(ident))
        # 阶段5 G3b:视频入场动画计划(池内无 verified 条目 → 空,不发射)
        segments = _sorted_video_segments(find_video_track(draft))
        group_first = _group_first_segment_indices(segments, draft, state)
        anim_flags = list(ai_flags) if ai_flags is not None else [False] * len(segments)
        animations_plan, anim_summary = _plan_video_animations(
            segments, anim_flags, template_lib, job_id, group_first
        )
        # 构建计划同步入 spec(双稿各自独立,SDK 编译数据源;失败 fail-closed)
        _emit_fx_spec(
            Path(draft_file).parent, draft, transitions_plan, effects_plan,
            status_log, animations_plan,
        )
        error_log.extend(warnings)
        if anim_summary.get("video_animations_written"):
            status_log.append(
                f"node_09_inject_fx_{tag}_video_anims:{anim_summary['video_animations_written']}"
            )
        if summary.get("not_applicable"):
            status_log.append(f"node_09_inject_fx_{tag}_not_applicable")
        if summary.get("all_cut_fallback"):
            status_log.append(f"node_09_inject_fx_{tag}_all_cut_fallback")
        if summary.get("transitions_skipped_ai"):
            status_log.append(
                f"node_09_fx_ai_skipped:{summary['transitions_skipped_ai']}"
            )
        if summary.get("opening_boost_skipped_ai"):
            status_log.append(f"node_09_fx_opening_boost_skipped_ai")
        if summary.get("video_effects_empty_whitelist"):
            status_log.append(f"node_09_inject_fx_{tag}_vfx_whitelist_empty")
        vfx_rotation_status = summary.get("video_effects_rotation_status")
        if vfx_rotation_status in ("no_alternative", "no_alternative_reused_previous"):
            status_log.append(f"node_09_inject_fx_{tag}_vfx_no_alternative")
        if summary.get("video_effects_mounts_limited_by_rotation"):
            status_log.append(
                f"node_09_inject_fx_{tag}_vfx_mounts_limited:"
                f"{summary.get('video_effects_mounts_written', 0)}/"
                f"{summary.get('video_effects_mounts_requested', 0)}"
            )
        # 第八期阶段3:开场加强结果标签(三态,§6.3 —— requested 已在上方记过)
        if summary.get("opening_boost_applied"):
            status_log.append(f"node_09_inject_fx_{tag}_opening_boost_applied")
        elif summary.get("opening_boost_not_applicable"):
            status_log.append(f"node_09_inject_fx_{tag}_opening_boost_not_applicable")
        elif opening_boost:
            status_log.append(f"node_09_inject_fx_{tag}_opening_boost_degraded")
        status_log.append(
            "node_09_inject_fx_done" if tag == ZH else "node_09_inject_fx_en_done"
        )

    if len(targets) == 1 and en_file is not None:
        error_log.append(missing_en_note(state))

    if rotation_active and snapshot_dir is not None and rotation_ctx is not None:
        vfx_status = str(
            last_video_summary.get("video_effects_rotation_status") or "previous_unknown"
        )
        degraded = bool(
            vfx_status in ("no_alternative", "no_alternative_reused_previous")
        )
        with effect_rotation.snapshot_lock(snapshot_dir):
            snapshot = effect_rotation.load_snapshot(snapshot_dir) or effect_rotation.new_snapshot(
                job_id, rotation_ctx
            )
            pool_audit = {
                "pool_size": last_video_summary.get("video_effects_candidates_resolved", 0),
                "excluded_count": last_video_summary.get("video_effects_excluded", 0),
                "remaining_count": last_video_summary.get("video_effects_remaining", 0),
                "mounts_requested": last_video_summary.get("video_effects_mounts_requested", 0),
                "mounts_written": last_video_summary.get("video_effects_mounts_written", 0),
                "limited_by_rotation": bool(
                    last_video_summary.get("video_effects_mounts_limited_by_rotation")
                ),
                "rotation_status": vfx_status,
            }
            selections = snapshot.setdefault("selections", {})
            selections["video_effects"] = {
                "status": "selected" if collected_video_identities else (
                    "no_alternative" if vfx_status == "no_alternative" else "none"
                ),
                "selected": [dict(i) for i in collected_video_identities],
                "rotation_status": vfx_status,
                "collision_avoided": bool(
                    last_video_summary.get("video_effects_collision_avoided")
                ),
                "reused_previous": bool(
                    last_video_summary.get("video_effects_reused_previous")
                ),
                "degraded_reason": last_video_summary.get(
                    "video_effects_degraded_reason"
                ),
                "candidate_pool": pool_audit,
            }
            audit = snapshot.setdefault("audit", {})
            degraded_categories = list(audit.get("degraded_categories") or [])
            if degraded and "video_effects" not in degraded_categories:
                degraded_categories.append("video_effects")
            audit["degraded_categories"] = degraded_categories
            audit.setdefault("candidate_pool", {})["video_effects"] = pool_audit
            audit["video_effects_rotation_status"] = vfx_status
            audit["video_effects_collision_avoided"] = bool(
                last_video_summary.get("video_effects_collision_avoided")
            )
            if rotation_ctx.state_store == "unavailable":
                audit["rotation_status"] = "state_store_unavailable"
            elif degraded:
                audit["rotation_status"] = "no_alternative"
            elif audit.get("rotation_status") in (None, "disabled"):
                audit["rotation_status"] = (
                    "rotated" if rotation_ctx.previous_known else "previous_unknown"
                )
            snapshot["updated_at"] = effect_rotation._now_iso()
            effect_rotation.save_snapshot(snapshot_dir, snapshot)
        if collected_video_identities:
            effect_rotation.record_rotation_selection(
                rotation_ctx, {"video_effects": collected_video_identities}
            )

    return {**state, "status_log": status_log, "error_log": error_log}
