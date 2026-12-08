"""阶段5 G3b 视频动画发射单测(设计 §6 G3b / §8.6)。

覆盖:池 verified 过滤(未实证恒不发射)、挂载位(首段+group 首段、跳过 AI)、
确定性轮换(zh/en 一致、跨进程稳定)、_emit_fx_spec 写入 spec、COMPILER_VERSION bump。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from jy_common.template_library import TemplateLibrary
from nodes.node_09_inject_fx import (
    _group_first_segment_indices,
    _plan_video_animations,
    _usable_video_animations,
)
from tests.unit.test_node_09_inject_fx import _VIP_ID_PATTERN


def _anim_row(name: str, *, verified: bool = True) -> dict:
    return {
        "name": name,
        "kind": "in",
        "effect_id": f"E-{name}",
        "resource_id": f"73119{abs(hash(name)) % 10**14:014d}",
        "md5": f"md5-{name}",
        "duration_s": 0.5,
        "is_vip": False,
        "verified": verified,
    }


def _lib(rows: list[dict]) -> TemplateLibrary:
    return TemplateLibrary({"video_animations": rows})


def _segments(n: int) -> list[dict]:
    return [
        {"id": f"seg-{k}", "target_timerange": {"start": k * 10_000_000, "duration": 10_000_000}}
        for k in range(n)
    ]


# ---------------------------------------------------------------------------
# verified 过滤:未实证恒不发射
# ---------------------------------------------------------------------------
def test_no_verified_pool_emits_nothing() -> None:
    lib = _lib([_anim_row("a", verified=False), _anim_row("b", verified=False)])
    assert _usable_video_animations(lib) == []
    plan, summary = _plan_video_animations(_segments(3), [False] * 3, lib, "j")
    assert plan == []
    assert summary["video_animations_pool_ready"] == 0
    assert summary["video_animations_written"] == 0


def test_unverified_filter_excludes_vip_no_md5_and_non_in() -> None:
    rows = [
        _anim_row("ok", verified=True),
        {**_anim_row("vip", verified=True), "is_vip": True},
        {**_anim_row("nomd5", verified=True), "md5": ""},
        {**_anim_row("out", verified=True), "kind": "out"},
        _anim_row("unverified", verified=False),
    ]
    usable = _usable_video_animations(_lib(rows))
    assert [r["name"] for r in usable] == ["ok"]


# ---------------------------------------------------------------------------
# 挂载位:首段 + group 首段,跳过 AI
# ---------------------------------------------------------------------------
def test_default_position_is_first_segment_only() -> None:
    lib = _lib([_anim_row("a")])
    plan, summary = _plan_video_animations(_segments(4), [False] * 4, lib, "j")
    assert [p["segment_index"] for p in plan] == [0]
    assert summary["video_animations_written"] == 1


def test_group_first_positions_plus_first() -> None:
    lib = _lib([_anim_row("a")])
    plan, _ = _plan_video_animations(_segments(5), [False] * 5, lib, "j", {2, 4})
    assert [p["segment_index"] for p in plan] == [0, 2, 4]


def test_ai_segment_is_skipped() -> None:
    lib = _lib([_anim_row("a")])
    # 首段是 AI → 不挂首段;group 首段 2 非 AI → 挂
    plan, _ = _plan_video_animations(_segments(4), [True, False, False, False], lib, "j", {0, 2})
    assert [p["segment_index"] for p in plan] == [2]


def test_group_first_segment_indices_maps_clip_id() -> None:
    """plan group 首 clip 的 material_name → segment 下标。"""
    draft = {
        "materials": {"videos": [
            {"id": "v0", "material_name": "clip_0"},
            {"id": "v1", "material_name": "clip_1"},
            {"id": "v2", "material_name": "clip_2"},
        ]},
    }
    segments = [
        {"id": "s0", "material_id": "v0", "target_timerange": {"start": 0, "duration": 1}},
        {"id": "s1", "material_id": "v1", "target_timerange": {"start": 1, "duration": 1}},
        {"id": "s2", "material_id": "v2", "target_timerange": {"start": 2, "duration": 1}},
    ]
    state = {"storyline_plan": {"clips": [
        {"clip_id": "clip_0", "group_id": "g1"},
        {"clip_id": "clip_1", "group_id": "g1"},
        {"clip_id": "clip_2", "group_id": "g2"},
    ]}}
    assert _group_first_segment_indices(segments, draft, state) == {0, 2}


# ---------------------------------------------------------------------------
# 确定性轮换
# ---------------------------------------------------------------------------
def test_rotation_is_deterministic() -> None:
    rows = [_anim_row("a"), _anim_row("b"), _anim_row("c")]
    lib = _lib(rows)
    p1, _ = _plan_video_animations(_segments(3), [False] * 3, lib, "job-x", {0, 1, 2})
    p2, _ = _plan_video_animations(_segments(3), [False] * 3, lib, "job-x", {0, 1, 2})
    assert [(p["segment_index"], p["effect_id"]) for p in p1] == [
        (p["segment_index"], p["effect_id"]) for p in p2
    ]


def test_plan_entry_fields() -> None:
    lib = _lib([_anim_row("入场")])
    plan, _ = _plan_video_animations(_segments(1), [False], lib, "j")
    (entry,) = plan
    assert entry["kind"] == "in"
    assert entry["duration_us"] == 500_000
    assert entry["name"] == "入场"
    assert _VIP_ID_PATTERN.match(entry["resource_id"])


# ---------------------------------------------------------------------------
# emit → spec
# ---------------------------------------------------------------------------
def test_emit_fx_spec_writes_video_animations(tmp_path: Path) -> None:
    from jianying_sdk.spec import VideoAnimationSpec
    from nodes._draft_build_spec import load_build_spec
    from nodes.node_09_inject_fx import _emit_fx_spec

    draft = {"materials": {}, "tracks": [{"type": "video", "segments": [
        {"id": "seg-0", "target_timerange": {"start": 0, "duration": 10_000_000}},
    ]}]}
    plan = [{
        "segment_index": 0, "kind": "in", "effect_id": "E-a", "resource_id": "R-a",
        "name": "入场", "duration_us": 500_000,
    }]
    log: list[str] = []
    _emit_fx_spec(tmp_path, draft, [], [], log, plan)
    spec = load_build_spec(tmp_path)
    assert spec is not None and len(spec.video_animations) == 1
    va = spec.video_animations[0]
    assert isinstance(va, VideoAnimationSpec)
    assert va.clip_id == "seg-0" and va.kind == "in" and va.duration_us == 500_000
    assert any("video_animations=1" in t for t in log)


def test_emit_fx_spec_default_empty_video_animations(tmp_path: Path) -> None:
    """不传动画计划 → spec 视频动画段为空(向后兼容旧调用)。"""
    from nodes._draft_build_spec import load_build_spec
    from nodes.node_09_inject_fx import _emit_fx_spec

    draft = {"materials": {}, "tracks": [{"type": "video", "segments": [
        {"id": "seg-0", "target_timerange": {"start": 0, "duration": 10_000_000}},
    ]}]}
    _emit_fx_spec(tmp_path, draft, [], [], [])
    spec = load_build_spec(tmp_path)
    assert spec is not None and spec.video_animations == []


# ---------------------------------------------------------------------------
# 版本 bump
# ---------------------------------------------------------------------------
def test_compiler_version_bumped_to_v2() -> None:
    from jianying_sdk.compiler import COMPILER_VERSION
    from jianying_sdk.spec import CompileMeta

    assert COMPILER_VERSION == "pyjy-adapter-v2"
    assert CompileMeta().compiler_version == COMPILER_VERSION
