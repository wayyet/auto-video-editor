"""第17期阶段 3/4:逐组推荐样式 → compile_and_publish_draft → 真实草稿 JSON。

方案 §7 阶段 4「完整编译发布」与阶段 3 验收要求从**发布后的**
``draft_content.json`` 验证字号、颜色、位置与字体 ID,而不只测 SDK 对象。
沿用 ``test_jianying_sdk_phase7`` 的 stub 素材夹具,使管线可在单测内封闭运行。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import config
from jianying_sdk._sdk_loader import ensure_sdk_on_path, sdk
from tests.unit.test_jianying_sdk_phase7 import _companion_materials, _base_draft

ensure_sdk_on_path()

import pyJianYingDraft  # noqa: E402
from tests.unit.test_jianying_sdk_phase2 import StubAudioMaterial, StubVideoMaterial  # noqa: E402

MEMBER = "SourceHanSansCN_Bold"
RESOURCE_ID = str(sdk().FontType.SourceHanSansCN_Bold.value.resource_id)
RESOURCE_BYTES = b"jianying-font-resource"


@pytest.fixture(autouse=True)
def _hermetic_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """与 phase7 同款封闭化:跳过 MediaInfo 探测与真实剪映进程检查。"""
    monkeypatch.setattr(
        pyJianYingDraft, "VideoMaterial",
        lambda path, material_name=None, crop_settings=None: StubVideoMaterial(path, crop_settings),
    )
    monkeypatch.setattr(
        pyJianYingDraft, "AudioMaterial",
        lambda path, material_name=None: StubAudioMaterial(path),
    )
    import draft_ops.atomic_writer as aw

    monkeypatch.setattr(aw, "_default_proc_checker", lambda: False)


def _setup(tmp_path: Path) -> Path:
    draft = _base_draft()
    _companion_materials(draft)
    (tmp_path / "draft_content.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _spec(tmp_path: Path, *, with_font: bool = False) -> None:
    from jianying_sdk.spec import SubtitleSpec
    from nodes._draft_build_spec import replace_spec_sections

    base = {
        "bold": True, "align": 1, "border": {"width": 40.0}, "transform_y": -0.8,
    }
    first = {"size": 6.67, "color": [0.0, 1.0, 0.0], **base}
    if with_font:
        first["font_member"] = MEMBER
    replace_spec_sections(
        tmp_path,
        job_id="style-publish",
        language="zh",
        subtitles=[
            SubtitleSpec(
                subtitle_id="text-zh-1", text="第一组字幕", start_us=0, end_us=2_000_000,
                language="zh", style=first, wrap_content="第一组字幕",
            ),
            SubtitleSpec(
                subtitle_id="text-zh-2", text="第二组字幕", start_us=2_000_000, end_us=4_000_000,
                language="zh", style={"size": 5.0, "color": [1.0, 1.0, 1.0], **base},
                wrap_content="第二组字幕",
            ),
        ],
    )


def _published_texts(tmp_path: Path) -> dict[str, dict]:
    payload = json.loads((tmp_path / "draft_content.json").read_text(encoding="utf-8"))
    out = {}
    for text in payload["materials"]["texts"]:
        content = json.loads(text["content"])
        out[content["text"]] = {"material": text, "content": content}
    return out


def _font_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jianying_sdk import font_cache

    root = tmp_path / "font_cache"
    root.mkdir(exist_ok=True)
    (root / "font.bin").write_bytes(RESOURCE_BYTES)
    manifest = tmp_path / "font_evidence.json"
    manifest.write_text(
        json.dumps({
            "schema_version": font_cache.FONT_CACHE_SCHEMA_VERSION,
            "resources": {RESOURCE_ID: {
                "path": "font.bin",
                "sha256": hashlib.sha256(RESOURCE_BYTES).hexdigest(),
                "member": MEMBER,
            }},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    font_cache._manifest_payload.cache_clear()
    monkeypatch.setattr(config, "JIANYING_FONT_CACHE_ROOT", str(root))
    monkeypatch.setattr(config, "JIANYING_FONT_CACHE_MANIFEST", str(manifest))


def test_publish_writes_guarded_size_color_position_without_font(tmp_path: Path) -> None:
    """真实草稿落地:两组字号/颜色不同、位置均为 bottom、无字体证据不写 font。"""
    from jianying_sdk.pipeline import compile_and_publish_draft

    _setup(tmp_path)
    _spec(tmp_path)
    record = compile_and_publish_draft(
        tmp_path, tmp_path / "draft_content.json", job_id="style-publish"
    )
    assert record["status"] == "compiled", record
    assert record["counts"]["subtitles"] == 2

    texts = _published_texts(tmp_path)
    assert set(texts) == {"第一组字幕", "第二组字幕"}
    first = texts["第一组字幕"]["content"]["styles"][0]
    second = texts["第二组字幕"]["content"]["styles"][0]
    assert first["size"] == 6.67 and second["size"] == 5.0
    assert first["fill"]["content"]["solid"]["color"] == [0.0, 1.0, 0.0]
    assert second["fill"]["content"]["solid"]["color"] == [1.0, 1.0, 1.0]
    assert "font" not in first and "font" not in second

    payload = json.loads((tmp_path / "draft_content.json").read_text(encoding="utf-8"))
    text_tracks = [t for t in payload["tracks"] if t.get("type") == "text"]
    assert len(text_tracks) == 1
    assert all(
        seg["clip"]["transform"]["y"] == -0.8 for seg in text_tracks[0]["segments"]
    ), "正文位置白名单应阻止 center/top 进入草稿"
    # 编译回执与 spec 指纹一致(§7 阶段 6 第 6 条的可自动化部分)
    from nodes._draft_build_spec import load_build_spec

    assert load_build_spec(tmp_path).compile.last_compiled_fingerprint == record["fingerprint"]


def test_publish_font_requires_verified_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """字体资源证据缺失/可用/过期三态在真实草稿上的 fail-closed 验收。"""
    from jianying_sdk import font_cache
    from jianying_sdk.pipeline import compile_and_publish_draft

    _setup(tmp_path)
    _spec(tmp_path, with_font=True)
    monkeypatch.setattr(config, "TEXT_STYLE_FONT_ENABLED", True)

    # 1) 开关开启但无实机证据 → 不写 font
    record = compile_and_publish_draft(tmp_path, tmp_path / "draft_content.json", job_id="style-publish")
    assert record["status"] == "compiled"
    assert "font" not in _published_texts(tmp_path)["第一组字幕"]["content"]["styles"][0]

    # 2) 证据核验通过 → font.id 为已验证 resource ID
    _font_evidence(tmp_path, monkeypatch)
    record = compile_and_publish_draft(
        tmp_path, tmp_path / "draft_content.json", job_id="style-publish", force_rebuild=True
    )
    assert record["status"] == "compiled"
    styles = _published_texts(tmp_path)["第一组字幕"]["content"]["styles"][0]
    assert styles["font"]["id"] == RESOURCE_ID
    assert styles["font"]["path"] == "D:"  # SDK 占位符,不是系统字体路径

    # 3) 证据过期(sha 不符) → 强制重建后仍不写 font
    manifest = Path(config.JIANYING_FONT_CACHE_MANIFEST)
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    doc["resources"][RESOURCE_ID]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(doc), encoding="utf-8")
    font_cache._manifest_payload.cache_clear()
    record = compile_and_publish_draft(
        tmp_path, tmp_path / "draft_content.json", job_id="style-publish", force_rebuild=True
    )
    assert record["status"] == "compiled"
    assert "font" not in _published_texts(tmp_path)["第一组字幕"]["content"]["styles"][0]
