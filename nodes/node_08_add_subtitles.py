"""节点 8:add_subtitles — 中文字幕原生落草稿的唯一写入口(2026-11-09 效果缺失修复)。

历史上本节点调用 ASR 客户端把语音转成逐句字幕写进草稿;B1 ASR 移除
(``docs/第三期开发/B1_ASR_移除设计与分阶段执行计划.md`` 阶段 3)后不再
识别语音。2026-11-09《剪映草稿效果缺失根因分析与修复设计执行计划》阶段 1
起,本节点承担**中文字幕原生落草稿**(此前的断点:mapper 私有形状 text 轨被
``storyline_to_native`` 整轨丢弃、node_08 只算样式不落草稿):

- 字幕文本 = ``storyline_script_artifact`` 的逐组旁白(``group_scripts[].narration``);
- 组 → 时间区间 = 当前草稿视频段反推(**源范围匹配**,抗关卡①人工调序;
  ``node_07`` 压缩后的时间变化天然被吸收 —— 这是写在 node_05 的初始草稿做不到的);
- 组内逐句:旁白按标点切句,按字符比例分摊组区间;
- 原生形状(materials.texts 条目 + text 轨道段)复用 ``nodes/_subtitle_texts.py``
  (与 node_08b 英文侧同一套已验证构造器);样式 = scout 换算 + storyline 推荐
  叠加(P4 代码自此真正上岗);
- 同步语义是**定向替换**:只替换/清理本节点自己的 id 前缀(``text-zh-``)与轨
  (``track-text-1``),人工在剪映加的其他文本素材/轨道原样保留(原则:自动节点
  不覆盖人工编辑);
- 无旁白 / 无 storyline_plan / 组映射失败 → 不写草稿,仅记 status_log(空输入
  跳过是常态路径,不是错误)。

保留的职责:
- 保持原图节点位置与中英两条分支的共同入口(拓扑不变);
- ``subtitle_scout`` 样式侦察与 ``_style_from_scout`` 换算(非 ASR 样式能力,
  ``_style_from_scout`` 仍被 ``node_08b_add_subtitles_en`` 复用);
- **不写** ``asr_segments_zh`` / ``asr_segments_zh_written``(计划 §3.3"置空或缺省"
  取缺省):新任务 state 天然无此键,节点 16a 走"无源字幕"正常跳过;旧线程
  checkpoint 里已有的段落经 ``{**state}`` 原样透传,按兼容语义继续可被 16a 消费。

字幕样式字段借鉴 ``E:\\Documents\\kuaishou\\.claude\\skills\\jianying-add-subtitles``
已实测惯例(字号 5.0 / 白色加粗 / 黑色描边 width 40 / transform_y=-0.8)。

9 工具迁移 §6.4 step 1 / §7.1:``subtitle_scout`` 的结论**真的落到草稿**。
scout 报告没有顶层 ``style`` 键(§7.1 片段里的 ``result.data["style"]`` 写错了),
两条建议分别挂在 ``contrast_recommendation.style`` 与
``font_recommendation.style``,且用的是 libass 世界(绝对像素 + ASS 颜色 +
``readability`` 宏),剪映 ``style`` 是另一套键名和单位——两边不能直接 merge。
对照表见 ``STYLE_KEY_MAP``,换算逻辑见 ``_style_from_scout``。
scout 失败 / 异常 / 判定"当前设置已合适" → 一律回落到 ``_JIANYING_DEFAULT_STYLE``,
不拖垮主链(§6.4 step 1 的降级原则)。
"""

from __future__ import annotations

import copy
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

import config
from assembly_capabilities.run_context import RunContext
from nodes._draft_io import apply_and_write, load_draft
from nodes._dual_draft import ZH_VOICEOVER_TRACK_NAME as _ZH_VOICEOVER_TRACK_NAME
from nodes._subtitle_texts import (
    canvas_width_from_draft,
    make_text_material,
)
from nodes.storyline._common import (
    PLAN_SOURCE_FINAL_INVALID,
    effective_canonical_plan,
)
from state import WorkflowState
from storyline_capabilities.text_style_contract import (
    BODY_DEFAULT_STYLE,
    normalize_body_recommendation,
    role_of,
    role_rejection,
)
from video_edit_capabilities import subtitle_style as sty
from video_edit_capabilities.subtitle_scout import subtitle_scout

logger = logging.getLogger(__name__)


# Week 4 硬编码的 JianYing 字幕样式,借鉴 jianying-add-subtitles 已实测惯例。
# 该样式是 9 工具迁移 §6.4 step 1 的"降级兜底默认",scout 调用失败时原样保留。
_JIANYING_DEFAULT_STYLE: dict = {
    "size": 5.0,
    "bold": True,
    "color": [1.0, 1.0, 1.0],
    "align": 1,
    "border": {"color": [0, 0, 0], "width": 40.0},
    "transform_y": -0.8,
}

# ---------------------------------------------------------------------------
# scout(libass 世界) → 剪映草稿 style(剪映世界)的字段对照表
# ---------------------------------------------------------------------------
# 只列**确实有对应关系、且有实测基准**的两个键。其余 scout 字段一律不落到草稿,
# 理由写在这里而不是留给下一个人猜:
#   color       : scout 从不改 primary_colour(三个 preset 都是纯白 &H00FFFFFF),
#                 映射过来是恒等空操作,写了反而多一条假路径。
#   align       : ASS ``alignment=2`` 是"底部居中",剪映 ``align=1`` 是"居中",
#                 语义不同,照搬会让字幕整体上移一行。
#   transform_y : scout 把 ``caption_band`` 当**诊断信息**报出(告诉人字幕带在哪),
#                 不给推荐值;动它等于替人做一次排版决定,不该由这一步默认承担。
#   shadow      : node_08 调好的默认样式里没有这个键(= 不描阴影,这是
#                 jianying-add-subtitles 实测出来的约定),本链路从没校准过它,
#                 往里写 ``shadow: false`` 只会给一个没基准的旋钮凭空赋值。
STYLE_KEY_MAP: dict[str, str] = {
    "size": "font_size",         # 字号:scout 判 too_small / too_large 时给绝对像素
    "border.width": "outline",   # 描边粗细:对比度建议最终落在这里
}

# 剪映 ``size`` / ``border.width`` 的单位与 ASS 像素之间没有公开换算公式,编一个
# 系数就是拿真实字幕的观感赌一个猜出来的数。改用比值锚定:默认值 5.0 / 40.0 是
# jianying-add-subtitles 在**真实剪映**上调出来的,对应的就是 scout 当前 preset 在
# 本片分辨率下的 baseline(``sty.resolve_style(preset)``)。拿"建议值 / baseline 值"
# 这个无量纲比值去缩放默认值,不需要知道剪映的内部单位——scout 判的是"大了还是
# 小了",比值刚好就是差多少倍。顺带保证 baseline 无变化时草稿一个像素都不动。
# 上下限防止 scout 一句建议把字幕推到不可用的极端。
_STYLE_SCALE_LIMITS: dict[str, tuple[float, float]] = {
    "size": (0.6, 2.0),
    "border.width": (0.5, 3.0),
}

# ``readability`` 是 ASS 的四字段宏(border_style / outline / shadow / 底色带),
# 剪映这边本链路只校准过"描边粗细"这一个对比度旋钮(见 STYLE_KEY_MAP):
#   heavy_outline → 直接按 resolve_style 算出的描边比例缩放
#   box           → ASS 那边是**一整条半透明底色带**;本仓库已实测的剪映 style
#                   字段里没有背景字段,只能降级成"描边加到最厚"。描边 ≠ 底色带,
#                   这是**不等价的降级**,所以 status_log 会明说,不装作两者一回事。
_BOX_BORDER_RATIO = 2.5

