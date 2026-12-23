"""DraftBuildSpec → pyJianYingDraft ScriptFile 统一编译器(迁移设计文档 §5;阶段1/2)。

编译模式(§0 约束 A):**读取时间线 → DraftBuildSpec → 空白 SDK 草稿完整重建
→ 安全发布**。编译器在一次构建里创建所有 SDK 对象与受控轨道:

- 受控轨道(video_main / 音频轨 / subtitles / stickers)按需由 ``append_track``
  新建;**绝不**在模板导入轨道上追加任何效果(§0 约束 A);
- 原生转场挂到边界的**前一片段**(``segments[i].add_transition``,SDK 语义;
  §4.5/§6.3 —— 旧实现挂后一段是行为差异,编译器禁止沿用);
- AI 转场 MP4 是普通 ``VideoMaterial`` + ``VideoSegment`` 片段(§0 约束 B),
  绝不伪装成 TransitionType;
- ``timeline.blocked_features`` 非空 → 抛 :class:`UnsupportedManualFeatureError`
  暂停编译并保留原草稿(§7.2,不静默生成丢失人工成果的重建稿);
- 指纹一致跳过编译(:func:`jianying_sdk.fingerprint.needs_compile`);指纹变化
  从空白草稿完整重建,无增量 upsert(§5.3)。

阶段1 交付:骨架 + 无效果最小草稿;阶段2 交付:时间线片段(视频+音频)编译。
字幕/文本装饰/视频效果/贴纸/转场在阶段3-6 逐段接入。
"""
from __future__ import annotations

import config
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from jianying_sdk._sdk_loader import sdk
from jianying_sdk.fingerprint import compute_build_fingerprint
from jianying_sdk.font_cache import STATUS_VERIFIED, font_resource_status
from jianying_sdk.publisher import validate_sdk_payload
from jianying_sdk.spec import (
    TRACK_VOICEOVER_EN,
    TRACK_VOICEOVER_ZH,
    AudioClipSpec,
    DraftBuildSpec,
    TimelineClipSpec,
)

#: 编译器版本(写入 spec.compile.compiler_version 与摘要;契约变更须 bump)
COMPILER_VERSION = "pyjy-adapter-v2"  # 阶段5 G3b 视频动画发射:编译契约变更(§8.1)

#: 受控轨道名(§8.1;轨道名同时出现在草稿 JSON 里,便于人工识别我方轨道)
TRACK_VIDEO_MAIN = "video_main"
TRACK_AUDIO = "audio_main"
TRACK_SUBTITLES = "subtitles"
TRACK_STICKERS = "stickers"

logger = logging.getLogger(__name__)

#: SDK VideoMaterial 工厂签名:(path, crop_dict|None) → material 实例。
#: 生产默认 = SDK VideoMedia 探测;测试注入替身(阶段2 单测不依赖真实媒体)。
VideoMaterialFactory = Callable[[str, dict[str, float] | None], Any]
AudioMaterialFactory = Callable[[str], Any]


class UnsupportedManualFeatureError(RuntimeError):
    """spec 携带 SDK 无法忠实重建的人工高级特征 —— 暂停编译,保留原草稿(§7.2)。"""


class FingerprintUnchangedError(RuntimeError):
    """spec 指纹与上次编译一致 —— 调用方应跳过本次编译/发布。"""


class AudioClipOverlapError(ValueError):
    """同一受控音轨上的音频片段时间区间重叠 —— 编译前预检 fail-closed。

    2026-11-23(console-3e866b87d5d6):SDK ``Track.add_segment`` 遇重叠只抛
    ``SegmentOverlap('New segment overlaps with existing segment [start, end]')``,
    不带轨名/片段身份/重叠量,排障只能翻 checkpoint。本预检在任何 SDK 落轨前
    给出可定位的报错(轨名 + 两段 audio_id + 区间 + 重叠毫秒 + 上游提示)。
    继承 ``ValueError`` 与 SDK ``SegmentOverlap`` 同类,调用方(pipeline 折叠为
    ``failed``)语义不变;**不自动挪轨/裁剪**——那会掩盖上游时间槽缺陷。
    """


@dataclass
class CompileResult:
    """一次编译的产物与摘要(payload 经 publisher 发布;对象本身不落盘)。"""

    payload: dict[str, Any]
    fingerprint: str
    duration_us: int
    #: 编译摘要(轨道名/各轨道段数/素材桶计数),写回 spec.compile.last_result
    summary: dict[str, Any] = field(default_factory=dict)


def new_script(spec: DraftBuildSpec):
    """按 spec 画布创建空白 ``ScriptFile``(纯内存,不触盘)。"""
    jy = sdk()
    return jy.ScriptFile(
        int(spec.canvas.width),
        int(spec.canvas.height),
        int(spec.canvas.fps),
        maintrack_adsorb=True,
    )


