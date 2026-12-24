"""第19期:资源规格/分组注册表与失败关闭单测(阶段 0/2)。"""

from __future__ import annotations

import json

import pytest

from jy_common.jianying_resource_candidates import (
    ensure_kind_parseable,
    parse_candidates_for_kinds,
    parser_supported_kinds,
)
from jy_common.jianying_resource_specs import (
    ACTION_SEMANTICS,
    JOB_PERSISTENCE,
    LEGACY_RESOURCE_KINDS,
    NEW_RESOURCE_KINDS,
    RESOURCE_GROUPS,
    RESOURCE_GROUP_KEYS,
    RESOURCE_SPECS,
    TASK_SCOPE,
    ResourceSpecError,
    archive_subdir_for,
    get_group_spec,
    get_resource_spec,
    group_blocking_reasons,
    group_catalog_snapshot,
    group_disabled_kinds,
    group_enabled,
    group_enabled_kinds,
    legacy_cache_config_attr_for,
    require_group_spec,
    require_resource_spec,
)
from jy_common.resource_cache import (
    archive_cache_root,
    candidate_cache_roots,
    legacy_cache_root,
    resolve_effect_cache_dir,
)

EXPECTED_GROUPS = {
    "text_bubble": (("text_bubble",), "文字装饰", "更新文字气泡"),
    "font": (("font",), "文字装饰", "更新字体"),
    "transition": (("transition",), "视频效果", "更新转场"),
    "video_effects": (
        ("video_scene_effect", "video_character_effect"),
        "视频效果",
        "更新视频画面/人物特效",
    ),
    "filter": (("filter",), "视频效果", "更新滤镜"),
    "sticker": (("sticker",), "贴纸", "更新贴纸"),
    "audio_effects": (
        ("audio_scene_effect", "tone_effect", "speech_to_song"),
        "音频",
        "更新音频场景音/音色/声音成曲",
    ),
}


def test_ten_new_kinds_registered_and_disabled():
    assert LEGACY_RESOURCE_KINDS == ("flower", "animation")
    assert len(NEW_RESOURCE_KINDS) == 10
    assert set(NEW_RESOURCE_KINDS) == {
        "text_bubble", "font", "transition", "video_scene_effect",
        "video_character_effect", "filter", "sticker",
        "audio_scene_effect", "tone_effect", "speech_to_song",
    }
    assert len(RESOURCE_SPECS) == 12
    for kind in NEW_RESOURCE_KINDS:
        spec = get_resource_spec(kind)
        assert spec is not None
        # 未完成实机证据:一律禁用,不得猜测缓存根/归档目录/身份 schema
        assert spec.enabled is False
        assert spec.archive_subdir is None
        assert spec.legacy_cache_config_attr is None
        assert spec.identity_scheme is None
        assert spec.evidence_state == "pending"
        assert spec.blocking_reason
        assert spec.evidence_ref
        assert spec.draft_parser_available is False
        assert spec.archive_path_builder_available is False
        assert spec.manifest_builder_available is False
        assert spec.verification["structure"] == "pending"
        assert spec.verification["cache"] == "pending"
        assert spec.verification["gui"] == "pending"
    # 旧 kind 行为保持不变
    for kind in LEGACY_RESOURCE_KINDS:
        spec = get_resource_spec(kind)
        assert spec is not None and spec.enabled is True
        assert spec.archive_subdir in ("artistEffect", "effect")
        assert spec.legacy_cache_config_attr in (
            "JIANYING_ARTIST_EFFECT_CACHE_ROOT",
            "JIANYING_CACHE_ROOT",
        )
        assert spec.blocking_reason == ""


def test_seven_groups_mapping_no_duplicate_or_omission():
    assert RESOURCE_GROUP_KEYS == tuple(EXPECTED_GROUPS.keys())
    all_kinds: list[str] = []
    for key, (kinds, category, label) in EXPECTED_GROUPS.items():
        group = get_group_spec(key)
        assert group is not None
        assert group.kinds == kinds
        assert group.category == category
        assert group.label == label
        all_kinds.extend(group.kinds)
        # 7 个分组在当前阶段全部未启用,且给出阻塞原因
        assert group_enabled(key) is False
        assert group_enabled_kinds(key) == ()
        assert set(group_disabled_kinds(key)) == set(group.kinds)
        assert group_blocking_reasons(key)
    assert len(all_kinds) == len(set(all_kinds))
    assert set(all_kinds) == set(NEW_RESOURCE_KINDS)