# ---------------------------------------------------------------------------
# P4(2026-11-08,相似功能节点计划 决定 2 选 A):storyline 推荐 → 剪映样式的换算
# ---------------------------------------------------------------------------
# storyline_recommend_text 的 size 是**设计基准像素**(缺省 24),与剪映 size 无
# 公开换算公式 —— 与 scout 同用"比值锚定法":建议值 / 基准 24 的无量纲比值缩放
# 剪映默认 5.0(复用 _scaled 夹取),基准不变时草稿一个数都不动。
_STORYLINE_SIZE_BASELINE_PX = 24.0

# storyline 的 position 是枚举字符串;剪映侧是 transform_y(当前默认 bottom=-0.8)。
# center/middle 归并为 0.0,top 取对称 +0.8。未知值一律保留原值。
_STORYLINE_POSITION_TO_Y: dict[str, float] = {
    "bottom": -0.8,
    "center": 0.0,
    "middle": 0.0,
    "top": 0.8,
}


# ---------------------------------------------------------------------------
# 阶段 1(2026-11-09,效果缺失修复计划):中文旁白字幕
# 2026-11-22 SDK 链转正:字幕不再原生落草稿,本节点产出 material 形态后经
# subtitle_specs_from_materials 转为 DraftBuildSpec.subtitles(SDK 编译数据源)
# ---------------------------------------------------------------------------
#: 本节点拥有的字幕 material id 前缀(spec subtitle_id 口径)
_ZH_ID_PREFIX = "text-zh"
#: 私有轨名(仅进 material 私有键/日志;剪映原生轨 name 恒为 "")
_ZH_TRACK_NAME = "Subtitles_zh"

#: 句子边界:在 。!?;!?;\n 之后切(lookbehind,标点留在前句)
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[。！？；!?;\n])")


def _split_sentences(narration: str) -> list[str]:
    """组旁白 → 逐句(标点切分;切不出任何边界时整段一条)。"""
    text = str(narration or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in _SENTENCE_BOUNDARY_RE.split(text) if p and p.strip()]
    return parts or [text]


def _proportional_ranges(
    start_us: int, end_us: int, sentences: list[str]
) -> list[tuple[int, int]]:
    """把 [start_us, end_us] 按句子字符数比例切分;末句吃整数余量避免累计漂移。"""
    span = max(0, int(end_us) - int(start_us))
    weights = [max(1, len(s)) for s in sentences]
    total = sum(weights)
    out: list[tuple[int, int]] = []
    acc = int(start_us)
    for i, w in enumerate(weights):
        if i == len(weights) - 1:
            dur = int(end_us) - acc
        else:
            dur = int(span * w / total)
        out.append((acc, max(0, dur)))
        acc += dur
    return out