def audio_track_name(role: str) -> str:
    """AudioClipSpec.role → 落轨名(配音分语言独立成轨,其余进 audio_main)。"""
    if role == "voiceover_zh":
        return TRACK_VOICEOVER_ZH
    if role == "voiceover_en":
        return TRACK_VOICEOVER_EN
    return TRACK_AUDIO


def append_base_tracks(script, spec: DraftBuildSpec) -> dict[str, Any]:
    """按需创建受控轨道(渲染层级 = 追加顺序:视频在底,字幕/贴纸在上)。

    空轨道不创建(剪映对空轨行为未验证,SDK 正常用法也是"加段时建轨");
    字幕/贴纸轨在阶段3/6 有计划数据时才出现。音频按 role 分轨(2026-11-22:
    配音轨名语义在编译稿存活,node_12 关卡②/镜像、node_13 音量角色、QA 语言
    隔离均按轨名识别配音),只创建实际用到的音轨。
    """
    jy = sdk()
    refs: dict[str, Any] = {
        "video": script.append_track(jy.TrackSpec(jy.TrackType.video, name=TRACK_VIDEO_MAIN)),
    }
    if spec.timeline.audio_clips:
        refs["audio_tracks"] = {}
        for clip in spec.timeline.audio_clips:
            name = audio_track_name(clip.role)
            if name not in refs["audio_tracks"]:
                refs["audio_tracks"][name] = script.append_track(
                    jy.TrackSpec(jy.TrackType.audio, name=name)
                )
    if spec.subtitles:
        refs["text"] = script.append_track(jy.TrackSpec(jy.TrackType.text, name=TRACK_SUBTITLES))
    if spec.stickers:
        refs["sticker"] = script.append_track(jy.TrackSpec(jy.TrackType.sticker, name=TRACK_STICKERS))
    return refs


def _default_crop() -> dict[str, float]:
    return {
        "lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0,
        "lower_right_y": 1.0, "upper_left_x": 0.0, "upper_left_y": 0.0,
        "upper_right_x": 1.0, "upper_right_y": 0.0,
    }


def _crop_is_default(crop: dict[str, float] | None) -> bool:
    if not crop:
        return True
    base = _default_crop()
    try:
        return {k: float(crop.get(k, base[k])) for k in base} == base
    except (TypeError, ValueError):
        return False


def _build_video_material(jy, path: str, crop: dict[str, float] | None):
    """按 crop 构造 VideoMaterial(默认全幅 → 无 crop 设置)。"""
    if crop and not _crop_is_default(crop):
        return jy.VideoMaterial(path, crop_settings=jy.CropSettings(**{k: float(crop[k]) for k in crop}))
    return jy.VideoMaterial(path)


def _clamp_source_timerange(
    source_in_us: int,
    source_duration_us: int,
    material_duration_us: int,
) -> tuple[int, int, bool]:
    """把源时间范围钳进素材真实时长(2026-12-22 修复 console-5be26404f525)。

    根因:上游媒体探测用容器 format duration(0004.mp4=28633ms),而 SDK
    ``VideoMaterial.duration`` 取视频流时长(28561ms),末段 source_out 超出
    72ms 时 SDK 构造 ``VideoSegment`` 直接抛 ValueError,导致**整次 SDK 编译
    失败**(字幕/转场/特效全部未落草稿)。此处只钳源范围、保持目标时长不变
    (速度由 SDK 按 源跨度/目标跨度 重算),并记录 degradation 供审计。
    """
    src_in = int(source_in_us or 0)
    src_dur = int(source_duration_us or 0)
    mat_dur = int(material_duration_us or 0)
    if mat_dur <= 0 or src_dur <= 0:
        return src_in, src_dur, False
    clamped = False
    if src_in >= mat_dur:
        src_in = 0
        clamped = True
    end = src_in + src_dur
    if end > mat_dur:
        src_dur = max(1, mat_dur - src_in)
        clamped = True
    return src_in, src_dur, clamped


