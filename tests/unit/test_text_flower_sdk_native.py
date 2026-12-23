"""第17期:剪映原生花字素材结构 / SDK 幂等与冲突 / 发布前语义校验单测。

覆盖重构方案 §7.2 A-C:
- 花字编译产物字段对照 GUI 黄金样本(26 字段 + 私有 role 标记,不伪造 request_id);
- path = config 花字缓存根/effect_id/md5(POSIX 斜杠),effectStyle 与素材一致;
- TextSegment.add_effect 幂等/冲突;重复装饰计划、重复动画类型、SDK ValueError
  降级不中断整稿;
- publish 前 validate_sdk_payload 拒绝字段缺失/占位 path/effectStyle 不一致/
  重复 refs/悬空 refs/孤立花字/动画时长越界。
"""
from __future__ import annotations

import copy
import json

import pytest

from jianying_sdk._sdk_loader import ensure_sdk_on_path

ensure_sdk_on_path()

import pyJianYingDraft as jy  # noqa: E402

import jianying_sdk.text_effect_adapter as text_effect_adapter  # noqa: E402
from jianying_sdk.compiler import compile_spec  # noqa: E402
from jianying_sdk.publisher import validate_sdk_payload  # noqa: E402
from jianying_sdk.spec import (  # noqa: E402
    ResourceRef,
    TextAnimationEntry,
    TextDecorationSpec,
)
from jianying_sdk.text_effect_adapter import resolve_flower_metadata  # noqa: E402
from tests.unit.test_jianying_sdk_phase4 import (  # noqa: E402
    _FLOWER_ID,
    _compile,
    _segments_by_material,
    _spec_with_subtitle,
    _supported_effect_id,
)

_FLOWER_MD5 = "c093f229a5b9529beab4d27c00bc0c4f"
_NEW_FLOWER_ID = "7371391474404986150"
_NEW_FLOWER_MD5 = "d52e735b99d974586cac1d861d8c0d65"


def _flower_pkg_sha(root, eid: str = _FLOWER_ID, md5: str = _FLOWER_MD5, payload: str = "v1") -> str:
    from jy_common.cache_manifest import build_cache_manifest

    leaf = root / eid / md5
    leaf.mkdir(parents=True, exist_ok=True)
    (leaf / "config.json").write_text('{"version":"1.0"}', encoding="utf-8")
    (leaf / "data.json").write_text(json.dumps({"demo": payload}), encoding="utf-8")
    manifest = build_cache_manifest(root, eid, md5)
    assert manifest is not None
    return str(manifest["manifest_sha256"])


