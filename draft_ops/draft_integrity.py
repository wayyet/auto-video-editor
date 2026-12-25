"""draft_integrity — 双语草稿交付 QA 的结构化检查(2026-11-07 阶段 4)。

计划 §8 阶段 4(人工关卡与剪映草稿导入)的检查落地:

- 检查双草稿(中文主草稿 + 英文分支)双文件、元数据、素材路径、轨道和必要索引;
- 检查 ``fork_draft_for_english_branch`` 复制出的英文分支是否符合剪映项目目录
  结构(双文件 + 注册元数据,与 :mod:`draft_ops.draft_publisher` 的发布产物同口径);
- 校验转场 / 视频特效 / 贴纸等 ``extra_material_refs`` 引用不悬空;
- 校验关卡② 后中文音频轨完整镜像到英文分支(整轨复制 + audio materials 无丢失);
- QA 结果结构化为 issue dict 列表,供 ``join_before_delivery`` 写
  ``join_qa_report`` 并经 ``delivery.qa_*`` 事件在创建台展示。

纪律(沿用 join_before_delivery 既有口径):
- **英文分支从未生成**(``draft_dir_en_branch`` 为空,例如 fork 早退)→ 整段跳过,
  不当成问题 —— 那是上游降级,不是交付缺陷;
- 检查结果只记录不阻断:``join_before_delivery`` 仍走到 END,由创建台展示问题;
- ``severity="error"`` 才算 QA 失败;``warning`` 是提示(如 cover 路径存疑),
  不影响 passed 判定。

与既有 ``join_before_delivery`` 检查的分工:
- 节点内的封面 / SRT / 尾链四项检查保留原样(单测契约不变);
- 本模块是**新增的深度检查**(双文件一致性 / 索引 / 素材引用与路径 / 音频镜像),
  结果合并进同一份 ``join_qa_report``。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: 双文件契约文件名(与 safe_write_draft 写入产物一致)
DUAL_FILES: tuple[str, ...] = ("draft_content.json", "draft_info.json")

#: 单草稿元数据文件(fork / 发布产物都应带)
META_INFO_NAME = "draft_meta_info.json"

#: 根索引文件名(剪映首页列表依据)
ROOT_META_NAME = "root_meta_info.json"

#: 发布开启时,正式草稿库下的目录才要求已注册(见 _registered_expected)
SEV_ERROR = "error"
SEV_WARNING = "warning"


def _issue(check: str, severity: str, draft: str, detail: str) -> dict[str, str]:
    """构造一条结构化 issue。``draft`` 取 ``zh`` / ``en`` / ``-``(跨草稿)。"""
    return {"check": check, "severity": severity, "draft": draft, "detail": detail}


def issue_text(issue: dict[str, str]) -> str:
    """issue → 单行文本(并入 ``join_qa_report.error_texts`` 字符串视图用)。"""
    draft_tag = {"zh": "中文", "en": "英文"}.get(issue.get("draft", "-"), "")
    return f"[{draft_tag}{issue['check']}] {issue['detail']}" if draft_tag else (
        f"[{issue['check']}] {issue['detail']}"
    )


def _read_json(path: Path) -> tuple[Any | None, str | None]:
    """读 JSON 文件;返回 ``(obj, None)`` 或 ``(None, 错误说明)``;不存在返回 ``(None, None)``。"""
    if not path.is_file():
        return None, None
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError) as exc:
        return None, str(exc)


def _is_checkable_local_path(value: Any) -> bool:
    """值是否为"应该存在于本机"的路径(URI / 空串 / 相对占位不算)。"""
    if not isinstance(value, str):
        return False
    v = value.strip()
    if not v or "://" in v:  # file:// / http(s):// / assets:// 等 URI 不查盘
        return False
    if v.startswith("<") and v.endswith(">"):  # 测试占位
        return False
    return Path(v).is_absolute() or v.startswith("\\\\")


# ---------------------------------------------------------------------------
# 单草稿目录检查
# ---------------------------------------------------------------------------
def check_dual_files(draft_dir: Path, tag: str) -> tuple[list[dict[str, str]], dict | None]:
    """双文件存在、可解析、内容一致;返回 ``(issues, content_obj|None)``。"""
    issues: list[dict[str, str]] = []
    objs: list[Any] = []
    for name in DUAL_FILES:
        path = draft_dir / name
        obj, err = _read_json(path)
        if not path.is_file():
            issues.append(_issue("双文件", SEV_ERROR, tag, f"缺少 {name}: {draft_dir}"))
            continue
        if err is not None:
            issues.append(_issue("双文件", SEV_ERROR, tag, f"{name} 不可解析: {err}"))
            continue
        objs.append(obj)
    content: dict | None = None
    if len(objs) == len(DUAL_FILES):
        content_obj, info_obj = objs
        if content_obj != info_obj:
            issues.append(_issue("双文件", SEV_ERROR, tag, "draft_content.json 与 draft_info.json 内容不一致"))
        if isinstance(content_obj, dict):
            content = content_obj
        else:
            issues.append(_issue("双文件", SEV_ERROR, tag, "draft_content.json 顶层不是 dict"))
    return issues, content


def check_meta_info(draft_dir: Path, tag: str) -> list[dict[str, str]]:
    """``draft_meta_info.json`` 存在且可解析(仅注册场景调用)。"""
    issues: list[dict[str, str]] = []
    path = draft_dir / META_INFO_NAME
    obj, err = _read_json(path)
    if obj is None:
        detail = f"缺少 {META_INFO_NAME}(草稿未发布注册?)" if err is None else f"{META_INFO_NAME} 不可解析: {err}"
        issues.append(_issue("草稿元数据", SEV_ERROR, tag, detail))
    elif not isinstance(obj, dict) or not obj.get("draft_id"):
        issues.append(_issue("草稿元数据", SEV_ERROR, tag, f"{META_INFO_NAME} 缺 draft_id(注册元数据不完整)"))
    return issues


def check_root_index(draft_dir: Path, root: Path, tag: str) -> list[dict[str, str]]:
    """草稿已注册进 ``<root>/root_meta_info.json`` 的 ``all_draft_store[]``。"""
    issues: list[dict[str, str]] = []
    meta_path = root / ROOT_META_NAME
    obj, err = _read_json(meta_path)
    if obj is None:
        detail = f"根索引 {meta_path} 不存在(剪映首页不会列出该草稿)"
        if err is not None:
            detail = f"根索引 {meta_path} 不可读: {err}"
        issues.append(_issue("根索引", SEV_ERROR, tag, detail))
        return issues
    store = obj.get("all_draft_store")
    if not isinstance(store, list):
        issues.append(_issue("根索引", SEV_ERROR, tag, f"根索引缺 all_draft_store 列表: {meta_path}"))
        return issues
    draft_name = draft_dir.name
    if not any(isinstance(e, dict) and e.get("draft_name") == draft_name for e in store):
        issues.append(_issue("根索引", SEV_ERROR, tag, f"draft_name={draft_name} 未注册进根索引(剪映首页不会列出)"))
    return issues


def _material_ids(draft: dict) -> set[str]:
    """收集 ``materials`` 下所有 bucket 里出现过的 id(版本无关,防悬空引用)。"""
    ids: set[str] = set()
    materials = draft.get("materials") or {}
    for bucket in materials.values():
        if isinstance(bucket, list):
            for item in bucket:
                if isinstance(item, dict) and item.get("id"):
                    ids.add(str(item["id"]))
    return ids


def check_track_references(draft: dict, tag: str) -> list[dict[str, str]]:
    """所有轨道 segment 的 ``material_id`` 与 ``extra_material_refs`` 都能解析到素材。"""
    issues: list[dict[str, str]] = []
    known = _material_ids(draft)
    for ti, track in enumerate(draft.get("tracks") or []):
        if not isinstance(track, dict):
            continue
        track_type = str(track.get("type") or "?")
        for si, seg in enumerate(track.get("segments") or []):
            if not isinstance(seg, dict):
                continue
            where = f"track#{ti}({track_type}) segment#{si}"
            mid = seg.get("material_id")
            if mid and str(mid) not in known:
                issues.append(_issue("素材引用", SEV_ERROR, tag, f"{where} material_id={mid} 悬空(materials 中不存在)"))
            for ref in seg.get("extra_material_refs") or []:
                if ref and str(ref) not in known:
                    issues.append(_issue("素材引用", SEV_ERROR, tag, f"{where} extra_material_ref={ref} 悬空(materials 中不存在)"))
    return issues


def check_text_flowers(draft: dict, tag: str) -> list[dict[str, str]]:
    """原生花字(``materials.effects`` 中 ``type=text_effect``)结构一致性检查。

    2026-11-21 原生花字通道(审查修订版 §4.8);只补花字**专属**校验,通用
    悬空引用已由 :func:`check_track_references` 兜底,不重复实现。口径:

    - 同 ID 重复条目:内容完全一致 = warning(GUI 保存会复制条目/refs,观察
      现象,未验证渲染影响前不作无害断言也不作致命错误,R-06);内容冲突 = error;
    - 我方标记条目(私有键 ``autovideo_role=text-flower``)字段完整性;
    - 孤立花字(无任何轨段引用)= warning,不计入已应用花字(TF-21);
    - 同一轨段重复引用同一花字 = warning(TF-20;跨段引用共享同一 material 是
      GUI 正常行为,不报)。
    """
    issues: list[dict[str, str]] = []
    materials = draft.get("materials") or {}
    flowers_by_id: dict[str, list[dict]] = {}
    for e in materials.get("effects") or []:
        if isinstance(e, dict) and e.get("type") == "text_effect":
            flowers_by_id.setdefault(str(e.get("id") or ""), []).append(e)
    if not flowers_by_id:
        return issues

    for eid, group in flowers_by_id.items():
        if not eid:
            continue
        if len(group) > 1:
            canonical = json.dumps(group[0], ensure_ascii=False, sort_keys=True)
            if all(
                json.dumps(g, ensure_ascii=False, sort_keys=True) == canonical
                for g in group[1:]
            ):
                issues.append(
                    _issue(
                        "花字结构", SEV_WARNING, tag,
                        f"花字 material {eid} 重复 {len(group)} 条(内容一致;GUI 保存行为观察,渲染影响待金丝雀确认)",
                    )
                )
            else:
                issues.append(
                    _issue("花字结构", SEV_ERROR, tag, f"花字 material {eid} 重复 {len(group)} 条且内容冲突")
                )
        for item in group:
            if item.get("autovideo_role") == "text-flower":
                missing = [
                    k
                    for k in ("effect_id", "resource_id", "name", "category_id", "path")
                    if not str(item.get(k) or "")
                ]
                if missing:
                    issues.append(
                        _issue("花字结构", SEV_ERROR, tag, f"我方花字 {eid} 缺必填字段 {missing}")
                    )
                if item.get("category_id") != "panel-text-flower":
                    issues.append(
                        _issue("花字结构", SEV_ERROR, tag, f"我方花字 {eid} category_id 非花字分类: {item.get('category_id')}")
                    )

    flower_ids = set(flowers_by_id)
    ref_counts: dict[str, int] = {}
    for track in draft.get("tracks") or []:
        if not isinstance(track, dict) or track.get("type") != "text":
            continue
        for seg in track.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            seg_refs: dict[str, int] = {}
            for ref in seg.get("extra_material_refs") or []:
                ref_str = str(ref)
                if ref_str in flower_ids:
                    ref_counts[ref_str] = ref_counts.get(ref_str, 0) + 1
                    seg_refs[ref_str] = seg_refs.get(ref_str, 0) + 1
            for ref_str, cnt in seg_refs.items():
                if cnt > 1:
                    issues.append(
                        _issue(
                            "花字结构", SEV_WARNING, tag,
                            f"轨段 {seg.get('material_id', '?')} 重复引用花字 {ref_str} {cnt} 次(写入前须去重;GUI 保存产物观察)",
                        )
                    )
    for eid in flower_ids:
        if eid and ref_counts.get(eid, 0) == 0:
            issues.append(
                _issue("花字结构", SEV_WARNING, tag, f"花字 material {eid} 孤立(无轨段引用),不计入已应用花字")
            )
    return issues


def check_material_paths(draft: dict, tag: str) -> list[dict[str, str]]:
    """``materials.videos[].path`` 与 ``materials.audios[].path/ref`` 指向的本机文件存在。

    URI / 空串 / 占位一律跳过(远程素材、剪映 VIP 资源不在本机路径体系内)。
    """
    issues: list[dict[str, str]] = []
    materials = draft.get("materials") or {}
    for m in materials.get("videos") or []:
        if not isinstance(m, dict):
            continue
        p = m.get("path")
        if _is_checkable_local_path(p) and not Path(p).is_file():
            issues.append(_issue("素材路径", SEV_ERROR, tag, f"video material {m.get('id', '?')} 的文件不存在: {p}"))
    for m in materials.get("audios") or []:
        if not isinstance(m, dict):
            continue
        for key in ("path", "ref"):
            p = m.get(key)
            if _is_checkable_local_path(p) and not Path(p).is_file():
                issues.append(
                    _issue("素材路径", SEV_ERROR, tag, f"audio material {m.get('id', '?')} 的 {key} 文件不存在: {p}")
                )
        # 阶段 2(2026-11-09 效果缺失修复):时长<=0 的音频素材不可播放 ——
        # 有素材、有路径但时长为 0 是"stub 冒充成功"的典型形态,warning 提示。
        duration = m.get("duration")
        duration_ms = m.get("duration_ms")
        try:
            us = int(duration) if duration is not None else None
        except (TypeError, ValueError):
            us = None
        try:
            ms = int(duration_ms) if duration_ms is not None else None
        except (TypeError, ValueError):
            ms = None
        known = us is not None or ms is not None
        if known and (us or 0) <= 0 and (ms or 0) <= 0:
            issues.append(
                _issue("素材路径", SEV_WARNING, tag, f"audio material {m.get('id', '?')} 时长<=0(不可播放,疑为占位)")
            )
    return issues


def check_video_track(draft: dict, tag: str) -> list[dict[str, str]]:
    """至少一条 video 轨且带 ≥1 个 segment(空时间轴的草稿进剪映没有可编辑内容)。"""
    video_tracks = [t for t in (draft.get("tracks") or []) if isinstance(t, dict) and t.get("type") == "video"]
    total_segments = sum(len(t.get("segments") or []) for t in video_tracks)
    issues: list[dict[str, str]] = []
    if not video_tracks or total_segments == 0:
        issues.append(_issue("视频轨", SEV_ERROR, tag, f"无视频轨或视频轨为空(video_tracks={len(video_tracks)}, segments={total_segments})"))
    return issues


def check_texts(draft: dict, tag: str) -> list[dict[str, str]]:
    """``materials.texts[]`` 条目 content 非空、时间 range 合法(字幕/花字引用完整性)。

    双形态(2026-11-07 文本链原生升级):人工在剪映保存后 material 的私有
    ``target_timerange`` 被丢弃,计时权威移到 text 轨道段 —— 按 material_id
    兜底;两处都缺才告警(字幕不可见)。
    """
    issues: list[dict[str, str]] = []
    texts = (draft.get("materials") or {}).get("texts") or []
    text_track_tr_by_mat: dict[str, dict] = {}
    for tr in draft.get("tracks") or []:
        if not isinstance(tr, dict) or tr.get("type") != "text":
            continue
        for s in tr.get("segments") or []:
            if isinstance(s, dict) and s.get("material_id"):
                text_track_tr_by_mat.setdefault(str(s["material_id"]), s.get("target_timerange") or {})
    for i, t in enumerate(texts):
        if not isinstance(t, dict):
            issues.append(_issue("字幕文本", SEV_ERROR, tag, f"texts#{i} 不是 dict"))
            continue
        content = t.get("content")
        if not isinstance(content, str) or not content.strip():
            issues.append(_issue("字幕文本", SEV_ERROR, tag, f"texts#{i}({t.get('id', '?')}) content 为空"))
        tr = t.get("target_timerange")
        if not isinstance(tr, dict):
            tr = text_track_tr_by_mat.get(str(t.get("id") or ""))
        if isinstance(tr, dict):
            try:
                if int(tr.get("duration") or 0) <= 0:
                    issues.append(_issue("字幕文本", SEV_WARNING, tag, f"texts#{i}({t.get('id', '?')}) duration<=0"))
            except (TypeError, ValueError):
                issues.append(_issue("字幕文本", SEV_WARNING, tag, f"texts#{i}({t.get('id', '?')}) target_timerange 非法"))
        else:
            issues.append(_issue(
                "字幕文本", SEV_WARNING, tag,
                f"texts#{i}({t.get('id', '?')}) 无计时(既无 target_timerange 也无 text 轨段,字幕不可见)",
            ))
    return issues


def check_texts_track_alignment(draft: dict, tag: str) -> list[dict[str, str]]:
    """text 轨道段 ↔ ``materials.texts`` 双向一致性(阶段 1,2026-11-09)。

    背景(效果缺失根因分析 §5.1):mapper 私有形状 text 轨曾被原生转换整轨
    丢弃而 QA 不报 —— "有字幕数据"与"时间轴可见"是两回事。本检查对每条
    text 轨段验证 material_id 可解析且显示文本非空;反向对未被任何段引用的
    texts 素材给 warning(躺在桶里、剪映时间轴不可见)。无 text 轨 + 无 texts
    是合法态(空输入),不报。
    """
    from jy_common.native_text import text_display_text

    issues: list[dict[str, str]] = []
    texts = {
        str(t.get("id") or ""): t
        for t in (draft.get("materials") or {}).get("texts") or []
        if isinstance(t, dict) and t.get("id")
    }
    referenced: set[str] = set()
    for tr in draft.get("tracks") or []:
        if not isinstance(tr, dict) or tr.get("type") != "text":
            continue
        for i, s in enumerate(tr.get("segments") or []):
            if not isinstance(s, dict):
                continue
            mid = str(s.get("material_id") or "")
            mat = texts.get(mid)
            if mat is None:
                issues.append(_issue(
                    "字幕一致", SEV_ERROR, tag,
                    f"text 轨段#{i}({s.get('id', '?')}) 引用的字幕素材 {mid!r} 不存在",
                ))
                continue
            referenced.add(mid)
            if not text_display_text(mat).strip():
                issues.append(_issue(
                    "字幕一致", SEV_ERROR, tag,
                    f"text 轨段#{i} 引用的字幕素材 {mid} 显示文本为空",
                ))
    for tid, mat in texts.items():
        if tid not in referenced:
            issues.append(_issue(
                "字幕一致", SEV_WARNING, tag,
                f"字幕素材 {tid}({text_display_text(mat)[:20]}) 未被任何 text 轨道段引用(时间轴不可见)",
            ))
    return issues


# ---------------------------------------------------------------------------
# 2026-11-11 模糊修复防线:crop 全幅 + 模糊类特效全片挂载
# ---------------------------------------------------------------------------
#: 全幅单位正方形(与 storyline/native_draft._CROP_TEMPLATE、剪映原生工程一致)
_FULL_FRAME_CROP: dict[str, float] = {
    "lower_left_x": 0.0, "lower_left_y": 1.0, "lower_right_x": 1.0,
    "lower_right_y": 1.0, "upper_left_x": 0.0, "upper_left_y": 0.0,
    "upper_right_x": 1.0, "upper_right_y": 0.0,
}


def check_video_crops(draft: dict, tag: str) -> list[dict[str, str]]:
    """video material 的 crop 必须是全幅单位正方形。

    退化裁切(如 lower_right_y=0.0 使四角变成三角形)会被剪映拉伸铺满画布,
    成片出现大面积定向拉丝——该 bug 曾随 ``_CROP_TEMPLATE`` 存活数日,字段级
    验收测不出,必须像素语义级校验。缺失 crop 的素材跳过(非我方写入形态)。
    """
    issues: list[dict[str, str]] = []
    for m in (draft.get("materials") or {}).get("videos") or []:
        if not isinstance(m, dict):
            continue
        crop = m.get("crop")
        if not isinstance(crop, dict) or not crop:
            continue
        mismatched = {
            k: crop.get(k)
            for k, v in _FULL_FRAME_CROP.items()
            if not isinstance(crop.get(k), (int, float)) or abs(float(crop[k]) - v) > 1e-6
        }
        if mismatched:
            issues.append(_issue(
                "素材裁切", SEV_ERROR, tag,
                f"video material {m.get('material_name') or m.get('id', '?')} crop 非全幅"
                f"(退化裁切会被剪映拉伸铺满画面): {mismatched}",
            ))
    return issues


def check_blur_video_effects(draft: dict, tag: str) -> list[dict[str, str]]:
    """我方 vfx 特效名字含"模糊"且**每个视频段都挂了至少一个**→ 告警。

    "抖动模糊"(0.3) 逐段全时长挂载(node_09 每段一个 vfx-N 条目)曾把成片
    染成全画面模糊(2026-11-11 定案)——注意各段引用的是不同 id,判定必须
    按"段覆盖率"而不是单 id 出现次数。只检查 id 前缀 ``vfx-`` 的我方特效,
    人工在剪映里添加的 uuid 特效不误伤。
    """
    issues: list[dict[str, str]] = []
    blur = {
        str(m.get("id")): str(m.get("name") or "")
        for m in (draft.get("materials") or {}).get("video_effects") or []
        if isinstance(m, dict) and str(m.get("id", "")).startswith("vfx-")
        and "模糊" in str(m.get("name") or "")
    }
    if not blur:
        return issues
    video_segments = [
        s
        for t in (draft.get("tracks") or [])
        if isinstance(t, dict) and t.get("type") == "video"
        for s in (t.get("segments") or []) if isinstance(s, dict)
    ]
    if not video_segments:
        return issues
    covered = sum(
        1 for s in video_segments
        if any(r in blur for r in (s.get("extra_material_refs") or []))
    )
    if covered == len(video_segments):
        names = sorted(set(blur.values()))
        issues.append(_issue(
            "模糊特效", SEV_WARNING, tag,
            f"模糊类特效 {names} 覆盖全部 {len(video_segments)} 个视频段(全片挂载):"
            "模糊类特效全片使用会把成片染糊,请确认是否有意为之",
        ))
    return issues


def check_video_material_aspect(draft: dict, tag: str) -> list[dict[str, str]]:
    """video material 的显示方向/比例必须与画布一致(阶段2 R3 修复的 QA 防线)。

    归一化(预裁切)失败被降级放行、或绕过归一化进入草稿的横屏素材,比例与
    1080×1920 画布不一致时剪映会拉伸/裁切变形 —— 字段级验收测不出,必须按
    **显示口径**(coded + 旋转元数据)实测。探测失败(合成路径 / 缺 ffprobe)
    静默跳过;归一化产物应已把方向烘焙进像素,仍带旋转元数据的条目一并告警。
    只报 warning:比例不一致是可交付但有观感缺陷的降级态,不是结构损坏。
    """
    import config
    from video_edit_capabilities.render import probe_video_dimensions

    issues: list[dict[str, str]] = []
    canvas_ratio = config.CANVAS_WIDTH / config.CANVAS_HEIGHT
    tolerance = config.DRAFT_SOURCE_ASPECT_TOLERANCE
    for m in (draft.get("materials") or {}).get("videos") or []:
        if not isinstance(m, dict):
            continue
        p = m.get("path")
        if not _is_checkable_local_path(p) or not Path(p).is_file():
            continue
        try:
            dims = probe_video_dimensions(Path(p))
        except Exception:  # noqa: BLE001 — QA 探测绝不阻断交付检查
            continue
        label = str(m.get("material_name") or m.get("id") or "?")
        if dims.rotation_degrees != 0:
            issues.append(_issue(
                "素材比例", SEV_WARNING, tag,
                f"video material {label} 带旋转元数据 rot={dims.rotation_degrees}"
                "(归一化产物应已烘焙方向,声明与显示方向可能不一致)",
            ))
        if dims.display_height <= 0 or dims.display_width <= 0:
            continue
        ratio = dims.display_width / dims.display_height
        if abs(ratio / canvas_ratio - 1.0) > tolerance:
            issues.append(_issue(
                "素材比例", SEV_WARNING, tag,
                f"video material {label} 显示尺寸 {dims.display_width}x{dims.display_height}"
                f" 与画布比例 {canvas_ratio:.4f} 不一致(未归一化或归一化降级,"
                "剪映将拉伸/裁切该素材)",
            ))
    return issues


def check_draft_dir(
    draft_dir: Path,
    *,
    tag: str,
    registered_expected: bool,
    root: Path | None = None,
) -> dict[str, Any]:
    """单草稿目录全套结构检查。

    Args:
        draft_dir: 草稿目录(含 draft_content.json)。
        tag: 报告里的草稿标识(``zh`` / ``en``)。
        registered_expected: 是否要求已注册(见 :func:`registered_expected_for`)。
        root: 剪映草稿库根(检查根索引用;``registered_expected=True`` 时必须给)。

    Returns:
        ``{"draft_dir": str, "present": bool, "draft": dict|None,
        "issues": [...], "checks": [...]}``。
    """
    result: dict[str, Any] = {
        "draft_dir": str(draft_dir),
        "present": False,
        "draft": None,
        "issues": [],
        "checks": [],
    }
    issues = result["issues"]
    if not draft_dir.is_dir():
        issues.append(_issue("目录", SEV_ERROR, tag, f"草稿目录不存在: {draft_dir}"))
        return result
    result["present"] = True

    dual_issues, content = check_dual_files(draft_dir, tag)
    issues.extend(dual_issues)
    result["checks"].append("dual_files")
    result["draft"] = content

    if registered_expected:
        issues.extend(check_meta_info(draft_dir, tag))
        result["checks"].append("meta_info")
        if root is not None:
            issues.extend(check_root_index(draft_dir, root, tag))
            result["checks"].append("root_index")

    if content is not None:
        issues.extend(check_video_track(content, tag))
        result["checks"].append("video_track")
        issues.extend(check_track_references(content, tag))
        result["checks"].append("track_references")
        issues.extend(check_text_flowers(content, tag))
        result["checks"].append("text_flowers")
        issues.extend(check_material_paths(content, tag))
        result["checks"].append("material_paths")
        issues.extend(check_texts(content, tag))
        result["checks"].append("texts")
        issues.extend(check_texts_track_alignment(content, tag))
        result["checks"].append("texts_track_alignment")
        issues.extend(check_resource_ids(content, tag))
        result["checks"].append("resource_ids")
        issues.extend(check_video_crops(content, tag))
        result["checks"].append("video_crops")
        issues.extend(check_blur_video_effects(content, tag))
        result["checks"].append("blur_video_effects")
        issues.extend(check_video_material_aspect(content, tag))
        result["checks"].append("video_material_aspect")
    return result


def registered_expected_for(draft_dir: Path) -> bool:
    """该草稿目录是否应视为"已发布注册":发布开启且目录在剪映草稿库根下。"""
    import config

    if not config.JY_DRAFT_PUBLISH_ENABLED:
        return False
    try:
        root = Path(config.JIANYING_DRAFT_ROOT).resolve()
        return Path(draft_dir).resolve().is_relative_to(root)
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 关卡② 音频镜像完整性
# ---------------------------------------------------------------------------
def _audio_materials_by_id(draft: dict) -> dict[str, dict]:
    """``materials.audios`` 按 id 建索引(镜像内容配对用)。"""
    return {
        str(m.get("id")): m
        for m in ((draft.get("materials") or {}).get("audios") or [])
        if isinstance(m, dict) and m.get("id")
    }


def _audio_segments(tracks: list[dict]) -> list[dict]:
    """展开音轨的段(只收 dict 段,保持轨序/段序)。"""
    return [
        s
        for t in tracks
        for s in (t.get("segments") or [])
        if isinstance(s, dict)
    ]


def _audio_content_key(segment: dict, audios_by_id: dict[str, dict]) -> tuple | None:
    """音频段的内容身份 ``(素材文件名小写, 目标起点 us, 目标时长 us)``。

    SDK 重编译会把段/素材 id 换成新 uuid,但素材路径与时间线位置不变 ——
    与 ``jianying_sdk.timeline_extractor`` 的稳定音频身份(路径主干@目标区间)
    同口径。素材解析不到或没有 ``path`` 时返回 ``None``(只能按 id 配对,
    不做模糊匹配,避免把两段不同的音频误配成一对)。
    """
    material = audios_by_id.get(str(segment.get("material_id") or ""))
    if not material:
        return None
    path = str(material.get("path") or "").strip()
    if not path:
        return None
    file_name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    target = segment.get("target_timerange") or {}

    def _us(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1

    return (file_name, _us(target.get("start")), _us(target.get("duration")))


def check_audio_mirror(zh_draft: dict, en_draft: dict) -> dict[str, Any]:
    """校验中文音频轨(含引用的 audio materials)完整镜像到英文草稿。

    与 :func:`nodes.node_12_human_add_bgm.mirror_bgm_to_en_draft` 的"按角色
    合并"语义对齐(P3b,2026-11-08):镜像成功 = 英文侧**镜像轨**的 audio 段
    集合与中文侧一致,且这些段引用的 audio materials 在英文侧都能解析到。

    两类配音轨都**不参与镜像比对**(2026-11-17 P0 起):
    - 英文配音轨 ``EN_VOICEOVER_TRACK_NAME`` —— 英文版合法特有内容(P3b);
    - 中文配音轨 ``ZH_VOICEOVER_TRACK_NAME`` —— v2 策略下"有意不镜像"
      (node_12 镜像已排除,英文草稿禁止残留由
      :func:`check_no_zh_voiceover_in_en_draft` 单独把关)。中文 VO 轨排除出
      比较集合后,中文主草稿只剩 BGM/人工音轨参与一致性比对。

    Returns:
        ``{"issues": [...], "summary": {...}}``;中文无(非配音)音频轨时无事
        可查(镜像本来就不产生内容),不算问题。
    """
    issues: list[dict[str, str]] = []
    # P3b:英文配音轨标记(权威定义 nodes/_dual_draft.py)。延迟 import:
    # draft_ops 不做包级反向依赖 nodes(nodes 侧 node_join_before_delivery
    # 正向 import 本模块),函数内取值无初始化顺序风险。
    from nodes._dual_draft import EN_VOICEOVER_TRACK_NAME, ZH_VOICEOVER_TRACK_NAME

    def _audio_tracks(draft: dict) -> list[dict]:
        return [t for t in (draft.get("tracks") or []) if isinstance(t, dict) and t.get("type") == "audio"]

    zh_tracks_all = _audio_tracks(zh_draft)
    en_tracks_all = _audio_tracks(en_draft)
    # P3b:英文配音轨不参与镜像比对;2026-11-17 P0:中文配音轨同样排除
    zh_voiceover_tracks = [t for t in zh_tracks_all if t.get("name") == ZH_VOICEOVER_TRACK_NAME]
    zh_tracks = [t for t in zh_tracks_all if t.get("name") != ZH_VOICEOVER_TRACK_NAME]
    en_voiceover_tracks = [t for t in en_tracks_all if t.get("name") == EN_VOICEOVER_TRACK_NAME]
    en_tracks = [
        t
        for t in en_tracks_all
        if t.get("name") not in (EN_VOICEOVER_TRACK_NAME, ZH_VOICEOVER_TRACK_NAME)
    ]
    summary: dict[str, Any] = {
        "zh_audio_tracks": len(zh_tracks),
        "en_audio_tracks": len(en_tracks),
        "en_voiceover_tracks": len(en_voiceover_tracks),
        "zh_voiceover_tracks": len(zh_voiceover_tracks),
        "zh_segments": sum(len(t.get("segments") or []) for t in zh_tracks),
        "en_segments": sum(len(t.get("segments") or []) for t in en_tracks),
        "matched": False,
    }
    if not zh_tracks:
        if en_tracks:
            issues.append(_issue("BGM镜像", SEV_WARNING, "-", "英文草稿有音频轨但中文主草稿没有(镜像来源缺失?)"))
            summary["matched"] = False
        else:
            # 两侧镜像轨都没有:关卡② 未加 BGM,无事可查
            # (英文侧只有配音轨时,P3b 起同样不算问题)
            summary["matched"] = True
        return {"issues": issues, "summary": summary}

    if not en_tracks:
        issues.append(_issue("BGM镜像", SEV_ERROR, "-", f"中文音频轨未镜像到英文草稿(中文 {summary['zh_segments']} 段)"))
        return {"issues": issues, "summary": summary}

    # 2026-11-23(console-4f97c7818e4c 复盘):段配对改两级口径。
    # SDK 每次编译用 uuid4 重新生成段/素材 id;delivery_qa_repair 对中英草稿各自
    # force_rebuild 后,同一条 BGM 两侧 id 必然不同,旧实现"段 id 集合相等"把
    # 内容完全一致的镜像误判为 failed(bgm 不可自动修复 → run.failed)。
    # 现在:① 段 id 相同直接配对(node_12 镜像后的常态,兼容无素材信息的旧夹具);
    # ② 余下的段按内容身份配对 ——(素材文件名, 目标起点, 目标时长),与
    # timeline_extractor 的稳定音频身份"路径主干@目标区间"同口径。
    # 镜像一致性不放宽:内容对不上的段照样报英文缺段/多段。
    zh_mats = _audio_materials_by_id(zh_draft)
    en_mats = _audio_materials_by_id(en_draft)
    zh_segs = _audio_segments(zh_tracks)
    en_segs = _audio_segments(en_tracks)

    pairs: list[tuple[dict, dict]] = []
    en_by_id: dict[str, dict] = {}
    for s in en_segs:
        if s.get("id"):
            en_by_id.setdefault(str(s["id"]), s)
    zh_left: list[dict] = []
    used_en: set[int] = set()
    for s in zh_segs:
        hit = en_by_id.get(str(s.get("id") or ""))
        if s.get("id") and hit is not None and id(hit) not in used_en:
            pairs.append((s, hit))
            used_en.add(id(hit))
        else:
            zh_left.append(s)
    en_left = [s for s in en_segs if id(s) not in used_en]

    en_pool: dict[tuple, list[dict]] = {}
    for s in en_left:
        key = _audio_content_key(s, en_mats)
        if key is not None:
            en_pool.setdefault(key, []).append(s)
    zh_unmatched: list[dict] = []
    content_matched = 0
    for s in zh_left:
        key = _audio_content_key(s, zh_mats)
        bucket = en_pool.get(key) if key is not None else None
        if bucket:
            hit = bucket.pop(0)
            pairs.append((s, hit))
            used_en.add(id(hit))
            content_matched += 1
        else:
            zh_unmatched.append(s)
    en_unmatched = [s for s in en_segs if id(s) not in used_en]

    summary["content_matched_segments"] = content_matched
    summary["matched"] = not zh_unmatched and not en_unmatched
    if not summary["matched"]:
        missing = sorted(str(s.get("id") or "?") for s in zh_unmatched)
        extra = sorted(str(s.get("id") or "?") for s in en_unmatched)
        detail = []
        if missing:
            detail.append(f"英文缺段 {missing}")
        if extra:
            detail.append(f"英文多段 {extra}")
        issues.append(_issue("BGM镜像", SEV_ERROR, "-", f"英文音频轨与中文不一致:{'; '.join(detail)}"))

    # 引用的 audio materials 必须能在英文侧解析(mirror 复制过)。
    # 配对段看英文侧段自己的 material_id(内容配对时两侧 id 本就不同);
    # 未配对的中文段沿用旧口径(中文 material id 在英文侧必须存在)。
    en_known = _material_ids(en_draft)
    zh_known = _material_ids(zh_draft)
    for zh_seg, en_seg in pairs:
        zh_mid = zh_seg.get("material_id")
        en_mid = en_seg.get("material_id")
        if zh_mid and str(zh_mid) in zh_known and not (en_mid and str(en_mid) in en_known):
            issues.append(_issue(
                "BGM镜像", SEV_ERROR, "-",
                f"英文草稿缺 audio material {en_mid or zh_mid}(镜像丢失)",
            ))
    for zh_seg in zh_unmatched:
        mid = zh_seg.get("material_id")
        if mid and str(mid) in zh_known and str(mid) not in en_known:
            issues.append(_issue("BGM镜像", SEV_ERROR, "-", f"英文草稿缺 audio material {mid}(镜像丢失)"))
    return {"issues": issues, "summary": summary}


def check_no_zh_voiceover_in_en_draft(
    en_draft: dict, policy_version: str | None
) -> list[dict[str, str]]:
    """英文草稿语言隔离检查(v2 分支的结构不变量,修订计划 §4.5-B)。

    - ``policy_version == "v2"``:英文草稿出现 ``ZH_VOICEOVER_TRACK_NAME`` 音轨
      → 每轨一条 SEV_ERROR(附 track id / 段数 / material ids,便于定位来源);
    - legacy / 无版本:返回空列表(not_applicable 语义),不追溯阻断旧任务;
      legacy 分支的残留由镜像一致性比对排除后不再误报,是否清理由人工决定。

    issue 的 ``check`` 名 "配音隔离" 经 ``DEEP_CHECK_CATEGORY`` 归入
    ``voice_language_isolation`` 类别;该类别在 :func:`build_qa_categories` 的
    gate 判定中对 v2 分支**无条件视为必需**,不受 ``required_features`` 配置关闭。
    """
    from nodes._dual_draft import EN_BRANCH_AUDIO_POLICY_V2, ZH_VOICEOVER_TRACK_NAME

    if str(policy_version or "") != EN_BRANCH_AUDIO_POLICY_V2:
        return []
    issues: list[dict[str, str]] = []
    for track in en_draft.get("tracks") or []:
        if (
            not isinstance(track, dict)
            or track.get("type") != "audio"
            or track.get("name") != ZH_VOICEOVER_TRACK_NAME
        ):
            continue
        segs = [s for s in track.get("segments") or [] if isinstance(s, dict)]
        mat_ids = sorted({str(s.get("material_id")) for s in segs if s.get("material_id")})
        issues.append(
            _issue(
                "配音隔离",
                SEV_ERROR,
                "en",
                f"英文草稿残留中文配音轨 {track.get('id')}"
                f"(segments={len(segs)}, materials={mat_ids})—— v2 分支禁止中文配音",
            )
        )
    return issues


# ---------------------------------------------------------------------------
# 阶段 6(2026-11-09 效果缺失修复):required-feature gate
# ---------------------------------------------------------------------------
#: 必需功能 10 类(计划 §7.3.G;第17期新增 text_flower)。
#: 创建台表单显式声明,缺省由 :func:`default_required_features` 按运行时能力推导。
REQUIRED_FEATURE_KEYS: tuple[str, ...] = (
    "subtitles_zh",
    "subtitles_en",
    "voiceover_zh",
    "voiceover_en",
    "bgm",
    "transitions",
    "text_animation",
    "text_flower",
    "stickers",
    "volume_fades",
)

#: QA 分类全集 = 10 类必需功能(第17期新增 text_flower)+ 恒检查但不 gate 的交付类别
#: (video_effects 不进 required:特效属"加分效果",缺资源时降级不阻断交付)。
#: voice_language_isolation(2026-11-17 P0)不在 REQUIRED_FEATURE_KEYS 里,
#: 但 v2 分支下在 gate 判定中无条件视为必需(结构不变量,不受配置关闭)。
CATEGORY_KEYS: tuple[str, ...] = REQUIRED_FEATURE_KEYS + (
    "video_effects",
    "effect_rotation",
    "duration_target",
    "covers",
    "srt",
    "draft_integrity",
    "voice_language_isolation",
)

#: 类别 → 创建台展示名(与 DELIVERY QA 明细的 check 字段中文一致)
CATEGORY_LABELS: dict[str, str] = {
    "subtitles_zh": "中文字幕",
    "subtitles_en": "英文字幕",
    "voiceover_zh": "中文配音",
    "voiceover_en": "英文配音",
    "bgm": "BGM",
    "transitions": "转场",
    "text_animation": "字幕动画",
    "text_flower": "字幕花字",
    "stickers": "贴纸",
    "volume_fades": "音量淡入淡出",
    "video_effects": "视频特效",
    "effect_rotation": "效果轮换",
    "duration_target": "目标时长",
    "covers": "封面",
    "srt": "英文字幕文件",
    "draft_integrity": "草稿结构",
    "voice_language_isolation": "配音语言隔离",
}

#: 深度 QA issue 的 check 文本 → category(尾链/交付物 issue 在节点侧自带 category)
DEEP_CHECK_CATEGORY: dict[str, str] = {
    "字幕文本": "subtitles",  # 按issue draft 标签再细分 zh/en
    "字幕一致": "subtitles",
    "BGM镜像": "bgm",
    "配音隔离": "voice_language_isolation",
    "双文件": "draft_integrity",
    "草稿元数据": "draft_integrity",
    "根索引": "draft_integrity",
    "目录": "draft_integrity",
    "视频轨": "draft_integrity",
    "素材引用": "draft_integrity",
    "花字结构": "draft_integrity",
    "素材路径": "draft_integrity",
    "素材裁切": "draft_integrity",
    "素材比例": "draft_integrity",
    "模糊特效": "video_effects",
}

#: 类别状态(passed=通过;failed=阻断级;degraded=降级,required 时阻断;
#: not_applicable=该类别本次运行不适用,永不阻断)
CAT_PASSED = "passed"
CAT_FAILED = "failed"
CAT_DEGRADED = "degraded"
CAT_NOT_APPLICABLE = "not_applicable"


def default_required_features() -> dict[str, bool]:
    """按运行时能力推导的必需功能默认集(无显式 ``required_features`` 时用)。

    推导原则(计划 §7.1 原则 6"按用户配置区分必需能力"):
    - 字幕/转场/动画/淡入淡出 = 阶段 1-5 已承诺能力,默认必选
      (单镜头转场、无旁白字幕等由 QA 判 not_applicable,不会误伤);
    - 配音 = ``TTS_BACKEND`` 为真实后端(``firered`` / ``jianying``,与
      ``nodes/storyline/_tts_adapter.py`` 生产门禁同口径)时默认必选 ——
      stub 环境不默认阻断联调,但表单显式勾选后 stub 即 degraded 阻断
      (「stub 不冒充成功」);2026-11-14 起 jianying(剪映朗读音色 SAMI
      云端)为生产默认后端(console-50cd4c6af941:FireRed :8010 本机从未
      部署导致交付阻断);
    - BGM = 关卡② 人工可选,默认不阻断;贴纸 = 资源 ID 未实机回填
      (fail-closed 降级),默认不阻断;
    - 花字(第17期) = 开关开启但无可用资源时至少记录 degraded,但仅在表单
      显式 required 时阻断交付(缺省 False,避免资源池维护/新机器下拉红)。
    """
    tts_backend = str(os.environ.get("TTS_BACKEND", "") or "").strip().lower()
    voiceover_required = tts_backend in ("firered", "jianying")
    return {
        "subtitles_zh": True,
        "subtitles_en": True,
        "voiceover_zh": voiceover_required,
        "voiceover_en": voiceover_required,
        "bgm": False,
        "transitions": True,
        "text_animation": True,
        "text_flower": False,
        "stickers": False,
        "volume_fades": True,
    }


def text_animation_resources_available(
    cache_root: str | os.PathLike[str] | None = None,
) -> bool:
    """本机是否有「verified + 本地缓存目录存在」的入场/出场字幕动画资源。

    第18期(2026-12-22)架构收敛:``text_animation`` 只在资源真正可用时才要求 ——
    否则「选不到资源就跳过」与「被列为必需」会互相矛盾,把交付拖到最后一关
    阻断(console-3a7d66ab5c63)。与 node_10 选取守卫同口径:verified 为主、
    ``Cache/effect/<effect_id>/<md5>`` 存在为辅,只看 selector 消费的 intro/outro。
    """
    import config as _config
    from jy_common.native_fx import text_animation_cache_available

    root = cache_root if cache_root is not None else getattr(_config, "JIANYING_CACHE_ROOT", "")
    if not root:
        return False
    lib_path = (
        Path(__file__).resolve().parent.parent
        / "templates"
        / "text_resource_library.json"
    )
    try:
        lib = json.loads(lib_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    for section in ("intro", "outro"):
        for row in lib.get(section) or []:
            if not isinstance(row, dict):
                continue
            if not row.get("is_vip") or not row.get("verified"):
                continue
            if text_animation_cache_available(row, root):
                return True
    return False


def text_flower_resource_summary(
    cache_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """只读盘点花字资源池(第19期:区分「无可用资源」与「上游未计划」)。

    与 ``nodes._text_flower._pick_flower`` 同口径:只有 ``flower_entry_status``
    返回 ``ready``(verified + 剪映客户端缓存 + manifest 校验通过)才算可用。
    """
    import config as _config
    from nodes._text_flower import flower_entry_status

    root = cache_root if cache_root is not None else getattr(
        _config, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", ""
    )
    lib_path = (
        Path(__file__).resolve().parent.parent
        / "templates"
        / "text_flower_resource_library.json"
    )
    try:
        raw = json.loads(lib_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"total": 0, "verified": 0, "ready": 0, "available": False}
    rows = raw.get("flowers") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        rows = []
    total = len(rows)
    verified = sum(1 for r in rows if isinstance(r, dict) and r.get("verified"))
    ready = sum(
        1
        for r in rows
        if isinstance(r, dict) and flower_entry_status(r, root) == "ready"
    )
    return {"total": total, "verified": verified, "ready": ready, "available": ready > 0}


def resolve_required_features(state: dict[str, Any]) -> dict[str, bool]:
    """解析本次运行的必需功能集:显式声明覆盖推导默认,键之外忽略。"""
    resolved = default_required_features()
    raw = state.get("required_features")
    if isinstance(raw, dict):
        for key in REQUIRED_FEATURE_KEYS:
            value = raw.get(key)
            if isinstance(value, bool):
                resolved[key] = value
    return resolved


def _is_our_fx_material(material_id: str) -> bool:
    """是否我方确定性 id 的效果素材(人工/剪映原生条目是 uuid,不受影响)。"""
    return material_id.startswith(("transition-", "vfx-", "sticker-", "text-anim-"))


def check_resource_ids(draft: dict, tag: str) -> list[dict[str, str]]:
    """我方 FX 素材的 ``resource_id`` 必须是真实 19 位剪映资源 ID。

    背景(计划 §7.3.D):占位 resource_id 写进草稿,剪映加载不到该资源 ——
    node_11 已对贴纸 fail-closed,本检查对转场/特效/动画兜底(资源库回填
    错误、模板被改坏时 QA 必须暴露,而不是静默写入废资源)。
    ``audio_fades`` 是原生结构不是资源条目(无 resource_id),不查。
    """
    from jy_common.native_fx import is_19_digit_resource_id

    issues: list[dict[str, str]] = []
    materials = draft.get("materials") or {}
    for bucket in ("transitions", "video_effects", "stickers", "material_animations"):
        for m in materials.get(bucket) or []:
            if not isinstance(m, dict):
                continue
            material_id = str(m.get("id") or "")
            if not _is_our_fx_material(material_id):
                continue
            resource_id = m.get("resource_id")
            if resource_id is None:
                # 键缺失:测试夹具/旧形态素材;真实构造器(native_fx)总是写该键,
                # 不在此列 —— QA 抓"存在但非法"(空串/PLACEHOLDER/非 19 位)。
                continue
            if not is_19_digit_resource_id(resource_id):
                issues.append(_issue(
                    "资源ID", SEV_ERROR, tag,
                    f"{bucket}#{material_id} resource_id 非法(占位或非 19 位): {resource_id!r}",
                ))
    return issues


def _our_text_ids(draft: dict | None, prefix: str) -> list[str]:
    if not draft:
        return []
    return [
        str(m.get("id"))
        for m in ((draft.get("materials") or {}).get("texts") or [])
        if isinstance(m, dict) and str(m.get("id")).startswith(prefix)
    ]


def _load_compiled_spec(draft_dir: str | None):
    """读草稿目录 spec sidecar;仅当编译回执为成功态(compiled/skipped_fingerprint)返回 spec。

    Returns:
        DraftBuildSpec;``None`` = 无目录/无 spec/读取失败/编译未成功(调用方
        回退 legacy 前缀口径,防止未编译稿被误放行)。
    """
    if not draft_dir:
        return None
    try:
        from nodes._draft_build_spec import load_build_spec

        spec = load_build_spec(Path(draft_dir))
    except Exception:
        return None
    if spec is None:
        return None
    status = str((spec.compile.last_result or {}).get("status") or "")
    if status not in ("compiled", "skipped_fingerprint"):
        return None
    return spec


def _sdk_compiled_subtitle_count(draft_dir: str | None) -> int | None:
    """SDK 编译稿(2026-11-22 链转正)的字幕计数。

    SDK 编译稿的文本 material id 是 uuid,``text-zh-`` 前缀计数恒 0;此处改读
    草稿目录 spec sidecar 的编译回执 —— 只有 SDK 真正编译过(``compiled`` /
    ``skipped_fingerprint``)才认 spec.subtitles 数,防止 legacy 稿被误放行。

    Returns:
        spec 已规划字幕数;``None`` = 非编译稿/无 spec/读取失败(调用方走
        legacy 前缀口径)。
    """
    spec = _load_compiled_spec(draft_dir)
    if spec is None:
        return None
    return len(spec.subtitles or [])


def _text_animation_state_from_spec(
    draft_dir: str | None,
) -> tuple[int, int, list[dict[str, Any]]] | None:
    """编译稿字幕动画口径(2026-11-22 补):读 spec sidecar 装饰计划与编译降级。

    编译稿文本 material id 是 uuid、动画素材落 ``material_animations``(vendor
    script_material;E2 实测 key 名,旧注释误写 materials.animations),
    legacy 的"前缀 id + material_animations 绑定"双口径均失效
    —— 改以 spec 为准:动画条目数 / 字幕计划数 / ``kind=text_animation`` 降级项。

    Returns:
        (planned_animations, planned_subtitles, degraded_entries);
        ``None`` = 非编译稿/无 spec/读取失败(调用方回退 legacy 口径)。

    第17期:QA 新逻辑改走 :func:`_text_decoration_state` +
    :func:`_text_decoration_draft_facts`(计划/应用/降级/草稿素材四方对账),
    本函数保留兼容旧调用方。
    """
    spec = _load_compiled_spec(draft_dir)
    if spec is None:
        return None
    decorations = list(spec.text_decorations or [])
    planned_anim = sum(len(d.animations or []) for d in decorations)
    degraded = [
        d
        for d in ((spec.compile.last_result or {}).get("degradations") or [])
        if isinstance(d, dict) and str(d.get("kind")) == "text_animation"
    ]
    return planned_anim, len(spec.subtitles or []), degraded


def _compile_digest(draft_dir: str | None) -> dict[str, Any] | None:
    """G2(2026-12):编译回执摘要 —— 让 QA 看见"计划 N 项、实际应用 M 项、降级 K 项"。

    仅编译成功态返回 dict(复用 :func:`_load_compiled_spec` 的成功态判据);
    无 spec / 编译未成功 → ``None``,QA 维持现状口径。字段:
      - ``applied``:来自 ``last_result.counts`` 的 ``*_applied``;
      - ``planned``:来自 spec 各效果段的条目数;
      - ``degraded_by_kind``:``last_result.degradations`` 按 ``kind`` 计数。
    本函数只读、不算 gate、不造 issue —— 可见性不阻断交付(§4.3)。
    """
    spec = _load_compiled_spec(draft_dir)
    if spec is None:
        return None
    last = spec.compile.last_result or {}
    counts = last.get("counts") or {}
    degradations = last.get("degradations") or []
    by_kind: dict[str, int] = {}
    for entry in degradations:
        if isinstance(entry, dict):
            kind = str(entry.get("kind") or "unknown")
            by_kind[kind] = by_kind.get(kind, 0) + 1
    decos = list(spec.text_decorations or [])
    return {
        "applied": {
            "transitions": int(counts.get("transitions_applied") or 0),
            "video_effects": int(counts.get("video_effects_applied") or 0),
            "video_animations": int(counts.get("video_animations_applied") or 0),
            "stickers": int(counts.get("stickers_applied") or 0),
            "text_decorations": int(counts.get("text_decorations_applied") or 0),
            # 第17期:文本装饰分类计数(旧回执缺键按 0,QA 按计划/降级对账)
            "animations": int(counts.get("animations_applied") or 0),
            "flowers": int(counts.get("flowers_applied") or 0),
            "bubbles": int(counts.get("bubbles_applied") or 0),
        },
        "planned": {
            "transitions": len(spec.transitions or []),
            "video_effects": len(spec.video_effects or []),
            "video_animations": len(spec.video_animations or []),
            "stickers": len(spec.stickers or []),
            "animations": sum(len(d.animations or []) for d in decos),
            "flowers": sum(1 for d in decos if d.text_effect is not None),
            "bubbles": sum(1 for d in decos if d.text_bubble is not None),
        },
        "degraded_by_kind": by_kind,
    }


def _text_decoration_state(draft_dir: str | None) -> dict[str, Any] | None:
    """编译稿文本装饰预期/回执状态(第17期 QA 对账用;仅编译成功态返回)。"""
    spec = _load_compiled_spec(draft_dir)
    if spec is None:
        return None
    decos = list(spec.text_decorations or [])
    last = spec.compile.last_result or {}
    counts = last.get("counts") or {}
    degradations = [d for d in (last.get("degradations") or []) if isinstance(d, dict)]
    anim_degs = [d for d in degradations if str(d.get("kind")) == "text_animation"]
    flower_degs = [d for d in degradations if str(d.get("kind")) == "text_flower"]
    planned_flower_ids = sorted(
        {
            str(d.text_effect.effect_id)
            for d in decos
            if d.text_effect is not None and str(d.text_effect.effect_id)
        }
    )
    return {
        "planned_subtitles": len(spec.subtitles or []),
        "planned_animations": sum(len(d.animations or []) for d in decos),
        "planned_flowers": sum(1 for d in decos if d.text_effect is not None),
        "planned_flower_ids": planned_flower_ids,
        "animations_applied": int(counts.get("animations_applied") or 0),
        "flowers_applied": int(counts.get("flowers_applied") or 0),
        "text_decorations_applied": int(counts.get("text_decorations_applied") or 0),
        "animation_degradations": anim_degs,
        "flower_degradations": flower_degs,
    }


def is_pipeline_owned_flower(
    role: str, effect_id: str, planned_flower_ids: set[str] | frozenset[str] | None
) -> bool:
    """判断花字素材是否为本流水线产出(第17期待办 P1:抽取为共享纯函数)。

    规则:``autovideo_role`` 显式标记为 ``text-flower``,或 ``effect_id`` 命中本次
    spec 计划的花字 ID 集合;两者皆否则视为手工/未归属花字。

    本函数被 :mod:`web.jianying_content_service`(Web 侧只读同步的归属判定)与
    本模块 :func:`_text_decoration_draft_facts`(QA 侧流水线花字识别)共同调用,
    避免同一条"是否判定为我方花字"规则在两处各自重写、后续维护期漂移。
    """
    planned = planned_flower_ids or frozenset()
    return role == "text-flower" or effect_id in planned


def _text_decoration_draft_facts(
    draft: dict | None,
    planned_flower_ids: list[str] | None = None,
) -> dict[str, Any]:
    """草稿侧文本装饰事实(素材是否存在/被文本轨段引用/refs 是否悬空)。

    我方花字识别:私有 ``autovideo_role=text-flower`` 标记,或 effect_id 属于
    本任务 spec 计划 ID;纯 GUI 手工花字(无计划、无标记)不计入"流水线已应用"。
    """
    draft = draft or {}
    planned = {str(x) for x in (planned_flower_ids or []) if str(x)}
    materials = draft.get("materials") or {}
    all_ids = _material_ids(draft)
    effects = [
        e for e in (materials.get("effects") or [])
        if isinstance(e, dict) and str(e.get("type") or "") == "text_effect"
    ]
    our_flowers = [
        e for e in effects
        if is_pipeline_owned_flower(str(e.get("autovideo_role") or ""), str(e.get("effect_id") or ""), planned)
    ]
    anim_materials = {
        str(am.get("id")): am
        for am in (materials.get("material_animations") or [])
        if isinstance(am, dict) and am.get("id")
    }
    refs_all: list[str] = []
    for track in draft.get("tracks") or []:
        if not isinstance(track, dict):
            continue
        for seg in track.get("segments") or []:
            if isinstance(seg, dict):
                refs_all.extend(str(r) for r in (seg.get("extra_material_refs") or []))
    ref_set = set(refs_all)
    referenced_flowers = [e for e in our_flowers if str(e.get("id") or "") in ref_set]
    orphan_flowers = [e for e in our_flowers if str(e.get("id") or "") not in ref_set]
    referenced_flower_effect_ids = sorted(
        {str(e.get("effect_id") or "") for e in referenced_flowers if e.get("effect_id")}
    )
    referenced_anim_ids = [aid for aid in anim_materials if aid in ref_set]
    referenced_anim_entries = sum(
        len(anim_materials[aid].get("animations") or []) for aid in referenced_anim_ids
    )
    orphan_anim_ids = sorted(aid for aid in anim_materials if aid not in ref_set)
    missing_refs = sum(1 for ref in refs_all if ref and ref not in all_ids)
    return {
        "our_flower_materials": len(our_flowers),
        "referenced_flower_materials": len(referenced_flowers),
        "referenced_flower_effect_ids": referenced_flower_effect_ids,
        "missing_planned_flower_ids": sorted(planned - set(referenced_flower_effect_ids)),
        "orphan_flower_ids": sorted(str(e.get("id")) for e in orphan_flowers if e.get("id")),
        "referenced_animation_materials": len(referenced_anim_ids),
        "referenced_animation_entries": referenced_anim_entries,
        "orphan_animation_ids": orphan_anim_ids,
        "missing_refs": missing_refs,
    }


def _bgm_segment_count(draft: dict | None) -> int:
    """非配音音轨的段数(0 = 关卡② 未加 BGM / 镜像缺失)。"""
    if not draft:
        return 0
    from nodes.node_13_adjust_volume import is_voiceover_track

    return sum(
        len(track.get("segments") or [])
        for track in (draft.get("tracks") or [])
        if isinstance(track, dict) and track.get("type") == "audio" and not is_voiceover_track(track)
    )


def _video_segment_count(draft: dict | None) -> int:
    if not draft:
        return 0
    return sum(
        len(track.get("segments") or [])
        for track in (draft.get("tracks") or [])
        if isinstance(track, dict) and track.get("type") == "video"
    )


def _category(
    status: str,
    issues: list[dict[str, str]],
    counts: dict[str, Any] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"status": status, "issues": issues}
    if counts:
        out["counts"] = counts
    if note:
        out["note"] = note
    return out


def _state_has_narration(state: dict[str, Any]) -> bool:
    """任务是否实际有中文旁白(2026-12-24,§8.4 摘要缺失判定用)。

    ``voiceover_summary`` 缺失时不能直接当"无旁白":还要看中文字幕段、
    中文脚本 artifact 的 ``group_scripts`` 是否有非空 narration。
    """
    if state.get("voiceover_summary"):
        return True
    if state.get("subtitle_segments_zh"):
        return True
    raw = state.get("storyline_script_artifact")
    if raw:
        try:
            doc = json.loads(Path(str(raw)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict):
            for g in doc.get("group_scripts") or []:
                if isinstance(g, dict) and str(g.get("narration") or "").strip():
                    return True
    return False


def _zh_voiceover_track_problems(
    draft: dict[str, Any] | None, written: int
) -> list[str]:
    """中文配音轨与摘要的一致性/可解析性检查(仅当草稿存在我方配音轨时执行)。

    2026-12-24(§8.4-6):段数与 summary.written 一致、段引用的 audio 素材可解析、
    音频文件存在且素材时长 > 0。草稿里没有我方配音轨时返回空(由 written/
    not_written 计数负责判定,不重复报错)。
    """
    if not isinstance(draft, dict):
        return []
    track = None
    for t in draft.get("tracks") or []:
        if not isinstance(t, dict) or t.get("type") != "audio":
            continue
        if t.get("id") == "track-audio-zh-voiceover" or t.get("name") == "Voiceover_zh":
            track = t
            break
    if track is None:
        return []
    problems: list[str] = []
    segs = [s for s in track.get("segments") or [] if isinstance(s, dict)]
    if written > 0 and len(segs) != written:
        problems.append(f"中文配音轨段数({len(segs)})与摘要 written({written})不一致")
    audios = {
        str(a.get("id") or ""): a
        for a in (draft.get("materials") or {}).get("audios") or []
        if isinstance(a, dict)
    }
    for seg in segs:
        mid = str(seg.get("material_id") or "")
        mat = audios.get(mid)
        if mat is None:
            problems.append(f"中文配音段 {seg.get('id', '?')} 引用的素材 {mid!r} 不存在")
            continue
        path = str(mat.get("path") or "")
        if (
            path
            and not path.startswith(("http://", "https://", "file://"))
            and not Path(path).is_file()
        ):
            problems.append(f"中文配音素材 {mid} 的音频文件不存在: {path}")
        try:
            duration = int(mat.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        if duration <= 0:
            problems.append(f"中文配音素材 {mid} 时长为 0")
    return problems


def _voiceover_issue_detail(
    summary: dict[str, Any], written: int, expected: int, not_written: int
) -> str:
    """中文配音未完整落稿的 issue 文本:区分阶段并指出具体段 ID(§8.4-7)。"""
    parts: list[str] = []
    tts_failed = int(summary.get("tts_failed") or 0)
    invalid_audio = int(summary.get("invalid_audio") or 0)
    placement_failed = int(summary.get("placement_failed") or 0)
    legacy_failed = int(summary.get("failed") or 0)
    if tts_failed:
        parts.append(f"TTS 合成失败 {tts_failed} 段")
    if invalid_audio:
        parts.append(f"WAV 校验失败 {invalid_audio} 段")
    if placement_failed:
        parts.append(f"草稿落盘失败 {placement_failed} 段")
    if not parts and legacy_failed:
        parts.append(f"未写入草稿 {legacy_failed} 段")
    seg_texts: list[str] = []
    segs = summary.get("failed_segments")
    if isinstance(segs, list):
        for seg in segs[:10]:
            if not isinstance(seg, dict):
                continue
            vid = str(seg.get("voiceover_id") or "?")
            stage = str(seg.get("stage") or "?")
            ftype = str(seg.get("failure_type") or "")
            code = seg.get("provider_code")
            extra = f"{ftype}:{code}" if code else ftype
            seg_texts.append(f"{vid}[{stage}/{extra}]" if extra else f"{vid}[{stage}]")
    detail = f"中文配音未完整落稿:{written}/{expected} 段写入,{not_written} 段未写入"
    if parts:
        detail += "(" + ",".join(parts) + ")"
    if seg_texts:
        detail += ";失败段:" + ",".join(seg_texts)
    return detail


def build_qa_categories(
    state: dict[str, Any],
    zh_draft: dict | None,
    en_draft: dict | None,
    deep_issues: list[dict[str, str]],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]], bool]:
    """按类别聚合 QA 结果并生成类别专属判定(阶段 6 required-feature gate)。

    Args:
        state: 工作流 state(读 voiceover_summary/tts_issue/sticker_summary
            等摘要;2026-11-12 修正:实现从不读 fx_summary,原文档字符串为
            注释失真 —— noop 治理阶段5批0)。
        zh_draft / en_draft: 两份草稿 dict(不可得时 None)。
        deep_issues: 深度 QA(draft_integrity)+ 尾链的结构化 issue,
            每条已带 ``category`` 键(节点侧写入)。

    Returns:
        ``(categories, new_issues, gate_failed)``;``new_issues`` 是类别判定
        **新产生**的 issue(如"有旁白但字幕未写入",已挂进对应类别的
        ``issues``),调用方并入事件明细与 ``join_qa_report.error_texts``;``gate_failed``
        = 任一 required 类别处于 failed/degraded。每类
        ``{"status", "issues", "counts"?, "note"?, "required"}``。
    """
    categories: dict[str, dict[str, Any]] = {key: {"status": CAT_PASSED, "issues": []} for key in CATEGORY_KEYS}
    new_issues: list[dict[str, str]] = []

    # 1) 深度/尾链 issue 按 category 归桶(severity=error 即 failed)
    for issue in deep_issues:
        cat = issue.get("category")
        if cat in categories:
            categories[cat]["issues"].append(issue)
            if issue.get("severity") == SEV_ERROR:
                categories[cat]["status"] = CAT_FAILED

    def _status_of(cat: str) -> str:
        return categories[cat]["status"]

    def _append_issue(cat: str, check: str, detail: str, *, severity: str = SEV_ERROR, draft: str = "-") -> dict[str, str]:
        issue = {"check": check, "severity": severity, "draft": draft, "detail": detail, "category": cat}
        categories[cat]["issues"].append(issue)
        new_issues.append(issue)
        if severity == SEV_ERROR or _status_of(cat) == CAT_PASSED:
            categories[cat]["status"] = CAT_FAILED if severity == SEV_ERROR else CAT_DEGRADED
        return issue

    required = resolve_required_features(state)
    en_checked = bool(state.get("draft_dir_en_branch"))

    # G2(2026-12):编译降级摘要(可见性,不 gate)。只读中文主草稿 spec;
    # 英文分支为 fork 快照,计划与降级同型,不重复并表。
    zh_draft_dir = str(Path(state["draft_path"]).parent) if state.get("draft_path") else None
    compile_digest = _compile_digest(zh_draft_dir)

    def _merge_compile_counts(
        key: str, applied_field: str, planned_field: str, degr_kinds: tuple[str, ...]
    ) -> None:
        """把 digest 的 applied/planned/降级并入类别 counts,降级写 note。

        用独立的 ``compile_degraded`` 键,不与 stickers 的 node_11 ``degraded``
        口径冲突(S4)。只加字段,不改 status/gate_failed(§4.3)。
        """
        if compile_digest is None:
            return
        counts = categories[key].setdefault("counts", {})
        counts["applied"] = compile_digest["applied"].get(applied_field, 0)
        counts["planned"] = compile_digest["planned"].get(planned_field, 0)
        counts["compile_degraded"] = sum(
            compile_digest["degraded_by_kind"].get(k, 0) for k in degr_kinds
        )
        counts["source"] = "sdk_compile"
        if counts["compile_degraded"]:
            categories[key]["note"] = (
                f"编译降级 {counts['compile_degraded']} 项"
                "(详见 spec.compile.last_result.degradations)"
            )

    # 2) subtitles_zh:有旁白产物却无我方中文字幕 = node_08 该写没写。
    #    2026-11-22 SDK 链转正:编译稿文本 material id 是 uuid,前缀计数恒 0;
    #    此时改读草稿目录 spec sidecar 的编译回执(_sdk_compiled_subtitle_count)。
    zh_texts = _our_text_ids(zh_draft, "text-zh-")
    has_narration = bool(state.get("voiceover_summary")) or bool(state.get("subtitle_segments_zh"))
    if zh_texts:
        if _status_of("subtitles_zh") == CAT_PASSED:
            categories["subtitles_zh"]["status"] = CAT_PASSED
        categories["subtitles_zh"]["counts"] = {"texts": len(zh_texts)}
    elif (sdk_zh_count := _sdk_compiled_subtitle_count(zh_draft_dir)) is not None:
        if sdk_zh_count:
            if _status_of("subtitles_zh") == CAT_PASSED:
                categories["subtitles_zh"]["status"] = CAT_PASSED
            categories["subtitles_zh"]["counts"] = {"texts": sdk_zh_count, "source": "sdk_compile"}
        elif has_narration:
            _append_issue("subtitles_zh", "中文字幕", "SDK 编译稿 spec 字幕为 0 但有旁白产物(node_08 发射缺失?)")
        else:
            categories["subtitles_zh"]["status"] = CAT_NOT_APPLICABLE
            categories["subtitles_zh"]["note"] = "无旁白产物"
    elif has_narration:
        _append_issue("subtitles_zh", "中文字幕", "有旁白产物但中文草稿无我方字幕(node_08 未写入?)")
    else:
        categories["subtitles_zh"]["status"] = CAT_NOT_APPLICABLE
        categories["subtitles_zh"]["note"] = "无旁白产物"

    # 3) subtitles_en:英文分支存在且中文侧有字幕时,英文侧必须有字幕;
    #    且翻译状态必须 real(2026-11-17 P1:stub/failed 不冒充可交付英文字幕)
    en_texts = _our_text_ids(en_draft, "text-en-")
    translation_status = str(state.get("subtitle_translation_status") or "")
    if not en_checked:
        categories["subtitles_en"]["status"] = CAT_NOT_APPLICABLE
        categories["subtitles_en"]["note"] = "英文分支未生成"
    elif translation_status in ("stub", "failed"):
        _append_issue(
            "subtitles_en", "英文字幕",
            f"英文字幕翻译状态非真实({translation_status},translator="
            f"{state.get('subtitle_translator_id') or 'unknown'}):stub 不冒充成功",
        )
    elif en_texts:
        categories["subtitles_en"]["counts"] = {"texts": len(en_texts)}
    elif (sdk_en_count := _sdk_compiled_subtitle_count(state.get("draft_dir_en_branch"))) is not None:
        if sdk_en_count:
            if _status_of("subtitles_en") == CAT_PASSED:
                categories["subtitles_en"]["status"] = CAT_PASSED
            categories["subtitles_en"]["counts"] = {"texts": sdk_en_count, "source": "sdk_compile"}
        elif zh_texts:
            _append_issue("subtitles_en", "英文字幕", "SDK 编译稿 spec 英文字幕为 0 但中文侧有字幕(node_16a/08b 发射缺失?)")
        else:
            categories["subtitles_en"]["status"] = CAT_NOT_APPLICABLE
            categories["subtitles_en"]["note"] = "无中文字幕来源"
    elif zh_texts:
        _append_issue("subtitles_en", "英文字幕", "中文侧有字幕但英文分支无我方英文字幕(node_16a/08b 链降级?)")
    else:
        categories["subtitles_en"]["status"] = CAT_NOT_APPLICABLE
        categories["subtitles_en"]["note"] = "无中文字幕来源"

    # 4) voiceover_zh(2026-12-24 console-504dca0ee0f4 修复 §8.4):
    #    - 只有确实没有旁白才可 not_applicable;有旁白且 required 但摘要缺失 → failed;
    #    - written < expected 或 tts_failed > 0 → failed/degraded(不再只看 written==0);
    #    - stub 一律 degraded(不冒充成功),required 时由 gate 阻断。
    vo_summary = state.get("voiceover_summary") or {}
    has_zh_narration = _state_has_narration(state)
    required_vo = bool(required.get("voiceover_zh"))
    if not has_zh_narration:
        categories["voiceover_zh"]["status"] = CAT_NOT_APPLICABLE
        categories["voiceover_zh"]["note"] = "无旁白产物"
    elif not vo_summary:
        if required_vo:
            _append_issue(
                "voiceover_zh", "中文配音",
                "有旁白且中文配音必需,但 voiceover_summary 缺失"
                "(配音未生成或产物读取失败)",
            )
        else:
            categories["voiceover_zh"]["status"] = CAT_DEGRADED
            categories["voiceover_zh"]["note"] = (
                "有旁白但未生成配音(voiceover_summary 缺失)"
            )
    else:
        provider = str(vo_summary.get("provider") or "")
        stub_count = int(vo_summary.get("stub_count") or 0)
        written = int(vo_summary.get("written") or 0)
        failed_count = int(vo_summary.get("failed") or 0)
        tts_failed = int(vo_summary.get("tts_failed") or 0)
        expected = int(vo_summary.get("expected", vo_summary.get("total", 0)) or 0)
        if expected <= 0:
            # 旧摘要无 expected/total:按 written + failed 还原预期段数
            expected = written + failed_count if (written + failed_count) > 0 else written
        not_written = max(expected - written, 0)
        categories["voiceover_zh"]["counts"] = {
            "provider": provider,
            "written": written,
            "expected": expected,
            "not_written": not_written,
            "stub": stub_count,
            "failed": failed_count,
            "tts_failed": tts_failed,
            "invalid_audio": int(vo_summary.get("invalid_audio") or 0),
            "placement_failed": int(vo_summary.get("placement_failed") or 0),
        }
        if stub_count > 0 or provider == "stub":
            _append_issue(
                "voiceover_zh", "中文配音",
                f"配音含静音 Stub({stub_count} 段,provider={provider or 'stub'}):不是真实语音",
                severity=SEV_WARNING,
            )
        if expected == 0 and has_zh_narration and written == 0:
            _append_issue(
                "voiceover_zh", "中文配音",
                "有旁白但中文配音摘要缺少预期段数且写入 0 段"
                "(voiceover.json 可能为空或读取失败)",
            )
        elif not_written > 0 or tts_failed > 0:
            _append_issue(
                "voiceover_zh", "中文配音",
                _voiceover_issue_detail(vo_summary, written, expected, not_written),
            )
        elif written == 0 and failed_count > 0:
            _append_issue(
                "voiceover_zh", "中文配音",
                f"中文配音未写入草稿({failed_count} 段未落稿)",
            )
        for problem in _zh_voiceover_track_problems(zh_draft, written):
            _append_issue("voiceover_zh", "中文配音", problem)

    # 5) voiceover_en:empty_text=无英文文本(n/a);其它 tts_issue=failed
    #    (2026-11-10 修复:node_17 实际写 ``"empty_text: ..."`` 带后缀串,
    #    全等比较曾把该 n/a 情形误判成 failed —— 改前缀匹配。)
    tts_issue = str(state.get("tts_issue") or "")
    if not en_checked:
        categories["voiceover_en"]["status"] = CAT_NOT_APPLICABLE
        categories["voiceover_en"]["note"] = "英文分支未生成"
    elif tts_issue.startswith("empty_text"):
        categories["voiceover_en"]["status"] = CAT_NOT_APPLICABLE
        categories["voiceover_en"]["note"] = "无英文字幕文本"
    elif tts_issue:
        _append_issue("voiceover_en", "英文配音", f"英文 TTS 失败: {tts_issue}")

    # 6) bgm:required 而无 BGM 轨 = failed(操作员未加);有轨时引用/fade 走 issue
    bgm_segments = _bgm_segment_count(zh_draft)
    categories["bgm"]["counts"] = {"bgm_segments": bgm_segments}
    if bgm_segments == 0 and _status_of("bgm") == CAT_PASSED:
        if required.get("bgm"):
            _append_issue("bgm", "BGM", "必需 BGM 但草稿无 BGM 音轨(关卡② 未添加?)")
        else:
            categories["bgm"]["status"] = CAT_NOT_APPLICABLE
            categories["bgm"]["note"] = "关卡② 未添加 BGM"

    # 7) transitions:单镜头(≤1 视频段)= not_applicable
    video_segments = _video_segment_count(zh_draft)
    categories["transitions"]["counts"] = {"video_segments": video_segments}
    # P1 修复(20261117):未要求转场的多镜头草稿也归 n/a(与 stickers/bgm
    # 同型)—— 尾链「转场缺失」issue 已按 required 闸门跳过,类别兜底不再被
    # 抢先污染,效果落盘不因未勾选的功能变红。
    if _status_of("transitions") == CAT_PASSED and (
        video_segments <= 1 or not required.get("transitions")
    ):
        categories["transitions"]["status"] = CAT_NOT_APPLICABLE
        categories["transitions"]["note"] = (
            "单镜头无剪辑边界" if video_segments <= 1 else "未要求转场"
        )
    # G2:编译期转场降级(个别边界 SDK 拒绝/越界)并入 counts+note,不改状态
    _merge_compile_counts("transitions", "transitions", "transitions", ("transition",))
    # G1(D1=A):转场 counts 拆 native(原生)/ai(AI 片段满足的转场),不改状态
    trans_spec = _load_compiled_spec(zh_draft_dir)
    if trans_spec is not None:
        tr_counts = categories["transitions"].setdefault("counts", {})
        tr_counts["native"] = len(trans_spec.transitions or [])
        tr_counts["ai"] = sum(
            1 for c in (trans_spec.timeline.clips or [])
            if getattr(c, "role", None) == "ai_transition"
        )

    # G2:video_effects 小块(特效恒可选不进 gate)——把编译期特效降级并入 counts+note
    _merge_compile_counts("video_effects", "video_effects", "video_effects", ("video_effect",))

    # 8) text_animation + text_flower(第17期):SDK 编译稿以 spec 装饰计划 +
    #    编译回执 + 草稿素材/refs 三方对账:
    #    - 计划降级逐条 issue;
    #    - 动画被要求但 planned_animations=0 → degraded(required 时阻断);
    #      未要求动画且无计划 → n/a(不误报);
    #    - 花字开关开启但无花字计划 → 至少 degraded(不伪装已应用);
    #      显式 required 花字但无计划/计划缺失素材/refs 缺失 → 失败;
    #    - 计划/应用/降级不一致、花字/动画素材存在但未被文本轨段引用 → issue。
    if not zh_texts and not en_texts:
        td_states: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        for lang, ddir, draft_obj in (
            ("zh", zh_draft_dir, zh_draft),
            ("en", state.get("draft_dir_en_branch"), en_draft),
        ):
            st = _text_decoration_state(ddir)
            if st is not None:
                td_states.append(
                    (lang, st, _text_decoration_draft_facts(draft_obj, st["planned_flower_ids"]))
                )
        if td_states:
            total_subs = sum(st["planned_subtitles"] for _l, st, _f in td_states)
            planned_anim = sum(st["planned_animations"] for _l, st, _f in td_states)
            applied_anim = sum(st["animations_applied"] for _l, st, _f in td_states)
            anim_deg_count = sum(
                len(st["animation_degradations"]) for _l, st, _f in td_states
            )
            categories["text_animation"]["counts"] = {
                "planned_animations": planned_anim,
                "planned_subtitles": total_subs,
                "animations_applied": applied_anim,
                "degraded": anim_deg_count,
                "source": "sdk_compile",
            }
            if total_subs == 0:
                if _status_of("text_animation") == CAT_PASSED:
                    categories["text_animation"]["status"] = CAT_NOT_APPLICABLE
                    categories["text_animation"]["note"] = "spec 无字幕计划"
            else:
                anim_deg_issues = 0
                for lang, st, _facts in td_states:
                    for entry in st["animation_degradations"]:
                        _append_issue(
                            "text_animation",
                            "字幕动画",
                            f"SDK 编译动画降级({lang}): {entry.get('reason') or entry}",
                            draft=lang,
                        )
                        anim_deg_issues += 1
                if planned_anim == 0:
                    if anim_deg_issues == 0:
                        if required.get("text_animation"):
                            if text_animation_resources_available():
                                _append_issue(
                                    "text_animation",
                                    "字幕动画",
                                    f"字幕动画被要求但 spec 字幕 {total_subs} 条均无动画计划"
                                    "(资源池无可用项或上游跳过)",
                                    severity=SEV_WARNING,
                                )
                            elif _status_of("text_animation") == CAT_PASSED:
                                # 资源可用时才要求:本机无任何「verified + 缓存存在」
                                # 的入场/出场资源时,零计划不判 degraded、不阻断交付
                                categories["text_animation"]["status"] = CAT_NOT_APPLICABLE
                                categories["text_animation"]["note"] = (
                                    "本机无可用的已验证入场/出场字幕动画缓存,"
                                    "text_animation 按资源不可用不适用处理(不阻断交付)"
                                )
                        elif _status_of("text_animation") == CAT_PASSED:
                            categories["text_animation"]["status"] = CAT_NOT_APPLICABLE
                            categories["text_animation"]["note"] = "未要求字幕动画(无动画计划)"
                else:
                    unexplained = planned_anim - applied_anim - anim_deg_count
                    if unexplained > 0:
                        _append_issue(
                            "text_animation",
                            "字幕动画",
                            f"字幕动画计划/应用/降级不一致:计划 {planned_anim} / "
                            f"应用 {applied_anim} / 降级 {anim_deg_count}",
                        )
                    if applied_anim > 0:
                        for lang, st, facts in td_states:
                            if st["planned_animations"] <= 0:
                                continue
                            if facts["referenced_animation_materials"] == 0:
                                _append_issue(
                                    "text_animation",
                                    "字幕动画",
                                    f"编译回执已应用 {st['animations_applied']} 条动画,"
                                    f"但{lang}草稿无文本轨段引用 material_animations 素材",
                                    draft=lang,
                                )
                            elif facts["missing_refs"] > 0:
                                _append_issue(
                                    "text_animation",
                                    "字幕动画",
                                    f"{lang}草稿文本装饰链存在 {facts['missing_refs']} 个"
                                    "悬空 extra_material_refs",
                                    draft=lang,
                                )

            from config import TEXT_FLOWER_ENABLED as _FLOWER_ENABLED

            flower_enabled = bool(_FLOWER_ENABLED)
            planned_flowers = sum(st["planned_flowers"] for _l, st, _f in td_states)
            applied_flowers = sum(st["flowers_applied"] for _l, st, _f in td_states)
            flower_deg_count = sum(
                len(st["flower_degradations"]) for _l, st, _f in td_states
            )
            flower_counts = categories["text_flower"]["counts"] = {
                "planned_flowers": planned_flowers,
                "planned_subtitles": total_subs,
                "flowers_applied": applied_flowers,
                "degraded": flower_deg_count,
                "source": "sdk_compile",
                "flower_enabled": flower_enabled,
                "flower_state": "planned" if planned_flowers > 0 else None,
            }
            if total_subs == 0:
                flower_counts["flower_state"] = "no_subtitles"
                if _status_of("text_flower") == CAT_PASSED:
                    categories["text_flower"]["status"] = CAT_NOT_APPLICABLE
                    categories["text_flower"]["note"] = "spec 无字幕计划"
            elif not flower_enabled and planned_flowers == 0:
                flower_counts["flower_state"] = "disabled"
                if _status_of("text_flower") == CAT_PASSED:
                    categories["text_flower"]["status"] = CAT_NOT_APPLICABLE
                    categories["text_flower"]["note"] = "花字功能关闭"
            else:
                for lang, st, _facts in td_states:
                    for entry in st["flower_degradations"]:
                        _append_issue(
                            "text_flower",
                            "字幕花字",
                            f"SDK 编译花字降级({lang}): {entry.get('reason') or entry}",
                            draft=lang,
                        )
                if planned_flowers == 0:
                    # 第19期(方案 C):开关开启但零计划时区分「资源池无可用项」与
                    # 「资源可用但上游未计划」——不自动关闭开关伪装成主动关闭。
                    pool = text_flower_resource_summary()
                    flower_counts["resource_total"] = int(pool["total"])
                    flower_counts["resource_verified"] = int(pool["verified"])
                    flower_counts["resource_ready"] = int(pool["ready"])
                    no_resource = not pool["available"]
                    flower_counts["flower_state"] = (
                        "no_available_resource" if no_resource else "upstream_not_planned"
                    )
                    if required.get("text_flower"):
                        _append_issue(
                            "text_flower",
                            "字幕花字",
                            "必需花字但 spec 无任何花字计划"
                            + (
                                "(花字资源池无可用项: verified/缓存校验未通过)"
                                if no_resource
                                else "(花字资源池可用但上游未计划)"
                            ),
                        )
                    elif flower_enabled:
                        _append_issue(
                            "text_flower",
                            "字幕花字",
                            (
                                "花字开关开启但资源池无可用项(verified/缓存校验未通过),"
                                "本轮未选择任何花字资源;未判定为流水线已应用"
                                if no_resource
                                else "花字开关开启且存在可用花字资源,但上游未计划花字"
                                "(spec planned_flowers=0);未判定为流水线已应用"
                            ),
                            severity=SEV_WARNING,
                        )
                    elif _status_of("text_flower") == CAT_PASSED:
                        flower_counts["flower_state"] = "disabled"
                        categories["text_flower"]["status"] = CAT_NOT_APPLICABLE
                        categories["text_flower"]["note"] = "花字功能关闭"
                else:
                    unexplained_flowers = planned_flowers - applied_flowers - flower_deg_count
                    if unexplained_flowers > 0:
                        _append_issue(
                            "text_flower",
                            "字幕花字",
                            f"花字计划/应用/降级不一致:计划 {planned_flowers} / "
                            f"应用 {applied_flowers} / 降级 {flower_deg_count}",
                        )
                    for lang, st, facts in td_states:
                        if st["planned_flowers"] <= 0:
                            continue
                        if facts["missing_planned_flower_ids"]:
                            _append_issue(
                                "text_flower",
                                "字幕花字",
                                f"spec 计划花字 {facts['missing_planned_flower_ids']} "
                                f"但{lang}草稿无对应 text_effect 素材被文本轨段引用"
                                "(素材不存在或 refs 缺失)",
                                draft=lang,
                            )
                        if facts["orphan_flower_ids"]:
                            _append_issue(
                                "text_flower",
                                "字幕花字",
                                f"{lang}草稿存在未被文本轨段引用的流水线花字素材: "
                                f"{facts['orphan_flower_ids']}",
                                draft=lang,
                            )
        else:
            if _status_of("text_animation") == CAT_PASSED:
                categories["text_animation"]["status"] = CAT_NOT_APPLICABLE
                categories["text_animation"]["note"] = "无我方字幕"
            if _status_of("text_flower") == CAT_PASSED:
                categories["text_flower"]["status"] = CAT_NOT_APPLICABLE
                categories["text_flower"]["note"] = "无编译稿 spec"

    # 9) stickers:required 且占位降级 = degraded(fail-closed 未落草稿);
    #    required 且无任何贴纸 = failed;非 required 无贴纸 = n/a
    sticker_summary = state.get("sticker_summary") or {}
    # S4(2026-12):node_11 的摘要是按 zh/en 标签嵌套的字典,键为
    # degraded_placeholder;旧实现直接读顶层 "degraded" 恒为 0,让"占位拦截"
    # 走成 error 分支(丢失回填提示)。先按嵌套求和,再兼容旧扁平 degraded 键。
    if isinstance(sticker_summary, dict):
        nested_degraded = sum(
            int(s.get("degraded_placeholder") or 0)
            for s in sticker_summary.values() if isinstance(s, dict)
        )
        degraded = nested_degraded if nested_degraded else int(sticker_summary.get("degraded") or 0)
    else:
        degraded = 0
    sticker_count = sum(
        1 for m in ((zh_draft or {}).get("materials") or {}).get("stickers") or [] if isinstance(m, dict)
    ) + sum(
        1 for m in ((en_draft or {}).get("materials") or {}).get("stickers") or [] if isinstance(m, dict)
    )
    categories["stickers"]["counts"] = {"stickers": sticker_count, "degraded": degraded}
    if sticker_count == 0 and _status_of("stickers") == CAT_PASSED:
        if required.get("stickers"):
            if degraded > 0:
                _append_issue(
                    "stickers", "贴纸",
                    f"必需贴纸但有 {degraded} 条因 resource_id 未回填被 fail-closed 拦截"
                    "(按 sticker_template.json _reverse_engineering_steps 实机回填)",
                    severity=SEV_WARNING,
                )
            else:
                _append_issue("stickers", "贴纸", "必需贴纸但草稿无任何贴纸(无关键词匹配或 node_11 降级)")
        else:
            categories["stickers"]["status"] = CAT_NOT_APPLICABLE
            categories["stickers"]["note"] = "未要求贴纸"
    # G2:编译期贴纸降级(占位/非法 resource_id)并入 counts+note,不改状态
    _merge_compile_counts("stickers", "stickers", "stickers", ("sticker",))

    # 10) volume_fades:无 BGM 段时 n/a(fade 只由 node_13 写;配音轨豁免)
    if bgm_segments == 0 and _status_of("volume_fades") == CAT_PASSED:
        categories["volume_fades"]["status"] = CAT_NOT_APPLICABLE
        categories["volume_fades"]["note"] = "无 BGM 段"

    # 12) voice_language_isolation(2026-11-17 P0):v2 分支英文草稿禁止中文配音轨。
    #     issue 由 check_no_zh_voiceover_in_en_draft 经深度 QA 汇入;此处只做
    #     n/a 归类:legacy / 英文分支未生成时不适用,不追溯阻断旧任务。
    from nodes._dual_draft import EN_BRANCH_AUDIO_POLICY_V2

    en_policy = str(state.get("en_branch_audio_policy_version") or "")
    if (not en_checked or en_policy != EN_BRANCH_AUDIO_POLICY_V2) and _status_of(
        "voice_language_isolation"
    ) == CAT_PASSED:
        categories["voice_language_isolation"]["status"] = CAT_NOT_APPLICABLE
        categories["voice_language_isolation"]["note"] = (
            "英文分支未生成" if not en_checked else "legacy 分支不启用隔离检查"
        )

    # 13) duration_target(第19期 P0-3):草稿最终时长不变量 + 统一容差判定。
    #     仅当 state 显式设置目标时长时 required;实际短于 min_acceptable 必须
    #     too_short,不得显示"时长符合目标";来源不一致给具体差值与来源。
    duration_inv: dict[str, Any] | None = None
    try:
        from draft_ops.duration_invariant import evaluate_state_duration_invariant

        inv_drafts: dict[str, dict[str, Any]] = {}
        inv_paths: dict[str, str] = {}
        if isinstance(zh_draft, dict) and zh_draft:
            inv_drafts["zh"] = zh_draft
            if state.get("draft_path"):
                inv_paths["zh"] = str(state.get("draft_path"))
        if isinstance(en_draft, dict) and en_draft:
            inv_drafts["en"] = en_draft
            en_dir_raw = state.get("draft_dir_en_branch")
            if en_dir_raw:
                inv_paths["en"] = str(Path(str(en_dir_raw)) / "draft_content.json")
        duration_inv = evaluate_state_duration_invariant(
            state, inv_drafts, draft_paths=inv_paths
        )
    except Exception as exc:  # noqa: BLE001 — 计算失败降级为 issue,不崩溃
        duration_inv = None
        categories["duration_target"]["status"] = CAT_FAILED
        categories["duration_target"]["note"] = f"时长不变量计算失败: {exc!r}"

    duration_explicit = bool(
        duration_inv and duration_inv.get("target_explicit")
    )
    if duration_inv is not None:
        categories["duration_target"]["counts"] = {
            "actual_ms": duration_inv.get("actual_duration_ms"),
            "target_ms": duration_inv.get("target_duration_ms"),
            "deviation_ms": (
                int(duration_inv.get("actual_duration_ms") or 0)
                - int(duration_inv.get("target_duration_ms") or 0)
            ),
            "tolerance_ms": duration_inv.get("tolerance_ms"),
            "min_acceptable_duration_ms": duration_inv.get("min_acceptable_duration_ms"),
            "max_acceptable_duration_ms": duration_inv.get("max_acceptable_duration_ms"),
            "duration_status": duration_inv.get("duration_status"),
            "sources": duration_inv.get("sources") or {},
            "consistent": bool(duration_inv.get("consistent")),
            "source_mismatch_count": len(duration_inv.get("warnings") or []),
        }
        if not duration_explicit:
            categories["duration_target"]["status"] = CAT_NOT_APPLICABLE
            categories["duration_target"]["note"] = "未设置目标时长"
        else:
            dur_status = str(duration_inv.get("duration_status") or "unknown")
            actual_ms = int(duration_inv.get("actual_duration_ms") or 0)
            target_ms = int(duration_inv.get("target_duration_ms") or 0)
            tolerance_ms = int(duration_inv.get("tolerance_ms") or 0)
            deviation_ms = actual_ms - target_ms
            policy_name = str(
                duration_inv.get("unreachable_policy") or "block"
            )
            if dur_status == "within_tolerance":
                categories["duration_target"]["note"] = (
                    f"实际 {actual_ms}ms 在目标 {target_ms}ms ±{tolerance_ms}ms 内"
                )
            elif dur_status == "unknown":
                _append_issue(
                    "duration_target",
                    "目标时长",
                    "设置了目标时长但未能从草稿计算出有效时长",
                    severity=SEV_WARNING,
                )
            else:
                direction = "短于" if deviation_ms < 0 else "长于"
                _append_issue(
                    "duration_target",
                    "目标时长",
                    f"实际时长 {actual_ms}ms {direction}目标 {target_ms}ms"
                    f"(偏差 {deviation_ms}ms,超过 ±{tolerance_ms}ms 容差;"
                    f"duration_status={dur_status})",
                    severity=(
                        SEV_WARNING if policy_name == "warning" else SEV_ERROR
                    ),
                )
            for detail in duration_inv.get("issues") or []:
                _append_issue(
                    "duration_target", "时长一致性", str(detail), severity=SEV_ERROR
                )
            for detail in duration_inv.get("warnings") or []:
                _append_issue(
                    "duration_target", "时长一致性", str(detail), severity=SEV_WARNING
                )

    # 11) required 但 required 类别 still passed 的,不额外处理;
    #     未 required 的类别即使 failed 也保持 failed(展示用),gate 只看 required。
    # 例外(2026-11-17 P0):voice_language_isolation 是 v2 分支的结构不变量,
    # 在 gate 判定中**无条件视为必需**(不受 required_features 配置关闭);
    # legacy / 未生成分支该类别为 not_applicable,永不阻断。
    # required_features 回显进报告(创建台展示判定依据),并输出权威 blocking:
    # blocking = 该类别当前是否实际阻断交付(必需且 failed/degraded)。
    # 前端以 blocking 为权威口径;旧事件缺该字段时按 required 回退。
    for key in CATEGORY_KEYS:
        if key == "voice_language_isolation":
            categories[key]["required"] = bool(en_checked and en_policy == EN_BRANCH_AUDIO_POLICY_V2)
        elif key == "duration_target":
            categories[key]["required"] = bool(duration_explicit)
        else:
            categories[key]["required"] = bool(required.get(key)) if key in REQUIRED_FEATURE_KEYS else False
        categories[key].setdefault("note", None)
        categories[key].setdefault("counts", {})
        categories[key]["blocking"] = bool(
            categories[key]["required"]
            and categories[key]["status"] in (CAT_FAILED, CAT_DEGRADED)
        )
    gate_failed = any(
        bool(categories[key].get("blocking")) for key in CATEGORY_KEYS
    )

    return categories, new_issues, gate_failed


# ---------------------------------------------------------------------------
# join 节点用的总报告
# ---------------------------------------------------------------------------
def build_join_qa_report(state: dict[str, Any]) -> dict[str, Any]:
    """把双语草稿深度 QA 打包成结构化报告(``join_qa_report`` 字段)。

    口径:``draft_dir_en_branch`` 为空 → 整段跳过(上游降级,不是交付缺陷),
    返回 ``{"skipped": True}``;否则检查 zh / en 两份草稿 + 音频镜像。

    Returns:
        ``{"skipped": bool, "passed": bool, "checked_at": iso8601,
        "zh": {...}, "en": {...}|None, "mirror": {...},
        "issues": [合并后的结构化 issue 列表]}``。
    """
    en_dir_raw = state.get("draft_dir_en_branch")
    if not en_dir_raw:
        return {"skipped": True, "passed": True, "issues": []}

    zh_raw = state.get("draft_path")
    zh_dir = Path(zh_raw).parent if zh_raw else None
    en_dir = Path(en_dir_raw)

    zh_root = registered_expected_for(zh_dir) if zh_dir else False
    en_root = registered_expected_for(en_dir)
    root = None
    if zh_root or en_root:
        import config

        root = Path(config.JIANYING_DRAFT_ROOT)

    zh_report = (
        check_draft_dir(zh_dir, tag="zh", registered_expected=zh_root, root=root)
        if zh_dir is not None
        else {
            "draft_dir": None,
            "present": False,
            "draft": None,
            "issues": [_issue("目录", SEV_ERROR, "zh", "state.draft_path 缺失,中文主草稿无从检查")],
            "checks": [],
        }
    )
    en_report = check_draft_dir(en_dir, tag="en", registered_expected=en_root, root=root)

    zh_draft = zh_report.get("draft") or {}
    en_draft = en_report.get("draft") or {}
    mirror = check_audio_mirror(zh_draft, en_draft) if (zh_report["present"] and en_report["present"]) else {
        "issues": [],
        "summary": {"matched": None, "note": "草稿不齐,镜像检查跳过"},
    }

    # 2026-11-17 P0:英文草稿语言隔离(v2 分支禁止中文配音轨;legacy 不检查)
    en_policy_raw = str(state.get("en_branch_audio_policy_version") or "")
    language_isolation = (
        check_no_zh_voiceover_in_en_draft(en_draft, en_policy_raw)
        if en_report["present"]
        else []
    )

    issues: list[dict[str, str]] = [
        *zh_report["issues"],
        *en_report["issues"],
        *mirror["issues"],
        *language_isolation,
    ]

    # 阶段 6:回读 SHA-256(创建台可指出"哪份草稿、哪个版本"的缺失;
    # hash_draft_files 对双文件各算一枚,缺文件少一键)。
    sha256: dict[str, Any] = {}
    from draft_ops.draft_lock import hash_draft_files

    if zh_report["present"] and zh_dir is not None:
        sha256["zh"] = hash_draft_files(zh_dir / "draft_content.json")
    if en_report["present"]:
        sha256["en"] = hash_draft_files(en_dir / "draft_content.json")

    # 阶段 6b:节点级草稿修改审计摘要(每节点最近一条;明细在草稿目录
    # .autovideo_draft_mutations.jsonl —— 权威落盘,零 state 侵入)。
    mutations: dict[str, Any] = {}
    from nodes._draft_io import read_draft_mutations

    for role, d in (("zh", zh_dir), ("en", en_dir)):
        if d is None:
            continue
        records = read_draft_mutations(d)
        if records:
            latest: dict[str, Any] = {}
            for rec in records:
                latest[str(rec.get("node_id"))] = {
                    "sha256_after": rec.get("sha256_after"),
                    "changed": rec.get("changed"),
                    "changed_counts": rec.get("changed_counts") or {},
                    "status": rec.get("status"),
                }
            mutations[role] = latest

    # 阶段5(2026-11-11 模糊修复):画质诊断报告(草稿侧三方对照:画布 ↔
    # material 声明 ↔ 显示口径实测 + 逐段 speed)。剪映手动导出后可携
    # ``exported_file`` 重跑 build_quality_report 补全成片侧;只读不阻断,
    # 告警不参与 passed 判定(结构性问题由上方各 check 把关)。
    quality: dict[str, Any] = {"skipped": True}
    if zh_report["present"] and zh_dir is not None:
        try:
            from draft_ops.quality_report import build_quality_report

            quality = build_quality_report(zh_dir, renderer="jianying_manual")
        except Exception as exc:  # noqa: BLE001 — 报告是增强诊断,失败不阻断交付
            quality = {"skipped": True, "error": repr(exc)}

    return {
        "skipped": False,
        "passed": not any(i["severity"] == SEV_ERROR for i in issues),
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "zh": {k: v for k, v in zh_report.items() if k != "draft"},
        "en": {k: v for k, v in en_report.items() if k != "draft"},
        "mirror": mirror["summary"],
        "language_isolation": {
            "policy": en_policy_raw or "legacy",
            "issue_count": len(language_isolation),
        },
        "sha256": sha256,
        "mutations": mutations,
        "quality": quality,
        "issues": issues,
    }


__all__ = [
    "CAT_DEGRADED",
    "CAT_FAILED",
    "CAT_NOT_APPLICABLE",
    "CAT_PASSED",
    "CATEGORY_KEYS",
    "CATEGORY_LABELS",
    "DUAL_FILES",
    "META_INFO_NAME",
    "REQUIRED_FEATURE_KEYS",
    "ROOT_META_NAME",
    "SEV_ERROR",
    "SEV_WARNING",
    "build_join_qa_report",
    "build_qa_categories",
    "check_audio_mirror",
    "check_blur_video_effects",
    "check_no_zh_voiceover_in_en_draft",
    "check_draft_dir",
    "check_dual_files",
    "check_material_paths",
    "check_meta_info",
    "check_resource_ids",
    "check_root_index",
    "check_texts",
    "check_texts_track_alignment",
    "check_video_crops",
    "check_video_material_aspect",
    "check_video_track",
    "default_required_features",
    "issue_text",
    "registered_expected_for",
    "resolve_required_features",
]
