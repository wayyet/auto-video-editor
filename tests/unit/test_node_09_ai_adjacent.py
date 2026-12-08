"""G1(2026-12,D1=A):AI 邻接边界不挂原生转场、AI 片段不挂视频特效。

纯计算层单测(_ai_segment_flags / _plan_fx_into),配合 node_09 现有回归。
设计 §6 G1 测试 1-5、7 在此覆盖;测试 6(QA counts native/ai)见
test_qa_compile_degradation_visibility.py 与 test_join 补充用例。
"""
from __future__ import annotations

import pytest

from jy_common.template_library import TemplateLibrary
from nodes.node_09_inject_fx import _ai_segment_flags, _plan_fx_into
from tests.unit.test_node_09_inject_fx import _stub_lib


def _state_with_ai_clips(clip_ids: list[str]) -> dict:
    """storyline_plan:指定 clip_id 带 ai_transition_pair(模拟 AI 片段)。"""
    clips = []
    for i, cid in enumerate(clip_ids):
        clip = {"clip_id": cid}
        if cid.startswith("transition"):
            clip["ai_transition_pair"] = f"clip_{i:04d}->clip_{i + 2:04d}"
        clips.append(clip)
    return {"storyline_plan": {"clips": clips}}


def _draft(n: int, *, ai_positions: set[int] | None = None) -> dict:
    """n 段视频;AI 段的 material_name 设为 transition_XXXX 以匹配 plan。"""
    ai_positions = ai_positions or set()
    materials, segments = [], []
    for k in range(n):
        cid = f"transition_{k:04d}" if k in ai_positions else f"clip_{k:04d}"
        materials.append({"id": f"v{k}", "material_name": cid})
        segments.append({
            "id": f"seg-{k}",
            "material_id": f"v{k}",
            "target_timerange": {"start": k * 10_000_000, "duration": 10_000_000},
        })
    return {
        "materials": {"videos": materials},
        "tracks": [{"type": "video", "segments": segments}],
    }


def _flags(n: int, ai_positions: set[int]) -> list[bool]:
    state = _state_with_ai_clips([
        f"transition_{k:04d}" if k in ai_positions else f"clip_{k:04d}"
        for k in range(n)
    ])
    draft = _draft(n, ai_positions=ai_positions)
    from nodes.node_09_inject_fx import _sorted_video_segments
    from nodes._draft_io import find_video_track

    return _ai_segment_flags(_sorted_video_segments(find_video_track(draft)), draft, state)


LIB = _stub_lib(pools={"pool_gentle": ["甲转场", "乙转场"], "pool_whip": ["快闪"]},
                sem_map={"fade": "pool_gentle", "cut": None, "whip": "pool_whip"})


# ---------------------------------------------------------------------------
# _ai_segment_flags
# ---------------------------------------------------------------------------
def test_ai_flags_align_with_segments() -> None:
    assert _flags(3, {1}) == [False, True, False]
    assert _flags(4, {0, 2}) == [True, False, True, False]


def test_ai_flags_empty_without_plan() -> None:
    draft = _draft(3)
    from nodes.node_09_inject_fx import _sorted_video_segments
    from nodes._draft_io import find_video_track

    flags = _ai_segment_flags(
        _sorted_video_segments(find_video_track(draft)), draft, {}
    )
    assert flags == [False, False, False]


# ---------------------------------------------------------------------------
# _plan_fx_into:转场/特效跳过 AI 邻接
# ---------------------------------------------------------------------------
def test_main_ai_main_skips_both_boundaries() -> None:
    """[主, AI, 主] → 0 条转场,transitions_skipped_ai == 2。"""
    draft = _draft(3, ai_positions={1})
    trans, vfx, _warnings, summary = _plan_fx_into(
        draft, LIB, [None, None], "job", True, ai_flags=_flags(3, {1})
    )
    assert len(trans) == 0
    assert summary["transitions_skipped_ai"] == 2


def test_main_main_ai_main_main_only_boundaries_0_and_3() -> None:
    """[主, 主, AI, 主, 主] → 只有边界 0、3 有转场。"""
    draft = _draft(5, ai_positions={2})
    flags = _flags(5, {2})
    trans, _vfx, _w, summary = _plan_fx_into(
        draft, LIB, [None] * 4, "job", True, ai_flags=flags
    )
    assert [t["boundary_index"] for t in trans] == [0, 3]
    assert summary["transitions_skipped_ai"] == 2


def test_video_effects_avoid_ai_segments() -> None:
    """视频特效挂载位不落在 AI 片段上。"""
    draft = _draft(4, ai_positions={1})
    effects_lib = _stub_lib(
        pools={"pool_gentle": ["甲转场"]},
        effects=[{"name": "特效甲", "intensity": 0.5}],
        sem_map={"fade": "pool_gentle", "cut": None},
    )
    _trans, vfx, _w, _summary = _plan_fx_into(
        draft, effects_lib, [None] * 3, "job", False, ai_flags=_flags(4, {1})
    )
    # 段 1 是 AI 段,任何情况下都不应挂载特效
    assert all(item["segment_index"] != 1 for item in vfx)


def test_plan_missing_regression_matches_current() -> None:
    """计划缺失 → 与现状一致(ai_flags 全 False,所有边界都挂)。"""
    draft = _draft(3)
    trans, _vfx, _w, summary = _plan_fx_into(
        draft, LIB, [None, None], "job", True
    )
    assert len(trans) == 2
    assert summary["transitions_skipped_ai"] == 0


def test_opening_boost_with_ai_boundary_zero() -> None:
    """开场加强 + 边界 0 AI 邻接 → opening_boost_skipped_ai == True。"""
    draft = _draft(3, ai_positions={0})
    _trans, _vfx, warnings, summary = _plan_fx_into(
        draft, LIB, [None, None], "job", True, opening_boost=True,
        ai_flags=_flags(3, {0}),
    )
    assert summary["opening_boost_skipped_ai"] is True
    assert any("开场加强" in w for w in warnings)


def test_skip_disabled_flag_restores_current() -> None:
    """ai_flags=None(= FX_SKIP_AI_ADJACENT=false 的调用形态)→ 与现状一致。"""
    draft = _draft(3, ai_positions={1})
    trans, _vfx, _w, summary = _plan_fx_into(
        draft, LIB, [None, None], "job", True, ai_flags=None
    )
    assert len(trans) == 2
    assert summary["transitions_skipped_ai"] == 0