@pytest.fixture(autouse=True)
def _client_flower_cache(monkeypatch, tmp_path):
    """准备真实客户端花字缓存包,并把资源池行摘要对齐到该包(第18期阶段1)。"""
    root = tmp_path / "artistEffect-client"
    sha = _flower_pkg_sha(root)
    monkeypatch.setattr("config.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(root))
    original_lookup = text_effect_adapter.lookup_flower_row

    def _lookup(effect_id: str):
        row = original_lookup(effect_id)
        if str(effect_id) == _FLOWER_ID and row:
            patched = copy.deepcopy(row)
            verification = dict(patched.get("verification") or {})
            verification["cache_manifest_sha256"] = sha
            patched["verification"] = verification
            return patched
        return row

    monkeypatch.setattr(text_effect_adapter, "lookup_flower_row", _lookup)
    return {"root": root, "sha": sha, "md5": _FLOWER_MD5}

# GUI 样本 materials.effects[] type=text_effect 观测到的 26 个字段
_GUI_FIELDS = {
    "adjust_params", "algorithm_artifact_path", "apply_target_type", "bloom_params",
    "category_id", "category_name", "color_match_info", "effect_id",
    "enable_skin_tone_correction", "exclusion_group", "face_adjust_params",
    "formula_id", "id", "intensity_key", "multi_language_current", "name",
    "panel_id", "path", "platform", "request_id", "resource_id",
    "source_platform", "sub_type", "time_range", "type", "value", "version",
}


def _flower_spec(effect_id: str = _FLOWER_ID, **ref_kwargs):
    spec = _spec_with_subtitle()
    ref_kwargs.setdefault("name", "互动立体")
    ref_kwargs.setdefault("verification", "cache_verified")
    spec.text_decorations = [
        TextDecorationSpec(
            subtitle_id="text-zh-1",
            text_effect=ResourceRef(
                effect_id=effect_id, resource_id=effect_id, **ref_kwargs
            ),
        )
    ]
    return spec


def _text_effect_material(result) -> dict:
    effects = result.payload["materials"]["effects"]
    flowers = [e for e in effects if e.get("type") == "text_effect"]
    assert len(flowers) == 1, effects
    return flowers[0]


def test_compiled_flower_matches_gui_sample_fields(monkeypatch) -> None:
    """A:编译产物含 GUI 样本 26 字段 + 私有 role;不伪造 request_id;effectStyle 一致。"""
    import config

    result = _compile(_flower_spec())
    eff = _text_effect_material(result)
    assert _GUI_FIELDS <= set(eff), f"缺 GUI 字段: {_GUI_FIELDS - set(eff)}"
    assert eff["type"] == "text_effect"
    assert eff["effect_id"] == eff["resource_id"] == _FLOWER_ID
    assert eff["name"] == "互动立体"
    assert eff["category_id"] == "panel-text-flower"
    assert eff["category_name"] == "花字"
    assert eff["platform"] == "all"
    assert eff["source_platform"] == 1
    assert eff["value"] == 1.0
    assert eff["apply_target_type"] == 0
    assert eff["request_id"] == "", "不得伪造客户端 request_id"
    assert eff["version"] == ""
    assert eff["adjust_params"] == [] and eff["exclusion_group"] == []
    assert eff["bloom_params"] is None and eff["time_range"] is None
    assert eff["autovideo_role"] == "text-flower"

    # path = <JIANYING_ARTIST_EFFECT_CACHE_ROOT>/<effect_id>/<md5> (POSIX)
    from jianying_sdk.text_effect_adapter import lookup_flower_row

    md5 = lookup_flower_row(_FLOWER_ID)["md5"]
    expected_path = (
        __import__("pathlib").Path(str(config.JIANYING_ARTIST_EFFECT_CACHE_ROOT))
        / _FLOWER_ID / md5
    ).as_posix()
    assert eff["path"] == expected_path
    assert "\\" not in eff["path"] and eff["path"] not in ("C:", "D:")
    # 文本素材 effectStyle 使用真实素材 path
    text_mat = next(
        t for t in result.payload["materials"]["texts"]
        if json.loads(t["content"]).get("text") == "第一句"
    )
    effect_style = json.loads(text_mat["content"])["styles"][0]["effectStyle"]
    assert effect_style == {"id": _FLOWER_ID, "path": expected_path}
    # segment refs 指向素材对象全局 id 且只出现一次
    seg = _segments_by_material(result)["第一句"]
    assert seg["extra_material_refs"].count(eff["id"]) == 1
    # 编译回执分类计数
    assert result.summary["counts"]["flowers_applied"] == 1
    assert result.summary["counts"]["text_decorations_applied"] == 1
    assert result.summary["counts"]["animations_applied"] == 0
    # 编译已过发布前校验
    validate_sdk_payload(result.payload)


def test_compiled_new_flower_uses_ref_metadata(_client_flower_cache) -> None:
    """第17期新资源(火焰燃烧花字):ResourceRef 透传 md5/category → path 正确且过校验。"""
    root = _client_flower_cache["root"]
    sha = _flower_pkg_sha(root, _NEW_FLOWER_ID, _NEW_FLOWER_MD5)
    spec = _flower_spec(
        _NEW_FLOWER_ID,
        name="火焰燃烧花字",
        md5=_NEW_FLOWER_MD5,
        category_id="panel-text-flower",
        category_name="花字",
        platform="all",
        source_platform=1,
        cache_manifest_sha256=sha,
    )
    result = _compile(spec)
    eff = _text_effect_material(result)
    assert eff["effect_id"] == _NEW_FLOWER_ID
    assert eff["path"].endswith(f"/artistEffect/{_NEW_FLOWER_ID}/{_NEW_FLOWER_MD5}") or eff[
        "path"
    ].endswith(f"/{_NEW_FLOWER_ID}/{_NEW_FLOWER_MD5}")
    assert eff["category_id"] == "panel-text-flower"
    validate_sdk_payload(result.payload)


def test_adapter_uses_config_root_dynamically(monkeypatch, tmp_path) -> None:
    custom_root = tmp_path / "artistRoot"
    monkeypatch.setattr("config.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(custom_root))
    sha = _flower_pkg_sha(custom_root)
    meta = resolve_flower_metadata(
        ResourceRef(
            effect_id=_FLOWER_ID,
            resource_id=_FLOWER_ID,
            verification="cache_verified",
            cache_manifest_sha256=sha,
        )
    )
    assert meta["path"] == (custom_root / _FLOWER_ID / _FLOWER_MD5).as_posix()
    assert meta["request_id"] == ""


def test_compile_flower_degrades_when_client_cache_missing(
    monkeypatch, tmp_path, _client_flower_cache
) -> None:
    """archive 存在而 client cache 缺失:不得生成指向缺失路径的 path,按降级不进 spec。"""
    archive_base = tmp_path / "resource"
    _flower_pkg_sha(archive_base / "artistEffect")
    empty_client = tmp_path / "empty-client"
    monkeypatch.setattr("config.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(empty_client))
    monkeypatch.setattr("config.AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    result = _compile(_flower_spec(cache_manifest_sha256=_client_flower_cache["sha"]))
    effects = [
        e for e in result.payload["materials"]["effects"] if e.get("type") == "text_effect"
    ]
    assert effects == []
    degradations = [
        d for d in result.summary["degradations"] if d.get("kind") == "text_flower"
    ]
    assert len(degradations) == 1
    assert "客户端缓存不可用" in degradations[0]["reason"]
    assert str(empty_client) not in degradations[0]["reason"]
    assert result.summary["counts"]["flowers_applied"] == 0
    # 字幕仍正常编译,不受花字降级影响
    assert result.payload["materials"]["texts"]
    # 空占位目录同样不算客户端缓存可用
    (empty_client / _FLOWER_ID / _FLOWER_MD5).mkdir(parents=True)
    result = _compile(_flower_spec(cache_manifest_sha256=_client_flower_cache["sha"]))
    assert not [
        e for e in result.payload["materials"]["effects"] if e.get("type") == "text_effect"
    ]


def test_compile_flower_prefers_verified_client_cache_and_blocks_digest_mismatch(
    monkeypatch, tmp_path, _client_flower_cache
) -> None:
    """双根并存摘要不同:只输出与客户端缓存命中一致的 path,客户端摘要被篡改则降级。"""
    root = _client_flower_cache["root"]
    archive_base = tmp_path / "resource"
    archive_sha = _flower_pkg_sha(archive_base / "artistEffect", payload="archive-other")
    assert archive_sha != _client_flower_cache["sha"]
    monkeypatch.setattr("config.AUTO_VIDEO_RESOURCE_ROOT", str(archive_base))
    spec = _flower_spec(cache_manifest_sha256=_client_flower_cache["sha"])
    result = _compile(spec)
    eff = _text_effect_material(result)
    assert eff["path"] == (root / _FLOWER_ID / _FLOWER_MD5).as_posix()

    # 客户端缓存内容被改 → 摘要不再匹配,即使 archive 存在也不得混用/输出
    (root / _FLOWER_ID / _FLOWER_MD5 / "data.json").write_text(
        '{"demo":"tampered"}', encoding="utf-8"
    )
    result = _compile(_flower_spec(cache_manifest_sha256=_client_flower_cache["sha"]))
    assert not [
        e for e in result.payload["materials"]["effects"] if e.get("type") == "text_effect"
    ]
    degradations = [
        d for d in result.summary["degradations"] if d.get("kind") == "text_flower"
    ]
    assert len(degradations) == 1
    assert "verification_stale" in degradations[0]["reason"]


def test_compile_flower_degrades_on_unsafe_client_cache(_client_flower_cache) -> None:
    """客户端缓存目录含符号链接 → fail-closed,不输出花字 path。"""
    import os

    root = _client_flower_cache["root"]
    leaf = root / _FLOWER_ID / _FLOWER_MD5
    link = leaf / "link.json"
    try:
        os.symlink(leaf / "config.json", link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    result = _compile(_flower_spec(cache_manifest_sha256=_client_flower_cache["sha"]))
    effects = [
        e for e in result.payload["materials"]["effects"] if e.get("type") == "text_effect"
    ]
    assert effects == []
    degradations = [
        d for d in result.summary["degradations"] if d.get("kind") == "text_flower"
    ]
    assert len(degradations) == 1
    assert "unsafe" in degradations[0]["reason"]


def test_resolve_flower_metadata_rejects_missing_explicit_client_cache_path(tmp_path) -> None:
    with pytest.raises(ValueError, match="客户端缓存目录不存在"):
        resolve_flower_metadata(
            ResourceRef(
                effect_id=_FLOWER_ID,
                resource_id=_FLOWER_ID,
                verification="cache_verified",
                cache_manifest_sha256="a" * 64,
            ),
            client_cache_path=tmp_path / "not-there",
        )


def test_add_effect_is_idempotent_and_rejects_conflict() -> None:
    """B:同资源重复 add_effect 幂等(不重复 refs);不同资源抛 ValueError 不覆盖。"""
    seg = jy.TextSegment("你好", jy.Timerange(0, 1_000_000))
    meta = {"path": "C:/cache/effect/1/x", "name": "互动立体", "category_id": "panel-text-flower"}
    seg.add_effect(_FLOWER_ID, metadata=meta)
    effect_obj = seg.effect
    refs_after_first = list(seg.extra_material_refs)
    assert refs_after_first.count(effect_obj.global_id) == 1

    seg.add_effect(_FLOWER_ID, metadata=meta)
    assert seg.effect is effect_obj
    assert seg.extra_material_refs == refs_after_first

    with pytest.raises(ValueError):
        seg.add_effect(_NEW_FLOWER_ID, metadata=meta)
    assert seg.effect is effect_obj
    assert seg.extra_material_refs == refs_after_first


def test_duplicate_text_decoration_spec_degrades_without_failing_compile() -> None:
    """同一 subtitle_id 重复 TextDecorationSpec → 降级跳过第二条,整稿可编译。"""
    spec = _spec_with_subtitle()
    ref = ResourceRef(
        effect_id=_FLOWER_ID, resource_id=_FLOWER_ID, name="互动立体",
        verification="cache_verified",
    )
    spec.text_decorations = [
        TextDecorationSpec(subtitle_id="text-zh-1", text_effect=ref),
        TextDecorationSpec(subtitle_id="text-zh-1", text_effect=ref),
    ]
    result = _compile(spec)
    assert len(result.payload["materials"]["effects"]) == 1
    degradations = result.summary["degradations"]
    assert any(d.get("reason") == "duplicate_subtitle_decoration" for d in degradations)
    assert result.summary["counts"]["flowers_applied"] == 1


def test_duplicate_animation_type_degrades_without_aborting() -> None:
    """同字幕重复 in 动画 → 第二条降级 text_animation_duplicate_type,整稿继续。"""
    intro = _supported_effect_id("text_intro")
    spec = _spec_with_subtitle()
    spec.text_decorations = [
        TextDecorationSpec(
            subtitle_id="text-zh-1",
            animations=[
                TextAnimationEntry(kind="in", effect_id=intro, resource_id="x", name="一", duration_us=300_000),
                TextAnimationEntry(kind="in", effect_id=intro, resource_id="x", name="二", duration_us=400_000),
            ],
        )
    ]
    result = _compile(spec)
    assert result.summary["counts"]["animations_applied"] == 1
    entries = result.payload["materials"]["material_animations"][0]["animations"]
    assert len(entries) == 1
    degs = [d for d in result.summary["degradations"] if d["kind"] == "text_animation"]
    assert len(degs) == 1
    assert degs[0]["reason"] == "text_animation_duplicate_type"
    assert degs[0]["subtitle_id"] == "text-zh-1"
    assert degs[0]["effect_id"] == intro


def test_sdk_valueerror_in_add_animation_is_recorded_as_degradation(monkeypatch) -> None:
    """SDK add_animation 抛 ValueError → 捕获记录 subtitle_id/effect_id/kind/reason,不中断。"""
    intro = _supported_effect_id("text_intro")
    spec = _spec_with_subtitle()
    spec.text_decorations = [
        TextDecorationSpec(
            subtitle_id="text-zh-1",
            animations=[TextAnimationEntry(kind="in", effect_id=intro, resource_id="x", name="一", duration_us=300_000)],
        )
    ]

    def _boom(self, *args, **kwargs):
        raise ValueError("sdk boom")

    monkeypatch.setattr(jy.TextSegment, "add_animation", _boom)
    result = _compile(spec)
    assert result.summary["counts"]["animations_applied"] == 0
    degraded = [d for d in result.summary["degradations"] if d["kind"] == "text_animation"]
    assert len(degraded) == 1
    assert degraded[0]["subtitle_id"] == "text-zh-1"
    assert degraded[0]["effect_id"] == intro
    assert "sdk boom" in degraded[0]["reason"]


# ---------------------------------------------------------------------------
# 发布前语义校验
# ---------------------------------------------------------------------------
def _valid_flower_payload() -> dict:
    spec = _flower_spec()
    spec.text_decorations[0].animations = [
        TextAnimationEntry(
            kind="in", effect_id=_supported_effect_id("text_intro"),
            resource_id="x", name="入场", duration_us=500_000,
        )
    ]
    return copy.deepcopy(_compile(spec).payload)


def test_publish_validation_rejects_missing_or_placeholder_fields() -> None:
    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    eff["name"] = ""
    with pytest.raises(ValueError, match="缺少必填字段"):
        validate_sdk_payload(payload)

    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    eff["path"] = "C:"
    with pytest.raises(ValueError, match="path"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_path_md5_or_root_mismatch() -> None:
    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    eff["path"] = eff["path"].rsplit("/", 1)[0] + "/" + "f" * 32
    with pytest.raises(ValueError, match="md5"):
        validate_sdk_payload(payload)

    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    eff["path"] = "/wrong/root/" + _FLOWER_ID + "/" + eff["path"].rsplit("/", 1)[1]
    with pytest.raises(ValueError, match="缓存根"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_effect_style_mismatch() -> None:
    payload = _valid_flower_payload()
    text_mat = next(t for t in payload["materials"]["texts"])
    content = json.loads(text_mat["content"])
    content["styles"][0]["effectStyle"]["path"] = "C:/stale/path"
    text_mat["content"] = json.dumps(content, ensure_ascii=False)
    with pytest.raises(ValueError, match="effectStyle"):
        validate_sdk_payload(payload)

    payload = _valid_flower_payload()
    text_mat = next(t for t in payload["materials"]["texts"])
    content = json.loads(text_mat["content"])
    content["styles"][0].pop("effectStyle")
    text_mat["content"] = json.dumps(content, ensure_ascii=False)
    with pytest.raises(ValueError, match="缺少 effectStyle"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_duplicate_or_dangling_refs() -> None:
    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    seg = next(
        s for t in payload["tracks"] if t["type"] == "text"
        for s in t["segments"]
    )
    seg["extra_material_refs"].append(eff["id"])
    with pytest.raises(ValueError, match="重复引用"):
        validate_sdk_payload(payload)

    payload = _valid_flower_payload()
    seg = next(
        s for t in payload["tracks"] if t["type"] == "text"
        for s in t["segments"]
    )
    seg["extra_material_refs"].append("ghost-material-id")
    with pytest.raises(ValueError, match="不存在的素材"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_duplicate_material_id() -> None:
    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    payload["materials"]["effects"].append(copy.deepcopy(eff))
    with pytest.raises(ValueError, match="重复素材 id"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_orphan_flower_material() -> None:
    payload = _valid_flower_payload()
    eff = next(e for e in payload["materials"]["effects"] if e.get("type") == "text_effect")
    seg = next(
        s for t in payload["tracks"] if t["type"] == "text"
        for s in t["segments"]
    )
    seg["extra_material_refs"] = [r for r in seg["extra_material_refs"] if r != eff["id"]]
    # 去掉 effectStyle,确保命中孤立素材判定而非 effectStyle 一致性
    text_mat_id = seg["material_id"]
    text_mat = next(t for t in payload["materials"]["texts"] if t["id"] == text_mat_id)
    content = json.loads(text_mat["content"])
    content["styles"][0].pop("effectStyle", None)
    text_mat["content"] = json.dumps(content, ensure_ascii=False)
    with pytest.raises(ValueError, match="孤立素材"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_animation_duration_out_of_range() -> None:
    payload = _valid_flower_payload()
    anim_mat = next(a for a in payload["materials"]["material_animations"])
    entry = anim_mat["animations"][0]
    entry["duration"] = 9_000_000  # 文本段仅 2s
    with pytest.raises(ValueError, match="时长越界"):
        validate_sdk_payload(payload)


def test_publish_validation_rejects_invalid_animation_resource_id() -> None:
    payload = _valid_flower_payload()
    entry = payload["materials"]["material_animations"][0]["animations"][0]
    entry["resource_id"] = "PLACEHOLDER_ANIM"
    with pytest.raises(ValueError, match="resource_id 非法"):
        validate_sdk_payload(payload)
