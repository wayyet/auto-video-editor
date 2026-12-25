"""第18期:跨任务效果轮换单元测试。

覆盖:
- 效果身份/生成指纹/最终草稿指纹提取(md5 从 path 解析、hook 分离、md5 缺失标记);
- 花字/字幕 intro/outro/视频特效/开场钩子的排除集选取、严格 no_alternative 与
  非严格显式复用、fixed 冲突;
- zh/en 经任务效果决策快照共享同一份选择;
- join QA 的跨任务碰撞指标与轮换降级报告。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import config
import nodes._text_flower as text_flower_mod
import nodes.node_09_inject_fx as node09_mod
import nodes.node_09b_inject_opening_hook as node09b_mod
import nodes.node_10_inject_text_fx as node10_mod
from db.effect_rotation_repository import InMemoryEffectRotationStore
from jy_common import effect_rotation
from jy_common.effect_identity import (
    KIND_OPENING_HOOK_EFFECT,
    KIND_TEXT_ANIMATION_INTRO,
    KIND_TEXT_ANIMATION_OUTRO,
    KIND_TEXT_FLOWER,
    KIND_VIDEO_EFFECTS,
    extract_final_draft_fingerprint,
    extract_generated_fingerprint,
    identity_key,
    make_identity,
)
from jy_common.template_library import TemplateLibrary


def _row_identity(kind: str, row: dict[str, Any]) -> dict[str, Any]:
    return make_identity(
        kind,
        row.get("effect_id"),
        row.get("resource_id"),
        row.get("md5"),
        row.get("name"),
    )


def _row_key(kind: str, row: dict[str, Any]) -> tuple[str, str, str, str]:
    key = identity_key(_row_identity(kind, row))
    assert key is not None
    return key


# ---------------------------------------------------------------------------
# 身份与指纹
# ---------------------------------------------------------------------------
def test_fingerprint_extraction_from_spec_and_draft() -> None:
    spec = {
        "text_decorations": [
            {
                "text_effect": {
                    "name": "花字甲",
                    "effect_id": "7000000000000000001",
                    "resource_id": "7000000000000000001",
                    "md5": "a" * 32,
                },
                "animations": [
                    {
                        "kind": "in",
                        "name": "入场甲",
                        "effect_id": "8001",
                        "resource_id": "8001",
                        "md5": "b" * 32,
                    },
                    {
                        "kind": "out",
                        "name": "出场甲",
                        "effect_id": "8002",
                        "resource_id": "8002",
                        "md5": "c" * 32,
                    },
                ],
            }
        ],
        "video_effects": [
            {
                "name": "特效甲",
                "effect_id": "9001",
                "resource_id": "9000000000000000001",
                "md5": "d" * 32,
            }
        ],
    }
    generated = extract_generated_fingerprint(spec)
    assert generated[KIND_TEXT_FLOWER]["effect_id"] == "7000000000000000001"
    assert generated[KIND_TEXT_ANIMATION_INTRO]["name"] == "入场甲"
    assert generated[KIND_TEXT_ANIMATION_OUTRO]["name"] == "出场甲"
    assert [i["effect_id"] for i in generated[KIND_VIDEO_EFFECTS]] == ["9001"]
    assert generated[KIND_VIDEO_EFFECTS][0]["md5_missing"] is False

    draft = {
        "materials": {
            "effects": [
                {
                    "id": "fx-1",
                    "type": "text_effect",
                    "effect_id": "7000000000000000001",
                    "resource_id": "7000000000000000001",
                    "name": "花字甲",
                    "path": "C:/Cache/artistEffect/7000000000000000001/" + "a" * 32,
                },
                {
                    "id": "fx-orphan",
                    "type": "text_effect",
                    "effect_id": "7000000000000000099",
                    "resource_id": "7000000000000000099",
                    "name": "孤儿花字",
                    "path": "",
                },
            ],
            "material_animations": [
                {
                    "id": "anim-group-1",
                    "type": "sticker_animation",
                    "animations": [
                        {
                            "type": "in",
                            "name": "入场甲",
                            "resource_id": "8001",
                            "path": "C:/Cache/effect/8001/" + "b" * 32,
                        },
                        {
                            "type": "out",
                            "name": "出场甲",
                            "resource_id": "8002",
                            "path": "C:/Cache/effect/8002/" + "c" * 32,
                        },
                    ],
                },
                {
                    "id": "sticker-anim-orphan",
                    "type": "sticker_animation",
                    "animations": [
                        {
                            "type": "in",
                            "name": "贴纸动画",
                            "resource_id": "9999",
                            "path": "C:/Cache/effect/9999/" + "e" * 32,
                        }
                    ],
                },
            ],
            "video_effects": [
                {
                    "id": "vfx-0",
                    "name": "特效甲",
                    "effect_id": "9001",
                    "resource_id": "9000000000000000001",
                    "path": "C:/Cache/effect/9001/" + "d" * 32,
                },
                {
                    "id": "hook-effect-1",
                    "name": "CCD闪光",
                    "effect_id": "4007303",
                    "resource_id": "7130585796020539941",
                    "path": "C:/Cache/effect/4007303/" + "f" * 32,
                },
            ],
        },
        "tracks": [
            {
                "type": "video",
                "segments": [
                    {"material_id": "clip-1", "extra_material_refs": ["vfx-0", "hook-effect-1"]},
                ],
            },
            {
                "type": "text",
                "segments": [
                    {"material_id": "text-zh-1", "extra_material_refs": ["anim-group-1", "fx-1"]},
                    {"material_id": "hook-title-1", "extra_material_refs": ["anim-hook-title-1"]},
                ],
            },
            {
                "type": "sticker",
                "segments": [{"material_id": "sticker-anim-orphan"}],
            },
        ],
    }
    final = extract_final_draft_fingerprint(draft)
    assert final[KIND_TEXT_FLOWER][0]["md5"] == "a" * 32
    # 只解析有效引用:未被 segment 引用的孤儿花字不计入
    assert len(final[KIND_TEXT_FLOWER]) == 1
    assert final[KIND_TEXT_FLOWER][0]["effect_id"] == "7000000000000000001"
    assert final[KIND_TEXT_ANIMATION_INTRO][0]["md5"] == "b" * 32
    assert final[KIND_TEXT_ANIMATION_OUTRO][0]["md5"] == "c" * 32
    # 贴纸动画不被计入文字动画
    assert len(final[KIND_TEXT_ANIMATION_INTRO]) == 1
    assert final[KIND_VIDEO_EFFECTS][0]["md5"] == "d" * 32
    assert final[KIND_OPENING_HOOK_EFFECT][0]["effect_id"] == "4007303"
    # 未被引用的孤儿 video_effect 不计入(此处仅 hook 被引用,正常 vfx 已引用)
    assert len(final[KIND_VIDEO_EFFECTS]) == 1
    # 缺失 md5 的显式标记
    no_md5 = extract_final_draft_fingerprint(
        {
            "materials": {
                "effects": [
                    {
                        "id": "fx-1",
                        "type": "text_effect",
                        "effect_id": "7000000000000000002",
                        "resource_id": "7000000000000000002",
                        "name": "无md5花字",
                        "path": "",
                    }
                ]
            },
            "tracks": [
                {
                    "type": "text",
                    "segments": [{"material_id": "t1", "extra_material_refs": ["fx-1"]}],
                }
            ],
        }
    )
    assert no_md5[KIND_TEXT_FLOWER][0]["md5_missing"] is True


# ---------------------------------------------------------------------------
# 花字选择
# ---------------------------------------------------------------------------
def _flower_rows() -> list[dict[str, Any]]:
    return [
        {
            "name": "花字A",
            "effect_id": "7100000000000000001",
            "resource_id": "7100000000000000001",
            "md5": "1" * 32,
            "verified": True,
            "enabled": True,
            "category_id": "panel-text-flower",
        },
        {
            "name": "花字B",
            "effect_id": "7100000000000000002",
            "resource_id": "7100000000000000002",
            "md5": "2" * 32,
            "verified": True,
            "enabled": True,
            "category_id": "panel-text-flower",
        },
    ]


def _flower_lib(rows: list[dict[str, Any]]) -> TemplateLibrary:
    return TemplateLibrary({"default_style": {}}, flower_lib={"flowers": rows})


def test_flower_rotation_excludes_previous_and_strict_no_alternative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _flower_rows()
    lib = _flower_lib(rows)
    monkeypatch.setattr(text_flower_mod, "flower_entry_status", lambda row, root: "ready")
    monkeypatch.setattr(text_flower_mod, "TEXT_FLOWER_POOL_MODE", "auto")
    excluded = {_row_key(KIND_TEXT_FLOWER, rows[0])}
    picked, audit = text_flower_mod._pick_flower(
        lib,
        "job-1",
        "/tmp/cache",
        exclude_identities=excluded,
        strict=True,
        rotation_active=True,
        previous_known=True,
    )
    assert picked is not None and picked["name"] == "花字B"
    assert audit["rotation_status"] == "rotated"
    assert audit["collision_avoided"] is True

    single = _flower_lib([rows[0]])
    picked, audit = text_flower_mod._pick_flower(
        single,
        "job-1",
        "/tmp/cache",
        exclude_identities=excluded,
        strict=True,
        rotation_active=True,
        previous_known=True,
    )
    assert picked is None
    assert audit["rotation_status"] == "no_alternative"
    assert audit["degraded_reason"] == "no_alternative_after_exclusion"

    warnings, summary = text_flower_mod.select_text_flower(
        single,
        job_id="job-1",
        enabled=True,
        tag="node_10",
        cache_root="/tmp/cache",
        exclude_identities=excluded,
        strict=True,
        rotation_active=True,
        previous_known=True,
    )
    assert summary["status"] == "no_alternative"
    assert summary["selected"] is None
    assert any("no_alternative_after_exclusion" in w for w in warnings)


def test_flower_rotation_non_strict_reuses_previous_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _flower_rows()
    single = _flower_lib([rows[0]])
    monkeypatch.setattr(text_flower_mod, "flower_entry_status", lambda row, root: "ready")
    monkeypatch.setattr(text_flower_mod, "TEXT_FLOWER_POOL_MODE", "auto")
    warnings, summary = text_flower_mod.select_text_flower(
        single,
        job_id="job-1",
        enabled=True,
        tag="node_10",
        cache_root="/tmp/cache",
        exclude_identities={_row_key(KIND_TEXT_FLOWER, rows[0])},
        strict=False,
        rotation_active=True,
        previous_known=True,
    )
    assert summary["status"] == "selected"
    assert summary["selected"]["name"] == "花字A"
    assert summary["selection_audit"]["rotation_status"] == "no_alternative_reused_previous"
    assert summary["selection_audit"]["reused_previous"] is True
    assert any("no_alternative_reused_previous" in w for w in warnings)


def test_flower_fixed_mode_conflict_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _flower_rows()
    lib = _flower_lib(rows)
    monkeypatch.setattr(text_flower_mod, "flower_entry_status", lambda row, root: "ready")
    monkeypatch.setattr(text_flower_mod, "TEXT_FLOWER_POOL_MODE", "fixed")
    monkeypatch.setattr(text_flower_mod, "TEXT_FLOWER_NAME", "花字A")
    excluded = {_row_key(KIND_TEXT_FLOWER, rows[0])}
    picked, audit = text_flower_mod._pick_flower(
        lib,
        "job-1",
        "/tmp/cache",
        exclude_identities=excluded,
        strict=True,
        rotation_active=True,
        previous_known=True,
        fixed_fallback="strict",
    )
    assert picked is None
    assert audit["rotation_status"] == "conflict"
    assert audit["degraded_reason"] == "fixed_conflict"

    picked, audit = text_flower_mod._pick_flower(
        lib,
        "job-1",
        "/tmp/cache",
        exclude_identities=excluded,
        strict=True,
        rotation_active=True,
        previous_known=True,
        fixed_fallback="next_available",
    )
    assert picked is not None and picked["name"] == "花字B"
    assert audit["rotation_status"] == "fixed_conflict_fallback"


# ---------------------------------------------------------------------------
# 字幕 intro/outro 动画
# ---------------------------------------------------------------------------
def _anim_rows(kind: str) -> list[dict[str, Any]]:
    return [
        {
            "name": f"{kind}-A",
            "effect_id": f"{kind}01",
            "resource_id": f"{kind}01",
            "md5": "a" * 32,
            "is_vip": True,
            "verified": True,
            "duration_s": 0.5,
        },
        {
            "name": f"{kind}-B",
            "effect_id": f"{kind}02",
            "resource_id": f"{kind}02",
            "md5": "b" * 32,
            "is_vip": True,
            "verified": True,
            "duration_s": 0.5,
        },
    ]


def test_text_animation_pool_excludes_previous(monkeypatch: pytest.MonkeyPatch) -> None:
    intro_rows = _anim_rows("intro")
    outro_rows = _anim_rows("outro")
    lib = TemplateLibrary(
        {"default_style": {}},
        text_lib={"intro": intro_rows, "outro": outro_rows},
    )
    monkeypatch.setattr(node10_mod, "_animation_usable", lambda meta: True)
    excluded_intro = {_row_key(KIND_TEXT_ANIMATION_INTRO, intro_rows[0])}
    excluded_outro = {_row_key(KIND_TEXT_ANIMATION_OUTRO, outro_rows[0])}
    warnings, summary = node10_mod._select_text_animations(
        lib,
        "node_10",
        "job-1",
        intro_exclude=excluded_intro,
        outro_exclude=excluded_outro,
        strict=True,
        rotation_active=True,
        previous_known=True,
    )
    assert warnings == []
    assert summary["intro"]["selected"]["name"] == "intro-B"
    assert summary["outro"]["selected"]["name"] == "outro-B"
    assert summary["intro"]["selection_audit"]["rotation_status"] == "rotated"
    assert summary["intro"]["selection_audit"]["collision_avoided"] is True
    assert summary["outro"]["selection_audit"]["collision_avoided"] is True

    all_intro = {_row_key(KIND_TEXT_ANIMATION_INTRO, row) for row in intro_rows}
    picked, audit = node10_mod._pick_intro_animation(
        lib,
        "job-1",
        exclude_identities=all_intro,
        strict=True,
        rotation_active=True,
        previous_known=True,
    )
    assert picked is None
    assert audit["rotation_status"] == "no_alternative"
    assert audit["degraded_reason"] == "no_alternative_after_exclusion"

    picked, audit = node10_mod._pick_intro_animation(
        lib,
        "job-1",
        exclude_identities=all_intro,
        strict=False,
        rotation_active=True,
        previous_known=True,
    )
    assert picked is not None
    assert audit["rotation_status"] == "no_alternative_reused_previous"
    assert audit["reused_previous"] is True


# ---------------------------------------------------------------------------
# 视频特效
# ---------------------------------------------------------------------------
def _fx_lib() -> TemplateLibrary:
    names = ["特效甲", "特效乙", "特效丙"]
    template = {
        "video_effects": [
            {"name": name, "intensity": 0.5} for name in names
        ]
    }
    fx_lib = {
        "video_effects": [
            {
                "name": name,
                "effect_id": f"10000000000000000{idx:02d}",
                "resource_id": f"10000000000000000{idx:02d}",
                "md5": f"{idx}" * 32,
            }
            for idx, name in enumerate(names, start=1)
        ]
    }
    return TemplateLibrary(template, fx_lib=fx_lib)


def _fx_draft(n_segments: int = 7) -> dict[str, Any]:
    segments = [
        {"id": f"s{i}", "target_timerange": {"start": i * 1_000_000, "duration": 1_000_000}}
        for i in range(n_segments)
    ]
    return {"materials": {}, "tracks": [{"type": "video", "segments": segments}]}


def test_video_effects_rotation_excludes_and_limits_mounts() -> None:
    lib = _fx_lib()
    rows = lib.video_effect_candidates()
    meta_a = lib.pick_video_effect_by_name(rows[0]["name"])
    assert meta_a is not None
    excluded = {_row_key(KIND_VIDEO_EFFECTS, meta_a)}
    transitions, effects, warnings, summary = node09_mod._plan_fx_into(
        _fx_draft(7),
        lib,
        [],
        "job-1",
        False,
        exclude_video_effect_identities=excluded,
        rotation_active=True,
        rotation_strict=True,
        rotation_seed_extra="0",
        previous_known=True,
    )
    assert transitions == []
    assert summary["video_effects_rotation_status"] == "rotated"
    assert summary["video_effects_collision_avoided"] is True
    assert summary["video_effects_mounts_requested"] == 3
    assert summary["video_effects_mounts_written"] == 2
    assert summary["video_effects_mounts_limited_by_rotation"] is True
    assert len(effects) == 2
    names = [item["name"] for item in effects]
    assert "特效甲" not in names
    assert len(set(names)) == len(names)
    assert all(item.get("md5") for item in effects)
    assert any("缩减" in w for w in warnings)


def test_video_effects_strict_no_alternative_and_reuse() -> None:
    lib = _fx_lib()
    all_keys = {
        _row_key(KIND_VIDEO_EFFECTS, lib.pick_video_effect_by_name(name))
        for name in ("特效甲", "特效乙", "特效丙")
    }
    _, effects, warnings, summary = node09_mod._plan_fx_into(
        _fx_draft(7),
        lib,
        [],
        "job-1",
        False,
        exclude_video_effect_identities=all_keys,
        rotation_active=True,
        rotation_strict=True,
        previous_known=True,
    )
    assert effects == []
    assert summary["video_effects_written"] == 0
    assert summary["video_effects_rotation_status"] == "no_alternative"
    assert any("no_alternative_after_exclusion" in w for w in warnings)

    _, effects, warnings, summary = node09_mod._plan_fx_into(
        _fx_draft(7),
        lib,
        [],
        "job-1",
        False,
        exclude_video_effect_identities=all_keys,
        rotation_active=True,
        rotation_strict=False,
        previous_known=True,
    )
    assert len(effects) == 3
    assert summary["video_effects_rotation_status"] == "no_alternative_reused_previous"
    assert summary["video_effects_reused_previous"] is True
    assert any("显式复用" in w for w in warnings)


def test_video_effects_legacy_formula_unchanged_without_rotation() -> None:
    lib = _fx_lib()
    _, effects, _, summary = node09_mod._plan_fx_into(
        _fx_draft(7), lib, [], "job-1", False
    )
    assert [item["name"] for item in effects] == ["特效甲", "特效乙", "特效丙"]
    assert summary["video_effects_rotation_status"] == "disabled"


# ---------------------------------------------------------------------------
# 开场钩子
# ---------------------------------------------------------------------------
def test_hook_rotation_availability_and_exclusion(monkeypatch: pytest.MonkeyPatch) -> None:
    ccd, flash = node09b_mod.HOOK_EFFECT_CANDIDATES
    monkeypatch.setattr(node09b_mod, "_available_hook_effects", lambda: [ccd, flash])
    monkeypatch.setattr(config, "OPENING_HOOK_ROTATION_MODE", "rotate")
    monkeypatch.setattr(config, "EFFECT_ROTATION_STRICT", True)
    ctx = effect_rotation.RotationContext(
        enabled=True,
        scope_key="default",
        thread_id="job-1",
        state_store="memory",
        previous_known=True,
        excluded_by_kind={
            KIND_OPENING_HOOK_EFFECT: {_row_key(KIND_OPENING_HOOK_EFFECT, ccd)}
        },
    )
    chosen, audit = node09b_mod._select_hook_effect("job-1", ctx)
    assert chosen is not None and chosen["name"] == "闪白"
    assert audit["rotation_status"] == "rotated"
    assert audit["collision_avoided"] is True

    ctx_both = effect_rotation.RotationContext(
        enabled=True,
        scope_key="default",
        thread_id="job-1",
        state_store="memory",
        previous_known=True,
        excluded_by_kind={
            KIND_OPENING_HOOK_EFFECT: {
                _row_key(KIND_OPENING_HOOK_EFFECT, ccd),
                _row_key(KIND_OPENING_HOOK_EFFECT, flash),
            }
        },
    )
    chosen, audit = node09b_mod._select_hook_effect("job-1", ctx_both)
    assert chosen is None
    assert audit["rotation_status"] == "no_alternative"
    assert audit["degraded_reason"] == "no_alternative_after_exclusion"

    monkeypatch.setattr(config, "EFFECT_ROTATION_STRICT", False)
    chosen, audit = node09b_mod._select_hook_effect("job-1", ctx_both)
    assert chosen is not None
    assert audit["rotation_status"] == "no_alternative_reused_previous"
    assert audit["reused_previous"] is True

    monkeypatch.setattr(config, "OPENING_HOOK_ROTATION_MODE", "fixed")
    chosen, audit = node09b_mod._select_hook_effect("job-1", ctx_both)
    assert chosen is not None and chosen["name"] == "CCD闪光"
    assert audit["rotation_status"] == "fixed_exempt"

    monkeypatch.setattr(node09b_mod, "_available_hook_effects", lambda: [])
    chosen, audit = node09b_mod._select_hook_effect("job-1", ctx)
    assert chosen is None
    assert audit["rotation_status"] == "no_alternative"
    assert audit["degraded_reason"] == "no_available_hook_effect"


# ---------------------------------------------------------------------------
# zh/en 快照共享
# ---------------------------------------------------------------------------
def _seed_spec(draft_dir: Path, *, language: str, ids: tuple[str, ...]) -> None:
    from jianying_sdk.spec import SubtitleSpec
    from nodes._draft_build_spec import replace_spec_sections, set_spec_language

    draft_dir.mkdir(parents=True, exist_ok=True)
    (draft_dir / "draft_content.json").write_text(
        json.dumps({"canvas_config": {"width": 1080, "height": 1920}}, ensure_ascii=False),
        encoding="utf-8",
    )
    replace_spec_sections(
        draft_dir,
        language=language,
        subtitles=[
            SubtitleSpec(
                subtitle_id=tid,
                text=f"字幕{i + 1}",
                start_us=i * 1_000_000,
                end_us=(i + 1) * 1_000_000,
                language=language,  # type: ignore[arg-type]
            )
            for i, tid in enumerate(ids)
        ],
    )
    set_spec_language(draft_dir, language)


def test_zh_en_share_rotation_snapshot_and_record_reservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jy_common.template_library import load_resource_libraries

    lib = load_resource_libraries(
        fx_template="templates/fx_template.json",
        fx_resource="templates/fx_resource_library.json",
        text_resource="templates/text_resource_library.json",
    )
    intro_rows = [r for r in lib.list_text_animation_rows("intro", vip_only=True) if r.get("verified")]
    outro_rows = [r for r in lib.list_text_animation_rows("outro", vip_only=True) if r.get("verified")]
    assert len(intro_rows) >= 2 and len(outro_rows) >= 2
    prev_effective = {
        "text_flower": [],
        "text_animation_intro": [_row_identity(KIND_TEXT_ANIMATION_INTRO, intro_rows[0])],
        "text_animation_outro": [_row_identity(KIND_TEXT_ANIMATION_OUTRO, outro_rows[0])],
        "video_effects": [],
        "opening_hook_effect": [],
    }
    store = InMemoryEffectRotationStore()
    store.begin_reservation("default", "prev-job")
    store.commit_reservation(
        "default",
        "prev-job",
        committed_payload={
            "schema_version": 1,
            "thread_id": "prev-job",
            "scope_key": "default",
            "generated": {},
            "final_draft": {},
            "effective": prev_effective,
        },
    )
    monkeypatch.setattr(config, "EFFECT_ROTATION_ENABLED", True)
    monkeypatch.setattr(config, "EFFECT_ROTATION_STRICT", True)
    monkeypatch.setattr(effect_rotation, "_store_factory", lambda: store)

    zh_dir = tmp_path / "zh_draft"
    en_dir = tmp_path / "en_draft"
    _seed_spec(zh_dir, language="zh", ids=("text-zh-1", "text-zh-2"))
    _seed_spec(en_dir, language="en", ids=("text-en-1", "text-en-2"))

    ctx = effect_rotation.begin_rotation("job-shared", {"draft_path": str(zh_dir / "draft_content.json")})
    assert ctx.previous_known is True
    assert ctx.previous_thread_id == "prev-job"

    log_zh, summary_zh = node10_mod.apply_text_fx(
        zh_dir,
        [],
        node_tag="node_10",
        done_tag="node_10_done",
        job_id="job-shared",
        language="zh",
        rotation_context=ctx,
        snapshot_dir=zh_dir,
    )
    log_en, summary_en = node10_mod.apply_text_fx(
        en_dir,
        [],
        node_tag="node_10b",
        done_tag="node_10b_done",
        job_id="job-shared",
        language="en",
        rotation_context=ctx,
        snapshot_dir=zh_dir,
    )
    assert summary_zh["intro"]["selected"]["effect_id"] == summary_en["intro"]["selected"]["effect_id"]
    assert summary_zh["outro"]["selected"]["effect_id"] == summary_en["outro"]["selected"]["effect_id"]
    assert summary_zh["intro"]["selected"]["name"] == intro_rows[1]["name"]
    assert summary_zh["outro"]["selected"]["name"] == outro_rows[1]["name"]
    assert summary_zh["effect_rotation"]["rotation_status"] == "rotated"
    assert summary_zh["effect_rotation"]["collision_avoided"] is True

    from nodes._draft_build_spec import load_build_spec

    zh_spec = load_build_spec(zh_dir)
    en_spec = load_build_spec(en_dir)
    zh_anims = [(a.kind, a.effect_id) for d in zh_spec.text_decorations for a in d.animations]
    en_anims = [(a.kind, a.effect_id) for d in en_spec.text_decorations for a in d.animations]
    assert zh_anims == en_anims
    assert ("in", intro_rows[1]["effect_id"]) in zh_anims
    assert ("out", outro_rows[1]["effect_id"]) in zh_anims

    snapshot = effect_rotation.load_snapshot(zh_dir)
    assert snapshot is not None
    assert snapshot["job_id"] == "job-shared"
    assert snapshot["scope_key"] == "default"
    assert snapshot["previous_thread_id"] == "prev-job"
    assert snapshot["selections"]["text_fx"]["rotation_audit"]["rotation_status"] == "rotated"
    raw_snapshot = (zh_dir / effect_rotation.SNAPSHOT_FILE_NAME).read_text(encoding="utf-8")
    assert "Cache" not in raw_snapshot or "<local_cache_root>" in raw_snapshot

    reservations = {r["thread_id"]: r for r in store.list_reservations("default")}
    reserved_fp = reservations["job-shared"]["reserved_fingerprint"]
    assert reserved_fp[KIND_TEXT_ANIMATION_INTRO]["effect_id"] == intro_rows[1]["effect_id"]
    assert reserved_fp[KIND_TEXT_ANIMATION_OUTRO]["effect_id"] == outro_rows[1]["effect_id"]


# ---------------------------------------------------------------------------
# join QA 轮换报告
# ---------------------------------------------------------------------------
def test_join_rotation_report_detects_collision_and_degradation(tmp_path: Path) -> None:
    from nodes.node_join_before_delivery import _evaluate_effect_rotation

    flower = {
        "kind": KIND_TEXT_FLOWER,
        "effect_id": "7200000000000000001",
        "resource_id": "7200000000000000001",
        "md5": "a" * 32,
        "name": "花字甲",
        "md5_missing": False,
    }
    snapshot = {
        "schema_version": 1,
        "job_id": "job-new",
        "scope_key": "default",
        "rotation_enabled": True,
        "state_store": "postgres",
        "previous_thread_id": "job-old",
        "previous_fingerprint": {KIND_TEXT_FLOWER: [flower]},
        "previous_known": True,
        "commit_status": "committed",
        "effective_source": "final_draft",
        "audit": {
            "rotation_status": "no_alternative",
            "degraded_categories": ["text_flower"],
        },
        "selections": {
            "text_flower": {
                "status": "no_alternative",
                "selected": None,
                "rotation_status": "no_alternative",
                "degraded_reason": "no_alternative_after_exclusion",
            }
        },
    }
    effect_rotation.save_snapshot(tmp_path, snapshot)
    draft = {
        "materials": {
            "effects": [
                {
                    "id": "fx-1",
                    "type": "text_effect",
                    "effect_id": flower["effect_id"],
                    "resource_id": flower["resource_id"],
                    "name": "花字甲",
                    "path": "C:/Cache/artistEffect/" + flower["effect_id"] + "/" + flower["md5"],
                }
            ],
            "texts": [{"id": "text-zh-1"}],
        },
        "tracks": [
            {
                "type": "text",
                "segments": [
                    {"material_id": "text-zh-1", "extra_material_refs": ["fx-1"]},
                    {"material_id": "hook-title-1", "extra_material_refs": ["fx-1"]},
                ],
            }
        ],
    }
    state = {"draft_path": str(tmp_path / "draft_content.json")}
    report = _evaluate_effect_rotation(state, draft, None)
    assert report["status"] == "collision"
    assert report["metrics"]["text_flower_applied_count"] == 1
    assert report["metrics"]["text_flower_unique_identity_count"] == 1
    assert report["metrics"]["previous_flower_collision"] == 1
    assert report["degraded_categories"] == ["text_flower"]
    assert any("效果轮换未通过" in detail for detail in report["issues"])
    assert any("跨任务效果重复" in detail for detail in report["issues"])
    assert report["collision_identities"][0]["effect_id"] == flower["effect_id"]


# ---------------------------------------------------------------------------
# node_09 → node_09b 端到端(内存仓储)
# ---------------------------------------------------------------------------
def _e2e_fx_lib() -> TemplateLibrary:
    data = {
        "transition_semantic_map": {"fade": "pool_gentle", "cut": None},
        "transition_pools": {"pool_gentle": ["甲转场"]},
        "video_effects": [
            {"name": "特效甲", "intensity": 0.5},
            {"name": "特效乙", "intensity": 0.5},
        ],
    }
    fx_lib = {
        "transitions": [
            {
                "name": "甲转场",
                "is_vip": False,
                "resource_id": "7000000000000000001",
                "effect_id": "T1",
                "md5": "m" * 32,
                "default_duration_s": 0.5,
                "is_overlap": False,
            }
        ],
        "video_effects": [
            {
                "name": "特效甲",
                "effect_id": "1000000000000000001",
                "resource_id": "1000000000000000001",
                "md5": "1" * 32,
            },
            {
                "name": "特效乙",
                "effect_id": "1000000000000000002",
                "resource_id": "1000000000000000002",
                "md5": "2" * 32,
            },
        ],
    }
    return TemplateLibrary(data, fx_lib=fx_lib, text_lib={})


def test_node09_and_node09b_rotation_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft_dir = tmp_path / "AutoVideo_job-e2e"
    draft_dir.mkdir(parents=True, exist_ok=True)
    draft_file = draft_dir / "draft_content.json"
    segs = [
        {"id": f"s{i + 1}", "target_timerange": {"start": i * 10_000_000, "duration": 10_000_000}}
        for i in range(3)
    ]
    draft = {
        "canvas_config": {"width": 1080, "height": 1920},
        "duration": 30_000_000,
        "materials": {
            "texts": [
                {
                    "id": "text-zh-1",
                    "content": "马六甲海上清真寺,日落时分海面金光闪烁。",
                    "target_timerange": {"start": 0, "duration": 3_000_000},
                }
            ]
        },
        "tracks": [
            {"type": "video", "segments": segs},
            {
                "type": "text",
                "segments": [
                    {
                        "id": "seg-text-1",
                        "material_id": "text-zh-1",
                        "target_timerange": {"start": 0, "duration": 3_000_000},
                        "extra_material_refs": [],
                    }
                ],
            },
        ],
    }
    draft_file.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")

    lib = _e2e_fx_lib()
    monkeypatch.setattr(node09_mod, "load_resource_libraries", lambda **_kw: lib)
    monkeypatch.setattr(config, "EFFECT_ROTATION_ENABLED", True)
    monkeypatch.setattr(config, "EFFECT_ROTATION_STRICT", True)
    monkeypatch.setattr(config, "OPENING_HOOK_ENABLED", True)
    monkeypatch.setattr(config, "OPENING_HOOK_ROTATION_MODE", "rotate")
    monkeypatch.setattr(
        node09b_mod,
        "_available_hook_effects",
        lambda: [node09b_mod.HOOK_EFFECT_CANDIDATES[0]],
    )
    store = InMemoryEffectRotationStore()
    monkeypatch.setattr(effect_rotation, "_store_factory", lambda: store)

    meta_a = lib.pick_video_effect_by_name("特效甲")
    meta_b = lib.pick_video_effect_by_name("特效乙")
    assert meta_a is not None and meta_b is not None
    ident_a = _row_identity(KIND_VIDEO_EFFECTS, meta_a)
    prev_effective = {
        "text_flower": [],
        "text_animation_intro": [],
        "text_animation_outro": [],
        "video_effects": [ident_a],
        "opening_hook_effect": [],
    }
    store.begin_reservation("default", "prev-job")
    store.commit_reservation(
        "default",
        "prev-job",
        committed_payload={
            "schema_version": 1,
            "thread_id": "prev-job",
            "scope_key": "default",
            "generated": {},
            "final_draft": {},
            "effective": prev_effective,
        },
    )

    state: dict[str, Any] = {
        "draft_path": str(draft_file),
        "thread_id": "job-e2e",
        "status_log": [],
        "error_log": [],
    }
    out09 = node09_mod.inject_fx(state, None)
    assert "node_09_inject_fx_done" in out09["status_log"]
    from nodes._draft_build_spec import load_build_spec

    spec = load_build_spec(draft_dir)
    assert spec is not None
    assert [v.name for v in spec.video_effects] == ["特效乙"]
    snapshot = effect_rotation.load_snapshot(draft_dir)
    assert snapshot is not None
    assert snapshot["selections"]["video_effects"]["rotation_status"] == "rotated"
    assert snapshot["selections"]["video_effects"]["selected"][0]["effect_id"] == meta_b["effect_id"]

    # 模拟 node_11 已编译:把本轮唯一视频特效落到草稿,供最终草稿指纹提取
    draft = json.loads(draft_file.read_text(encoding="utf-8"))
    draft["materials"]["video_effects"] = [
        {
            "id": "vfx-0",
            "type": "video_effect",
            "name": meta_b["name"],
            "effect_id": meta_b["effect_id"],
            "resource_id": meta_b["resource_id"],
            "path": f"C:/Cache/effect/{meta_b['effect_id']}/{meta_b['md5']}",
        }
    ]
    draft["tracks"][0]["segments"][0].setdefault("extra_material_refs", []).append("vfx-0")
    draft_file.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")

    out09b = node09b_mod.inject_opening_hook(state, None)
    assert "node_09b_effect_rotation_committed" in out09b["status_log"]
    final_draft = json.loads(draft_file.read_text(encoding="utf-8"))
    hook_effects = [
        e for e in final_draft["materials"]["video_effects"] if e["id"].startswith("hook-effect-")
    ]
    assert len(hook_effects) == 1 and hook_effects[0]["effect_id"] == "4007303"

    snapshot = effect_rotation.load_snapshot(draft_dir)
    assert snapshot is not None
    assert snapshot["finalized"] is True
    assert snapshot["commit_status"] == "committed"
    assert snapshot["selections"]["opening_hook_effect"]["selected"]["effect_id"] == "4007303"
    assert snapshot["generated"]["video_effects"][0]["effect_id"] == meta_b["effect_id"]
    assert snapshot["generated"]["opening_hook_effect"]["effect_id"] == "4007303"
    assert snapshot["final_draft"]["zh"]["video_effects"][0]["effect_id"] == meta_b["effect_id"]
    assert snapshot["final_draft"]["zh"]["opening_hook_effect"][0]["effect_id"] == "4007303"

    rotation_state = store.get_rotation_state("default")
    assert rotation_state is not None
    assert rotation_state["last_committed_thread_id"] == "job-e2e"
    assert rotation_state["version"] == 2
    effective = rotation_state["last_committed_fingerprint"]["effective"]
    assert effective["video_effects"][0]["effect_id"] == meta_b["effect_id"]
    assert effective["opening_hook_effect"][0]["effect_id"] == "4007303"


def test_identity_excluded_matches_previous_md5_missing() -> None:
    """第19期:上一份最终草稿 md5 缺失时,按 (kind,effect_id,resource_id) 仍须命中排除。"""
    from jy_common.effect_identity import (
        KIND_VIDEO_EFFECTS,
        identity_key,
        is_identity_excluded,
        make_identity,
    )

    candidate = make_identity(
        KIND_VIDEO_EFFECTS, "eff-1", "res-1", "a" * 32, "精致辉光"
    )
    previous_no_md5 = {
        identity_key(make_identity(KIND_VIDEO_EFFECTS, "eff-1", "res-1", "", "精致辉光"))
    }
    assert is_identity_excluded(candidate, previous_no_md5) is True
    # 精确四元组一致(既有行为)
    assert is_identity_excluded(candidate, {identity_key(candidate)}) is True
    # effect/resource 不同不得误判为碰撞
    other = make_identity(KIND_VIDEO_EFFECTS, "eff-2", "res-2", "b" * 32, "其他")
    assert is_identity_excluded(other, previous_no_md5) is False
    # 候选侧 md5 缺失、排除侧带 md5(路径尾部解析出)也必须命中
    no_md5_candidate = make_identity(KIND_VIDEO_EFFECTS, "eff-1", "res-1", "", "精致辉光")
    assert is_identity_excluded(no_md5_candidate, {identity_key(candidate)}) is True
    assert is_identity_excluded(None, previous_no_md5) is False
    assert is_identity_excluded(candidate, set()) is False