def _narration_by_group(state: WorkflowState) -> dict[str, str]:
    """``storyline_script_artifact``(script.json) → {group_id: narration}。"""
    raw_path = state.get("storyline_script_artifact")
    if not raw_path:
        return {}
    try:
        doc = json.loads(Path(str(raw_path)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    for g in (doc or {}).get("group_scripts") or []:
        if isinstance(g, dict) and g.get("group_id"):
            out[str(g["group_id"])] = str(g.get("narration") or "")
    return out


def _voiceover_to_group(state: WorkflowState, plan: dict) -> dict[str, str]:
    """voiceover_id → group_id 桥。

    优先解析 plan ``audio.voiceover`` 的 JSON 映射串({group_id: voiceover_id},
    plan_timeline_pro 写入的联调字段);缺失时回落 voiceover.json 产物的逐段
    ``voiceover_id``/``group_id``。
    """
    bridge: dict[str, str] = {}
    audio = plan.get("audio") if isinstance(plan.get("audio"), dict) else {}
    raw = (audio or {}).get("voiceover")
    if isinstance(raw, str) and raw.strip():
        try:
            for gid, vid in json.loads(raw).items():
                bridge[str(vid)] = str(gid)
        except (ValueError, AttributeError):
            pass
    if bridge:
        return bridge
    raw_artifact = state.get("storyline_voiceover_artifact")
    if not raw_artifact:
        return {}
    try:
        doc = json.loads(Path(str(raw_artifact)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for entry in (doc or {}).get("voiceover") or []:
        if isinstance(entry, dict) and entry.get("voiceover_id") and entry.get("group_id"):
            bridge[str(entry["voiceover_id"])] = str(entry["group_id"])
    return bridge


def _norm_path_key(path: str) -> str:
    """路径归一化键:统一分隔符 + 小写(剪映保存可能改写 \\ 为 /)。"""
    return str(path or "").replace("\\", "/").strip().lower()


def _group_spans_from_draft(
    draft: dict, state: WorkflowState
) -> dict[str, tuple[int, int]] | None:
    """当前草稿视频段 → {voiceover_id: (start_us, end_us)} 组时间区间。

    匹配键 = (素材路径归一化, source 起点 µs, source 跨度 µs):关卡① 人工调序
    只改 target 位置不改源范围,所以按源范围匹配是抗调序的;plan 缺失/键对不上
    时退化为**顺序配对**(mapper 保序产出,段数一致即可靠);再失败返回 None
    (调用方跳过写字幕,不猜)。
    """
    from storyline.mapper import file_uri_to_path

    # P1-7:优先消费 assembly 最终批准计划(assembly 改过 clips 后按旧计划
    # 匹配会静默失配);最终计划不可用时回落原始 storyline_plan(辅助消费方
    # 不 fail-closed,匹配失败走既有的顺序配对/跳过降级)。
    plan, plan_source, _plan_notes = effective_canonical_plan(state)
    if plan_source == PLAN_SOURCE_FINAL_INVALID:
        plan = state.get("storyline_plan")
    if not isinstance(plan, dict):
        return None
    clips = [c for c in (plan.get("clips") or []) if isinstance(c, dict)]
    if not clips:
        return None

    media = {
        str(m.get("media_id")): m
        for m in (plan.get("source_media") or [])
        if isinstance(m, dict) and m.get("media_id")
    }
    key_to_clip: dict[tuple[str, int, int], dict] = {}
    clip_path_key: dict[int, str] = {}
    for c in clips:
        m = media.get(str(c.get("source_media_id") or ""))
        if not m:
            continue
        try:
            path = file_uri_to_path(str(m.get("file_uri") or ""))
        except ValueError:
            continue
        pk = _norm_path_key(path)
        clip_path_key[id(c)] = pk
        in_us = int(c.get("source_in_ms", 0) or 0) * 1000
        dur_us = (int(c.get("source_out_ms", 0) or 0) - int(c.get("source_in_ms", 0) or 0)) * 1000
        key_to_clip.setdefault((pk, in_us, dur_us), c)

    mat_path_by_id: dict[str, str] = {}
    for v in (draft.get("materials") or {}).get("videos") or []:
        if isinstance(v, dict) and v.get("id") and isinstance(v.get("path"), str):
            mat_path_by_id[str(v["id"])] = v["path"]

    draft_segs: list[dict] = []
    for t in draft.get("tracks") or []:
        if not isinstance(t, dict) or t.get("type") != "video":
            continue
        for s in t.get("segments") or []:
            if not isinstance(s, dict):
                continue
            src = s.get("source_timerange") or {}
            tgt = s.get("target_timerange") or {}
            if not src or not tgt:
                continue
            draft_segs.append(
                {
                    "path": mat_path_by_id.get(str(s.get("material_id") or ""), ""),
                    "src_start": int(src.get("start") or 0),
                    "src_dur": int(src.get("duration") or 0),
                    "tgt_start": int(tgt.get("start") or 0),
                    "tgt_dur": int(tgt.get("duration") or 0),
                }
            )
    if not draft_segs:
        return None

    # 段 → clip:先源范围精确匹配;miss 的段优先顺序配对(段数与 clips 一致时),
    # 段数不一致时按"同素材路径 + 未占用 + 源起点最近"兜底(2026-12-22:
    # 编译器钳制源范围/上游段数变化时不再整组丢字幕)。
    matched: list[dict | None] = []
    misses: list[int] = []
    for i, seg in enumerate(draft_segs):
        clip = key_to_clip.get(
            (_norm_path_key(seg["path"]), seg["src_start"], seg["src_dur"])
        )
        matched.append(clip)
        if clip is None:
            misses.append(i)
    if misses:
        ordered = sorted(
            clips,
            key=lambda c: (int(c.get("timeline_in_ms", 0) or 0), str(c.get("clip_id") or "")),
        )
        if len(draft_segs) == len(clips):
            for i in misses:
                matched[i] = ordered[i]
        else:
            used = {id(c) for c in matched if c is not None}
            for i in misses:
                seg = draft_segs[i]
                pk = _norm_path_key(seg["path"])
                cands = [
                    c for c in ordered
                    if id(c) not in used and clip_path_key.get(id(c)) == pk
                ]
                if not cands:
                    continue
                best = min(
                    cands,
                    key=lambda c: (
                        abs(int(c.get("source_in_ms", 0) or 0) * 1000 - seg["src_start"]),
                        abs(int(c.get("timeline_in_ms", 0) or 0) * 1000 - seg["tgt_start"]),
                    ),
                )
                matched[i] = best
                used.add(id(best))

    vo_group = _voiceover_to_group(state, plan)
    spans: dict[str, tuple[int, int]] = {}
    for seg, clip in zip(draft_segs, matched):
        if not clip:
            continue
        # 组定位双通道:配音驱动路径用 clip.voiceover_id 经 vo_group 桥;
        # TTS 失败(has_tts=False)时 voiceover_id_map 为空、clips 无
        # voiceover_id —— 2026-11-10 console-4bf596407c19 复盘:此时字幕
        # 不应连带消失,fallback 读 plan clips 恒带的
        # subtitle_style.group_id(与 narration 分组键同源)。
        vid = str(clip.get("voiceover_id") or "")
        if vid:
            gid = vo_group.get(vid, vid)
        else:
            gid = str(((clip.get("subtitle_style") or {}).get("group_id")) or "")
        if not gid:
            continue
        start = seg["tgt_start"]
        end = start + seg["tgt_dur"]
        lo, hi = spans.get(gid, (start, end))
        spans[gid] = (min(lo, start), max(hi, end))
    return spans or None


def _build_zh_subtitles(
    draft: dict, state: WorkflowState, style: dict, text_style_plan: Any = None
) -> tuple[list[dict], list[dict], list[str]]:
    """构造中文字幕 materials + state 段落元数据;返回 (materials, segments, notes)。

    ``style`` 是 scout 换算后的**基础样式**;``text_style_plan`` 是节点⑥
    ``storyline_text_style_plan``。2026-12-21 修复:按 ``spans`` 的 group_id
    逐组叠加 ``items`` 推荐(此前只读 ``default``,而 LLM 常不返回 default →
    恒等变换,推荐彻底失效)。每组样式独立进 material 私有键 ``style`` →
    ``SubtitleSpec.style`` → SDK 编译落草稿。
    """
    notes: list[str] = []
    spans = _group_spans_from_draft(draft, state)
    if spans is None:
        notes.append(
            "中文字幕跳过:无法把当前草稿视频段映射到分组(缺 storyline_plan 或段数不符)"
        )
        return [], [], notes
    narration = _narration_by_group(state)
    if not narration:
        notes.append("中文字幕跳过:script 无旁白(空 narration 是上游断裂的信号,见根因分析)")
        return [], [], notes

    materials: list[dict] = []
    segments: list[dict] = []
    index = 0
    # 2026-11-18 P2-03:折行宽度优先用目标草稿自身画布(config 只作兼容回落)
    canvas_width = canvas_width_from_draft(draft)
    for gid, (start_us, end_us) in sorted(spans.items(), key=lambda kv: kv[1][0]):
        text = (narration.get(gid) or "").strip()
        if not text:
            notes.append(f"组 {gid} 旁白为空,跳过该组字幕")
            continue
        sentences = _split_sentences(text)
        # 逐组样式:group_id 与 recommend_text.items[].group_id 同源(见
        # _group_spans_from_draft 的 subtitle_style.group_id 兜底注释)。
        group_style, group_notes = _overlay_storyline_style(
            copy.deepcopy(style), text_style_plan, lang="zh", group_id=gid
        )
        for note in group_notes:
            notes.append(f"组 {gid} storyline 推荐样式已生效:{note}")
        for (s_us, d_us), sentence in zip(_proportional_ranges(start_us, end_us, sentences), sentences):
            if d_us <= 0 or not sentence:
                continue
            materials.append(
                make_text_material(
                    index=index,
                    content=sentence,
                    start_us=s_us,
                    duration_us=d_us,
                    style=group_style,
                    track_name=_ZH_TRACK_NAME,
                    id_prefix=_ZH_ID_PREFIX,
                    extra={"text_zh": sentence},
                    canvas_width=canvas_width,
                )
            )
            segments.append(
                {
                    "index": index,
                    "start_ms": s_us // 1000,
                    "end_ms": (s_us + d_us) // 1000,
                    "text_zh": sentence,
                }
            )
            index += 1
    if not materials:
        notes.append("中文字幕跳过:全部分组旁白为空")
    return materials, segments, notes


# ---------------------------------------------------------------------------
# 阶段 2(2026-11-09 效果缺失修复):中文 TTS 落草稿(权威配音轨重写)
# 2026-11-22 SDK 链转正:legacy 字幕原生写入(_sync_zh_text_materials /
# _sync_zh_text_track)已删除 —— 字幕经 _emit_subtitle_spec 进 DraftBuildSpec,
# node_11 SDK 编译统一落轨;配音轨(音频)仍由本节点权威原生重写。
# ---------------------------------------------------------------------------
#: 本节点拥有的配音轨名 —— 2026-11-17 P0 起权威定义移至
#: ``nodes/_dual_draft.ZH_VOICEOVER_TRACK_NAME``(node_fork 清理/node_12 镜像
#: 过滤/QA 语言隔离检查三方共用),此处以别名引用,消除双处漂移。
#: 本节点拥有的配音轨 id(重建时的固定 id,重放幂等)
_ZH_VOICEOVER_TRACK_ID = "track-audio-zh-voiceover"
#: 配音"加速塞进时间槽"的速度上限(2026-11-23 SegmentOverlap 修复)。
#:
#: node_07 把视频时间轴压到目标时长(缺省 35s)时只改视频段,TTS 配音时长不变;
#: 本节点按组起点铺配音,配音长于压缩后的组区间就会越过下一段起点 → 同轨
#: 重叠 → SDK 编译抛 SegmentOverlap(console-3e866b87d5d6:35.628s→35.0s,
#: 每组超 314ms,且超出部分实测含人声,不能直接裁尾)。
#: 超出比例 ≤ 本上限 → 整段加速完整塞入(不丢语音、不变调);超过上限 → 退化
#: 为裁尾(保持旧行为,并显式记 note 提示语音被截)。
_ZH_VOICEOVER_MAX_FIT_SPEED = 1.15


def _fmt_ms(us: int) -> str:
    """微秒 → 毫秒整数字符串(note 用)。"""
    return str(int(us) // 1000)


#: WAV 头的保守大小(字节);文件不超过它视为空音频
_WAV_HEADER_MIN_BYTES = 44


def _wav_usable(path: str) -> bool:
    """WAV 文件存在且大于头部的保守校验(阶段 2 任务 4;时长口径信任
    voiceover.json 的 duration —— P3 适配器即按 WAV 头计算)。"""
    try:
        return Path(str(path)).is_file() and Path(str(path)).stat().st_size > _WAV_HEADER_MIN_BYTES
    except OSError:
        return False


def _voiceover_track_owned(track: dict, audio_path_by_id: dict[str, str], storyline_root: str) -> bool:
    """音频轨是否属本链产物(删除守卫):轨名为本节点轨名,或其全部段引用的
    素材路径都位于本次运行 storyline 输出目录内。官方草稿里人工在剪映添加的
    音乐(剪映 Cache/VIP 库/本地其他路径)一律不满足 → 不删(阶段 0 基线实证
    AutoVideo_console-d103e894da2b 人工音轨必须保留)。"""
    if str(track.get("name") or "") == _ZH_VOICEOVER_TRACK_NAME:
        return True
    seg_mats = [
        str(s.get("material_id") or "")
        for s in track.get("segments") or []
        if isinstance(s, dict) and s.get("material_id")
    ]
    if not seg_mats:
        return False
    paths = [audio_path_by_id.get(mid, "") for mid in seg_mats]
    return bool(paths) and all(
        p and _norm_path_key(p).startswith(storyline_root) for p in paths
    )


def _expected_voiceover_count(state: WorkflowState, entries: list[dict]) -> int:
    """预期配音段数:优先读中文脚本 ``group_scripts`` 段数;读不到回落条目数。

    2026-12-24(§8.4):期望段数不能只依赖已生成的 voiceover.json 条目数
    (节点提前失败/漏段时条目数会偏小,导致未落稿段被漏检)。
    """
    raw = state.get("storyline_script_artifact")
    if raw:
        try:
            doc = json.loads(Path(str(raw)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict):
            groups = doc.get("group_scripts")
            if isinstance(groups, list) and groups:
                return len(groups)
    return len(entries)


def _missing_script_groups(state: WorkflowState, entries: list[dict]) -> list[dict]:
    """脚本里有旁白段但 voiceover.json 完全缺失对应条目 → 失败段记录(§8.4)。"""
    raw = state.get("storyline_script_artifact")
    if not raw:
        return []
    try:
        doc = json.loads(Path(str(raw)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    groups = doc.get("group_scripts") if isinstance(doc, dict) else None
    if not isinstance(groups, list) or not groups:
        return []
    seen = {str(e.get("group_id") or "") for e in entries}
    missing: list[dict] = []
    for i, group in enumerate(groups, start=1):
        if not isinstance(group, dict):
            continue
        gid = str(group.get("group_id") or f"group_{i:04d}")
        if gid not in seen:
            missing.append(
                {
                    "voiceover_id": f"voiceover_{i:04d}",
                    "group_id": gid,
                    "stage": "artifact_missing",
                    "failure_type": "missing_segment",
                    "provider_code": None,
                }
            )
    return missing


def _write_zh_voiceover_track(draft: dict, state: WorkflowState) -> tuple[dict | None, list[str]]:
    """把 voiceover.json 的有效段按当前草稿组区间重写成权威配音轨(就地改 draft)。

    双落点的第二落:node_05 初稿的配音按计划时间铺(关卡①调序时可听),node_07
    压缩/人工调序后时间失效 —— 本函数在 snapshot2(适配后)上按当前草稿组区间
    重铺并删除我方旧轨,时间自愈。返回 ``(voiceover_summary, notes)``。

    2026-12-24(console-504dca0ee0f4,§8.4):summary 拆分
    ``synthesized`` / ``tts_failed`` / ``invalid_audio`` / ``placement_failed``
    / ``written`` / ``not_written``,不再把"未落草稿"一律叫"合成失败"。
    """
    from storyline.native_draft import (
        build_native_audio_material,
        build_native_audio_segment,
    )

    notes: list[str] = []
    raw = state.get("storyline_voiceover_artifact")
    if not raw:
        return None, ["中文配音跳过:无 voiceover.json 产物"]
    try:
        doc = json.loads(Path(str(raw)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ["中文配音跳过:voiceover.json 读取失败"]
    entries = [e for e in (doc or {}).get("voiceover") or [] if isinstance(e, dict)]
    if not entries:
        return None, ["中文配音跳过:voiceover.json 无段落(空旁白/上游断裂)"]

    provider = str(doc.get("provider") or "")
    stub_count = sum(1 for e in entries if str(e.get("provider") or "") == "stub")
    expected = _expected_voiceover_count(state, entries)

    synthesized = 0
    tts_failed = 0
    invalid_audio = 0
    placement_failed = 0
    failed_segments: list[dict] = _missing_script_groups(state, entries)

    valid: list[dict] = []
    for e in entries:
        vid = str(e.get("voiceover_id") or "")
        gid = str(e.get("group_id") or "")
        if e.get("error") or e.get("status") == "failed":
            tts_failed += 1
            failed_segments.append(
                {
                    "voiceover_id": vid,
                    "group_id": gid,
                    "stage": "tts_synthesis",
                    "failure_type": str(e.get("failure_type") or "unknown_error"),
                    "provider_code": e.get("provider_code"),
                }
            )
            continue
        path = str(e.get("path") or "")
        if not path or int(e.get("duration") or 0) <= 0 or not _wav_usable(path):
            invalid_audio += 1
            failed_segments.append(
                {
                    "voiceover_id": vid,
                    "group_id": gid,
                    "stage": "wav_validation",
                    "failure_type": "invalid_audio",
                    "provider_code": None,
                }
            )
            if path:
                notes.append(f"中文配音 {vid} 跳过:WAV 文件缺失或过小")
            continue
        synthesized += 1
        valid.append(e)

    total_us = int(draft.get("duration") or 0)
    storyline_root = _norm_path_key(str(Path(str(raw)).parent)) + "/"
    audio_path_by_id = {
        str(a.get("id") or ""): str(a.get("path") or a.get("ref") or "")
        for a in (draft.get("materials") or {}).get("audios") or []
        if isinstance(a, dict)
    }

    new_mats: list[dict] = []
    new_segs: list[dict] = []
    new_speeds: list[dict] = []
    # 2026-11-23 SegmentOverlap 修复:先收集全部落点,再按"下一段起点 / 草稿
    # 末尾"算每段可用时间槽,保证同轨不重叠(旧实现只钳草稿末尾,配音长于
    # 压缩后的组区间时会压到下一段上)。
    placements: list[tuple[int, str, dict]] = []
    if valid:
        spans = _group_spans_from_draft(draft, state)
        if spans is None:
            notes.append("中文配音跳过:无法把当前草稿视频段映射到分组(同字幕映射口径)")
            for e in valid:
                placement_failed += 1
                failed_segments.append(
                    {
                        "voiceover_id": str(e.get("voiceover_id") or ""),
                        "group_id": str(e.get("group_id") or ""),
                        "stage": "group_mapping",
                        "failure_type": "group_mapping_failed",
                        "provider_code": None,
                    }
                )
            valid = []
        else:
            for e in valid:
                vid = str(e.get("voiceover_id") or "")
                span = spans.get(str(e.get("group_id") or ""))
                if span is None:
                    placement_failed += 1
                    failed_segments.append(
                        {
                            "voiceover_id": vid,
                            "group_id": str(e.get("group_id") or ""),
                            "stage": "group_mapping",
                            "failure_type": "group_span_missing",
                            "provider_code": None,
                        }
                    )
                    notes.append(f"中文配音 {vid} 跳过:组 {e.get('group_id')} 在当前草稿无时间区间")
                    continue
                placements.append((int(span[0]), vid, e))
            placements.sort(key=lambda p: (p[0], p[1]))

    for idx, (start_us, vid, e) in enumerate(placements):
        natural_us = int(e["duration"]) * 1000
        slot_end_candidates: list[int] = []
        if total_us > 0:
            slot_end_candidates.append(total_us)
        if idx + 1 < len(placements):
            slot_end_candidates.append(int(placements[idx + 1][0]))
        slot_us = (
            min(slot_end_candidates) - start_us if slot_end_candidates else natural_us
        )
        if slot_us <= 0:
            placement_failed += 1
            failed_segments.append(
                {
                    "voiceover_id": vid,
                    "group_id": str(e.get("group_id") or ""),
                    "stage": "draft_write",
                    "failure_type": "no_time_slot",
                    "provider_code": None,
                }
            )
            notes.append(
                f"中文配音 {vid} 跳过:起点 {_fmt_ms(start_us)}ms 无可用时间槽"
                "(与下一段同起点或已在草稿末尾之后)"
            )
            continue

        speed = 1.0
        duration_us = natural_us
        source_us = natural_us
        if natural_us > slot_us:
            over_us = natural_us - slot_us
            ratio = natural_us / slot_us
            if ratio <= _ZH_VOICEOVER_MAX_FIT_SPEED:
                # 加速完整塞入:目标时长 = 时间槽,源跨度 = 整段配音
                speed = ratio
                duration_us = slot_us
                notes.append(
                    f"中文配音 {vid} 长 {_fmt_ms(natural_us)}ms 超出时间槽 "
                    f"{_fmt_ms(slot_us)}ms(超 {_fmt_ms(over_us)}ms),已加速 "
                    f"x{speed:.4f} 完整塞入(防同轨重叠 SegmentOverlap)"
                )
            else:
                # 超出过多:加速会明显失真 → 裁尾(旧行为),显式提示语音被截
                duration_us = slot_us
                source_us = slot_us
                notes.append(
                    f"中文配音 {vid} 长 {_fmt_ms(natural_us)}ms 超出时间槽 "
                    f"{_fmt_ms(slot_us)}ms(超 {_fmt_ms(over_us)}ms,需 x{ratio:.2f} "
                    f"> 上限 x{_ZH_VOICEOVER_MAX_FIT_SPEED}),已裁尾 —— 尾部语音会被截掉"
                )
        if duration_us <= 0:
            placement_failed += 1
            failed_segments.append(
                {
                    "voiceover_id": vid,
                    "group_id": str(e.get("group_id") or ""),
                    "stage": "draft_write",
                    "failure_type": "zero_duration_slot",
                    "provider_code": None,
                }
            )
            continue
        mat = build_native_audio_material(
            id_seed=f"zh-voiceover:{vid}", path=str(e["path"]), duration_us=source_us
        )
        seg, companions = build_native_audio_segment(
            id_seed=f"zh-voiceover-seg:{vid}",
            material_id=mat["id"],
            start_us=start_us,
            duration_us=duration_us,
            speed=speed,
        )
        new_mats.append(mat)
        new_segs.append(seg)
        new_speeds.extend(companions)

    # 删除守卫:只移除我方产物轨;人工音乐轨原样保留
    tracks = draft.setdefault("tracks", []) or []
    removed_owned: list[dict] = []
    kept_tracks: list[dict] = []
    for t in tracks:
        if (
            isinstance(t, dict)
            and t.get("type") == "audio"
            and _voiceover_track_owned(t, audio_path_by_id, storyline_root)
        ):
            removed_owned.append(t)
        else:
            kept_tracks.append(t)
    kept_tracks.append(
        {
            "type": "audio",
            "id": _ZH_VOICEOVER_TRACK_ID,
            "name": _ZH_VOICEOVER_TRACK_NAME,
            "segments": new_segs,
        }
    )
    draft["tracks"] = kept_tracks

    mats = draft.setdefault("materials", {})
    from nodes._draft_io import upsert_by_id

    for mat in new_mats:
        upsert_by_id(mats.setdefault("audios", []), mat)
    # speed 伴随素材按 id upsert(确定性 id,重放覆盖旧值而不是翻倍)
    speeds_bucket = mats.setdefault("speeds", [])
    for comp in new_speeds:
        upsert_by_id(speeds_bucket, comp)

    # 清理被我方旧轨独占、且新轨不再引用的废弃 audio 素材(否则孤儿素材残留)
    new_mat_ids = {m["id"] for m in new_mats}
    removed_mat_ids = {
        str(s.get("material_id") or "")
        for t in removed_owned
        for s in t.get("segments") or []
        if isinstance(s, dict) and s.get("material_id")
    }
    kept_mat_ids = {
        str(s.get("material_id") or "")
        for t in kept_tracks
        if isinstance(t, dict) and t.get("id") != _ZH_VOICEOVER_TRACK_ID
        for s in t.get("segments") or []
        if isinstance(s, dict) and s.get("material_id")
    }
    if removed_mat_ids:
        mats["audios"] = [
            a
            for a in mats.get("audios") or []
            if not (
                isinstance(a, dict)
                and str(a.get("id") or "") in removed_mat_ids
                and str(a.get("id") or "") not in new_mat_ids
                and str(a.get("id") or "") not in kept_mat_ids
            )
        ]

    written = len(new_segs)
    not_written = max(expected - written, 0)
    summary = {
        "provider": provider,
        "stub_count": stub_count,
        "total": expected,
        "expected": expected,
        "synthesized": synthesized,
        "tts_failed": tts_failed,
        "invalid_audio": invalid_audio,
        "placement_failed": placement_failed,
        "written": written,
        "not_written": not_written,
        # 兼容旧字段:failed 表示"最终未写入草稿的段数",不等于 TTS 合成失败
        "failed": not_written,
        "failed_segments": failed_segments[:50],
    }
    notes.append(
        f"中文配音已落草稿:{written} 段(provider={provider or '未知'},"
        f"stub={stub_count},未写入={not_written},tts_failed={tts_failed},"
        f"invalid_audio={invalid_audio},placement_failed={placement_failed};"
        f"轨 {_ZH_VOICEOVER_TRACK_NAME},时间取自当前草稿)"
    )
    return summary, notes


def _scout_style_overrides(scout_report: dict) -> dict:
    """从 scout 报告里抽出可直接喂给 ``sty.resolve_style`` 的 override 字典。

    两处 ``*.style`` 都是 drop-in override(见 ``subtitle_style.OVERRIDABLE``),
    直接合到一起即可;非 dict / 缺键一律跳过。
    """
    overrides: dict = {}
    for section in ("contrast_recommendation", "font_recommendation"):
        block = scout_report.get(section)
        if isinstance(block, dict) and isinstance(block.get("style"), dict):
            overrides.update(block["style"])
    return overrides


def _scaled(default_value: float, ratio: float, key: str) -> float:
    """按"相对 preset baseline 的倍数"缩放剪映默认值,并夹在 ``_STYLE_SCALE_LIMITS`` 内。"""
    lo, hi = _STYLE_SCALE_LIMITS[key]
    return round(default_value * min(hi, max(lo, ratio)), 2)


def _scaled_body(default_value: float, ratio: float, key: str = "size") -> float:
    """正文样式专用缩放:上限取正文配置,不沿用 scout/标题的宽松上限。

    第17期阶段 2:``TEXT_STYLE_BODY_SIZE_SCALE_MAX``(建议 1.5)独立于
    ``_STYLE_SCALE_LIMITS``(0.6~2.0),正文字幕不被标题语义推到 2 倍。
    """
    lo, hi = _STYLE_SCALE_LIMITS[key]
    hi = min(hi, float(config.TEXT_STYLE_BODY_SIZE_SCALE_MAX))
    return round(default_value * min(hi, max(lo, ratio)), 2)


def _safe_ratio(rec_px: float, base_px: float) -> float:
    """建议值 / baseline 值。baseline 缺失或为 0 时返回 1.0(即"不用改")。"""
    return float(rec_px) / float(base_px) if base_px else 1.0


def _hex_to_rgb_floats(value: Any) -> list[float] | None:
    """'#RRGGBB' → [r, g, b] 0-1 浮点(round 4);非法返回 None。

    剪映 style 的 color 是 0-1 浮点三元组(``_JIANYING_DEFAULT_STYLE["color"]``),
    storyline 推荐的是 ``#RRGGBB`` 字符串,这里是两者唯一的换算点。
    第17期阶段 4 明确只支持 6 位:``#RRGGBBAA`` 的 alpha 在本链路无 SDK
    TextStyle.alpha 落点,按非法输入回落(由正文护栏给出明确 note),不假装
    透明度已生效。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("#"):
        return None
    hex_part = text[1:]
    if len(hex_part) != 6:
        return None
    try:
        r = int(hex_part[0:2], 16)
        g = int(hex_part[2:4], 16)
        b = int(hex_part[4:6], 16)
    except ValueError:
        return None
    return [round(r / 255.0, 4), round(g / 255.0, 4), round(b / 255.0, 4)]


def _font_file_available(name: Any) -> bool:
    """推荐字体文件名(如 SourceHanSansCN-Bold.otf)在 ``config.ASSETS_FONTS_DIR`` 是否存在。

    recommend_text 的字体候选约定来自本地资源库(``assets/fonts``);该目录当前
    只有 README,所以"查不到"是本机的常态路径 —— 调用方据此回落并记日志。
    """
    if not isinstance(name, str) or not name.strip():
        return False
    try:
        return (Path(config.ASSETS_FONTS_DIR) / name.strip()).is_file()
    except (OSError, ValueError):
        return False


def _storyline_style_recommendation(
    text_style_plan: Any, group_id: str | None = None
) -> dict | None:
    """挑选本次要叠加的推荐记录(纯函数)。

    2026-12-21 修复:此前只读 ``plan.default``,``plan.items``(逐组推荐)是死端 ——
    LLM 常只返回 items 不返回 default,能力层便用代码默认 24/#FFFFFF/bottom
    补 default,恰好与剪映默认等值,造成「节点跑了但零可观察效果」。

    优先级:``group_id`` 命中 ``items[].group_id`` > ``default`` > None(不叠加)。
    group_id 未命中时**不**回落 items[0](下标配对是能力层的组装语义,不能跨
    节点复用),避免把 A 组样式错贴到 B 组字幕上。
    """
    plan = text_style_plan if isinstance(text_style_plan, dict) else None
    if not plan:
        return None
    if group_id:
        items = plan.get("items")
        for item in items if isinstance(items, (list, tuple)) else []:
            if isinstance(item, dict) and str(item.get("group_id") or "") == group_id:
                return item
    default_rec = plan.get("default")
    return default_rec if isinstance(default_rec, dict) else None


def _overlay_storyline_style(
    style: dict, text_style_plan: Any, *, lang: str = "zh", group_id: str | None = None
) -> tuple[dict, list[str]]:
    """P4(决定 2 选 A):storyline 推荐(``storyline_text_style_plan``)叠加到基础样式。

    优先级(计划 §5.5):storyline 推荐 > 调用方已算好的基础样式(scout 换算结果 /
    默认)。「用户明确要求」层当前无数据源(console 无样式输入;历史上的
    ``style_request`` 键无写者,已于 2026-12-20 随预留键清理删除),
    不实现 —— 见执行记录偏差。

    ``group_id`` 传入时按 :func:`_storyline_style_recommendation` 取逐组推荐
    (node_08 中文线在 ``_build_zh_subtitles`` 里逐组调用);不传时取 ``default``
    (node_08b 英文线无 group 上下文,沿用原语义)。

    只叠加语义明确、且有剪映渲染路径的字段:
    - size:    推荐值 / 基准 24px 的比值缩放剪映 size(``_scaled_body`` 用正文上限);
    - color:   ``#RRGGBB`` → [r,g,b] 浮点;非法/缺省保留原值;
    - position: bottom/center/middle/top → ``transform_y``;未知值保留原值;
    - font:    ``font_zh``(zh)/``font_en``(en)先查 ``config.ASSETS_FONTS_DIR``
      记 note(仅代表项目本地文件,不代表剪映资源);只有开关开启、名字命中
      ``config.SUBTITLE_FONT_MEMBERS``,且 ``font_cache`` 的剪映客户端实机
      证据核验通过时才写 ``style["font_member"]`` 交给编译器挂字体。
      默认关闭 + 探测失败 fail-closed,不写坏草稿。

    plan 缺失/非 dict/无匹配推荐 → 原样返回([],无 note)。推荐 stub 默认
    (24 / bottom / #FFFFFF)与剪映默认逐项等值 → 恒等变换,「无推荐时行为不变」
    由构造成立。永不抛异常:非法输入一律原样返回。
    """
    notes: list[str] = []
    recommendation = _storyline_style_recommendation(text_style_plan, group_id)
    if recommendation is None:
        return style, notes

    # --- applies_to 角色路由:标题/未知语义不得进入正文字幕(阶段 2)---
    role = role_of(recommendation)
    rejection = role_rejection(role)
    if rejection:
        note = f"storyline 推荐不应用:{rejection}(group={group_id or 'default'},applies_to={role or '缺失'})"
        notes.append(note)
        logger.warning("storyline_style_role_rejected: role=%s group=%s", role, group_id or "default")
        return style, notes

    # --- 正文护栏(消费层二次校验;旧任务的历史 plan 同样被钳制,阶段 2)---
    default_rec, guard_notes = normalize_body_recommendation(
        recommendation,
        base=BODY_DEFAULT_STYLE,
        context=f"正文样式护栏[group={group_id or 'default'}]",
    )
    for note in guard_notes:
        notes.append(note)
        logger.warning("storyline_style_body_guard: %s", note)

    # --- size(比值锚定,正文专用上限)---
    try:
        rec_size = float(default_rec.get("size"))
    except (TypeError, ValueError):
        rec_size = 0.0
    if rec_size > 0 and isinstance(style.get("size"), (int, float)):
        ratio = rec_size / _STORYLINE_SIZE_BASELINE_PX
        before = style["size"]
        new_size = _scaled_body(float(before), ratio)
        if new_size != before:
            style["size"] = new_size
            notes.append(
                f"字号 {before} → {new_size}(storyline 推荐 {rec_size:g}px / 基准 "
                f"{_STORYLINE_SIZE_BASELINE_PX:g}px;正文缩放上限 "
                f"x{float(config.TEXT_STYLE_BODY_SIZE_SCALE_MAX):g})"
            )

    # --- color(hex → 0-1 浮点三元组)---
    rgb = _hex_to_rgb_floats(default_rec.get("color"))
    if rgb is not None and isinstance(style.get("color"), (list, tuple)):
        before_color = [round(float(c), 4) for c in style["color"]]
        if before_color != rgb:
            style["color"] = rgb
            notes.append(
                f"字幕颜色 {before_color} → {rgb}(storyline 推荐 {default_rec.get('color')})"
            )

    # --- position(枚举 → transform_y)---
    position = str(default_rec.get("position") or "").strip().lower()
    target_y = _STORYLINE_POSITION_TO_Y.get(position)
    if target_y is not None and isinstance(style.get("transform_y"), (int, float)):
        before_y = style["transform_y"]
        if float(before_y) != target_y:
            style["transform_y"] = target_y
            notes.append(
                f"字幕位置 {position}(transform_y {before_y} → {target_y})"
            )

    # --- font(存在性检查 + 受控渲染路径)---
    font_key = "font_en" if lang == "en" else "font_zh"
    font_name = default_rec.get(font_key)
    if isinstance(font_name, str) and font_name.strip():
        if _font_file_available(font_name):
            notes.append(f"推荐字体 {font_name} 本机资源库存在")
        else:
            notes.append(f"推荐字体 {font_name} 本机资源库不存在,回落当前默认(仅记录)")
        member = config.SUBTITLE_FONT_MEMBERS.get(font_name.strip())
        if config.TEXT_STYLE_FONT_ENABLED and member:
            # 阶段 3:开关 + 白名单之外,必须再有剪映客户端实机资源证据;
            # 探测失败/证据过期一律 fail-closed(编译器还会二次校验)。
            from jianying_sdk.font_cache import STATUS_VERIFIED, font_resource_status

            status, reason = font_resource_status(member)
            if status == STATUS_VERIFIED:
                style["font_member"] = member
                notes.append(f"推荐字体 {font_name} → SDK FontType.{member}(实机资源证据已核验)")
            else:
                style.pop("font_member", None)
                notes.append(f"推荐字体 {font_name} 不落草稿({status}:{reason})")
        else:
            style.pop("font_member", None)
            reason = "TEXT_STYLE_FONT_ENABLED 未开启" if member else "未加入允许字体映射"
            notes.append(
                f"推荐字体 {font_name} 不落草稿({reason}:原生字幕字体需剪映客户端已下载资源)"
            )
    return style, notes


def _style_from_scout(scout_report: dict | None) -> tuple[dict, list[str]]:
    """scout 报告 → 剪映 ``texts[].style``。

    返回 ``(style, notes)``。``notes`` 是人可读的变更说明,拼进 ``status_log``,
    这样"scout 到底改了什么"在跑批日志里就能看清,不必去翻 draft。

    **任何**异常都吞掉并回落到 ``_JIANYING_DEFAULT_STYLE``。scout 是旁路增强,
    它自己的坑(字体找不到 / 报告结构变了 / 未知 preset)不应该拖垮主链。
    """
    default = copy.deepcopy(_JIANYING_DEFAULT_STYLE)
    if not config.SUBTITLE_SCOUT_STYLE_ENABLED:
        return default, []
    if not scout_report:
        return default, []

    video = scout_report.get("video")
    if not isinstance(video, dict):
        return default, []
    try:
        width = int(video["width"])
        height = int(video["height"])
    except (KeyError, TypeError, ValueError):
        return default, []
    if width <= 0 or height <= 0:
        return default, []

    overrides = _scout_style_overrides(scout_report)
    if not overrides:
        # contrast level=low 且 font level=ok 时,两处 style 都是空 dict——
        # scout 的原话就是"当前设置就合适",草稿不该有任何变化。
        return default, []

    try:
        baseline = sty.resolve_style(
            scout_report.get("preset"), None, video_width=width, video_height=height
        )
        recommended = sty.resolve_style(
            scout_report.get("preset"), overrides, video_width=width, video_height=height
        )
    except Exception:
        # 未知 preset / 未知 override 键 / 机器上没有可用 CJK 字体,都会走到这里。
        return default, []

    style = copy.deepcopy(_JIANYING_DEFAULT_STYLE)
    notes: list[str] = []

    font_rec = scout_report.get("font_recommendation") or {}
    if "font_size" in overrides:
        before = style["size"]
        ratio = _safe_ratio(recommended["font_size"], baseline["font_size"])
        style["size"] = _scaled(before, ratio, "size")
        notes.append(
            f"字号 {before} → {style['size']}(scout 判定 {font_rec.get('level', '?')},"
            f"建议 {recommended['font_size']}px / baseline {baseline['font_size']}px)"
        )

    contrast_rec = scout_report.get("contrast_recommendation") or {}
    if "readability" in overrides or "outline" in overrides:
        mode = str(overrides.get("readability") or "")
        if mode in ("box", "opaque_box"):
            ratio = _BOX_BORDER_RATIO
            notes.append(
                f"对比度 {contrast_rec.get('level', '?')} → 描边加粗至 {ratio} 倍"
                f"(降级:剪映 style 无背景色带字段,描边 ≠ ASS 的 box)"
            )
        else:
            ratio = _safe_ratio(recommended["outline"], baseline["outline"])
        before = style["border"]["width"]
        style["border"]["width"] = _scaled(before, ratio, "border.width")
        notes.append(
            f"描边宽度 {before} → {style['border']['width']}"
            f"(scout 判定 {contrast_rec.get('level', '?')},treatment {mode or 'outline'})"
        )

    if not notes:
        # override 里有键,但没有一个落在 STYLE_KEY_MAP 覆盖的字段上。
        return default, []
    return style, notes


def _run_subtitle_scout(video_path: str) -> dict | None:
    """调 ``subtitle_scout`` 拿字幕排版建议;失败 / 异常 / ``SystemExit`` → ``None``。

    对照 9 工具迁移 §6.4 step 1:失败回退原样式,不抛异常(主链不阻塞)。

    2026-12-10 SystemExit 修复(阶段 1/2/5,见第14期设计执行计划):
    - 每次调用生成唯一 ``invocation_id``,帧目录与 JSON 报告都带该 ID,避免
      同名视频 / 重复运行 / 并发 workflow 互相覆盖(D-06);
    - 在 scout 边界**窄范围**捕获 ``SystemExit``(外部批量删除守卫会以
      ``SystemExit(1)`` 终止调用),降级为 ``None`` 不传播到主链(D-01/D-04);
      **不**捕获 ``KeyboardInterrupt`` / ``GeneratorExit``,也**不**用宽泛的
      ``except BaseException``;
    - 降级原因以固定错误类别 + 退出码 + 阶段 + invocation_id 写入 worker log;
      完整 traceback 只进受控日志,不进 state / 事件 payload(D-09)。
    """
    if not video_path:
        return None

    invocation_id = uuid.uuid4().hex
    video_stem = Path(video_path).stem or "video"
    frames_dir = f".video_agent/subtitle_scout/{video_stem}/{invocation_id}"
    output_json = f"out/subtitle_scout/{invocation_id}.json"

    try:
        ctx = RunContext()
        result = subtitle_scout(
            {
                "video_path": video_path,
                "frames_dir": frames_dir,
                "output_json": output_json,
            },
            ctx=ctx,
        )
    except SystemExit as exc:
        # 外部删除守卫(sitecustomize shim)拒绝 cleanup 时 raise SystemExit(1)。
        # 这是可选侦察能力,按契约降级为默认样式,不把进程退出信号传播到工作流。
        logger.warning(
            "subtitle_scout_system_exit: invocation_id=%s stage=scout exit_code=%s",
            invocation_id,
            getattr(exc, "code", None),
        )
        return None
    except Exception:
        # 普通异常(import error / scenedetect 未装 / ffmpeg 缺失等)→ 兜底;
        # traceback 只写受控 worker log,不进 state / 事件 payload。
        logger.warning(
            "subtitle_scout_runtime_error: invocation_id=%s stage=scout",
            invocation_id,
            exc_info=True,
        )
        return None
    if result.text.startswith("[ERROR]"):
        logger.warning(
            "subtitle_scout_error_result: invocation_id=%s stage=scout",
            invocation_id,
        )
        return None
    # data 是 dict;若结构异常也兜底
    data = result.data if isinstance(result.data, dict) else None
    return data


def _emit_subtitle_spec(
    draft_dir: Path,
    text_materials: list[dict],
    *,
    language: str,
    log: list[str],
    node_tag: str,
) -> None:
    """字幕构建计划 → DraftBuildSpec.subtitles(SDK 编译数据源;失败 fail-closed)。

    2026-11-22 SDK 链转正:本函数是字幕进草稿的**唯一**通道(legacy 原生
    文本轨写入已退役)。空输入=清空 spec 字幕段(重放幂等)。英文分支 fork
    复制的 spec 带 zh 身份,``set_spec_language`` 由分支节点显式接管。
    """
    from nodes._draft_build_spec import replace_spec_sections, set_spec_language
    from nodes._subtitle_texts import subtitle_specs_from_materials

    specs = subtitle_specs_from_materials(text_materials, language=language)
    replace_spec_sections(draft_dir, subtitles=specs)
    set_spec_language(draft_dir, language)
    log.append(f"[{node_tag}] 字幕构建计划已入 spec:{len(specs)} 条(language={language})")


def add_subtitles(state: WorkflowState) -> dict:
    """读取草稿(不动字幕)→ scout 样式侦察 → 原子写回。

    B1 ASR 移除后本节点不做语音转写、不注入字幕、**不写** ``asr_segments_zh`` /
    ``asr_segments_zh_written``:新任务 state 无此键 → 节点 16a 走"无源字幕"
    正常跳过;旧线程残留值经 ``{**state}`` 透传,按兼容语义继续可用。
    """
    raw_draft_path = state.get("draft_path")
    if not raw_draft_path:
        # node_05 早退时草稿不存在(D7,2026-10-20 修):降级跳过,别抛 TypeError
        state.setdefault("error_log", []).append(
            "[node_08] state.draft_path 缺失,跳过字幕注入"
        )
        status_log = list(state.get("status_log", []) or [])
        status_log.append("node_08_add_subtitles_skipped")
        return {**state, "status_log": status_log}
    draft_path = Path(raw_draft_path)
    # 优先读 snapshot2,缺失时退化到 draft_path
    snapshot2 = state.get("snapshot2_path")
    src = Path(snapshot2) if snapshot2 and Path(snapshot2).exists() else draft_path

    draft = load_draft(src)

    # 9 工具迁移 §6.4 step 1 / §7.1:scout 失败 → 沿用 _JIANYING_DEFAULT_STYLE。
    # 换算结果暂无草稿落点(ASR 字幕素材通道已移除),但 scout 报告与换算说明
    # 仍按原契约落到 state / status_log;``_style_from_scout`` 本身仍被 08b 复用。
    scout_report = state.get("subtitle_scout_report")
    if scout_report is None:
        scout_report = _run_subtitle_scout(state.get("video_input_path", ""))
    _style, scout_notes = _style_from_scout(scout_report)
    # P4(决定 2 选 A):storyline 推荐叠加在 scout 换算结果之上。
    # 2026-12-21 修复:逐组叠加下沉到 _build_zh_subtitles(那里才有 group_id,
    # 能消费 plan.items);此处只取 default 层说明落 status_log 保持日志契约,
    # 不再把 default 叠加结果当 base 传下去(否则会双重叠加)。
    text_style_plan = state.get("storyline_text_style_plan")
    _, plan_notes = _overlay_storyline_style(
        copy.deepcopy(_style), text_style_plan, lang="zh"
    )

    # 阶段 1(2026-11-09 效果缺失修复):中文旁白字幕原生落草稿 —— 本节点是
    # 中文字幕唯一写入口。时机在 node_07 时长适配之后(读 snapshot2):组→时间
    # 区间从当前草稿视频段按源范围反推,关卡①人工调序与压缩后的时间变化天然被
    # 吸收。空输入(无旁白/无 plan)→ 不写草稿,仅记 notes(常态跳过路径)。
    zh_materials, zh_segments, zh_notes = _build_zh_subtitles(
        draft, state, _style, text_style_plan
    )

    # 阶段 2(2026-11-09 效果缺失修复):中文配音权威轨重写 —— 读 voiceover.json
    # 有效段,按当前草稿组区间重铺(自愈 node_07 压缩/关卡①调序导致的错位);
    # 删除守卫保人工音乐轨。空产物(无 voiceover.json/无有效段)→ 不写。
    vo_summary, vo_notes = _write_zh_voiceover_track(draft, state)

    # Week 5:参数从 draft_path 提升为 draft_path.parent,safe_write_draft 双写
    log = list(state.get("status_log", []) or [])
    log.extend(
        apply_and_write(
            draft_path,
            draft,
            "node_08",
            done_tag="node_08_add_subtitles_done",
        )
    )
    # 2026-11-22 SDK 链转正:字幕构建计划发射(空产物=清空 spec 字幕段,重放幂等);
    # 失败 fail-closed(SDK 链无 legacy 兜底,§13.2 禁静默缺段)
    _emit_subtitle_spec(
        draft_path.parent, zh_materials, language="zh", log=log, node_tag="node_08"
    )
    if zh_materials:
        log.append(
            f"[node_08] 中文字幕构建计划已入 spec:{len(zh_materials)} 条"
            f"(样式=scout+storyline 叠加)"
        )
    # 9 工具迁移 §6.4 step 1:成功调 scout → 把侦察报告落到 state;失败 → 不写
    if scout_report is not None:
        log.append("[node_08] subtitle_scout 成功,推荐已落到 state.subtitle_scout_report")
    else:
        log.append("[node_08] subtitle_scout 失败,沿用默认样式")
    for note in scout_notes:
        log.append(f"[node_08] scout 样式已生效:{note}")
    if scout_report is not None and not scout_notes:
        log.append("[node_08] scout 未提出需要改样式的建议(当前设置已合适)")
    for note in plan_notes:
        log.append(f"[node_08] storyline 推荐样式:{note}")
    for note in zh_notes:
        log.append(f"[node_08] {note}")
    for note in vo_notes:
        log.append(f"[node_08] {note}")
    out: dict = {
        **state,
        "status_log": log,
    }
    if scout_report is not None:
        out["subtitle_scout_report"] = scout_report
    if zh_segments:
        # 阶段 1:中文字幕段落(state 形状复用 SubtitleSegment),node_16a 英文
        # 翻译以此为源(替代已废弃的 asr_segments_zh,见阶段 2)。
        out["subtitle_segments_zh"] = zh_segments
    if vo_summary is not None:
        # 阶段 2:配音摘要(provider/stub 数/写入数/失败数),状态卡与 QA 消费。
        out["voiceover_summary"] = vo_summary
    return out
