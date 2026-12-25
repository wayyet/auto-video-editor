"""节点 9b:inject_opening_hook — 开场钩子(开头 0–3 秒免费开场特效 + 大字标题)。

第四期阶段 3(G2 / 原计划 WP7),方案 A(D4):开头 0–3 秒加免费开场特效 +
大字标题(带入场动画),**不切分镜头**;第 1 个转场仍在镜头 1→2 切点(node_09)。
中文草稿做特效 + 标题 + 入场动画,英文草稿只做特效(不做英文标题,见原计划 §7.12)。

设计要点(第四期计划 §3.2 对位表):

1. **写法与 node_09 同模式**:video_effect 素材经 ``extra_material_refs`` 绑到
   视频轨 ``segments[0]``,**不建 effect 轨**(原生转换器实证的引用通道)。
2. **标题轨自拼**(``track-text-hook``):不用 ``sync_text_track``/``build_text_track``
   —— 它们写死 ``track-text-1`` 且 node_08 的同步是定向替换(只动 ``text-zh-``
   前缀与 ``track-text-1``),不会误删本轨;但本节点排在 node_08 之后运行,
   标题必须在字幕之后写(图顺序天然满足:node_09 → 09b → node_11)。
3. **标题资源内置免费档**(``jy_common/hook_title.py``,来源 vendor metadata,
   is_vip=False):特效默认「CCD闪光」备选「闪白」;入场动画默认「冲屏位移」
   备选「放大」「渐显」。
4. **幂等**:我方产物用确定性 id(素材 ``hook-effect-`` / ``hook-title-`` /
   ``anim-hook-title-``,轨道 ``track-text-hook``);重放先清自己的旧产物再写。
   node_10 只处理 ``text-zh-``/``text-en-`` 前缀(不动标题),node_11 跳过
   ``hook-title-`` 前缀文字(标题不被贴贴纸),node_09 的幂等清理只认
   ``transition-``/``vfx-`` 模式 —— 三者与本节点的产物互不干扰。
5. **开关**:``config.OPENING_HOOK_ENABLED``(默认开,env
   ``AUTO_VIDEO_EDITOR_OPENING_HOOK_ENABLED``);关闭时只记
   ``…_noop:disabled``,不写草稿。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Optional

import config

#: 兼容既有测试对 ``nodes.node_09b_inject_opening_hook.config`` 的 monkeypatch;
#: 节点函数参数名为 ``config``(LangGraph 注入),故内部统一经此别名读取配置。
_config_module = config
from jy_common import effect_rotation
from jy_common.effect_identity import (
    KIND_OPENING_HOOK_EFFECT,
    identity_key,
    is_identity_excluded,
    make_identity,
)
from jy_common.hook_title import (
    HOOK_ANIMATION_CANDIDATES,
    HOOK_EFFECT_CANDIDATES,
    HOOK_SEGMENT_ID_BASE,
    HOOK_TITLE_ID_BASE,
    HOOK_TITLE_PREFIX,
    HOOK_TITLE_TRACK_NAME,
    HOOK_TRACK_ID,
    pick_hook_title,
)
from jy_common.job_identity import resolve_job_id
from jy_common.native_fx import (
    build_native_text_animation_material,
    build_native_video_effect_material,
    text_animation_cache_available,
)
from jy_common.native_text import text_display_text
from nodes._draft_io import (
    apply_and_write,
    find_video_track,
    load_draft,
    upsert_by_id,
)
from nodes._dual_draft import ZH, dual_draft_targets, missing_en_note
from nodes._subtitle_texts import (
    canvas_width_from_draft,
    make_text_material,
    make_text_segment,
)
from state import WorkflowState
from langchain_core.runnables import RunnableConfig

#: 我方开场钩子产物的确定性 id / 轨道约定(幂等清理只动这些;人工素材 id 是
#: 剪映 uuid,不落这些前缀,不受影响)。轨道/标题身份常量自
#: jy_common.hook_title 导入(提取器豁免识别同源,防漂移);特效/动画前缀
#: 仅本节点消费,留本地。
HOOK_EFFECT_PREFIX = "hook-effect-"
HOOK_ANIM_PREFIX = "anim-hook-title-"
_HOOK_REFS_PREFIXES = (HOOK_EFFECT_PREFIX, HOOK_TITLE_PREFIX, HOOK_ANIM_PREFIX)

#: 开场窗口上限(方案 A:前 3 秒,µs);标题/特效时长 = min(窗口, 视频总长)。
HOOK_WINDOW_US = 3_000_000

#: 开场大字标题样式(原生口径:字号 12.0 = 标题级,字幕默认 5.0;
#: transform_y 0.35 = 上半屏,字幕默认 −0.8 下沉)。
_HOOK_TITLE_STYLE = {"size": 12.0, "bold": True, "transform_y": 0.35}

#: node_08 我方字幕素材 id 前缀(取第 1 条字幕文本用)
_ZH_SUBTITLE_PREFIX = "text-zh-"


def _seg_duration_us(seg: dict) -> int:
    tr = seg.get("target_timerange") or {}
    return int(tr.get("duration", 0) or 0)


def _sorted_video_segments(draft: dict) -> list[dict]:
    """按 target_timerange.start 升序返回视频段(无计时段保持原顺序)。"""
    video_track = find_video_track(draft) or {}
    segments = list(video_track.get("segments") or [])
    segments.sort(key=lambda s: int((s.get("target_timerange") or {}).get("start", 0) or 0))
    return segments


def _first_subtitle_text(draft: dict, draft_dir: Path | None = None) -> str | None:
    """中文草稿里第 1 条字幕的显示文本;没有则 None。

    2026-11-22 SDK 链转正:编译稿的文本 material id 是 uuid,``text-zh-`` 前缀
    扫描失效 —— 字幕计划权威在 spec sidecar(subtitle_id 保留 text-zh- 口径),
    spec 有中文字幕时优先读它;旧任务草稿(无 spec/空字幕)走 draft 前缀扫描兜底。
    """
    if draft_dir is not None:
        try:
            from nodes._draft_build_spec import load_build_spec

            spec = load_build_spec(draft_dir)
        except Exception:  # noqa: BLE001 — spec 读取异常回落草稿扫描
            spec = None
        subs = [s for s in (spec.subtitles or []) if s.language == "zh"] if spec else []
        if subs:
            first = min(subs, key=lambda s: s.start_us)
            return first.wrap_content or first.text
    texts = [
        t
        for t in (draft.get("materials", {}).get("texts") or [])
        if isinstance(t, dict) and str(t.get("id") or "").startswith(_ZH_SUBTITLE_PREFIX)
    ]
    if not texts:
        return None
    texts.sort(key=lambda t: int((t.get("target_timerange") or {}).get("start", 0) or 0))
    return text_display_text(texts[0])


def _cleanup_stale_hook_products(draft: dict) -> int:
    """清掉本节点上一轮的全部产物(轨道/素材/refs),返回清理条数。

    先清后写(而不是保留续用):本节点每份草稿至多 1 特效 + 1 标题 + 1 动画,
    重放语义 = 按当前输入重建;title 变为 None 时上一轮的标题也会被清掉。
    """
    removed = 0
    materials = draft.setdefault("materials", {})

    tracks = draft.setdefault("tracks", []) or []
    kept_tracks: list[Any] = []
    for track in tracks:
        if isinstance(track, dict) and track.get("id") == HOOK_TRACK_ID:
            removed += len(track.get("segments") or [])
            continue
        kept_tracks.append(track)
    draft["tracks"] = kept_tracks

    for bucket_key, prefix in (
        ("texts", HOOK_TITLE_PREFIX),
        ("video_effects", HOOK_EFFECT_PREFIX),
        ("material_animations", HOOK_ANIM_PREFIX),
    ):
        bucket = materials.setdefault(bucket_key, [])
        kept: list[dict] = []
        for item in bucket:
            item_id = str(item.get("id") or "")
            if item_id.startswith(prefix):
                removed += 1
                continue
            kept.append(item)
        bucket[:] = kept

    # refs 剥离:特效 ref 在视频段,动画 ref 在标题段;遍历所有轨道统一剥
    for track in draft["tracks"]:
        if not isinstance(track, dict):
            continue
        for seg in track.get("segments", []) or []:
            refs = seg.get("extra_material_refs")
            if not isinstance(refs, list):
                continue
            kept_refs = [r for r in refs if not str(r).startswith(_HOOK_REFS_PREFIXES)]
            if len(kept_refs) != len(refs):
                removed += len(refs) - len(kept_refs)
                seg["extra_material_refs"] = kept_refs
    return removed


def _bind_ref(seg: dict, material_id: str) -> None:
    refs = seg.setdefault("extra_material_refs", [])
    if material_id not in refs:
        refs.append(material_id)


def _hook_identity(candidate: dict[str, Any]) -> dict[str, Any]:
    return make_identity(
        KIND_OPENING_HOOK_EFFECT,
        candidate.get("effect_id"),
        candidate.get("resource_id"),
        candidate.get("md5"),
        candidate.get("name"),
    )


def _available_hook_effects() -> list[dict[str, Any]]:
    """钩子特效候选可用性检查(本机缓存必须可用);不含未下载候选。"""
    out: list[dict[str, Any]] = []
    for cand in HOOK_EFFECT_CANDIDATES:
        if not isinstance(cand, dict):
            continue
        if not cand.get("effect_id") or not cand.get("resource_id") or not cand.get("md5"):
            continue
        if not text_animation_cache_available(cand, _config_module.JIANYING_CACHE_ROOT):
            continue
        out.append(cand)
    return out


def _select_hook_effect(
    job_id: str,
    ctx: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """开场钩子特效选取(rotate/fixed;支持排除集与显式降级)。"""
    mode = str(
        getattr(_config_module, "OPENING_HOOK_ROTATION_MODE", "rotate") or "rotate"
    ).strip().lower()
    available = _available_hook_effects()
    excluded = (
        ctx.excluded_keys(KIND_OPENING_HOOK_EFFECT)
        if ctx is not None and getattr(ctx, "enabled", False)
        else set()
    )
    audit: dict[str, Any] = {
        "mode": mode,
        "pool_size": len(HOOK_EFFECT_CANDIDATES),
        "available_count": len(available),
        "available_effects": [str(c.get("name") or "") for c in available],
        "excluded_count": len(excluded),
        "remaining_count": 0,
        "rotation_status": "disabled",
        "collision_avoided": False,
        "reused_previous": False,
        "degraded_reason": None,
        "selected": None,
    }
    if not available:
        audit["rotation_status"] = "no_alternative"
        audit["degraded_reason"] = "no_available_hook_effect"
        return None, audit
    if mode == "fixed":
        chosen = available[0]
        audit["rotation_status"] = "fixed_exempt"
        audit["selected"] = _hook_identity(chosen)
        return chosen, audit
    remaining = [
        c for c in available if not is_identity_excluded(_hook_identity(c), excluded)
    ]
    audit["remaining_count"] = len(remaining)
    if not remaining:
        if effect_rotation.rotation_strict():
            audit["rotation_status"] = "no_alternative"
            audit["degraded_reason"] = "no_alternative_after_exclusion"
            return None, audit
        audit["rotation_status"] = "no_alternative_reused_previous"
        audit["degraded_reason"] = "no_alternative_reused_previous"
        audit["reused_previous"] = True
        chosen = available[0]
        audit["selected"] = _hook_identity(chosen)
        return chosen, audit
    seed = int(
        hashlib.sha256(f"{job_id}|opening_hook_pool".encode("utf-8")).hexdigest()[:8],
        16,
    )
    chosen = remaining[seed % len(remaining)]
    if ctx is not None and getattr(ctx, "enabled", False):
        if excluded:
            audit["rotation_status"] = "rotated"
            audit["collision_avoided"] = True
        elif not getattr(ctx, "previous_known", False):
            audit["rotation_status"] = "previous_unknown"
        else:
            audit["rotation_status"] = "rotated"
    else:
        audit["rotation_status"] = "disabled"
    audit["selected"] = _hook_identity(chosen)
    return chosen, audit


def _setup_rotation(
    state: WorkflowState,
    config: Optional[RunnableConfig],
) -> tuple[Any, Path | None, str | None, dict | None]:
    """初始化轮换上下文与任务快照;不持有快照锁跨越草稿处理。"""
    if not effect_rotation.rotation_enabled():
        return None, None, None, None
    snapshot_dir = (
        Path(state["draft_path"]).parent if state.get("draft_path") else None
    )
    if snapshot_dir is None:
        return None, None, None, None
    try:
        job_id = resolve_job_id(state, config)
    except ValueError:
        return None, snapshot_dir, None, None
    with effect_rotation.snapshot_lock(snapshot_dir):
        snapshot = effect_rotation.load_snapshot(snapshot_dir)
        if snapshot is not None and snapshot.get("job_id") != job_id:
            snapshot = None
        if snapshot is None:
            ctx = effect_rotation.begin_rotation(job_id, state)
            snapshot = effect_rotation.new_snapshot(job_id, ctx)
            effect_rotation.save_snapshot(snapshot_dir, snapshot)
        else:
            ctx = (
                effect_rotation.build_ctx_from_snapshot(snapshot, job_id)
                or effect_rotation.begin_rotation(job_id, state)
            )
    return ctx, snapshot_dir, job_id, snapshot


def _resolve_hook_choice(
    *,
    job_id: str | None,
    ctx: Any,
    snapshot_dir: Path | None,
    snapshot: dict | None,
    status_log: list[str],
    error_log: list[str],
) -> tuple[dict[str, Any] | None, bool]:
    """确定本轮钩子特效(优先复用快照已有选择,保证重放/双语一致)。"""
    if not effect_rotation.rotation_enabled() or ctx is None or snapshot_dir is None:
        return HOOK_EFFECT_CANDIDATES[0], True
    existing = None
    if isinstance(snapshot, dict):
        entry = (snapshot.get("selections") or {}).get("opening_hook_effect")
        if isinstance(entry, dict) and "selected" in entry:
            existing = entry
    if existing is not None:
        selected = existing.get("selected")
        meta = selected if isinstance(selected, dict) and selected.get("effect_id") else None
        return meta, meta is not None

    chosen, audit = _select_hook_effect(job_id or "", ctx)
    rotation_status = audit.get("rotation_status")
    if rotation_status == "no_alternative":
        status_log.append("node_09b_inject_opening_hook_hook_effect_no_alternative")
        error_log.append(
            "[node_09b] 开场钩子特效排除上一份效果后无可用候选"
            "(no_alternative_after_exclusion),本轮不写钩子特效"
        )
    elif rotation_status == "no_alternative_reused_previous":
        status_log.append("node_09b_inject_opening_hook_hook_effect_reused_previous")
        error_log.append(
            "[node_09b] 开场钩子特效候选不足,显式复用上一份效果"
            "(no_alternative_reused_previous)"
        )
    elif rotation_status == "fixed_exempt":
        status_log.append("node_09b_inject_opening_hook_hook_effect_fixed_exempt")
    if chosen is not None and audit.get("selected"):
        effect_rotation.record_rotation_selection(
            ctx, {KIND_OPENING_HOOK_EFFECT: audit["selected"]}
        )
    if snapshot_dir is not None:
        with effect_rotation.snapshot_lock(snapshot_dir):
            latest = effect_rotation.load_snapshot(snapshot_dir) or effect_rotation.new_snapshot(
                job_id or "", ctx
            )
            latest.setdefault("selections", {})["opening_hook_effect"] = {
                "status": (
                    "selected"
                    if chosen is not None
                    else ("no_alternative" if rotation_status == "no_alternative" else "none")
                ),
                "selected": audit.get("selected"),
                "rotation_status": rotation_status,
                "collision_avoided": bool(audit.get("collision_avoided")),
                "reused_previous": bool(audit.get("reused_previous")),
                "degraded_reason": audit.get("degraded_reason"),
                "candidate_pool": {
                    "pool_size": audit.get("pool_size"),
                    "available_count": audit.get("available_count"),
                    "available_effects": audit.get("available_effects"),
                    "excluded_count": audit.get("excluded_count"),
                    "remaining_count": audit.get("remaining_count"),
                    "mode": audit.get("mode"),
                    "rotation_status": rotation_status,
                },
            }
            snap_audit = latest.setdefault("audit", {})
            degraded = list(snap_audit.get("degraded_categories") or [])
            if rotation_status in (
                "no_alternative",
                "no_alternative_reused_previous",
            ) and "opening_hook_effect" not in degraded:
                degraded.append("opening_hook_effect")
            snap_audit["degraded_categories"] = degraded
            snap_audit.setdefault("candidate_pool", {})["opening_hook_effect"] = (
                latest["selections"]["opening_hook_effect"]["candidate_pool"]
            )
            if getattr(ctx, "state_store", "") == "unavailable":
                snap_audit["rotation_status"] = "state_store_unavailable"
            elif rotation_status == "no_alternative":
                snap_audit["rotation_status"] = "no_alternative"
            elif rotation_status == "fixed_exempt":
                snap_audit["rotation_status"] = "fixed_exempt"
            elif snap_audit.get("rotation_status") in (None, "disabled"):
                snap_audit["rotation_status"] = (
                    "rotated" if getattr(ctx, "previous_known", False) else "previous_unknown"
                )
            latest["updated_at"] = effect_rotation._now_iso()
            effect_rotation.save_snapshot(snapshot_dir, latest)
    return chosen, chosen is not None


def _finalize_rotation(
    state: WorkflowState,
    *,
    ctx: Any,
    snapshot_dir: Path | None,
    job_id: str | None,
    status_log: list[str],
    release_only: bool = False,
) -> None:
    """编译+钩子落盘后提交轮换状态,写 metadata_json.effect_selection。"""
    if ctx is None or snapshot_dir is None or job_id is None:
        return
    if release_only:
        effect_rotation.release_rotation(ctx, reason="no_targets")
        return
    snapshot = effect_rotation.load_snapshot(snapshot_dir) or {}
    zh_file = Path(state["draft_path"]) if state.get("draft_path") else None
    en_dir = state.get("draft_dir_en_branch")
    en_file = Path(en_dir) / "draft_content.json" if en_dir else None
    final_draft = effect_rotation.build_final_draft_fingerprints(zh_file, en_file)
    try:
        from nodes._draft_build_spec import spec_path_of

        zh_dir = zh_file.parent if zh_file else snapshot_dir
        zh_spec = spec_path_of(zh_dir)
        en_spec = spec_path_of(Path(en_dir)) if en_dir else None
        hook_entry = (
            (snapshot.get("selections") or {}).get("opening_hook_effect") or {}
        )
        hook_identity = hook_entry.get("selected") if isinstance(hook_entry, dict) else None
        generated = effect_rotation.extract_generated_from_specs(
            zh_spec,
            en_spec,
            opening_hook_identity=(
                hook_identity if isinstance(hook_identity, dict) else None
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 生成指纹失败不阻塞提交
        generated = {}
        status_log.append(
            f"node_09b_effect_rotation_generated_fp_failed:{type(exc).__name__}"
        )
    audit = dict(snapshot.get("audit") or {})
    result = effect_rotation.commit_rotation(
        ctx,
        generated=generated,
        final_draft=final_draft,
        audit=audit,
    )
    with effect_rotation.snapshot_lock(snapshot_dir):
        latest = effect_rotation.load_snapshot(snapshot_dir) or snapshot
        latest["finalized"] = bool(result.get("committed"))
        latest["commit_status"] = result.get("status")
        latest["commit_already"] = bool(result.get("already_committed"))
        latest["final_draft"] = final_draft
        latest["generated"] = generated
        latest["effective_source"] = result.get("effective_source")
        latest["committed_at"] = (
            effect_rotation._now_iso() if result.get("committed") else None
        )
        latest["updated_at"] = effect_rotation._now_iso()
        effect_rotation.save_snapshot(snapshot_dir, latest)
    status = result.get("status")
    if status == "committed":
        status_log.append(
            "node_09b_effect_rotation_already_committed"
            if result.get("already_committed")
            else "node_09b_effect_rotation_committed"
        )
    elif status == "state_store_unavailable":
        status_log.append("node_09b_effect_rotation_state_store_unavailable")
    elif status == "commit_failed":
        status_log.append("node_09b_effect_rotation_commit_failed")


def _inject_hook_into(
    draft: dict,
    title: str | None,
    tag: str,
    *,
    hook_effect_meta: dict[str, Any] | None = None,
    write_hook_effect: bool = True,
) -> tuple[list[str], dict]:
    """把开场特效(+ 标题/动画,仅中文)注入**一份**草稿(就地改 ``draft``)。

    Returns:
        (告警列表, 摘要 dict)。摘要只做日志/单测口径,不进 state(与
        fx_summary 移除后的"草稿原生条目 + status_log 为准"口径一致)。
    """
    warnings: list[str] = []
    summary: dict[str, Any] = {
        "effect_written": 0,
        "effect_status": "written" if write_hook_effect else "skipped_no_alternative",
        "title_written": 0,
        "animation_written": 0,
        "animation_restored": 0,
        "no_video": False,
        "cleaned_stale": 0,
    }

    # 非破坏降级(2026-11-19 审查 P1-02):cleanup 会先删上一轮 hook 动画;
    # 若本轮候选不可用而标题仍会重建,需要恢复上一轮动画条目 —— 清理前先留存引用。
    previous_title_anim = next(
        (
            item
            for item in draft.setdefault("materials", {}).get("material_animations") or []
            if str(item.get("id") or "").startswith(HOOK_ANIM_PREFIX)
        ),
        None,
    )

    summary["cleaned_stale"] = _cleanup_stale_hook_products(draft)

    segments = _sorted_video_segments(draft)
    if not segments or _seg_duration_us(segments[0]) <= 0:
        summary["no_video"] = True
        warnings.append(f"[{tag}] 无可用视频段,开场钩子不写入(noop)")
        return warnings, summary

    materials = draft.setdefault("materials", {})

    # ---- 开场特效:hook-effect-1 绑视频轨 segments[0](不建 effect 轨)----
    # 特效跟随片段本身(原生 video_effect 无独立时长),3 秒窗口只约束标题时长。
    # 第18期:严格轮换无候选时 write_hook_effect=False,不写特效(不静默复用)。
    if write_hook_effect:
        effect_material = build_native_video_effect_material(
            material_id="hook-effect-1",
            meta=hook_effect_meta or HOOK_EFFECT_CANDIDATES[0],
            value=1.0,
        )
        upsert_by_id(materials.setdefault("video_effects", []), effect_material)
        _bind_ref(segments[0], "hook-effect-1")
        summary["effect_written"] = 1
        summary["effect_status"] = "written"

    # ---- 大字标题 + 入场动画(仅中文;title=None 时特效仍保留)----
    if title:
        title_dur_us = min(HOOK_WINDOW_US, _seg_duration_us(segments[0]))
        title_material = make_text_material(
            index=0,
            content=title,
            start_us=0,
            duration_us=title_dur_us,
            style=_HOOK_TITLE_STYLE,
            track_name=HOOK_TITLE_TRACK_NAME,
            id_prefix=HOOK_TITLE_ID_BASE,
            canvas_width=canvas_width_from_draft(draft),
        )
        upsert_by_id(materials.setdefault("texts", []), title_material)

        title_seg = make_text_segment(
            index=0,
            material_id=f"{HOOK_TITLE_ID_BASE}-1",
            start_us=0,
            duration_us=title_dur_us,
            style=_HOOK_TITLE_STYLE,
            id_prefix=HOOK_SEGMENT_ID_BASE,
        )
        # 入场动画守卫(2026-11-19 审查 P1-02):与字幕池同一套标准 —— verified
        # (GUI 实证)+ 本地缓存存在双闸,候选按序取第一个双闸通过的;不允许仅凭
        # 「目录存在」写入未验证候选(坏包目录同样存在,螺旋上升实证)。
        # 全缺时非破坏降级:上一轮动画已留存则恢复绑定(标题仍在),无旧动画才
        # 降级纯标题 —— 不伪装成功。
        animation_meta = next(
            (
                cand
                for cand in HOOK_ANIMATION_CANDIDATES
                if cand.get("verified")
                and text_animation_cache_available(cand, _config_module.JIANYING_CACHE_ROOT)
            ),
            None,
        )
        if animation_meta is not None:
            animation = build_native_text_animation_material(
                material_id="anim-hook-title-1",
                anim_meta=animation_meta,
                kind="in",
            )
            upsert_by_id(materials.setdefault("material_animations", []), animation)
            _bind_ref(title_seg, "anim-hook-title-1")
        elif previous_title_anim is not None:
            materials.setdefault("material_animations", []).append(previous_title_anim)
            _bind_ref(title_seg, str(previous_title_anim.get("id") or ""))
            warnings.append(
                f"[{tag}] 标题动画候选不可用(verified+缓存双闸),恢复上一轮标题动画"
            )
        else:
            warnings.append(
                f"[{tag}] 标题入场动画候选不可用(verified+缓存双闸),降级纯标题"
            )

        # 自拼标题轨追加在 tracks 末尾(不用 sync_text_track/build_text_track,
        # 见模块 docstring 第 2 点)
        draft.setdefault("tracks", []).append(
            {
                "attribute": 0,
                "flag": 0,
                "id": HOOK_TRACK_ID,
                "is_default_name": True,
                "name": HOOK_TITLE_TRACK_NAME,
                "segments": [title_seg],
                "type": "text",
            }
        )
        summary["title_written"] = 1
        if animation_meta is not None:
            summary["animation_written"] = 1
        elif previous_title_anim is not None:
            summary["animation_restored"] = 1

    return warnings, summary


def replay_hook_for_draft(draft_file: Path, state: WorkflowState, *, lang: str) -> dict:
    """对**单份**草稿重放开场钩子(交付 QA repair 编译成功后恢复;2026-11-23)。

    SDK 编译是全量重建,我方 hook 产物(spec 计划外)会被静默抹掉 —— 交付 QA
    repair 在编译回执确认该分支成功后按分支调本函数恢复。复用
    :func:`_inject_hook_into` 的幂等构建(确定性 id + 先清后写),不另起一套
    标题构建逻辑(审查计划 §4.5);日志以**增量**返回(纯 state-update 契约,
    R-04/R-07:由调用方合并,不依赖对输入 state 的原地修改)。

    - zh:特效 + 大字标题 + 入场动画(标题文本同主链 ``pick_hook_title``,
      从 spec sidecar 取第 1 条字幕 —— 编译稿文本 material id 是 uuid);
    - en:只特效(主链口径,英文不做标题);
    - ``OPENING_HOOK_ENABLED=false`` → noop(空增量,不为关闭的 hook 写产物)。
    """
    if not _config_module.OPENING_HOOK_ENABLED:
        return {
            "status_log": [f"node_09b_hook_replay_{lang}_noop:disabled"],
            "error_log": [],
        }
    status_log: list[str] = []
    error_log: list[str] = []
    draft = load_draft(draft_file)
    title: str | None = None
    if lang == ZH:
        title = pick_hook_title(state, _first_subtitle_text(draft, draft_file.parent))
        if title is None:
            status_log.append(f"node_09b_hook_replay_{lang}_noop:no_title")
    snapshot_dir = (
        Path(state["draft_path"]).parent if state.get("draft_path") else draft_file.parent
    )
    hook_meta, write_effect = _hook_selection_for_replay(snapshot_dir)
    warnings, _summary = _inject_hook_into(
        draft,
        title,
        f"node_09b_replay_{lang}",
        hook_effect_meta=hook_meta,
        write_hook_effect=write_effect,
    )
    error_log.extend(warnings)
    status_log.extend(
        apply_and_write(
            draft_file,
            draft,
            "node_09b",
            done_tag=f"node_09b_hook_replay_{lang}_done",
        )
    )
    return {"status_log": status_log, "error_log": error_log}


def _hook_selection_for_replay(
    snapshot_dir: Path | None,
) -> tuple[dict[str, Any] | None, bool]:
    """重放时沿用任务快照里已选钩子特效;无快照时回落默认候选(旧行为)。"""
    snapshot = effect_rotation.load_snapshot(snapshot_dir)
    if isinstance(snapshot, dict):
        entry = (snapshot.get("selections") or {}).get("opening_hook_effect")
        if isinstance(entry, dict) and "selected" in entry:
            selected = entry.get("selected")
            if isinstance(selected, dict) and selected.get("effect_id"):
                return selected, True
            return None, False
    return HOOK_EFFECT_CANDIDATES[0], True


def inject_opening_hook(
    state: WorkflowState, config: Optional[RunnableConfig] = None
) -> dict:
    """读取草稿 → 清旧产物 → 注入开场特效/标题/动画 → 原子写回。

    K2=B:对**中文主草稿 + 英文分支草稿**各处理一次(见 ``nodes/_dual_draft.py``);
    中文做特效 + 标题 + 动画,英文只做特效(不做英文标题)。
    第18期:编译+钩子落盘后提交跨任务效果轮换指纹(metadata_json.effect_selection)。
    """
    status_log = list(state.get("status_log", []) or [])
    error_log = list(state.get("error_log", []) or [])

    rotation_ctx, snapshot_dir, job_id, snapshot = _setup_rotation(state, config)

    if not _config_module.OPENING_HOOK_ENABLED:
        status_log.append("node_09b_inject_opening_hook_noop:disabled")
        _finalize_rotation(
            state,
            ctx=rotation_ctx,
            snapshot_dir=snapshot_dir,
            job_id=job_id,
            status_log=status_log,
        )
        return {**state, "status_log": status_log, "error_log": error_log}

    targets = dual_draft_targets(state)
    if not targets:
        # node_05 早退时草稿不存在:降级跳过(与 node_09 同语义),别抛
        # FileNotFoundError 把整个 worker 带走。
        error_log.append("[node_09b] state.draft_path 缺失,跳过开场钩子(降级通过)")
        status_log.append("node_09b_inject_opening_hook_skipped")
        _finalize_rotation(
            state,
            ctx=rotation_ctx,
            snapshot_dir=snapshot_dir,
            job_id=job_id,
            status_log=status_log,
            release_only=True,
        )
        return {**state, "status_log": status_log, "error_log": error_log}

    hook_meta, write_hook_effect = _resolve_hook_choice(
        job_id=job_id,
        ctx=rotation_ctx,
        snapshot_dir=snapshot_dir,
        snapshot=snapshot,
        status_log=status_log,
        error_log=error_log,
    )

    for tag, draft_file in targets:
        draft = load_draft(draft_file)
        title: str | None = None
        if tag == ZH:
            title = pick_hook_title(state, _first_subtitle_text(draft, draft_file.parent))
            if title is None:
                status_log.append("node_09b_inject_opening_hook_noop:no_title")
        warnings, _summary = _inject_hook_into(
            draft,
            title,
            f"node_09b_{tag}",
            hook_effect_meta=hook_meta,
            write_hook_effect=write_hook_effect,
        )
        error_log.extend(warnings)
        # Week 5:参数从 draft_path 提升为 draft_path.parent,safe_write_draft 双写
        status_log.extend(
            apply_and_write(
                draft_file,
                draft,
                "node_09b",
                done_tag=(
                    "node_09b_inject_opening_hook_done"
                    if tag == ZH
                    else "node_09b_inject_opening_hook_en_done"
                ),
            )
        )

    if len(targets) == 1 and state.get("draft_dir_en_branch"):
        error_log.append(missing_en_note(state))

    _finalize_rotation(
        state,
        ctx=rotation_ctx,
        snapshot_dir=snapshot_dir,
        job_id=job_id,
        status_log=status_log,
    )

    return {**state, "status_log": status_log, "error_log": error_log}