def test_unknown_kind_and_group_fail_closed():
    with pytest.raises(ResourceSpecError) as e:
        require_resource_spec("video_effect")
    assert e.value.code == "unknown_resource_kind"
    assert e.value.status_code == 400

    with pytest.raises(ResourceSpecError) as e:
        require_group_spec("legacy_text")
    assert e.value.code == "unknown_resource_group"
    assert get_group_spec("legacy_text") is None

    for kind in NEW_RESOURCE_KINDS:
        with pytest.raises(ResourceSpecError) as e:
            archive_subdir_for(kind)
        assert e.value.code == "resource_kind_not_enabled"
        assert e.value.status_code == 409
        with pytest.raises(ResourceSpecError):
            legacy_cache_config_attr_for(kind)

    assert archive_subdir_for("flower") == "artistEffect"
    assert archive_subdir_for("animation") == "effect"
    assert legacy_cache_config_attr_for("flower") == "JIANYING_ARTIST_EFFECT_CACHE_ROOT"
    assert legacy_cache_config_attr_for("animation") == "JIANYING_CACHE_ROOT"


def test_cache_resolver_never_falls_back_to_animation_root(tmp_path, monkeypatch):
    import config

    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(tmp_path / "resource"))
    monkeypatch.setattr(config, "JIANYING_CACHE_ROOT", str(tmp_path / "cache-effect"))
    for kind in ("text_bubble", "font", "transition", "sticker", "filter", "tone_effect"):
        with pytest.raises(ResourceSpecError):
            archive_cache_root(kind)
        with pytest.raises(ResourceSpecError):
            legacy_cache_root(kind)
        with pytest.raises(ResourceSpecError):
            candidate_cache_roots(kind)
        with pytest.raises(ResourceSpecError):
            resolve_effect_cache_dir(kind, "12345", "a" * 32)
    # 已启用旧 kind 仍正常
    roots = candidate_cache_roots("animation")
    assert [src for src, _ in roots] == ["archive", "cache"]
    assert roots[0][1] == tmp_path / "resource" / "effect"


def test_group_catalog_snapshot_semantics_and_disabled_reasons():
    snap = group_catalog_snapshot()
    assert snap["schema_version"] == 2
    assert snap["action_semantics"] == ACTION_SEMANTICS == "local_cache_sync_archive"
    assert snap["scope"] == TASK_SCOPE == "task_draft"
    assert snap["job_persistence"] == JOB_PERSISTENCE == "process_memory"
    assert "不主动云端下载" in snap["action_text"]
    assert "thread_id" in snap["scope_text"]
    assert "服务重启" in snap["job_persistence_text"]
    assert [g["key"] for g in snap["groups"]] == list(RESOURCE_GROUP_KEYS)
    for group in snap["groups"]:
        assert group["enabled"] is False
        assert group["blocking_reasons"]
        assert group["kind_specs"]
        for ks in group["kind_specs"]:
            assert ks["enabled"] is False
            assert ks["blocking_reason"]
    raw = json.dumps(snap, ensure_ascii=False)
    # 快照不含缓存根/归档目录等路径信息
    assert "artistEffect" not in raw
    assert "JIANYING_" not in raw


def test_candidate_parser_kind_dispatch_is_fail_closed():
    assert parser_supported_kinds() == ("animation", "flower")
    ensure_kind_parseable("flower")
    ensure_kind_parseable("animation")
    with pytest.raises(ResourceSpecError) as e:
        ensure_kind_parseable("text_bubble")
    assert e.value.code == "resource_kind_not_enabled"
    assert e.value.status_code == 409
    with pytest.raises(ResourceSpecError):
        ensure_kind_parseable("unknown_kind")
    with pytest.raises(ResourceSpecError):
        parse_candidates_for_kinds({}, ["sticker"])

    # 仅请求已启用 kind:正常返回解析结构(空草稿候选为空但结构完整)
    out = parse_candidates_for_kinds({}, ["flower"])
    assert isinstance(out.get("candidates"), list)
    assert out["candidates"] == []
    assert out["summary"]["candidate_count"] == 0
    # 请求未启用 kind 一律抛错,不返回空结果冒充成功
    with pytest.raises(ResourceSpecError):
        parse_candidates_for_kinds({}, ["flower", "text_bubble"])