def _build_clips(
    script,
    spec: DraftBuildSpec,
    refs: dict[str, Any],
    *,
    video_material_factory: VideoMaterialFactory | None = None,
    degradations: list[dict[str, Any]] | None = None,
) -> list[tuple]:
    """时间线视频片段 → SDK VideoSegment(顺序 = spec.order/target start)。

    返回 ``(TimelineClipSpec, segment)`` 对;**暂不 add_segment** —— SDK 在
    ``add_segment`` 时才把 transition/effects/ animations 注册进素材桶,效果
    必须先挂后注册(阶段4/5 顺序约束,与字幕装饰同款)。调用方在效果挂完后
    统一 add_segment。
    """
    jy = sdk()
    built: list[tuple] = []
    for clip in sorted(spec.timeline.clips, key=lambda c: (c.order, c.target_start_us)):
        transform = (clip.clip_settings or {}).get("transform") or {}
        crop = (clip.clip_settings or {}).get("crop")
        if video_material_factory is not None:
            material = video_material_factory(clip.source_path, crop)
        else:
            material = _build_video_material(jy, clip.source_path, crop)
        # 业务身份进 material_name(mapper 同款先例):SDK 默认写文件名,会让
        # 下轮重提取的 clip_id 漂移、指纹失稳(阶段7)。替换前段引用同一素材的
        # 场景:同路径多 clip 各有 material 实例,互不影响。
        try:
            material.material_name = clip.clip_id
        except Exception:  # noqa: BLE001 - 替身/异常素材不影响编译主流程
            pass
        src_in, src_dur, clamped = _clamp_source_timerange(
            int(clip.source_in_us),
            int(clip.source_duration_us),
            int(getattr(material, "duration", 0) or 0),
        )
        if clamped and degradations is not None:
            degradations.append({
                "kind": "video_source_range_clamped",
                "clip_id": clip.clip_id,
                "requested_source_in_us": int(clip.source_in_us),
                "requested_source_duration_us": int(clip.source_duration_us),
                "clamped_source_in_us": src_in,
                "clamped_source_duration_us": src_dur,
                "material_duration_us": int(getattr(material, "duration", 0) or 0),
            })
        clip_settings = _build_clip_settings(jy, transform)
        segment = jy.VideoSegment(
            material,
            jy.Timerange(int(clip.target_start_us), int(clip.target_duration_us)),
            source_timerange=jy.Timerange(src_in, src_dur),
            volume=float(clip.volume),
            clip_settings=clip_settings,
        )
        built.append((clip, segment))
    return built


def _build_clip_settings(jy, transform: dict[str, Any]):
    """原生 ``clip.transform`` → SDK ``ClipSettings``(同字段;全默认返回 None)。

    原生嵌套形状 ``{scale:{x,y}, transform:{x,y}, flip:{horizontal,vertical},
    rotation, alpha}`` 与 ClipSettings 平面参数一一对应;缺省字段用 SDK 默认值,
    与全默认 ClipSettings 相等时不设置(保持草稿与旧链路的默认形态一致)。
    """
    scale = transform.get("scale") or {}
    position = transform.get("transform") or {}
    flip = transform.get("flip") or {}
    clip_kwargs: dict[str, Any] = {
        "alpha": float(transform.get("alpha", 1.0)),
        "flip_horizontal": bool(flip.get("horizontal", False)),
        "flip_vertical": bool(flip.get("vertical", False)),
        "rotation": float(transform.get("rotation", 0.0)),
        "scale_x": float(scale.get("x", 1.0)),
        "scale_y": float(scale.get("y", 1.0)),
        "transform_x": float(position.get("x", 0.0)),
        "transform_y": float(position.get("y", 0.0)),
    }
    default = {
        "alpha": 1.0, "flip_horizontal": False, "flip_vertical": False,
        "rotation": 0.0, "scale_x": 1.0, "scale_y": 1.0,
        "transform_x": 0.0, "transform_y": 0.0,
    }
    if clip_kwargs == default:
        return None
    return jy.ClipSettings(**clip_kwargs)


def _check_audio_overlaps(audio_clips: list[AudioClipSpec]) -> None:
    """按落轨名分组检查同轨重叠(首尾相接不算重叠);有重叠即抛 AudioClipOverlapError。"""
    by_track: dict[str, list[AudioClipSpec]] = {}
    for clip in audio_clips:
        by_track.setdefault(audio_track_name(clip.role), []).append(clip)
    problems: list[str] = []
    for track_name, clips in by_track.items():
        ordered = sorted(clips, key=lambda a: (int(a.target_start_us), a.audio_id))
        for prev, cur in zip(ordered, ordered[1:]):
            prev_end = int(prev.target_start_us) + int(prev.target_duration_us)
            cur_start = int(cur.target_start_us)
            if cur_start < prev_end:
                problems.append(
                    f"轨 {track_name}: {prev.audio_id} [{int(prev.target_start_us)}, {prev_end}]"
                    f" 与 {cur.audio_id} [{cur_start}, "
                    f"{cur_start + int(cur.target_duration_us)}] 重叠 "
                    f"{(prev_end - cur_start) // 1000}ms"
                )
    if problems:
        hint = ""
        if any(f"轨 {TRACK_VOICEOVER_ZH}" in p or f"轨 {TRACK_VOICEOVER_EN}" in p for p in problems):
            hint = (
                ";配音轨重叠通常是上游配音写轨时间槽越界(node_07 压缩视频后配音未重新"
                "适配,见 node_08 _write_zh_voiceover_track)"
            )
        raise AudioClipOverlapError(
            "音频片段同轨重叠,SDK 无法落轨(会抛 SegmentOverlap),已暂停编译并保留原草稿:"
            + "; ".join(problems)
            + hint
        )


