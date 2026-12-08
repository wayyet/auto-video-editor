"""文字气泡选取器单测(第13期阶段4 G4)。

覆盖 §6 G4 设计:双 ID、六态验证过滤(仅 cache_verified/client_preview_verified
为 ready)、确定性轮换(zh/en 一致)、开关关闭不发射、库空降级、与花字互斥接线。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jy_common.template_library import TemplateLibrary
from nodes._text_bubble import bubble_entry_status, select_text_bubble


def _bubble_lib(rows: list[dict]) -> TemplateLibrary:
    return TemplateLibrary(
        {"default_style": {}}, fx_lib={}, text_lib={}, flower_lib={},
        bubble_lib={"bubbles": rows},
    )


def _row(name: str, verification: str, *, enabled: bool = True) -> dict:
    return {
        "name": name,
        "effect_id": f"E-{name}",
        "resource_id": f"R-{name}",  # 双 ID 不同
        "verification": verification,
        "enabled": enabled,
    }


def _seed_position(job_id: str, pool_len: int) -> int:
    seed = int(hashlib.sha256(f"{job_id}|text_bubble_pool".encode("utf-8")).hexdigest()[:8], 16)
    return seed % pool_len


# ---------------------------------------------------------------------------
# 验证状态机
# ---------------------------------------------------------------------------
def test_bubble_entry_status_states() -> None:
    assert bubble_entry_status(_row("a", "cache_verified")) == "ready"
    assert bubble_entry_status(_row("b", "client_preview_verified")) == "ready"
    assert bubble_entry_status(_row("c", "structure_verified")) == "unverified"
    assert bubble_entry_status(_row("d", "degraded")) == "unverified"
    assert bubble_entry_status(_row("e", "unsupported")) == "unverified"
    assert bubble_entry_status(_row("f", "cache_verified", enabled=False)) == "disabled"
    no_ids = {"name": "g", "verification": "cache_verified"}
    assert bubble_entry_status(no_ids) == "missing_ids"


def test_switch_off_never_emits() -> None:
    lib = _bubble_lib([_row("a", "cache_verified")])
    warnings, summary = select_text_bubble(lib, job_id="j", enabled=False, tag="t")
    assert warnings == []
    assert summary["status"] == "disabled"
    assert summary["selected"] is None


def test_empty_lib_degrades() -> None:
    warnings, summary = select_text_bubble(
        _bubble_lib([]), job_id="j", enabled=True, tag="t"
    )
    assert summary["status"] == "degraded_no_resource"
    assert any("无可用文字气泡" in w for w in warnings)


def test_all_unverified_degrades() -> None:
    lib = _bubble_lib([_row("a", "structure_verified"), _row("b", "degraded")])
    warnings, summary = select_text_bubble(lib, job_id="j", enabled=True, tag="t")
    assert summary["status"] == "degraded_no_resource"
    assert summary["selection_audit"]["status_counts"]["unverified"] == 2


# ---------------------------------------------------------------------------
# 确定性轮换 + 双 ID + 真实验证状态透传
# ---------------------------------------------------------------------------
def test_selection_is_deterministic_and_carries_real_fields() -> None:
    rows = [
        _row("a", "cache_verified"),
        _row("b", "client_preview_verified"),
        _row("c", "cache_verified"),
    ]
    lib = _bubble_lib(rows)
    _, s1 = select_text_bubble(lib, job_id="console-bubble-1", enabled=True, tag="t")
    _, s2 = select_text_bubble(lib, job_id="console-bubble-1", enabled=True, tag="t")
    assert s1["status"] == s2["status"] == "selected"
    assert s1["selected"] == s2["selected"], "同任务同结果(zh/en 一致)"
    expected = rows[_seed_position("console-bubble-1", len(rows))]
    assert s1["selected"]["name"] == expected["name"]
    assert s1["selected"]["effect_id"] == expected["effect_id"]
    assert s1["selected"]["resource_id"] == expected["resource_id"]
    assert s1["selected"]["effect_id"] != s1["selected"]["resource_id"], "双 ID 不同"
    # 关键:verification 取库条目真实值,不写死 cache_verified
    assert s1["selected"]["verification"] == expected["verification"]


def test_seed_member_unverified_falls_back_to_ready() -> None:
    rows = [_row("bad", "unsupported"), _row("ok", "client_preview_verified")]
    lib = _bubble_lib(rows)
    job_id = "bubble-fallback"
    assert _seed_position(job_id, 2) == 0, "前置:seed 落在未验证条目(否则换 job_id)"
    _, summary = select_text_bubble(lib, job_id=job_id, enabled=True, tag="t")
    assert summary["status"] == "selected"
    assert summary["selected"]["name"] == "ok"
    assert summary["selection_audit"]["fallback_offset"] == 1


# ---------------------------------------------------------------------------
# node_10 发射接线(spec 层)
# ---------------------------------------------------------------------------
def _tmp_spec_dir(tmp_path: Path) -> Path:
    (tmp_path / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return tmp_path


def _seed_subtitles(d: Path) -> None:
    from jianying_sdk.spec import SubtitleSpec
    from nodes._draft_build_spec import replace_spec_sections

    replace_spec_sections(d, subtitles=[
        SubtitleSpec(subtitle_id="text-zh-1", text="字幕1", start_us=0, end_us=1_500_000),
        SubtitleSpec(subtitle_id="text-zh-2", text="字幕2", start_us=1_500_000, end_us=3_000_000),
    ])


def test_node_10_emits_text_bubble_with_real_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """气泡开启且库有 ready 条目 → spec 每条字幕挂 text_bubble,verification 真实值。"""
    from jianying_sdk.spec import ResourceRef
    from nodes import node_10_inject_text_fx as n10
    from nodes._draft_build_spec import load_build_spec

    monkeypatch.setattr(n10, "TEXT_BUBBLE_ENABLED", True)
    fake_row = _row("实证气泡", "client_preview_verified")
    monkeypatch.setattr(
        n10, "load_resource_libraries",
        lambda **_kw: _bubble_lib([fake_row]),
    )
    d = _tmp_spec_dir(tmp_path)
    _seed_subtitles(d)
    log, summary = n10.apply_text_fx(d, [], node_tag="node_10", done_tag="done", job_id="j")

    assert summary["text_bubble"]["status"] == "selected"
    spec = load_build_spec(d)
    assert spec is not None and len(spec.text_decorations) == 2
    for deco in spec.text_decorations:
        assert isinstance(deco.text_bubble, ResourceRef)
        assert deco.text_bubble.effect_id == fake_row["effect_id"]
        assert deco.text_bubble.resource_id == fake_row["resource_id"]
        assert deco.text_bubble.verification == "client_preview_verified"
    assert any("text_bubble_selected" in t for t in log)


def test_node_10_bubble_selected_skips_flower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G4 §6.6:气泡真正选中 → 花字 enabled 被关(默认互斥)。"""
    from nodes import node_10_inject_text_fx as n10

    monkeypatch.setattr(n10, "TEXT_BUBBLE_ENABLED", True)
    monkeypatch.setattr(n10, "TEXT_FLOWER_ENABLED", True)
    fake_row = _row("实证气泡", "cache_verified")
    monkeypatch.setattr(n10, "load_resource_libraries", lambda **_kw: _bubble_lib([fake_row]))

    seen: dict[str, bool] = {}

    def _spy_flower(lib, *, job_id, enabled, tag):
        seen["flower_enabled"] = enabled
        return [], {"status": "disabled", "selected": None, "selection_audit": {}}

    monkeypatch.setattr(n10, "select_text_flower", _spy_flower)
    d = _tmp_spec_dir(tmp_path)
    _seed_subtitles(d)
    n10.apply_text_fx(d, [], node_tag="node_10", done_tag="done", job_id="j")
    assert seen["flower_enabled"] is False


def test_node_10_bubble_degraded_keeps_flower_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """气泡库空/降级 → 不改花字既有行为(enabled 仍为 True)。"""
    from nodes import node_10_inject_text_fx as n10

    monkeypatch.setattr(n10, "TEXT_BUBBLE_ENABLED", True)
    monkeypatch.setattr(n10, "TEXT_FLOWER_ENABLED", True)
    monkeypatch.setattr(n10, "load_resource_libraries", lambda **_kw: _bubble_lib([]))

    seen: dict[str, bool] = {}

    def _spy_flower(lib, *, job_id, enabled, tag):
        seen["flower_enabled"] = enabled
        return [], {"status": "disabled", "selected": None, "selection_audit": {}}

    monkeypatch.setattr(n10, "select_text_flower", _spy_flower)
    d = _tmp_spec_dir(tmp_path)
    _seed_subtitles(d)
    n10.apply_text_fx(d, [], node_tag="node_10", done_tag="done", job_id="j")
    assert seen["flower_enabled"] is True
