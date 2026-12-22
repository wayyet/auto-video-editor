"""节点 10:inject_text_fx — 字幕文本装饰**构建计划**发射(对应原文档 4.5 节)。

2026-11-22 SDK 链转正(六段 legacy 链退役):本节点不再直接改写草稿,只做
选取决策并把装饰计划写入 DraftBuildSpec.text_decorations;node_11 编译时经
``TextSegment.add_animation`` / ``add_effect`` 落草稿(SDK in/out/loop 语义,
先入/出场后循环)。字幕对象来源 = spec sidecar 的 ``subtitles`` 段(node_08/
08b 发射,subtitle_id 即 ``text-zh-``/``text-en-`` 口径)—— legacy 链的
``materials.texts`` 扫描随原生文本轨写入一并退役。

选取逻辑保持既有语义(2026-11-18 池化 + 2026-11-19 缓存守卫):

1. **默认动画池化**:``config.TEXT_FX_INTRO_POOL_MODE`` = auto(缺省)时,
   每任务从 intro 段全部 VIP 入场动画按 ``sha256(job_id|"text_intro_pool")``
   确定性选 1 个 —— 同一支视频所有字幕同一动画,zh/en 双稿一致;= fixed 时走
   ``config.TEXT_FX_INTRO_ANIMATION`` + 旧默认名兜底。出场动画(第18期补齐)
   同款池化:outro 段按 ``sha256(job_id|"text_outro_pool")`` 选 1 个,与入场
   动画**追加共存**进每条字幕的 ``animations``(kind=out)。
2. **缓存可用性守卫**(动画丢失根因修复):入场/出场选取都只落在「verified
   (GUI 实证)+ 缓存目录存在」的条目上;seed 命中不可用条目按池序向后回退,
   全不可用则降级不进 spec —— 宁可没有动画,不出丢失徽章。
3. **花字**(nodes/_text_flower):三条件守卫(verified + Cache/artistEffect
   目录 + manifest sha256)选取;SDK 编译侧另有三重门禁(双 ID 一致 +
   cache_verified + 交叉表 supported)。
4. **非破坏降级**:本轮零选取 → 不动 spec 既有装饰段(与 legacy 同语义)。
5. **spec 严格读取(第17期)**:只要本轮至少选中一种资源,就必须先经
   ``load_build_spec_strict`` 确认字幕计划有效;spec 缺失/损坏/schema 不兼容/
   语言不匹配/subtitle_id 前缀错误或重复 → 失败,不创建空 spec、不覆盖旧计划;
   有效 spec 但无字幕 → ``no_subtitles``,不写空装饰条目。
6. **中英文隔离(第17期)**:中文节点只接受 ``language=zh`` + ``text-zh-*``,
   英文节点只接受 ``language=en`` + ``text-en-*``;英文分支 fork 遗留的中文
   spec 由 10b 拒绝并记录 skipped_wrong_spec_language,不装饰中文字幕。

失败语义(SDK 链无 legacy 兜底,§13.2 禁静默缺段):模板库缺失/spec 严格读取
失败/装饰 spec 写入失败 → 记录 error_log + 结构化 status 标签(不写 done);
资源级降级(无可用动画/花字)不阻断。中英文均通过稳定事件
``{node_tag}_text_fx_summary:<json>`` 输出结构化摘要(审计剔除本机缓存绝对路径)。

job_id 解析(2026-11-18 缺陷修复):两个入口统一走公共层
``jy_common.job_identity.resolve_job_id`` —— LangGraph config 的
``configurable.thread_id`` 为权威源;解析失败显式降级跳过,禁止静默退化。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from config import (
    JIANYING_CACHE_ROOT,
    TEXT_BUBBLE_ENABLED,
    TEXT_FLOWER_ENABLED,
    TEXT_FX_INTRO_ANIMATION,
    TEXT_FX_INTRO_POOL_MODE,
    TEXT_FX_OUTRO_ANIMATION,
    TEXT_FX_OUTRO_POOL_MODE,
)
from jy_common.job_identity import resolve_job_id
from jy_common.native_fx import text_animation_cache_available
from jy_common.template_library import TemplateLibrary, load_resource_libraries
from langchain_core.runnables import RunnableConfig
from nodes._draft_build_spec import BuildSpecLoadError
from nodes._text_bubble import select_text_bubble
from nodes._text_flower import select_text_flower
from state import WorkflowState


#: 旧默认动画名(保留为兜底顺序的一部分;经实证全不在库内)
_LEGACY_INTRO_NAMES = ("居中打字机", "渐次出现", "渐显", "打字机 II")
#: 原生花字池文件(2026-11-21;缺失/为空 = 空花字库,花字降级)
FLOWER_LIBRARY_PATH = "templates/text_flower_resource_library.json"
#: 原生文字气泡池文件(第13期阶段4 G4;缺失/为空 = 空气泡库,气泡降级)
BUBBLE_LIBRARY_PATH = "templates/text_bubble_resource_library.json"


def _animation_usable(anim_meta: dict) -> bool:
    """池条目可用守卫(2026-11-19 动画丢失根因修复)。

    双条件缺一不可:``verified=True``(只能由剪映 GUI 实证授予,元数据扫描
    不携带)且本地缓存目录 ``Cache/effect/<effect_id>/<md5>`` 存在。目录存在
    不代表可渲染(坏包占目录,「螺旋上升」实证),故以 verified 为主判据、
    缓存存在为辅(防缓存被清理后的陈旧 verified)。入场/出场动画共用同一
    剪映缓存根与守卫口径。
    """
    if not anim_meta.get("verified"):
        return False
    return text_animation_cache_available(anim_meta, JIANYING_CACHE_ROOT)


#: 旧名兼容(既有引用/测试沿用)
def _intro_usable(anim_meta: dict) -> bool:
    return _animation_usable(anim_meta)


def _pick_text_animation_pool(
    template_lib: TemplateLibrary,
    *,
    kind: str,
    job_id: str,
    mode: str,
    fixed_names: tuple[str, ...],
) -> tuple[dict | None, dict[str, Any]]:
    """入场/出场动画池选取公共实现(池化 + verified/缓存双重门禁)。

    ``kind`` ∈ {"intro", "outro"};auto 模式 seed 输入
    ``f"{job_id}|text_{kind}_pool"``(intro→text_intro_pool / outro→
    text_outro_pool),同任务同结果、zh/en 一致、跨任务多样化。
    """
    audit: dict[str, Any] = {
        "mode": "fixed" if mode == "fixed" else "auto",
        "cache_root": JIANYING_CACHE_ROOT,
        "pool_size": 0,
        "usable_count": 0,
        "seed_start_index": None,
        "selected_index": None,
        "fallback_offset": None,
        "degraded_reason": None,
    }
    if template_lib.is_empty or not template_lib.has_text_lib:
        audit["degraded_reason"] = "text_library_missing"
        return None, audit
    rows = template_lib.list_text_animation_rows(kind, vip_only=True)
    audit["pool_size"] = len(rows)
    if not rows:
        audit["degraded_reason"] = f"{kind}_pool_empty"
        return None, audit
    usable_ids = {id(row) for row in rows if _animation_usable(row)}
    audit["usable_count"] = len(usable_ids)
    if not usable_ids:
        audit["degraded_reason"] = "no_usable_verified_cache"
        return None, audit
    if mode != "fixed":
        seed_input = f"{job_id}|text_{kind}_pool"
        seed = int(hashlib.sha256(seed_input.encode("utf-8")).hexdigest()[:8], 16)
        start = seed % len(rows)
        audit["seed_start_index"] = start
        for offset in range(len(rows)):
            candidate = rows[(start + offset) % len(rows)]
            if id(candidate) in usable_ids:
                audit["selected_index"] = (start + offset) % len(rows)
                audit["fallback_offset"] = offset
                return candidate, audit
        return None, audit
    for name in fixed_names:
        if not name:
            continue
        anim = template_lib.pick_text_animation(kind, name)
        if anim is not None and _animation_usable(anim):
            audit["selected_index"] = next(
                (
                    i
                    for i, r in enumerate(rows)
                    if r.get("name") == anim.get("name")
                ),
                None,
            )
            return anim, audit
    # fixed 兜底:可用子集按池序第一个(不再无条件回退 rows[0] —— 它可能不可用)
    for idx, row in enumerate(rows):
        if id(row) in usable_ids:
            audit["selected_index"] = idx
            return row, audit
    audit["degraded_reason"] = "no_usable_resource"
    return None, audit


def _pick_intro_animation(
    template_lib: TemplateLibrary, job_id: str = ""
) -> tuple[dict | None, dict[str, Any]]:
    """入场动画选取(池化,2026-11-18;缓存可用性守卫,2026-11-19)。

    - auto(缺省):intro 段全部 VIP 动画按 ``sha256(job_id|"text_intro_pool")``
      定位全池起点,从该位置起**按池序轮转**,选取第一个可用条目(verified
      且本地缓存存在)—— 同任务同结果,zh/en 一致,跨任务多样化。
    - fixed:config 名 → 旧默认名兜底(均须过守卫)→ 可用子集池序第一个。
    - 无可用条目 → ``(None, audit)``,调用方降级(不进 spec)。

    返回 ``(选中条目或 None, 选取审计)``;审计含池大小/可用数/seed 起点/
    最终选中 index/回退偏移/缓存根 —— 事件流与测试均可复算选择结果(审查 P2-01)。
    """
    return _pick_text_animation_pool(
        template_lib,
        kind="intro",
        job_id=job_id,
        mode=TEXT_FX_INTRO_POOL_MODE,
        fixed_names=(TEXT_FX_INTRO_ANIMATION, *_LEGACY_INTRO_NAMES),
    )


def _pick_outro_animation(
    template_lib: TemplateLibrary, job_id: str = ""
) -> tuple[dict | None, dict[str, Any]]:
    """出场动画选取(第18期补齐,2026-12-22;参照 ``_pick_intro_animation``)。

    从 ``outro`` 段全部 VIP 出场动画中按 ``sha256(job_id|"text_outro_pool")``
    确定性轮转,施加同样的「``verified=True`` + 本机缓存目录存在」双重门禁;
    fixed 模式(config ``TEXT_FX_OUTRO_POOL_MODE=fixed``)先试
    ``TEXT_FX_OUTRO_ANIMATION`` 指定名,再回落可用子集池序第一个;无可用条目
    返回 ``(None, audit)``,调用方降级(不进 spec)。
    """
    return _pick_text_animation_pool(
        template_lib,
        kind="outro",
        job_id=job_id,
        mode=TEXT_FX_OUTRO_POOL_MODE,
        fixed_names=(TEXT_FX_OUTRO_ANIMATION,),
    )


def _animation_selection_group(
    anim_meta: dict | None,
    audit: dict[str, Any],
    *,
    kind: str,
    label: str,
    tag: str,
    warnings: list[str],
) -> dict[str, Any]:
    """单类动画(入场/出场)选取摘要块;降级时记 warning 并返回 degraded。"""
    group: dict[str, Any] = {
        "kind": kind,
        "status": "degraded_no_resource",
        "animations_selected": 0,
        "degraded": 0,
        "selection_audit": audit,
        "selected": None,
    }
    if anim_meta is None:
        group["degraded"] = 1
        if kind == "in":
            # 保持第17期既有入场降级告警文案不变(日志/测试兼容)
            warnings.append(f"[{tag}] 无可用入场动画资源,动画降级不进 spec")
        else:
            warnings.append(f"[{tag}] 无可用{label}动画资源,{label}动画降级不进 spec")
        return group
    # 选中信息进摘要与 status_log 标签(text_fx_summary 已在死键治理中移除;
    # 第17期改为稳定 *_text_fx_summary 事件,不再写 state 字段)
    group["status"] = "selected"
    group["animations_selected"] = 1
    group["selected"] = {
        "kind": kind,
        "name": str(anim_meta.get("name") or ""),
        "effect_id": str(anim_meta.get("effect_id") or ""),
        "resource_id": str(anim_meta.get("resource_id") or anim_meta.get("effect_id") or ""),
        "duration_s": float(anim_meta.get("duration_s") or 0.0),
        "md5": str(anim_meta.get("md5") or ""),
        "verification": "cache_verified",
    }
    return group


def _select_text_animations(
    template_lib: TemplateLibrary,
    tag: str,
    job_id: str = "",
) -> tuple[list[str], dict]:
    """入场 + 出场动画选取(**纯选取,不改草稿**),返回 (告警, 摘要)。

    第18期(2026-12-22):``summary`` 同时携带 in/out 两类动画条目 ——
    ``intro`` / ``outro`` 两个分组块 + 扁平列表 ``selected_animations``;
    顶层 ``status`` / ``selected`` / ``selection_audit`` 保持入场兼容口径
    (第17期摘要事件字段不破坏),``animations_selected`` 为两类合计,``degraded``
    为降级类别计数。
    """
    warnings: list[str] = []
    intro_meta, intro_audit = _pick_intro_animation(template_lib, job_id)
    outro_meta, outro_audit = _pick_outro_animation(template_lib, job_id)
    intro_group = _animation_selection_group(
        intro_meta,
        intro_audit,
        kind="in",
        label="入场",
        tag=tag,
        warnings=warnings,
    )
    outro_group = _animation_selection_group(
        outro_meta,
        outro_audit,
        kind="out",
        label="出场",
        tag=tag,
        warnings=warnings,
    )
    selected_animations = [
        group["selected"]
        for group in (intro_group, outro_group)
        if group.get("selected")
    ]
    summary: dict[str, Any] = {
        "status": "selected" if selected_animations else "degraded_no_resource",
        "animations_selected": len(selected_animations),
        "degraded": intro_group["degraded"] + outro_group["degraded"],
        "selection_audit": intro_group["selection_audit"],
        "selected": intro_group["selected"],
        "intro": intro_group,
        "outro": outro_group,
        "selected_animations": selected_animations,
    }
    return warnings, summary


def _resolve_language(node_tag: str, language: str | None) -> str:
    """装饰链期望语言:显式参数优先;缺省按 node_tag 推断(10b/en → en)。"""
    if language in ("zh", "en"):
        return str(language)
    tag = str(node_tag or "")
    return "en" if ("10b" in tag or tag.endswith("_en") or "_en_" in tag) else "zh"


def _redact_audit(audit: dict | None) -> dict:
    """summary 事件用审计副本:剔除本机缓存绝对路径(审查 §4.7)。"""
    out = dict(audit or {})
    if out.get("cache_root"):
        out["cache_root"] = "<local_cache_root>"
    return out


def _build_status_event(
    summary: dict,
    flower_summary: dict,
    bubble_summary: dict,
    language: str,
) -> dict[str, Any]:
    """中英文统一的结构化摘要(写稳定 status_log 事件,不落 state 字段)。

    第18期(2026-12-22):``text_animation`` 顶层保留入场兼容口径字段,新增
    ``intro`` / ``outro`` 分组块与 ``outro`` 选取审计,便于分别排查两类动画。
    """
    intro_group = summary.get("intro") or {}
    outro_group = summary.get("outro") or {}

    def _group_block(group: dict, fallback: dict | None = None) -> dict[str, Any]:
        src = group or fallback or {}
        audit = src.get("selection_audit") or {}
        return {
            "status": src.get("status"),
            "animations_selected": src.get("animations_selected", 0),
            "degraded": src.get("degraded", 0),
            "selected": src.get("selected"),
            "selection_audit": _redact_audit(audit),
            "degraded_reason": audit.get("degraded_reason"),
        }

    return {
        "language": language,
        "spec_status": summary.get("spec_status"),
        "spec_emission": summary.get("spec_emission"),
        "subtitles_planned": summary.get("subtitles_planned", 0),
        "text_animation": {
            "status": summary.get("status"),
            "animations_selected": summary.get("animations_selected", 0),
            "degraded": summary.get("degraded", 0),
            "selected": summary.get("selected"),
            "selection_audit": _redact_audit(summary.get("selection_audit")),
            "degraded_reason": (summary.get("selection_audit") or {}).get("degraded_reason"),
            "intro": _group_block(intro_group, fallback=summary),
            "outro": _group_block(outro_group),
            "selected_animations": summary.get("selected_animations") or [],
        },
        "text_flower": {
            "status": flower_summary.get("status"),
            "selected": flower_summary.get("selected"),
            "selection_audit": _redact_audit(flower_summary.get("selection_audit")),
            "degraded_reason": (flower_summary.get("selection_audit") or {}).get("degraded_reason"),
        },
        "text_bubble": {
            "status": bubble_summary.get("status"),
            "selected": bubble_summary.get("selected"),
            "selection_audit": _redact_audit(bubble_summary.get("selection_audit")),
        },
    }


def apply_text_fx(
    draft_dir: Path,
    status_log: list[str] | None,
    *,
    node_tag: str,
    done_tag: str,
    job_id: str = "",
    language: str | None = None,
) -> tuple[list[str], dict]:
    """选取动画/花字 → 发射 TextDecorationSpec 到 DraftBuildSpec(**不改草稿**)。

    中文主线(``inject_text_fx``)与英文分支(``inject_text_fx_en``)共用的核心。
    ``language`` 显式指定装饰链语言(缺省按 node_tag 推断);spec.language 与
    subtitle_id 前缀必须与之一致,否则抛 :class:`BuildSpecLoadError`。
    ``job_id`` 仅用于 auto 池模式的确定性轮换 seed(zh/en 传同一值保证动画与
    花字一致)。字幕对象来源 = spec sidecar ``subtitles`` 段(node_08/08b 已发射)。
    花字逻辑见 ``nodes._text_flower``(摘要随返回值 ``text_flower`` 子键携带)。

    Returns:
        (新的 status_log 列表, 摘要 dict;含 ``language`` / ``spec_status`` /
        ``text_flower`` / ``text_bubble`` / 选择审计)。零选取保持非破坏返回;
        spec 严格读取/语言校验失败时抛 BuildSpecLoadError(不写 done 标签)。
    """
    expected_language = _resolve_language(node_tag, language)
    template_lib = load_resource_libraries(
        fx_template="templates/fx_template.json",
        fx_resource="templates/fx_resource_library.json",
        text_resource="templates/text_resource_library.json",
        text_flower_resource=FLOWER_LIBRARY_PATH,
        text_bubble_resource=BUBBLE_LIBRARY_PATH,
    )

    warnings, summary = _select_text_animations(template_lib, node_tag, job_id)
    bubble_warnings, bubble_summary = select_text_bubble(
        template_lib,
        job_id=job_id,
        enabled=TEXT_BUBBLE_ENABLED,
        tag=node_tag,
    )
    # 阶段4 G4 设计 §6.6:气泡与花字默认互斥(叠加渲染效果未实证)。气泡真正
    # 选中时才跳过花字;库空/降级/开关关闭时不改变花字既有行为。
    bubble_selected = str(bubble_summary.get("status") or "") == "selected"
    flower_warnings, flower_summary = select_text_flower(
        template_lib,
        job_id=job_id,
        enabled=TEXT_FLOWER_ENABLED and not bubble_selected,
        tag=node_tag,
    )

    log = list(status_log or [])
    # 动画选取审计标签(P2-01;第18期补出场):池大小/可用数/seed 起点/选中
    # index/回退偏移齐全,不打开草稿也能复算并解释选择结果(降级时走 warnings)
    for group_key, tag_suffix in (
        ("intro", "text_anim_selected"),
        ("outro", "text_anim_outro_selected"),
    ):
        group = summary.get(group_key) or (summary if group_key == "intro" else {})
        selected = group.get("selected") or {}
        if not selected.get("name"):
            continue
        audit = group.get("selection_audit") or summary.get("selection_audit") or {}
        log.append(
            f"{node_tag}_{tag_suffix}:{selected['name']}@{selected.get('effect_id')}"
            f"(pool={audit.get('pool_size')},usable={audit.get('usable_count')},"
            f"start={audit.get('seed_start_index')},pick={audit.get('selected_index')},"
            f"offset={audit.get('fallback_offset')},mode={audit.get('mode')})"
        )
    flower_selected = flower_summary.get("selected") or {}
    if flower_selected.get("name"):
        # 花字审计标签(同款可复算口径;不落本机缓存绝对路径,审查 §4.7)
        audit = flower_summary.get("selection_audit") or {}
        status_counts = audit.get("status_counts") or {}
        log.append(
            f"{node_tag}_text_flower_selected:{flower_selected['name']}"
            f"@{flower_selected['effect_id']}"
            f"(pool={audit.get('pool_size')},usable={status_counts.get('ready', 0)},"
            f"start={audit.get('seed_start_index')},pick={audit.get('selected_index')},"
            f"offset={audit.get('fallback_offset')},mode={audit.get('mode')})"
        )
    bubble_selected_meta = bubble_summary.get("selected") or {}
    if bubble_selected_meta.get("name"):
        status_counts = (bubble_summary.get("selection_audit") or {}).get("status_counts") or {}
        log.append(
            f"{node_tag}_text_bubble_selected:{bubble_selected_meta['name']}"
            f"@{bubble_selected_meta['effect_id']}"
            f"(verification={bubble_selected_meta.get('verification')},"
            f"ready={status_counts.get('ready', 0)})"
        )
    log.extend(warnings)
    log.extend(flower_warnings)
    log.extend(bubble_warnings)
    # 文本装饰计划发射(SDK 编译数据源;失败 fail-closed,§13.2 禁静默缺段)
    emission = _emit_text_decoration_spec(
        draft_dir,
        summary,
        flower_summary,
        bubble_summary,
        log,
        node_tag,
        language=expected_language,
    )
    summary["language"] = expected_language
    summary["spec_status"] = emission.get("status")
    summary["subtitles_planned"] = int(emission.get("subtitles") or 0)
    summary["spec_emission"] = emission
    event = _build_status_event(summary, flower_summary, bubble_summary, expected_language)
    log.append(f"{node_tag}_text_fx_summary:{json.dumps(event, ensure_ascii=False, sort_keys=True)}")
    log.append(done_tag)
    return log, {**summary, "text_flower": flower_summary, "text_bubble": bubble_summary}


def _emit_text_decoration_spec(
    draft_dir: Path,
    animation_summary: dict,
    flower_summary: dict,
    bubble_summary: dict | None,
    log: list[str],
    node_tag: str,
    language: str = "zh",
) -> dict[str, Any]:
    """文本装饰计划 → DraftBuildSpec.text_decorations(SDK 编译数据源)。

    数据源:动画取 ``animation_summary["selected_animations"]``(第18期起同时
    含入场 kind=in 与出场 kind=out,兼容旧 ``selected`` 入场单条),花字取
    ``flower_summary["selected"]``,气泡取 ``bubble_summary["selected"]``;逐字幕
    展开到 spec ``subtitles`` 段的全部字幕(subtitle_id 即 ``text-zh-``/``text-en-``
    口径)。气泡 ``verification`` 取库条目真实值(编译器气泡分支门禁靠它拦截未验证
    资源,禁止写死)。

    第17期严格语义:
    - 零选取 → 不读/不写 spec,保留既有装饰段返回 ``no_selection``;
    - 至少一种资源选中 → ``load_build_spec_strict``;缺失/损坏/schema 不兼容抛
      BuildSpecLoadError,禁止新建空 spec;
    - 校验 ``spec.language`` 与 ``subtitle_id`` 前缀/唯一性,不匹配即拒绝写入;
    - 有效 spec 但无字幕 → 返回 ``no_subtitles``,不写空装饰列表。

    Returns:
        结构化发射结果(``status`` ∈ ``written`` / ``no_selection`` /
        ``no_subtitles``,以及 subtitles/animations_planned/flowers_planned/
        bubbles_planned 计数)。
    """
    from jianying_sdk.spec import ResourceRef, TextAnimationEntry, TextDecorationSpec
    from nodes._draft_build_spec import (
        load_build_spec_strict,
        spec_path_of,
        write_build_spec,
    )

    bubble_summary = bubble_summary or {}
    selected_anims = list(animation_summary.get("selected_animations") or [])
    if not selected_anims:
        legacy_selected = animation_summary.get("selected") or {}
        if legacy_selected.get("effect_id"):
            selected_anims = [{**legacy_selected, "kind": "in"}]
    flower_meta = flower_summary.get("selected") or {}
    bubble_meta = bubble_summary.get("selected") or {}
    has_animation = any(bool(a.get("effect_id")) for a in selected_anims)
    flower_selected = (
        str(flower_summary.get("status") or "") == "selected"
        and bool(flower_meta.get("effect_id"))
    )
    bubble_selected = (
        str(bubble_summary.get("status") or "") == "selected"
        and bool(bubble_meta.get("effect_id"))
    )
    if not has_animation and not flower_selected and not bubble_selected:
        # 本轮零选取:非破坏,spec 既有装饰段保持原样(不严格读,不新建)
        return {
            "status": "no_selection",
            "written": False,
            "subtitles": 0,
            "animations_planned": 0,
            "flowers_planned": 0,
            "bubbles_planned": 0,
        }

    spec_path = spec_path_of(draft_dir)
    spec = load_build_spec_strict(draft_dir)
    if spec.language != language:
        raise BuildSpecLoadError(
            "language_mismatch",
            spec_path,
            f"spec.language={spec.language!r}, expected {language!r}",
        )
    prefix = f"text-{language}-"
    subtitle_ids: list[str] = []
    seen_ids: set[str] = set()
    for sub in spec.subtitles or []:
        sid = str(sub.subtitle_id or "")
        if not sid.startswith(prefix):
            raise BuildSpecLoadError(
                "subtitle_id_invalid",
                spec_path,
                f"subtitle_id={sid!r} 不以 {prefix!r} 开头",
            )
        if sid in seen_ids:
            raise BuildSpecLoadError(
                "subtitle_id_duplicate",
                spec_path,
                f"subtitle_id={sid!r} 在 spec.subtitles 中重复",
            )
        seen_ids.add(sid)
        subtitle_ids.append(sid)

    if not subtitle_ids:
        log.append(f"{node_tag}_text_fx_no_subtitles")
        return {
            "status": "no_subtitles",
            "written": False,
            "subtitles": 0,
            "animations_planned": 0,
            "flowers_planned": 0,
            "bubbles_planned": 0,
        }

    animations: list[TextAnimationEntry] = []
    for anim_meta in selected_anims:
        if not anim_meta.get("effect_id"):
            continue
        duration_s = float(anim_meta.get("duration_s") or 0.0)
        animations.append(
            TextAnimationEntry(
                kind=str(anim_meta.get("kind") or "in"),  # type: ignore[arg-type]
                effect_id=str(anim_meta.get("effect_id") or ""),
                resource_id=str(anim_meta.get("resource_id") or anim_meta.get("effect_id") or ""),
                name=str(anim_meta.get("name") or ""),
                md5=str(anim_meta.get("md5") or ""),
                duration_us=(int(round(duration_s * 1_000_000)) or None),
            )
        )
    text_effect = None
    if flower_selected:
        verification = str(flower_meta.get("verification") or "")
        if verification not in ("cache_verified", "client_preview_verified"):
            raise BuildSpecLoadError(
                "schema_invalid",
                spec_path,
                f"花字 ResourceRef.verification 非法(应由 ready 状态归一化): {verification!r}",
            )
        text_effect = ResourceRef(
            effect_id=str(flower_meta.get("effect_id") or ""),
            resource_id=str(flower_meta.get("resource_id") or flower_meta.get("effect_id") or ""),
            name=str(flower_meta.get("name") or ""),
            verification=verification,
            md5=str(flower_meta.get("md5") or ""),
            category_id=str(flower_meta.get("category_id") or ""),
            category_name=str(flower_meta.get("category_name") or ""),
            platform=str(flower_meta.get("platform") or "all"),
            source_platform=int(flower_meta.get("source_platform") or 1),
            version=str(flower_meta.get("version") or ""),
            cache_manifest_sha256=str(flower_meta.get("cache_manifest_sha256") or ""),
        )
    text_bubble = None
    if bubble_selected:
        text_bubble = ResourceRef(
            effect_id=str(bubble_meta.get("effect_id") or ""),
            resource_id=str(bubble_meta.get("resource_id") or ""),
            name=str(bubble_meta.get("name") or ""),
            # 真实验证状态透传(编译器气泡门禁靠它判定;库条目已是 ready 两态之一)
            verification=bubble_meta.get("verification") or "unsupported",
        )

    specs: list[TextDecorationSpec] = [
        TextDecorationSpec(
            subtitle_id=sid,
            text_effect=text_effect,
            text_bubble=text_bubble,
            animations=list(animations or []),
        )
        for sid in subtitle_ids
    ]
    spec.text_decorations = specs
    write_build_spec(draft_dir, spec)
    log.append(
        f"[{node_tag}] 文本装饰计划已入 spec:{len(specs)} 条字幕"
        f"(动画={len(animations)},花字={'有' if flower_selected else '无'},"
        f"气泡={'有' if bubble_selected else '无'})"
    )
    return {
        "status": "written",
        "written": True,
        "subtitles": len(specs),
        "animations_planned": len(specs) * len(animations or []),
        "flowers_planned": len(specs) if text_effect is not None else 0,
        "bubbles_planned": len(specs) if text_bubble is not None else 0,
    }


def inject_text_fx(state: WorkflowState, config: Optional[RunnableConfig] = None) -> dict:
    """中文主线节点 10:为中文草稿(``state["draft_path"]``)发射字幕装饰计划。

    返回 **增量 patch**(仅 status_log / error_log)。2026-11-20 修正:此前
    ``{**state}`` 全量回传会把通道里的既有值原样重发 —— 本节点与
    ``fork_draft_for_english_branch`` 同一超步并发执行(fork 唯一写
    ``draft_dir_en_branch``),当线程复用旧 checkpoint(该键残留旧值)时,
    全量回传 = 同一超步对该键二次写入 → LangGraph ``InvalidUpdateError`` 崩溃。
    改为增量后语义不变(patch 合并结果一致)。

    ``config`` 由 LangGraph 注入(``Optional[RunnableConfig]`` 在其节点签名
    白名单内);job_id 经公共 ``resolve_job_id`` 解析。draft_path 已前置校验,
    末级兜底必命中中文草稿目录名,``ValueError`` 分支仅为防御性显式降级。

    第17期:spec 严格读取/语言校验失败 → error_log + ``node_10_inject_text_fx_failed:<status>``,
    不写 done 标签;结构化摘要由 apply_text_fx 的 ``node_10_text_fx_summary`` 事件输出。
    """
    raw_draft_path = state.get("draft_path")
    if not raw_draft_path:
        # node_05 早退时草稿不存在(D7,2026-10-20 修):降级跳过,别抛 TypeError
        status_log = list(state.get("status_log", []) or [])
        status_log.append("node_10_inject_text_fx_skipped")
        return {
            "error_log": ["[node_10] state.draft_path 缺失,跳过字幕动画注入"],
            "status_log": status_log,
        }
    # job_id 与 node_09/node_10b 同源解析(公共 resolver)—— zh/en 池轮换一致
    try:
        job_id = resolve_job_id(state, config)
    except ValueError as exc:
        status_log = list(state.get("status_log", []) or [])
        status_log.append("node_10_inject_text_fx_skipped")
        return {
            "error_log": [f"[node_10] {exc},跳过字幕动画注入"],
            "status_log": status_log,
        }
    try:
        log, _ = apply_text_fx(
            Path(raw_draft_path).parent,
            state.get("status_log"),
            node_tag="node_10",
            done_tag="node_10_inject_text_fx_done",
            job_id=job_id,
            language="zh",
        )
    except BuildSpecLoadError as exc:
        status_log = list(state.get("status_log", []) or [])
        status_log.append(f"node_10_inject_text_fx_failed:{exc.status}")
        return {
            "status_log": status_log,
            "error_log": [
                f"[node_10] 文本装饰计划未写入({exc.status}): {exc.detail or exc}"
            ],
        }
    return {"status_log": log}


def _en_skipped_delta(reason: str, message: str) -> dict[str, Any]:
    """英文节点早退统一结果:稳定 skipped 标签 + error_log,不产生 done 标签。"""
    tags = [
        "node_10b_inject_text_fx_en_skipped",
        f"node_10b_inject_text_fx_en_skipped:{reason}",
    ]
    if reason == "language_mismatch":
        tags.append("node_10b_inject_text_fx_en_skipped_wrong_spec_language")
    return {"error_log": [message], "status_log": tags}


def inject_text_fx_en(state: WorkflowState, config: Optional[RunnableConfig] = None) -> dict:
    """英文分支节点 10b:为英文分支草稿发射字幕装饰计划(与中文共用同一核心)。

    - 目标:``state["draft_dir_en_branch"]`` 草稿目录的 spec sidecar。
    - **只返回 delta**:与中文主线节点同一超步并行,不能返回整份 state。
    - done_tag 用独立名字,避免被 status_log 的去重 reducer 与中文 node_10 合并成一条。
    - job_id 与中文主线 node_10 同源(公共 ``resolve_job_id``)—— **禁止**用英文
      草稿目录的上级名兜底;四级全空时显式降级跳过注入。
    - 第17期:只接受 ``language=en`` + ``text-en-*``;fork 复制的 zh spec / 缺失 /
      损坏 / 无英文字幕均按稳定 skipped 状态返回,不装饰中文字幕、不写 done。
    """
    draft_dir_raw = state.get("draft_dir_en_branch")
    if not draft_dir_raw:
        return _en_skipped_delta(
            "missing_draft_dir",
            "[node_10b] draft_dir_en_branch 缺失,跳过英文字幕动画与花字",
        )
    draft_file = Path(draft_dir_raw) / "draft_content.json"
    if not draft_file.exists():
        return _en_skipped_delta(
            "draft_missing",
            f"[node_10b] 英文分支草稿不存在,跳过: {draft_file}",
        )
    try:
        job_id = resolve_job_id(state, config)
    except ValueError as exc:
        return _en_skipped_delta(
            "job_id_unresolved",
            f"[node_10b] {exc},跳过英文字幕动画注入(降级,不伪装成功)",
        )
    try:
        log, summary = apply_text_fx(
            Path(draft_dir_raw),
            [],
            node_tag="node_10b",
            done_tag="node_10b_inject_text_fx_en_done",
            job_id=job_id,
            language="en",
        )
    except BuildSpecLoadError as exc:
        return _en_skipped_delta(
            exc.status,
            f"[node_10b] 文本装饰计划未写入({exc.status}): {exc.detail or exc}",
        )
    return {
        "status_log": [
            *log,
            f"node_10b_text_animations_selected:{summary.get('animations_selected', 0)}",
        ],
    }