def _build_audio_clips(
    script,
    spec: DraftBuildSpec,
    refs: dict[str, Any],
    *,
    audio_material_factory: AudioMaterialFactory | None = None,
    degradations: list[dict[str, Any]] | None = None,
) -> list[AudioClipSpec]:
    """音频片段(BGM/配音/人工)→ SDK AudioSegment(按 role 分轨,含淡入淡出)。"""
    jy = sdk()
    audio_clips = sorted(spec.timeline.audio_clips, key=lambda a: (a.target_start_us, a.audio_id))
    # 落轨前预检:同轨重叠给出可定位报错(而非 SDK 裸 SegmentOverlap)
    _check_audio_overlaps(audio_clips)
    for audio in audio_clips:
        if audio_material_factory is not None:
            material = audio_material_factory(audio.source_path)
        else:
            material = jy.AudioMaterial(audio.source_path)
        src_start = int(audio.source_start_us)
        src_dur = int(audio.source_duration_us)
        if src_dur > 0:
            src_start, src_dur, clamped = _clamp_source_timerange(
                src_start, src_dur, int(getattr(material, "duration", 0) or 0)
            )
            if clamped and degradations is not None:
                degradations.append({
                    "kind": "audio_source_range_clamped",
                    "audio_id": audio.audio_id,
                    "requested_source_start_us": int(audio.source_start_us),
                    "requested_source_duration_us": int(audio.source_duration_us),
                    "clamped_source_start_us": src_start,
                    "clamped_source_duration_us": src_dur,
                    "material_duration_us": int(getattr(material, "duration", 0) or 0),
                })
        segment = jy.AudioSegment(
            material,
            jy.Timerange(int(audio.target_start_us), int(audio.target_duration_us)),
            source_timerange=(
                jy.Timerange(src_start, src_dur)
                if src_dur > 0
                else None
            ),
            volume=float(audio.volume),
        )
        if audio.fade_in_us > 0 or audio.fade_out_us > 0:
            segment.add_fade(int(audio.fade_in_us), int(audio.fade_out_us))
        script.add_segment(segment, refs["audio_tracks"][audio_track_name(audio.role)])
    return audio_clips


def _build_subtitles(script, spec: DraftBuildSpec, refs: dict[str, Any]) -> list[tuple]:
    """字幕计划 → SDK TextSegment(样式经 style_mapper,折行文本为渲染口径)。

    返回 ``(SubtitleSpec, segment)`` 对;**暂不 add_segment** —— SDK 在
    ``add_segment`` 时才把 animations/bubble/effect 注册进素材桶,装饰必须先挂
    后注册(阶段4 顺序约束)。调用方在装饰后统一 add_segment。
    """
    jy = sdk()
    from jianying_sdk.style_mapper import subtitle_text_segment_kwargs

    built: list[tuple] = []
    for sub in sorted(spec.subtitles, key=lambda s: (s.start_us, s.subtitle_id)):
        duration_us = int(sub.end_us - sub.start_us)
        if duration_us <= 0:
            continue
        kwargs = subtitle_text_segment_kwargs(sub)
        clip_kwargs = kwargs.pop("clip_settings")
        style_kwargs = kwargs.pop("style")
        border_kwargs = kwargs.pop("border", None)
        text = sub.wrap_content or sub.text
        segment = jy.TextSegment(
            text,
            jy.Timerange(int(sub.start_us), duration_us),
            style=jy.TextStyle(**style_kwargs),
            border=jy.TextBorder(**border_kwargs) if border_kwargs else None,
            clip_settings=jy.ClipSettings(**clip_kwargs),
        )
        # 2026-12-21 节点⑥修复 + 第17期阶段 3:字体受控渲染路径。
        # style.font_member 由 node_08/_overlay_storyline_style 在开关开启、
        # 白名单与实机缓存证据都通过时写入;此处作为**编译期二次 fail-closed**,
        # 防止 spec 残留/注入任意 SDK 属性。SDK enum 存在不等于客户端资源可用:
        # 只有 font_cache 的实机证据核验通过(status=verified)才挂字体。
        if config.TEXT_STYLE_FONT_ENABLED:
            font_member = (sub.style or {}).get("font_member")
            if font_member:
                status, reason = font_resource_status(str(font_member))
                font_meta = getattr(jy.FontType, str(font_member), None)
                if status == STATUS_VERIFIED and font_meta is not None:
                    segment.font = font_meta.value
                else:
                    logger.warning(
                        "compiler_font_mount_rejected: subtitle=%s status=%s reason=%s",
                        sub.subtitle_id, status, reason,
                    )
        built.append((sub, segment))
    return built


def _apply_text_decorations(
    script,
    spec: DraftBuildSpec,
    refs: dict[str, Any],
    built_subs: list[tuple],
    degradations: list[dict[str, Any]],
) -> dict[str, int]:
    """文本装饰(动画/花字/气泡)→ 续加到已建 TextSegment(阶段4,§6.2)。

    第17期治理:
    - 编译前校验同一 subtitle_id 不重复(重复计划降级跳过,避免整稿失败);
    - 动画顺序遵守 SDK 约束:先入场/出场,后循环;同字幕重复动画类型记录
      ``text_animation_duplicate_type`` 降级;SDK ``ValueError`` 捕获为降级;
    - 花字经 ``text_effect_adapter.resolve_flower_metadata`` 生成 GUI 样本同款
      原生字段,再调 ``TextSegment.add_effect(effect_id, resource_id, metadata)``;
      仅当 ``effect_id == resource_id``、cache_verified、交叉表 supported,且
      **剪映客户端缓存真实存在并通过 manifest 校验**(仅项目归档副本不算);
      客户端缓存缺失时 ``ValueError`` 被捕获为降级,不输出指向缺失路径的 path;
    - 不支持的装饰资源 **降级不阻断**(记录 degradations;§6.2 非破坏性降级),
      每条降级含 subtitle_id / effect_id(或动画类型)/ kind / reason。

    Returns:
        分类计数 ``{"total", "animations", "flowers", "bubbles"}``(total 与旧
        ``text_decorations_applied`` 口径一致)。
    """
    from jianying_sdk import resource_registry
    from jianying_sdk.text_effect_adapter import resolve_flower_metadata
    from jianying_sdk.text_animation_adapter import resolve_text_animation_metadata

    seg_by_id = {sub.subtitle_id: seg for sub, seg in built_subs}
    counts = {"total": 0, "animations": 0, "flowers": 0, "bubbles": 0}
    seen_deco_subtitles: set[str] = set()
    for deco in spec.text_decorations:
        if deco.subtitle_id in seen_deco_subtitles:
            degradations.append({
                "kind": "text_decoration",
                "subtitle_id": deco.subtitle_id,
                "reason": "duplicate_subtitle_decoration",
            })
            continue
        seen_deco_subtitles.add(deco.subtitle_id)
        segment = seg_by_id.get(deco.subtitle_id)
        if segment is None:
            degradations.append({
                "kind": "text_decoration",
                "subtitle_id": deco.subtitle_id,
                "reason": "subtitle_not_built(零时长或未规划)",
            })
            continue
        # 动画:in/out 先于 loop(SDK SegmentAnimations 约束)
        applied_kinds: set[str] = set()
        for anim in sorted(deco.animations, key=lambda a: (0 if a.kind in ("in", "out") else 1, a.effect_id)):
            if anim.kind in applied_kinds:
                degradations.append({
                    "kind": "text_animation",
                    "subtitle_id": deco.subtitle_id,
                    "effect_id": anim.effect_id,
                    "animation_kind": anim.kind,
                    "reason": "text_animation_duplicate_type",
                })
                continue
            resolved = resource_registry.resolve_text_animation(anim.effect_id, require_supported=True)
            if resolved is None:
                degradations.append({
                    "kind": "text_animation",
                    "subtitle_id": deco.subtitle_id,
                    "effect_id": anim.effect_id,
                    "animation_kind": anim.kind,
                    "reason": "unsupported_or_unverified",
                })
                continue
            try:
                segment.add_animation(
                    resolved.member,
                    int(anim.duration_us) if anim.duration_us else None,
                    metadata=resolve_text_animation_metadata(anim),
                )
            except (ValueError, TypeError) as exc:
                degradations.append({
                    "kind": "text_animation",
                    "subtitle_id": deco.subtitle_id,
                    "effect_id": anim.effect_id,
                    "animation_kind": anim.kind,
                    "reason": f"sdk_rejected: {exc}",
                })
                continue
            applied_kinds.add(anim.kind)
            counts["animations"] += 1
        # 花字:SDK 双 ID 合一约束(§4.2)+ 验证门禁(§6.2)+ 原生字段适配
        flower = deco.text_effect
        if flower is not None:
            if (
                flower.effect_id == flower.resource_id
                and flower.verification in ("cache_verified", "client_preview_verified")
                and resource_registry.compat_status("flower", flower.effect_id) == "supported"
            ):
                try:
                    metadata = resolve_flower_metadata(flower)
                    segment.add_effect(
                        flower.effect_id,
                        resource_id=flower.resource_id,
                        metadata=metadata,
                    )
                except ValueError as exc:
                    degradations.append({
                        "kind": "text_flower",
                        "subtitle_id": deco.subtitle_id,
                        "effect_id": flower.effect_id,
                        "reason": f"sdk_rejected: {exc}",
                    })
                else:
                    counts["flowers"] += 1
            else:
                degradations.append({
                    "kind": "text_flower",
                    "subtitle_id": deco.subtitle_id,
                    "effect_id": flower.effect_id,
                    "reason": "needs_sdk_extension_or_unverified",
                })
        # 气泡:effect_id 与 resource_id 分开传(§4.3)
        bubble = deco.text_bubble
        if bubble is not None:
            if bubble.verification in ("cache_verified", "client_preview_verified"):
                try:
                    segment.add_bubble(bubble.effect_id, bubble.resource_id)
                except ValueError as exc:
                    degradations.append({
                        "kind": "text_bubble",
                        "subtitle_id": deco.subtitle_id,
                        "effect_id": bubble.effect_id,
                        "reason": f"sdk_rejected: {exc}",
                    })
                else:
                    counts["bubbles"] += 1
            else:
                degradations.append({
                    "kind": "text_bubble",
                    "subtitle_id": deco.subtitle_id,
                    "effect_id": bubble.effect_id,
                    "reason": "unverified",
                })
    counts["total"] = counts["animations"] + counts["flowers"] + counts["bubbles"]
    return counts


def _build_transitions(
    script,
    spec: DraftBuildSpec,
    built_clips: list[tuple],
    degradations: list[dict[str, Any]],
) -> int:
    """原生转场 → **前一片段** ``add_transition``(阶段5,§4.5/§6.3 边界映射)。

    旧实现把转场 material ref 绑定 ``segments[i+1]`` 是行为差异;SDK 语义是
    转场属于边界**左侧**片段,编译器禁止沿用旧挂法。时长沿用 node_09 的
    "不超过相邻两段较短者" 钳制(spec 值已钳制,此处再钳一次防越界)。
    """
    jy = sdk()
    from jianying_sdk import resource_registry

    clips_sorted = [clip for clip, _seg in built_clips]
    applied = 0
    for trans in sorted(spec.transitions, key=lambda t: t.boundary_index):
        i = int(trans.boundary_index)
        if i < 0 or i + 1 >= len(clips_sorted):
            degradations.append({
                "kind": "transition", "boundary_index": i,
                "reason": "boundary_out_of_range",
            })
            continue
        resolved = resource_registry.resolve_transition(trans.effect_id, require_supported=True)
        if resolved is None:
            degradations.append({
                "kind": "transition", "boundary_index": i,
                "effect_id": trans.effect_id,
                "reason": "unsupported_missing_in_sdk_or_unverified",
            })
            continue
        left_seg = built_clips[i][1]
        right = clips_sorted[i + 1]
        neighbor_min = min(
            int(clips_sorted[i].target_duration_us), int(right.target_duration_us)
        )
        duration_us = int(trans.duration_us)
        if neighbor_min > 0:
            duration_us = min(duration_us, neighbor_min)
        if duration_us <= 0:
            degradations.append({
                "kind": "transition", "boundary_index": i,
                "reason": "non_positive_duration",
            })
            continue
        # 同一片段已有转场时 SDK 抛 ValueError → 视为降级(spec 重放/重复边界防呆)
        try:
            left_seg.add_transition(resolved.member, duration=duration_us)
        except ValueError as exc:
            degradations.append({
                "kind": "transition", "boundary_index": i,
                "reason": f"sdk_rejected: {exc}",
            })
            continue
        applied += 1
    return applied


def _build_video_effects(
    spec: DraftBuildSpec,
    seg_by_clip_id: dict[str, Any],
    degradations: list[dict[str, Any]],
) -> int:
    """视频特效 → ``VideoSegment.add_effect``(阶段5,§6.4;强度 0-100)。"""
    from jianying_sdk import resource_registry

    applied = 0
    for vfx in spec.video_effects:
        segment = seg_by_clip_id.get(vfx.clip_id)
        if segment is None:
            degradations.append({
                "kind": "video_effect", "clip_id": vfx.clip_id,
                "reason": "clip_not_found",
            })
            continue
        resolved = resource_registry.resolve_video_effect(vfx.effect_id, require_supported=True)
        if resolved is None:
            degradations.append({
                "kind": "video_effect", "clip_id": vfx.clip_id,
                "effect_id": vfx.effect_id,
                "reason": "unsupported_or_unverified",
            })
            continue
        meta = resolved.member.value
        params = [float(min(max(vfx.intensity, 0.0), 100.0))] if getattr(meta, "params", None) else None
        segment.add_effect(resolved.member, params)
        applied += 1
    return applied


def _build_video_animations(
    spec: DraftBuildSpec,
    seg_by_clip_id: dict[str, Any],
    degradations: list[dict[str, Any]],
    clip_by_id: dict[str, Any] | None = None,
) -> int:
    """视频动画(in/out/group)→ ``VideoSegment.add_animation``(阶段5,§6.4)。

    G3a(2026-12):SDK 不钳制时长 —— 出场 10s 挂 3s 片段会得到负 start。
    此处按片段实际时长做三条钳制(设计 §6 G3a):
      1. duration = min(请求时长 或 SDK 默认时长, 片段时长);
      2. 同片段已挂入场(in)时,出场(out)时长 ≤ 片段时长 − 入场时长;
      3. 结果 ≤ 0 → 降级 ``exceeds_segment``,不调用 SDK。
    ``clip_by_id`` 缺省(旧调用)时退化为原行为,不钳制。
    """
    from jianying_sdk import resource_registry

    clip_by_id = clip_by_id or {}
    # 先解析资源 + 记录同片段入场时长(出场钳制要用),顺序无关
    prepared: list[tuple[Any, Any, Any, str, int, int]] = []  # (anim, segment, member, kind, seg_us, default_us)
    in_us_by_clip: dict[str, int] = {}
    for anim in spec.video_animations:
        segment = seg_by_clip_id.get(anim.clip_id)
        if segment is None:
            degradations.append({
                "kind": "video_animation", "clip_id": anim.clip_id,
                "reason": "clip_not_found",
            })
            continue
        resolved = resource_registry.resolve_video_animation(anim.effect_id, require_supported=False)
        if resolved is None or resolved.anim_kind != anim.kind:
            degradations.append({
                "kind": "video_animation", "clip_id": anim.clip_id,
                "effect_id": anim.effect_id,
                "reason": "unsupported_or_kind_mismatch",
            })
            continue
        clip = clip_by_id.get(anim.clip_id)
        seg_us = int(getattr(clip, "target_duration_us", 0) or 0) if clip is not None else 0
        default_us = int(getattr(getattr(resolved.member, "value", None), "duration", 0) or 0)
        prepared.append((anim, segment, resolved.member, anim.kind, seg_us, default_us))
        # 入场钳制后的时长(供同片段出场使用)
        if anim.kind == "in" and seg_us > 0:
            requested = int(anim.duration_us) if anim.duration_us else default_us
            in_us_by_clip[anim.clip_id] = min(requested, seg_us) if requested > 0 else seg_us

    applied = 0
    for anim, segment, member, kind, seg_us, default_us in prepared:
        requested = int(anim.duration_us) if anim.duration_us else default_us
        duration = requested
        if seg_us > 0 and duration > 0:
            duration = min(duration, seg_us)  # 钳制 1
        if kind == "out" and anim.clip_id in in_us_by_clip and seg_us > 0:
            duration = min(duration, seg_us - in_us_by_clip[anim.clip_id])  # 钳制 2
        if duration <= 0:
            degradations.append({
                "kind": "video_animation", "clip_id": anim.clip_id,
                "reason": "exceeds_segment",
            })
            continue
        try:
            segment.add_animation(member, duration)
        except ValueError as exc:
            degradations.append({
                "kind": "video_animation", "clip_id": anim.clip_id,
                "reason": f"sdk_rejected: {exc}",
            })
            continue
        applied += 1
    return applied


def _build_stickers(
    script,
    spec: DraftBuildSpec,
    refs: dict[str, Any],
    degradations: list[dict[str, Any]],
) -> int:
    """贴纸 → SDK StickerSegment + 独立 sticker 轨(阶段6,§6.6)。

    fail-closed:占位/非 19 位 resource_id 一律降级不落草稿(§4.7;
    ``PLACEHOLDER_*`` 会让剪映加载到无效素材)。与旧链路同一判据
    (``jy_common.native_fx.is_19_digit_resource_id``)。
    """
    jy = sdk()
    from jy_common.native_fx import is_19_digit_resource_id

    applied = 0
    for sticker in sorted(spec.stickers, key=lambda s: (s.start_us, s.sticker_id)):
        if not is_19_digit_resource_id(sticker.resource_id):
            degradations.append({
                "kind": "sticker", "sticker_id": sticker.sticker_id,
                "resource_id": sticker.resource_id,
                "reason": "placeholder_or_invalid_resource_id",
            })
            continue
        duration_us = int(sticker.duration_us)
        if duration_us <= 0:
            degradations.append({
                "kind": "sticker", "sticker_id": sticker.sticker_id,
                "reason": "non_positive_duration",
            })
            continue
        segment = jy.StickerSegment(
            str(sticker.resource_id),
            jy.Timerange(int(sticker.start_us), duration_us),
        )
        script.add_segment(segment, refs["sticker"])
        applied += 1
    return applied


def compile_spec(
    spec: DraftBuildSpec,
    *,
    force: bool = False,
    video_material_factory: VideoMaterialFactory | None = None,
    audio_material_factory: AudioMaterialFactory | None = None,
) -> CompileResult:
    """把一份 DraftBuildSpec 编译为 SDK 草稿载荷(内存,不触盘)。

    Raises:
        FingerprintUnchangedError: 指纹与 last_compiled_fingerprint 一致。
        UnsupportedManualFeatureError: timeline.blocked_features 非空(§7.2)。
        ValueError/NameError: SDK 构建失败(素材越界/轨道缺失等)。
        (2026-12 说明修正:旧注释列 NotImplementedError"尚未交付编译段",
        但全 jianying_sdk 无任何抛出点,已删以免误导)。
    """
    fingerprint = compute_build_fingerprint(spec)
    if not force and spec.compile.last_compiled_fingerprint == fingerprint:
        raise FingerprintUnchangedError(fingerprint)

    if spec.timeline.blocked_features:
        raise UnsupportedManualFeatureError(
            "spec 携带 SDK 无法忠实重建的人工高级特征,已暂停编译并保留原草稿:"
            + json.dumps(spec.timeline.blocked_features, ensure_ascii=False)
        )

    script = new_script(spec)
    refs = append_base_tracks(script, spec)
    degradations: list[dict[str, Any]] = []
    built_clips = _build_clips(
        script, spec, refs, video_material_factory=video_material_factory,
        degradations=degradations,
    )
    # 阶段5:转场(前段挂载)/视频特效/视频动画 —— 先挂效果,再统一落轨
    # (SDK 在 add_segment 时注册 transition/effects/动画素材)
    transitions_applied = _build_transitions(script, spec, built_clips, degradations)
    seg_by_clip_id = {clip.clip_id: seg for clip, seg in built_clips}
    video_effects_applied = _build_video_effects(spec, seg_by_clip_id, degradations)
    clip_by_id = {clip.clip_id: clip for clip, _seg in built_clips}
    video_animations_applied = _build_video_animations(
        spec, seg_by_clip_id, degradations, clip_by_id=clip_by_id
    )
    for _clip, _seg in built_clips:
        script.add_segment(_seg, refs["video"])
    audio_clips = _build_audio_clips(
        script, spec, refs, audio_material_factory=audio_material_factory,
        degradations=degradations,
    )
    built_subs = _build_subtitles(script, spec, refs)
    decoration_counts = _apply_text_decorations(
        script, spec, refs, built_subs, degradations
    )
    decorations_applied = decoration_counts["total"]
    # 装饰挂完再统一落轨(SDK 在 add_segment 时注册动画/花字/气泡素材)
    for _sub, _seg in built_subs:
        script.add_segment(_seg, refs["text"])
    # 阶段6:贴纸(独立 sticker 轨;refs["sticker"] 需 spec.stickers 非空才建轨)
    stickers_applied = _build_stickers(script, spec, refs, degradations)

    payload = json.loads(script.dumps())
    validate_sdk_payload(payload)

    duration_us = int(script.duration or 0)
    # 音频按 role 分轨,counts.tracks 逐轨名计数(audio_main 只含 bgm/manual)
    audio_track_counts: dict[str, int] = {}
    for clip in audio_clips:
        name = audio_track_name(clip.role)
        audio_track_counts[name] = audio_track_counts.get(name, 0) + 1
    counts = {
        "video_clips": len(built_clips),
        "audio_clips": len(audio_clips),
        "subtitles": len(built_subs),
        "text_decorations_applied": decorations_applied,
        # 第17期:分类计数(计划数/应用数/降级数由 QA 对账)
        "animations_applied": decoration_counts["animations"],
        "flowers_applied": decoration_counts["flowers"],
        "bubbles_applied": decoration_counts["bubbles"],
        "transitions_applied": transitions_applied,
        "video_effects_applied": video_effects_applied,
        "video_animations_applied": video_animations_applied,
        "stickers_applied": stickers_applied,
        "tracks": {
            TRACK_VIDEO_MAIN: len(built_clips),
            **audio_track_counts,
            TRACK_SUBTITLES: len(built_subs),
        },
        "materials_total": sum(
            len(v) for v in payload.get("materials", {}).values() if isinstance(v, list)
        ),
    }
    summary = {
        "compiler_version": COMPILER_VERSION,
        "fingerprint": fingerprint,
        "compiled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": counts,
        "degradations": degradations,
    }
    return CompileResult(
        payload=payload,
        fingerprint=fingerprint,
        duration_us=duration_us,
        summary=summary,
    )


__all__ = [
    "COMPILER_VERSION",
    "CompileResult",
    "FingerprintUnchangedError",
    "TRACK_AUDIO",
    "TRACK_STICKERS",
    "TRACK_SUBTITLES",
    "TRACK_VIDEO_MAIN",
    "UnsupportedManualFeatureError",
    "_build_clip_settings",
    "append_base_tracks",
    "compile_spec",
    "new_script",
]
