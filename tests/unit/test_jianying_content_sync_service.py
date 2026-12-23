"""第17期 剪映内容只读同步服务单测。

覆盖:
- 任务上下文(404/400/503/checkpoint 一次读取/manifest 回退/越界拒绝);
- 草稿 JSON 与 spec 只读解析(缺文件/坏 JSON/语言不匹配/spec 回退/匹配歧义/
  草稿文本优先/截断上限/读取期间变更/微秒时间范围往返);
- 花字/气泡/文字动画实际应用与孤立素材(引用解析/effectStyle 一致性/归属/孤儿);
- 资源池六态/池选取/Hook 候选/SDK 兼容表不可用降级;
- 只读性(输入文件 SHA-256 不变)、DTO 脱敏(无绝对路径/cache_root/堆栈)。
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402
import nodes._text_flower as text_flower  # noqa: E402
import nodes.node_10_inject_text_fx as node10  # noqa: E402
import web.console_service as console_service  # noqa: E402
import web.history_service as history_service  # noqa: E402
from jianying_sdk import resource_registry  # noqa: E402
from jianying_sdk.compiler import compile_spec  # noqa: E402
from jianying_sdk.spec import DraftBuildSpec, SubtitleSpec  # noqa: E402
from jy_common.cache_manifest import build_cache_manifest  # noqa: E402
from web import jianying_content_service as svc  # noqa: E402
from web.console_service import ConsoleLaunchError  # noqa: E402
from web.console_uploads import ConsoleUploadError  # noqa: E402

TID = "console-ab12cd34ef56"
TID2 = "console-99fedcba4321"

FLOWER_EFFECT = "7407340226189757733"
FLOWER_MD5 = "c093f229a5b9529beab4d27c00bc0c4f"
ANIM_EFFECT = "40877554"
ANIM_RESOURCE = "7325648367747338802"
ANIM_MD5 = "00b40103690bfb45e0125592b6ec0f5c"
HOOK_EFFECT = "1643884"
HOOK_RESOURCE = "7078181271393800711"
HOOK_MD5 = "fd73ffc26a3f02fa6d957a94b590623a"


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _flower_row(
    name: str,
    effect_id: str,
    md5: str,
    *,
    enabled: bool = True,
    verified: bool = True,
    manifest_sha: str | None = None,
    resource_id: str | None = None,
) -> dict:
    row = {
        "name": name,
        "category_id": "panel-text-flower",
        "effect_id": effect_id,
        "resource_id": resource_id or effect_id,
        "md5": md5,
        "is_vip": True,
        "enabled": enabled,
        "verified": verified,
    }
    if verified:
        row["verification"] = {"status": "verified"}
        if manifest_sha is not None:
            row["verification"]["cache_manifest_sha256"] = manifest_sha
    return row


def _make_flower_cache(root: Path, effect_id: str, md5: str) -> str:
    folder = root / effect_id / md5
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
    (folder / "effect.json").write_text("{}", encoding="utf-8")
    manifest = build_cache_manifest(root, effect_id, md5)
    assert manifest is not None
    return manifest["manifest_sha256"]


def _anim_row(
    name: str,
    effect_id: str,
    resource_id: str,
    md5: str,
    *,
    is_vip: bool = True,
    verified: bool = False,
    duration_s: float = 1.0,
) -> dict:
    return {
        "name": name,
        "is_vip": is_vip,
        "duration_s": duration_s,
        "resource_id": resource_id,
        "effect_id": effect_id,
        "md5": md5,
        "verified": verified,
    }


def _bubble_row(name: str, effect_id: str, resource_id: str, verification: str = "cache_verified") -> dict:
    return {
        "name": name,
        "effect_id": effect_id,
        "resource_id": resource_id,
        "verification": verification,
        "enabled": True,
    }


def _spec(
    *,
    job_id: str = "job-1",
    language: str = "zh",
    subtitles: list[dict] | None = None,
    decorations: list[dict] | None = None,
) -> dict:
    return {
        "schema_version": 1,
        "job_id": job_id,
        "language": language,
        "subtitles": subtitles or [],
        "text_decorations": decorations or [],
    }


def _sub(
    subtitle_id: str,
    text: str,
    start_us: int,
    end_us: int,
    *,
    language: str = "zh",
    wrap_content: str | None = None,
) -> dict:
    doc = {
        "subtitle_id": subtitle_id,
        "text": text,
        "start_us": start_us,
        "end_us": end_us,
        "language": language,
    }
    if wrap_content is not None:
        doc["wrap_content"] = wrap_content
    return doc


def _text_material(mid: str, text: str, *, effect_style: dict | None = None) -> dict:
    content: dict = {
        "styles": [{"fill": {"alpha": 1.0}}],
        "text": text,
    }
    if effect_style is not None:
        content["styles"][0]["effectStyle"] = effect_style
    return {"id": mid, "type": "text", "content": json.dumps(content, ensure_ascii=False)}


def _draft(
    subtitles: list[dict] | None = None,
    *,
    track_name: str = "subtitles",
    effects: list[dict] | None = None,
    animations: list[dict] | None = None,
    hook: dict | None = None,
    texts_extra: list[dict] | None = None,
) -> dict:
    texts: list[dict] = list(texts_extra or [])
    segments: list[dict] = []
    for idx, sub in enumerate(subtitles or []):
        mid = str(sub.get("material_id") or f"text-{idx}")
        texts.append(_text_material(mid, sub["text"], effect_style=sub.get("effect_style")))
        refs = list(sub.get("refs") or [])
        duration = sub["end_us"] - sub["start_us"]
        segments.append({
            "id": f"seg-{idx}",
            "material_id": mid,
            "target_timerange": {"start": sub["start_us"], "duration": duration},
            "extra_material_refs": refs,
        })
    tracks = [{
        "id": "track-subtitles",
        "type": "text",
        "name": track_name,
        "segments": segments,
    }]
    if hook is not None:
        mid = str(hook.get("material_id") or "hook-title-1")
        texts.append(_text_material(mid, hook["text"]))
        tracks.append({
            "id": "track-text-hook",
            "type": "text",
            "name": "opening_title",
            "segments": [{
                "id": "hook-seg-1",
                "material_id": mid,
                "target_timerange": {"start": 0, "duration": 1000000},
                "extra_material_refs": list(hook.get("refs") or []),
            }],
        })
    return {
        "materials": {
            "texts": texts,
            "effects": effects or [],
            "material_animations": animations or [],
        },
        "tracks": tracks,
    }


def _flower_material(
    mid: str = "fx-1",
    *,
    effect_id: str = FLOWER_EFFECT,
    resource_id: str | None = None,
    md5: str = FLOWER_MD5,
    name: str = "互动立体",
    role: str = "text-flower",
    path: str = "cache/artistEffect/placeholder",
) -> dict:
    return {
        "id": mid,
        "type": "text_effect",
        "effect_id": effect_id,
        "resource_id": resource_id or effect_id,
        "md5": md5,
        "name": name,
        "path": path,
        "autovideo_role": role,
    }


def _animation_material(
    mid: str = "anim-1",
    *,
    name: str = "渐显",
    etype: str = "in",
    effect_id: str | None = ANIM_EFFECT,
    resource_id: str | None = ANIM_RESOURCE,
    md5: str | None = ANIM_MD5,
    start: int = 0,
    duration: int = 1000000,
    material_type: str = "sticker_animation",
) -> dict:
    entry: dict = {
        "id": "anim-entry-1",
        "name": name,
        "type": etype,
        "start": start,
        "duration": duration,
        "material_type": material_type,
    }
    if effect_id is not None:
        entry["effect_id"] = effect_id
    if resource_id is not None:
        entry["resource_id"] = resource_id
    if md5 is not None:
        entry["md5"] = md5
    return {"id": mid, "type": "sticker_animation", "animations": [entry]}


def _make_task(
    outputs_root: Path,
    tid: str,
    *,
    status: str = "completed",
    draft_path: str | None = None,
) -> Path:
    task_dir = outputs_root / tid
    task_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        task_dir / "console_run.json",
        {"thread_id": tid, "created_at": "2026-12-21T00:00:00+00:00", "status": status},
    )
    return task_dir


def _write_branch(draft_dir: Path, draft: dict | None, spec: dict | None) -> None:
    draft_dir.mkdir(parents=True, exist_ok=True)
    if draft is not None:
        _write_json(draft_dir / svc.DRAFT_CONTENT_NAME, draft)
    if spec is not None:
        _write_json(draft_dir / svc.SPEC_FILE_NAME, spec)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """隔离任务根/草稿根/资源模板/缓存/SDK 兼容表。"""
    outputs = tmp_path / "outputs"
    drafts = tmp_path / "drafts"
    outputs.mkdir()
    drafts.mkdir()
    repo = tmp_path / "repo"
    templates = repo / "templates"
    templates.mkdir(parents=True)

    anim_cache = tmp_path / "cache-effect"
    anim_cache.mkdir()
    flower_cache = tmp_path / "cache-artistEffect"
    flower_cache.mkdir()

    # 模板库(最小可控集合)
    _write_json(
        templates / "text_flower_resource_library.json",
        {
            "flowers": [
                _flower_row("互动立体", FLOWER_EFFECT, FLOWER_MD5, manifest_sha="0" * 64),
            ]
        },
    )
    _write_json(templates / "text_bubble_resource_library.json", {"bubbles": []})
    _write_json(
        templates / "text_resource_library.json",
        {
            "intro": [
                _anim_row("兔子弹跳", ANIM_EFFECT, ANIM_RESOURCE, ANIM_MD5, verified=True),
                _anim_row("未验证动画", "9000001", "9000002", "9" * 32, verified=False),
                _anim_row("非VIP动画", "9100001", "9100002", "8" * 32, is_vip=False),
            ],
            "loop": [_anim_row("循环A", "9200001", "9200002", "7" * 32, verified=True)],
            "outro": [],
        },
    )
    _write_json(
        templates / "sdk_resource_compatibility.json",
        {
            "categories": {
                "flower": {"items": [{"effect_id": FLOWER_EFFECT, "status": "supported"}]},
                "text_intro": {"items": [{"effect_id": ANIM_EFFECT, "status": "supported"}]},
            }
        },
    )
    # 造一个可用缓存(兔子弹跳),默认无花字缓存(状态 cache_missing)
    (anim_cache / ANIM_EFFECT / ANIM_MD5).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "CONSOLE_OUTPUTS_ROOT", outputs)
    monkeypatch.setattr(config, "JIANYING_DRAFT_ROOT", drafts)
    monkeypatch.setattr(config, "REPO_ROOT", repo)
    monkeypatch.setattr(config, "JIANYING_CACHE_ROOT", str(anim_cache))
    monkeypatch.setattr(config, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(flower_cache))
    monkeypatch.setattr(node10, "JIANYING_CACHE_ROOT", str(anim_cache))
    monkeypatch.setattr(text_flower, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(flower_cache))
    monkeypatch.setattr(config, "TEXT_FLOWER_ENABLED", True)
    monkeypatch.setattr(config, "TEXT_BUBBLE_ENABLED", False)
    monkeypatch.setattr(config, "TEXT_FLOWER_POOL_MODE", "auto")
    monkeypatch.setattr(config, "TEXT_FLOWER_NAME", "互动立体")
    monkeypatch.setattr(config, "TEXT_FX_INTRO_POOL_MODE", "auto")
    monkeypatch.setattr(config, "TEXT_FX_INTRO_ANIMATION", "")
    monkeypatch.setattr(text_flower, "TEXT_FLOWER_POOL_MODE", "auto")
    monkeypatch.setattr(text_flower, "TEXT_FLOWER_NAME", "互动立体")
    monkeypatch.setattr(node10, "TEXT_FX_INTRO_POOL_MODE", "auto")
    monkeypatch.setattr(node10, "TEXT_FX_INTRO_ANIMATION", "")
    monkeypatch.setattr(resource_registry, "COMPAT_TABLE_PATH", templates / "sdk_resource_compatibility.json")
    monkeypatch.setattr(console_service, "reconcile_run_state", lambda record, tid: "completed")
    monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {})
    monkeypatch.setattr(config, "HISTORY_CATALOG_ENABLED", False)
    return {
        "tmp": tmp_path,
        "outputs": outputs,
        "drafts": drafts,
        "templates": templates,
        "anim_cache": anim_cache,
        "flower_cache": flower_cache,
    }


def _build(env: dict, tid: str | None = TID, *, checkpoint: dict | None = None, monkeypatch=None) -> dict:
    if tid is None:
        return svc.build_snapshot(None)
    return svc.build_snapshot(tid)


# ---------------------------------------------------------------------------
# 任务上下文与错误码
# ---------------------------------------------------------------------------
class TestTaskContext:
    def test_no_thread_global_pool(self, env):
        snap = svc.build_snapshot(None)
        assert snap["ok"] is True
        assert snap["status"] == "partial"  # no_thread 属 partial
        assert snap["thread_id"] is None
        assert snap["task_status"] is None
        assert snap["text_content"]["status"] == "no_thread"
        assert snap["text_content"]["zh"]["status"] == "no_thread"
        assert snap["flowers"]["selection_preview"]["status"] == "not_evaluated_no_job"
        assert snap["text_animations"]["selection_preview"]["status"] == "not_evaluated_no_job"
        assert snap["flowers"]["status"] == "ok"
        assert snap["text_animations"]["status"] == "ok"
        assert "config_loaded_at" in snap["meta"]
        assert "config_note" in snap["meta"]

    def test_task_not_found_404(self, env):
        with pytest.raises(ConsoleLaunchError) as ei:
            svc.build_snapshot(TID)
        assert ei.value.status_code == 404

    def test_invalid_thread_id_400(self, env):
        with pytest.raises(ConsoleUploadError) as ei:
            svc.build_snapshot("not-a-console-thread")
        assert ei.value.status_code == 400

    def test_history_store_unavailable_503(self, env, monkeypatch):
        monkeypatch.setattr(history_service, "catalog_enabled", lambda: True)

        def _boom(tid):
            raise history_service.HistoryStoreUnavailable("postgres down at C:/secret")

        monkeypatch.setattr(history_service, "get_run_detail", _boom)
        with pytest.raises(ConsoleLaunchError) as ei:
            svc.build_snapshot(TID)
        assert ei.value.status_code == 503
        assert "postgres down" not in str(ei.value)
        assert "C:/secret" not in str(ei.value)

    def test_checkpoint_unreadable_with_manifest_fallback_is_partial(self, env, monkeypatch):
        task_dir = _make_task(env["outputs"], TID)
        draft_dir = env["drafts"] / "zh-draft"
        _write_branch(draft_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1000000}]), _spec())
        _write_json(task_dir / "manifest.json", {"draft_path": str(draft_dir)})
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: (_ for _ in ()).throw(RuntimeError("checkpoint down")),
        )
        snap = svc.build_snapshot(TID)
        assert snap["status"] == "partial"
        assert snap["text_content"]["zh"]["status"] == "ok"
        assert snap["text_content"]["zh"]["items"][0]["text"] == "你好"
        assert snap["text_content"]["en"]["status"] == "unavailable"
        assert "checkpoint_unreadable" in snap["warnings"]
        assert "manifest_fallback_used" in snap["warnings"]
        assert "checkpoint down" not in json.dumps(snap, ensure_ascii=False)

    def test_checkpoint_unreadable_without_manifest_503(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: (_ for _ in ()).throw(RuntimeError("down")),
        )
        with pytest.raises(ConsoleLaunchError) as ei:
            svc.build_snapshot(TID)
        assert ei.value.status_code == 503

    def test_checkpoint_values_read_once(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        calls = {"n": 0}

        def _fetch(tid):
            calls["n"] += 1
            return {"draft_path": str(env["drafts"] / "zh")}

        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", _fetch)
        svc.build_snapshot(TID)
        assert calls["n"] == 1

    @pytest.mark.parametrize("as_file", [True, False])
    def test_draft_path_accepts_file_or_dir(self, env, monkeypatch, as_file):
        _make_task(env["outputs"], TID)
        draft_dir = env["drafts"] / "zh"
        _write_branch(draft_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1000000}]), _spec())
        raw = str(draft_dir / svc.DRAFT_CONTENT_NAME) if as_file else str(draft_dir)
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": raw})
        snap = svc.build_snapshot(TID)
        assert snap["text_content"]["zh"]["status"] == "ok"

    def test_out_of_root_path_400_without_leaking_path(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        outside = env["tmp"] / "outside-draft"
        outside.mkdir()
        monkeypatch.setattr(
            console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(outside)}
        )
        with pytest.raises(ConsoleLaunchError) as ei:
            svc.build_snapshot(TID)
        assert ei.value.status_code == 400
        assert str(outside) not in str(ei.value)

    def test_out_of_root_symlink_rejected(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        outside = env["tmp"] / "outside-symlink-target"
        outside.mkdir()
        link = env["drafts"] / "link-draft"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("当前环境无创建目录符号链接权限")
        monkeypatch.setattr(
            console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(link)}
        )
        with pytest.raises(ConsoleLaunchError) as ei:
            svc.build_snapshot(TID)
        assert ei.value.status_code == 400

    def test_en_branch_missing_is_not_present(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1000000}]), _spec())
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: {"draft_path": str(zh_dir), "draft_dir_en_branch": str(env["drafts"] / "en-missing")},
        )
        snap = svc.build_snapshot(TID)
        assert snap["text_content"]["en"]["status"] == "not_present"
        assert snap["text_content"]["status"] == "ok"
        assert snap["status"] == "ok"


# ---------------------------------------------------------------------------
# 草稿文本 / spec 对账
# ---------------------------------------------------------------------------
class TestTextCollection:
    def test_zh_en_and_draft_text_priority(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        en_dir = env["drafts"] / "en"
        _write_branch(
            zh_dir,
            _draft([{"text": "草稿改过的文本", "start_us": 1_500_000, "end_us": 3_000_000}], hook={"text": "开场大字"}),
            _spec(subtitles=[_sub("zh-1", "spec原文", 1_500_000, 3_000_000)]),
        )
        _write_branch(
            en_dir,
            _draft([{"text": "Hello", "start_us": 0, "end_us": 1_000_000}], track_name="subtitles"),
            _spec(job_id="job-en", language="en", subtitles=[_sub("en-1", "Hello", 0, 1_000_000, language="en")]),
        )
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: {"draft_path": str(zh_dir), "draft_dir_en_branch": str(en_dir)},
        )
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "ok" and zh["source"] == "draft+spec"
        item = zh["items"][0]
        assert item["text"] == "草稿改过的文本"
        assert item["spec_text"] == "spec原文"
        assert item["spec_text_differs"] is True
        assert item["match_status"] == "matched"
        assert item["subtitle_id"] == "zh-1"
        assert snap["text_content"]["opening_title"]["status"] == "ok"
        assert snap["text_content"]["opening_title"]["text"] == "开场大字"
        en = snap["text_content"]["en"]
        assert en["status"] == "ok" and en["items"][0]["text"] == "Hello"
        assert snap["text_content"]["status"] == "ok"
        assert snap["status"] == "ok"

    def test_duplicate_same_text_same_time_ambiguous(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([{"text": "重复字幕", "start_us": 0, "end_us": 1_000_000}]),
            _spec(subtitles=[
                _sub("s1", "重复字幕", 0, 1_000_000),
                _sub("s2", "重复字幕", 0, 1_000_000),
            ]),
        )
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "partial"
        assert zh["items"][0]["match_status"] == "ambiguous"
        assert zh["items"][0]["subtitle_id"] is None
        assert any(u["kind"] == "ambiguous" for u in zh["unmatched"])
        assert snap["status"] == "partial"
        assert "zh:ambiguous" not in snap["warnings"]
        assert any("draft_partial" in w for w in snap["warnings"])

    def test_many_draft_segments_to_one_spec_ambiguous(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([
                {"text": "同一句", "start_us": 0, "end_us": 1_000_000},
                {"text": "同一句", "start_us": 0, "end_us": 1_000_000},
            ]),
            _spec(subtitles=[_sub("s1", "同一句", 0, 1_000_000)]),
        )
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        zh = svc.build_snapshot(TID)["text_content"]["zh"]
        assert all(it["match_status"] == "ambiguous" for it in zh["items"])
        assert zh["status"] == "partial"

    def test_spec_missing_draft_only_ok(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), None)
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "ok"
        assert zh["source"] == "draft_only"
        assert zh["spec_status"] == "not_present"

    def test_spec_invalid_keeps_draft_text_and_partial(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), None)
        (zh_dir / svc.SPEC_FILE_NAME).write_text("{broken", encoding="utf-8")
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "partial"
        assert zh["spec_status"] == "invalid_json"
        assert zh["items"][0]["text"] == "你好"
        assert snap["status"] == "partial"

    def test_invalid_text_content_and_spec_schema_invalid(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        draft = _draft([{"text": "占位", "start_us": 0, "end_us": 1_000_000}])
        # 文本 content 坏 JSON
        draft["materials"]["texts"][0]["content"] = "{broken"
        _write_branch(zh_dir, draft, None)
        _write_json(zh_dir / svc.SPEC_FILE_NAME, {"language": "zh", "subtitles": "not-a-list"})
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["items"][0]["content_status"] == "invalid_json"
        assert zh["spec_status"] == "schema_invalid"
        assert zh["status"] == "partial"
        assert "invalid_text_content" in zh["warnings"]

    def test_spec_language_mismatch_not_merged(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        en_dir = env["drafts"] / "en"
        _write_branch(
            en_dir,
            _draft([{"text": "Hello", "start_us": 0, "end_us": 1_000_000}]),
            _spec(job_id="job-1", language="zh", subtitles=[_sub("zh-1", "你好", 0, 1_000_000)]),
        )
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: {"draft_path": str(env["drafts"] / "zh"), "draft_dir_en_branch": str(en_dir)},
        )
        snap = svc.build_snapshot(TID)
        en = snap["text_content"]["en"]
        assert en["spec_status"] == "language_mismatch"
        assert en["items"][0]["match_status"] == "unmatched_draft_text"
        assert en["items"][0]["spec_text"] is None
        assert en["status"] == "partial"

    def test_spec_fallback_when_draft_missing_or_invalid(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        zh_dir.mkdir(parents=True)
        _write_json(zh_dir / svc.SPEC_FILE_NAME, _spec(subtitles=[_sub("s1", "仅spec", 0, 1_000_000)]))
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "partial"
        assert zh["source"] == "spec_fallback"
        assert zh["items"][0]["source"] == "spec_fallback"
        assert zh["items"][0]["text"] == "仅spec"
        assert snap["status"] == "partial"

        (zh_dir / svc.DRAFT_CONTENT_NAME).write_text("{bad json", encoding="utf-8")
        snap2 = svc.build_snapshot(TID)
        zh2 = snap2["text_content"]["zh"]
        assert zh2["status"] == "partial"
        assert zh2["source"] == "spec_fallback"
        assert zh2["draft_status"] == "invalid_json"
        assert "spec_fallback_used" in zh2["warnings"]

    def test_timerange_microseconds_roundtrip_via_sdk(self, env, monkeypatch):
        """TBC-02:用真实 SDK 导出做微秒时间范围往返,确认不映射到 start_us。"""
        spec_model = DraftBuildSpec(
            job_id="job-1",
            language="zh",
            subtitles=[SubtitleSpec(subtitle_id="s1", text="你好", start_us=1_500_000, end_us=3_000_000)],
        )
        result = compile_spec(spec_model)
        payload = result.payload
        track = next(t for t in payload["tracks"] if t["type"] == "text")
        tr = track["segments"][0]["target_timerange"]
        assert tr == {"start": 1_500_000, "duration": 1_500_000}

        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_json(zh_dir / svc.DRAFT_CONTENT_NAME, payload)
        _write_json(zh_dir / svc.SPEC_FILE_NAME, spec_model.model_dump(mode="json"))
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        zh = svc.build_snapshot(TID)["text_content"]["zh"]
        item = zh["items"][0]
        assert (item["start_us"], item["end_us"]) == (1_500_000, 3_000_000)
        assert item["match_status"] == "matched"
        assert item["spec_text_differs"] is False

    def test_truncation_limits(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        subs = [
            {"text": ("长" * 2100) if i == 0 else f"句{i}", "start_us": i * 1_000_000, "end_us": i * 1_000_000 + 500_000}
            for i in range(505)
        ]
        _write_branch(zh_dir, _draft(subs), None)
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        zh = svc.build_snapshot(TID)["text_content"]["zh"]
        assert len(zh["items"]) == 500
        assert zh["truncated"] is True
        assert "text_items_truncated" in zh["warnings"]
        assert zh["items"][0]["text_truncated"] is True
        assert len(zh["items"][0]["text"]) == svc.MAX_TEXT_CHARS + 1

    def test_long_text_sets_truncated_flag(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([{"text": "超" * 2500, "start_us": 0, "end_us": 1_000_000}]),
            None,
        )
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        zh = svc.build_snapshot(TID)["text_content"]["zh"]
        assert zh["truncated"] is True
        assert zh["items"][0]["text_truncated"] is True
        assert "text_truncated" in zh["warnings"]

    def test_draft_changed_during_sync_marks_partial(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        draft_file = zh_dir / svc.DRAFT_CONTENT_NAME
        original = svc._read_text
        bumped = {"done": False}

        def _read(path: Path) -> str:
            text = original(path)
            if path == draft_file and not bumped["done"]:
                bumped["done"] = True
                st = path.stat()
                import os

                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
            return text

        monkeypatch.setattr(svc, "_read_text", _read)
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "partial"
        assert "draft_changed_during_sync" in zh["warnings"]
        assert snap["status"] == "partial"

    def test_duplicate_material_and_dangling_ref_do_not_500(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        draft = _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000, "refs": ["missing-ref"]}])
        # 制造重复素材 ID(跨桶)
        draft["materials"]["effects"].append({"id": "text-0", "type": "text_effect", "effect_id": "1", "resource_id": "1"})
        draft["materials"]["texts"].append(_text_material("text-0", "重复"))
        _write_branch(zh_dir, draft, None)
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        zh = snap["text_content"]["zh"]
        assert zh["status"] == "partial"
        assert "duplicate_material_ids" in zh["warnings"]
        assert "dangling_ref" in zh["warnings"]
        assert zh["items"][0]["content_status"] == "duplicate_text_material_id"


# ---------------------------------------------------------------------------
# 草稿实际应用装饰 / Hook
# ---------------------------------------------------------------------------
class TestDraftDecorations:
    def test_flower_applied_inconsistent_orphan_and_ownership(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        flower_path = str(env["tmp"] / "secret-cache-path" / "flower")
        good = _flower_material("fx-good", path=flower_path)
        bad = _flower_material("fx-bad", effect_id="111", resource_id="111", md5="a" * 32, name="不一致", path=flower_path)
        orphan = _flower_material("fx-orphan", effect_id="222", resource_id="222", md5="b" * 32, name="孤立花字", role="")
        manual = _flower_material("fx-manual", effect_id="333", resource_id="333", md5="c" * 32, name="手挂花字", role="", path=flower_path)
        draft = _draft(
            [
                {
                    "text": "花字1",
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "refs": ["fx-good"],
                    "effect_style": {"id": FLOWER_EFFECT, "path": flower_path},
                },
                {
                    "text": "花字2",
                    "start_us": 1_000_000,
                    "end_us": 2_000_000,
                    "refs": ["fx-bad"],
                    "effect_style": {"id": "wrong-id", "path": flower_path},
                },
                {
                    "text": "手挂",
                    "start_us": 2_000_000,
                    "end_us": 3_000_000,
                    "refs": ["fx-manual"],
                    "effect_style": {"id": "333", "path": flower_path},
                },
            ],
            effects=[good, bad, orphan, manual],
        )
        _write_branch(zh_dir, draft, _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        flowers = snap["flowers"]
        facts = {f["material_id"]: f for f in flowers["draft_applied"]}
        assert facts["fx-good"]["draft_applied"] is True
        assert facts["fx-good"]["consistency"] == "ok"
        assert facts["fx-good"]["ownership"] == "pipeline_owned"
        assert facts["fx-good"]["gui_verified"] == "unknown"
        assert facts["fx-bad"]["draft_applied"] is False
        assert facts["fx-bad"]["consistency"] == "inconsistent"
        assert facts["fx-manual"]["draft_applied"] is True
        assert facts["fx-manual"]["ownership"] == "manual_or_unattributed"
        orphan_ids = [o["material_id"] for o in flowers["orphan_materials"]]
        assert "fx-orphan" in orphan_ids
        assert "fx-good" not in orphan_ids
        assert snap["status"] == "partial"  # 存在 inconsistent 事实
        raw = json.dumps(snap, ensure_ascii=False)
        assert flower_path not in raw
        assert "secret-cache-path" not in raw

    def test_animation_and_hook_title_separated(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        anim = _animation_material("anim-1")
        hook_anim = _animation_material(
            "anim-hook-title-1", name="冲屏位移", effect_id=HOOK_EFFECT,
            resource_id=HOOK_RESOURCE, md5=HOOK_MD5, duration=500000,
        )
        draft = _draft(
            [{"text": "正文", "start_us": 1_000_000, "end_us": 2_000_000, "refs": ["anim-1"]}],
            animations=[anim, hook_anim],
            hook={"text": "开场标题", "refs": ["anim-hook-title-1"]},
        )
        _write_branch(zh_dir, draft, _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        anims = snap["text_animations"]
        assert len(anims["draft_applied"]) == 1
        fact = anims["draft_applied"][0]
        assert fact["name"] == "渐显"
        assert fact["draft_applied"] is True
        assert fact["identity_complete"] is True
        assert fact["ownership"] == "manual_or_unattributed"  # 不在 spec 计划内
        hook = anims["opening_title_animation"]
        assert len(hook["draft_applied"]) == 1
        assert hook["draft_applied"][0]["material_id"] == "anim-hook-title-1"
        assert hook["draft_applied"][0]["ownership"] == "pipeline_owned"
        assert snap["text_content"]["opening_title"]["text"] == "开场标题"
        assert "开场标题" not in [it["text"] for it in snap["text_content"]["zh"]["items"]]

    def test_gui_stripped_animation_identity_incomplete_still_applied(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        anim = _animation_material("anim-gui", effect_id=None, resource_id=None, md5=None)
        draft = _draft(
            [{"text": "正文", "start_us": 0, "end_us": 1_000_000, "refs": ["anim-gui"]}],
            animations=[anim],
        )
        _write_branch(zh_dir, draft, None)
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        fact = svc.build_snapshot(TID)["text_animations"]["draft_applied"][0]
        assert fact["identity_complete"] is False
        assert fact["draft_applied"] is True
        assert fact["ownership"] == "unknown"


# ---------------------------------------------------------------------------
# 资源池
# ---------------------------------------------------------------------------
class TestResourcePools:
    def test_flower_six_states_and_selection(self, env, monkeypatch):
        cache_root = env["flower_cache"]
        sha_ready = _make_flower_cache(cache_root, FLOWER_EFFECT, FLOWER_MD5)
        _make_flower_cache(cache_root, "1004", "d" * 32)  # 有缓存但验证记录缺 manifest 摘要 → cache_unverified
        rows = [
            _flower_row("ready花字", FLOWER_EFFECT, FLOWER_MD5, manifest_sha=sha_ready),
            _flower_row("disabled花字", "1001", "a" * 32, enabled=False),
            _flower_row("unverified花字", "1002", "b" * 32, verified=False),
            _flower_row("missing花字", "1003", "c" * 32, manifest_sha="0" * 64),
            _flower_row("unverifiedCache花字", "1004", "d" * 32),
        ]
        _write_json(env["templates"] / "text_flower_resource_library.json", {"flowers": rows})
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        flowers = snap["flowers"]
        assert flowers["status"] == "ok"
        assert flowers["pool_size"] == 5
        by_name = {it["name"]: it for it in flowers["items"]}
        assert by_name["ready花字"]["cache_status"] == "ready"
        assert by_name["ready花字"]["compiler_eligible"] is True
        assert by_name["disabled花字"]["cache_status"] == "disabled"
        assert by_name["unverified花字"]["cache_status"] == "unverified"
        assert by_name["missing花字"]["cache_status"] == "cache_missing"
        assert by_name["unverifiedCache花字"]["cache_status"] == "cache_unverified"
        assert flowers["status_counts"]["ready"] == 1
        sel = flowers["selection_preview"]
        assert sel["status"] == "selected"
        assert sel["selected"]["name"] == "ready花字"
        assert sel["selection_blocked_by"] is None
        assert "cache_root" not in json.dumps(sel, ensure_ascii=False)
        assert str(cache_root) not in json.dumps(snap, ensure_ascii=False)

    def test_flower_dual_id_unsupported_and_fixed_mode(self, env, monkeypatch):
        cache_root = env["flower_cache"]
        sha_a = _make_flower_cache(cache_root, "500", "a" * 32)
        sha_b = _make_flower_cache(cache_root, "600", "b" * 32)
        sha_c = _make_flower_cache(cache_root, "700", "c" * 32)
        rows = [
            _flower_row("A花字", "500", "a" * 32, manifest_sha=sha_a),
            _flower_row("B花字", "600", "b" * 32, manifest_sha=sha_b, resource_id="601"),
            _flower_row("C花字", "700", "c" * 32, manifest_sha=sha_c),
        ]
        _write_json(env["templates"] / "text_flower_resource_library.json", {"flowers": rows})
        _write_json(
            env["templates"] / "sdk_resource_compatibility.json",
            {
                "categories": {
                    "flower": {
                        "items": [
                            {"effect_id": "500", "status": "supported"},
                            {"effect_id": "600", "status": "supported"},
                            {"effect_id": "700", "status": "unsupported_missing_in_sdk"},
                        ]
                    },
                    "text_intro": {"items": [{"effect_id": ANIM_EFFECT, "status": "supported"}]},
                }
            },
        )
        monkeypatch.setattr(config, "TEXT_FLOWER_POOL_MODE", "fixed")
        monkeypatch.setattr(config, "TEXT_FLOWER_NAME", "B花字")
        monkeypatch.setattr(text_flower, "TEXT_FLOWER_POOL_MODE", "fixed")
        monkeypatch.setattr(text_flower, "TEXT_FLOWER_NAME", "B花字")
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        by_name = {it["name"]: it for it in snap["flowers"]["items"]}
        # B 双 ID 不一致:缓存就绪但不可编译
        assert by_name["B花字"]["cache_ready"] is True
        assert by_name["B花字"]["sdk_compatibility"] == "supported"
        assert by_name["B花字"]["compiler_eligible"] is False
        # C SDK 不支持
        assert by_name["C花字"]["cache_ready"] is True
        assert by_name["C花字"]["sdk_compatibility"] == "unsupported"
        assert by_name["C花字"]["compiler_eligible"] is False
        sel = snap["flowers"]["selection_preview"]
        assert sel["pool_mode"] == "fixed"
        assert sel["status"] == "selected"
        # fixed 模式走节点同源 pick_flower_by_name(返回 dict 副本) + ready 守卫;
        # 断言确定性与模式,不臆造节点未实现的过滤
        assert sel["selected"]["name"] == "A花字"
        again = svc.build_snapshot(TID)["flowers"]["selection_preview"]
        assert again["selected"] == sel["selected"]
        assert again["pool_mode"] == "fixed"

    def test_resource_files_missing_or_corrupt_degrade_independently(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        flower_file = env["templates"] / "text_flower_resource_library.json"
        flower_backup = flower_file.read_text(encoding="utf-8")
        flower_file.unlink()
        snap = svc.build_snapshot(TID)
        assert snap["flowers"]["status"] == "unavailable"
        assert snap["text_animations"]["status"] == "ok"
        assert snap["text_content"]["zh"]["status"] == "ok"
        assert "flower_library_unavailable" in snap["warnings"]
        assert snap["status"] == "partial"

        flower_file.write_text(flower_backup, encoding="utf-8")
        (env["templates"] / "text_resource_library.json").write_text("{broken", encoding="utf-8")
        snap2 = svc.build_snapshot(TID)
        assert snap2["text_animations"]["status"] == "unavailable"
        assert snap2["flowers"]["status"] == "ok"
        assert snap2["text_content"]["zh"]["status"] == "ok"
        assert "text_animation_library_unavailable" in snap2["warnings"]
        assert snap2["status"] == "partial"

    def test_flower_verification_stale(self, env, monkeypatch):
        cache_root = env["flower_cache"]
        sha = _make_flower_cache(cache_root, FLOWER_EFFECT, FLOWER_MD5)
        # 改一个文件使 manifest 摘要不再匹配
        (cache_root / FLOWER_EFFECT / FLOWER_MD5 / "effect.json").write_text('{"changed": 1}', encoding="utf-8")
        _write_json(
            env["templates"] / "text_flower_resource_library.json",
            {"flowers": [_flower_row("stale花字", FLOWER_EFFECT, FLOWER_MD5, manifest_sha=sha)]},
        )
        snap = svc.build_snapshot(None)
        assert snap["flowers"]["items"][0]["cache_status"] == "verification_stale"

    def test_bubble_selected_blocks_flower_and_no_job(self, env, monkeypatch):
        _write_json(
            env["templates"] / "text_bubble_resource_library.json",
            {"bubbles": [_bubble_row("气泡A", "2001", "2002")]},
        )
        monkeypatch.setattr(config, "TEXT_BUBBLE_ENABLED", True)
        snap = svc.build_snapshot(None)
        assert snap["flowers"]["bubble_preview"]["status"] == "not_evaluated_no_job"
        assert snap["flowers"]["selection_preview"]["status"] == "not_evaluated_no_job"

        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap2 = svc.build_snapshot(TID)
        assert snap2["flowers"]["bubble_preview"]["status"] == "selected"
        sel = snap2["flowers"]["selection_preview"]
        assert sel["status"] == "disabled"
        assert sel["selected"] is None
        assert sel["selection_blocked_by"] == "text_bubble_selected"

    def test_animation_pool_counts_and_selection(self, env, monkeypatch):
        _write_json(
            env["templates"] / "sdk_resource_compatibility.json",
            {
                "categories": {
                    "flower": {"items": [{"effect_id": FLOWER_EFFECT, "status": "supported"}]},
                    "text_intro": {
                        "items": [
                            {"effect_id": ANIM_EFFECT, "status": "supported"},
                            {"effect_id": "9000001", "status": "unsupported_missing_in_sdk"},
                        ]
                    },
                }
            },
        )
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        anims = snap["text_animations"]
        assert anims["status"] == "ok"
        # intro VIP 2 条(兔子弹跳 verified + 未验证动画),非 VIP 不计入
        assert anims["intro_pool_size"] == 2
        assert anims["verified_count"] == 1
        assert anims["cache_available_count"] == 1
        assert anims["sdk_compatible_count"] == 1
        assert anims["loop_pool_size"] == 1
        assert anims["loop_verified_count"] == 1
        assert anims["outro_pool_size"] == 0
        assert len(anims["items"]) == 2
        by_name = {it["name"]: it for it in anims["items"]}
        assert by_name["兔子弹跳"]["sdk_compatibility"] == "supported"
        assert by_name["兔子弹跳"]["cache_available"] is True
        assert by_name["未验证动画"]["sdk_compatibility"] == "unsupported"
        assert by_name["未验证动画"]["cache_available"] is False
        assert by_name["未验证动画"]["draft_match"] == "unmatched"
        sel = anims["selection_preview"]
        assert sel["status"] == "selected"
        assert sel["selected"]["name"] == "兔子弹跳"
        assert "cache_root" not in json.dumps(sel, ensure_ascii=False)
        # 同 job_id 确定性
        snap2 = svc.build_snapshot(TID)
        assert snap2["text_animations"]["selection_preview"]["selected"] == sel["selected"]
        # 无任务不评估
        assert svc.build_snapshot(None)["text_animations"]["selection_preview"]["status"] == "not_evaluated_no_job"

    def test_animation_fixed_mode_and_degraded(self, env, monkeypatch):
        monkeypatch.setattr(config, "TEXT_FX_INTRO_POOL_MODE", "fixed")
        monkeypatch.setattr(config, "TEXT_FX_INTRO_ANIMATION", "不存在")
        monkeypatch.setattr(node10, "TEXT_FX_INTRO_POOL_MODE", "fixed")
        monkeypatch.setattr(node10, "TEXT_FX_INTRO_ANIMATION", "不存在")
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        sel = snap["text_animations"]["selection_preview"]
        assert sel["status"] == "selected"
        assert sel["selected"]["name"] == "兔子弹跳"
        assert sel["pool_mode"] == "fixed"

        # 删除缓存 → 无可选 → degraded
        import shutil

        shutil.rmtree(env["anim_cache"] / ANIM_EFFECT)
        snap2 = svc.build_snapshot(TID)
        sel2 = snap2["text_animations"]["selection_preview"]
        assert sel2["status"] == "degraded"
        assert sel2["selected"] is None
        assert snap2["text_animations"]["cache_available_count"] == 0

    def test_hook_candidates_separate_from_intro_pool(self, env):
        snap = svc.build_snapshot(None)
        hook = snap["text_animations"]["opening_title_animation"]
        assert hook["status"] == "ok"
        assert len(hook["candidates"]) >= 1
        names = {c["name"] for c in hook["candidates"]}
        intro_names = {it["name"] for it in snap["text_animations"]["items"]}
        assert not (names & intro_names)

    def test_flower_disabled_config(self, env, monkeypatch):
        monkeypatch.setattr(config, "TEXT_FLOWER_ENABLED", False)
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(zh_dir, _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]), _spec())
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        snap = svc.build_snapshot(TID)
        assert snap["flowers"]["enabled"] is False
        assert snap["flowers"]["selection_preview"]["status"] == "disabled"

    def test_compat_table_missing_degrades_partial(self, env, monkeypatch):
        monkeypatch.setattr(resource_registry, "COMPAT_TABLE_PATH", env["tmp"] / "no-such-compat.json")
        snap = svc.build_snapshot(None)
        assert snap["flowers"]["status"] == "partial"
        assert snap["text_animations"]["status"] == "partial"
        assert snap["meta"]["compat_table_status"] == "unavailable"
        assert "compat_table_unavailable" in snap["warnings"]
        assert snap["flowers"]["items"][0]["sdk_compatibility"] == "unknown"


# ---------------------------------------------------------------------------
# 只读 / 脱敏 / 并发边界
# ---------------------------------------------------------------------------
class TestReadOnlyAndRedaction:
    def test_snapshot_does_not_modify_inputs_and_leaks_no_paths(self, env, monkeypatch):
        task_dir = _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        flower_path = str(env["tmp"] / "private-cache" / "fx")
        draft = _draft(
            [{
                "text": "你好",
                "start_us": 0,
                "end_us": 1_000_000,
                "refs": ["fx-1"],
                "effect_style": {"id": FLOWER_EFFECT, "path": flower_path},
            }],
            effects=[_flower_material("fx-1", path=flower_path)],
            hook={"text": "开场"},
        )
        _write_branch(zh_dir, draft, _spec())
        _write_json(task_dir / "manifest.json", {"draft_path": str(zh_dir)})
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})

        watched = list(zh_dir.iterdir()) + list(env["templates"].iterdir()) + [task_dir / "console_run.json", task_dir / "manifest.json"]
        before = {str(p): _sha(p) for p in watched if p.is_file()}
        snap = svc.build_snapshot(TID)
        after = {str(p): _sha(p) for p in watched if p.is_file()}
        assert before == after

        raw = json.dumps(snap, ensure_ascii=False)
        assert str(env["tmp"]) not in raw
        assert str(env["outputs"]) not in raw
        assert str(env["drafts"]) not in raw
        assert str(env["anim_cache"]) not in raw
        assert str(env["flower_cache"]) not in raw
        assert "cache_root" not in raw
        assert flower_path not in raw
        assert not re.search(r"[A-Za-z]:\\\\", raw)
        assert "Traceback" not in raw
        assert set(snap.keys()) == {
            "ok", "status", "snapshot_id", "synced_at", "thread_id", "task_status",
            "text_content", "flowers", "text_animations", "warnings", "meta",
        }

    def test_process_local_semaphore_is_usable(self, env):
        # 并发 3 个快照请求(信号量容量 2)应全部成功完成,不出现死锁/异常
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: svc.build_snapshot(None), range(3)))
        assert all(r["ok"] is True for r in results)
        assert all(r["snapshot_id"] != results[0]["snapshot_id"] for r in results[1:])


# ---------------------------------------------------------------------------
# 2026-12-21 追加:分阶段进度回调、三分类汇总、文件筛选与去重
# ---------------------------------------------------------------------------
class TestComputeProgressAndDedupe:
    def _prepare_zh_task(self, env: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]),
            _spec(subtitles=[_sub("s1", "你好", 0, 1_000_000)]),
        )
        monkeypatch.setattr(console_service, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)})
        return zh_dir

    def test_progress_callback_emits_stage_order_and_category_blocks(self, env, monkeypatch):
        self._prepare_zh_task(env, monkeypatch)
        events: list[dict] = []
        snap = svc.build_snapshot(TID, progress_cb=events.append)

        kinds = [(e.get("type"), e.get("stage") or e.get("category")) for e in events]
        assert kinds[0] == ("stage_started", "prepare")
        assert ("stage_started", "text") in kinds
        assert ("category_done", "text") in kinds
        assert ("stage_started", "flowers") in kinds
        assert ("category_done", "flowers") in kinds
        assert ("stage_started", "animations") in kinds
        assert ("category_done", "animations") in kinds
        assert kinds[-1] == ("done", None)
        percents = [e["percent"] for e in events if isinstance(e.get("percent"), int)]
        assert percents[0] == 5 and percents[-1] == 100
        assert percents == sorted(percents)

        by_cat = {
            e["category"]: e["block"]
            for e in events
            if e.get("type") == "category_done"
        }
        assert list(by_cat.keys()) == ["text", "flowers", "animations"]
        assert by_cat["text"]["key"] == "text" and by_cat["text"]["label"] == "文字"
        assert by_cat["flowers"]["key"] == "flowers" and by_cat["flowers"]["label"] == "花字"
        assert by_cat["animations"]["key"] == "animations" and by_cat["animations"]["label"] == "动画"
        for block in by_cat.values():
            assert isinstance(block["success_count"], int)
            assert isinstance(block["failure_count"], int)
            assert block["issue_count"] == len(block["issues"])
            assert block["summary"]
        assert by_cat["text"]["success_count"] == 1
        assert by_cat["text"]["failure_count"] == 0
        assert "中文 1 条" in by_cat["text"]["summary"]
        # 回调事件不得泄露本机路径
        raw_events = json.dumps(events, ensure_ascii=False)
        assert str(env["tmp"]) not in raw_events
        assert str(env["drafts"]) not in raw_events

        view = svc.build_compute_view(snap)
        assert view["status"] == "ok"
        assert [c["key"] for c in view["categories"]] == ["text", "flowers", "animations"]
        assert view["success_count"] == sum(c["success_count"] for c in view["categories"])
        assert view["failure_count"] == sum(c["failure_count"] for c in view["categories"])
        assert view["issue_count"] == len(view["issues"])
        assert view["result_summary"].startswith("已完成")
        assert "文字 1 条" in view["result_summary"]
        raw_view = json.dumps(view, ensure_ascii=False)
        assert str(env["tmp"]) not in raw_view
        assert str(env["drafts"]) not in raw_view
        # 快照 DTO 白名单保持不变(compute 汇总只在作业/事件层暴露)
        assert "compute" not in snap

    def test_progress_callback_failure_does_not_break_snapshot(self, env):
        def _boom(_event):
            raise RuntimeError("progress boom")

        snap = svc.build_snapshot(None, progress_cb=_boom)
        assert snap["ok"] is True
        assert snap["status"] == "partial"
        assert "progress boom" not in json.dumps(snap, ensure_ascii=False)

    def test_zh_en_same_draft_dir_read_once_and_deduped(self, env, monkeypatch):
        shared = self._prepare_zh_task(env, monkeypatch)
        monkeypatch.setattr(
            console_service,
            "_fetch_checkpoint_values",
            lambda tid: {"draft_path": str(shared), "draft_dir_en_branch": str(shared)},
        )
        snap = svc.build_snapshot(TID)
        assert snap["text_content"]["zh"]["status"] == "ok"
        assert snap["text_content"]["en"]["status"] == "not_present"
        assert len(snap["text_content"]["zh"]["items"]) == 1
        assert len(snap["text_content"]["en"]["items"]) == 0
        assert "en:draft_dir_duplicate_of_zh" in snap["text_content"]["warnings"]
        assert "en:draft_dir_duplicate_of_zh" in snap["warnings"]

        view = svc.build_compute_view(snap)
        text_block = view["categories"][0]
        assert text_block["success_count"] == 1
        assert text_block["failure_count"] == 0
        codes = {issue["code"] for issue in view["issues"]}
        assert "en:draft_dir_duplicate_of_zh" in codes

    def test_duplicate_resource_rows_are_deduped(self, env):
        flower_lib = env["templates"] / "text_flower_resource_library.json"
        fdata = json.loads(flower_lib.read_text(encoding="utf-8"))
        fdata["flowers"].append(dict(fdata["flowers"][0]))
        _write_json(flower_lib, fdata)

        anim_lib = env["templates"] / "text_resource_library.json"
        adata = json.loads(anim_lib.read_text(encoding="utf-8"))
        adata["intro"].append(dict(adata["intro"][0]))
        _write_json(anim_lib, adata)

        snap = svc.build_snapshot(None)
        assert snap["flowers"]["pool_size"] == 1
        assert len(snap["flowers"]["items"]) == 1
        assert "flower_library_duplicate_row" in snap["flowers"]["warnings"]
        assert "flower_library_duplicate_row" in snap["warnings"]
        # env 中 2 条 VIP intro(兔子弹跳 + 未验证动画),重复行被跳过
        assert snap["text_animations"]["intro_pool_size"] == 2
        assert "text_animation_library_duplicate_row" in snap["text_animations"]["warnings"]
        assert "text_animation_library_duplicate_row" in snap["warnings"]
        view = svc.build_compute_view(snap)
        flower_codes = {i["code"] for i in view["issues"]}
        assert "flower_library_duplicate_row" in flower_codes
        assert "text_animation_library_duplicate_row" in flower_codes

    def test_compute_view_marks_unavailable_flower_library_failed(self, env):
        flower_lib = env["templates"] / "text_flower_resource_library.json"
        _write_json(flower_lib, {"not_flowers": []})
        snap = svc.build_snapshot(None)
        assert snap["status"] == "partial"
        view = svc.build_compute_view(snap)
        assert view["status"] == "partial"
        cats = {c["key"]: c for c in view["categories"]}
        assert cats["text"]["status"] == "skipped"
        assert cats["flowers"]["status"] == "failed"
        assert cats["flowers"]["success_count"] == 0
        assert cats["flowers"]["failure_count"] == 1
        assert any(
            i["category"] == "flowers" and i["level"] == "error" and i["code"] == "flower_library_unavailable"
            for i in view["issues"]
        )
        assert view["result_summary"].startswith("仅更新全局资源池")


class TestPhase18MetricsOutroAndCacheAudit:
    """第18期执行阶段1/2/4/5:计算视图 metrics、outro 审计与草稿关联统计。"""

    def test_flower_metrics_and_compute_view_badges(self, env, monkeypatch):
        leaf = env["flower_cache"] / FLOWER_EFFECT / FLOWER_MD5
        leaf.mkdir(parents=True, exist_ok=True)
        (leaf / "config.json").write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
        (leaf / "effect.json").write_text("{}", encoding="utf-8")
        ready_sha = build_cache_manifest(env["flower_cache"], FLOWER_EFFECT, FLOWER_MD5)["manifest_sha256"]
        _write_json(
            env["templates"] / "text_flower_resource_library.json",
            {
                "flowers": [
                    _flower_row("互动立体", FLOWER_EFFECT, FLOWER_MD5, manifest_sha=ready_sha),
                    _flower_row(
                        "缺失花字",
                        "7500000000000000001",
                        "a" * 32,
                        manifest_sha="b" * 64,
                    ),
                ]
            },
        )
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]),
            _spec(),
        )
        from web import console_service as cs

        monkeypatch.setattr(
            cs, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)}
        )
        snap = svc.build_snapshot(TID)
        view = svc.build_compute_view(snap)

        metrics = view["metrics"]
        assert metrics["text"]["total"] == 1
        assert metrics["text"]["readable"] == 1
        assert metrics["text"]["unreadable"] == 0
        assert metrics["text"]["ambiguous"] == 0
        assert metrics["text"]["structural_issue_count"] == 0

        flowers = metrics["flowers"]
        assert flowers["collection_status"] == "ok"
        assert flowers["pool_total"] == 2
        assert flowers["enabled"] == 2
        assert flowers["verified"] == 2
        assert flowers["cache_ready"] == 1
        assert flowers["cache_missing"] == 1
        assert flowers["verification_stale"] == 0
        assert flowers["cache_unverified"] == 0
        assert flowers["unsafe"] == 0
        assert flowers["availability_status"] == "partial"
        assert flowers["cache_source_legacy"] == 1
        assert flowers["cache_source_none"] == 1

        anims = metrics["animations"]
        assert anims["intro"]["pool_total"] == 2
        assert anims["intro"]["verified"] == 1
        assert anims["intro"]["cache_ready"] == 1
        assert anims["loop"]["pool_total"] == 1
        assert anims["loop"]["verified"] == 1
        assert anims["loop"]["cache_ready"] is None
        # outro 已实时计算(当前环境 outro 池为空),不再缺失字段
        assert anims["outro"]["pool_total"] == 0
        assert anims["outro"]["cache_ready"] == 0

        cats = {c["key"]: c for c in view["categories"]}
        assert cats["text"]["badge_label"].startswith("可解析")
        assert cats["flowers"]["badge_label"] == "资源库已读取 / 缓存部分可用"
        assert cats["animations"]["badge_label"] == "资源库已读取 / 缓存部分可用"
        assert "文本可解析 1/1" in view["result_summary"]
        assert "花字缓存就绪 1/2" in view["result_summary"]
        assert "入场动画 缓存可用 1/2" in view["result_summary"]
        # 旧兼容字段仍在(已弃用),供旧客户端读取
        assert isinstance(view["success_count"], int)
        assert isinstance(view["failure_count"], int)
        # 缓存恢复提示:不自动下载,提示打开剪映 GUI
        assert "剪映" in cats["flowers"]["recovery_hint"]
        assert "不会自动下载" in cats["flowers"]["recovery_hint"]

    def test_outro_snapshot_items_and_separate_selection_preview(self, env, monkeypatch):
        outro_eid = "9300001"
        outro_rid = "9300002"
        outro_md5 = "6" * 32
        _write_json(
            env["templates"] / "text_resource_library.json",
            {
                "intro": [
                    _anim_row("兔子弹跳", ANIM_EFFECT, ANIM_RESOURCE, ANIM_MD5, verified=True),
                ],
                "loop": [_anim_row("循环A", "9200001", "9200002", "7" * 32, verified=True)],
                "outro": [
                    _anim_row("出场渐隐", outro_eid, outro_rid, outro_md5, verified=True),
                    _anim_row("出场未验证", "9310001", "9310002", "5" * 32, verified=False),
                ],
            },
        )
        _write_json(
            env["templates"] / "sdk_resource_compatibility.json",
            {
                "categories": {
                    "flower": {
                        "items": [{"effect_id": FLOWER_EFFECT, "status": "supported"}]
                    },
                    "text_intro": {
                        "items": [{"effect_id": ANIM_EFFECT, "status": "supported"}]
                    },
                    "text_outro": {
                        "items": [{"effect_id": outro_eid, "status": "supported"}]
                    },
                }
            },
        )
        (env["anim_cache"] / outro_eid / outro_md5).mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(config, "TEXT_FX_OUTRO_POOL_MODE", "auto")
        monkeypatch.setattr(config, "TEXT_FX_OUTRO_ANIMATION", "")
        monkeypatch.setattr(node10, "TEXT_FX_OUTRO_POOL_MODE", "auto")
        monkeypatch.setattr(node10, "TEXT_FX_OUTRO_ANIMATION", "")
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        _write_branch(
            zh_dir,
            _draft([{"text": "你好", "start_us": 0, "end_us": 1_000_000}]),
            _spec(),
        )
        from web import console_service as cs

        monkeypatch.setattr(
            cs, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)}
        )
        snap = svc.build_snapshot(TID)
        anims = snap["text_animations"]
        assert anims["intro_pool_size"] == 1
        assert anims["outro_pool_size"] == 2
        assert anims["outro_verified_count"] == 1
        assert anims["outro_cache_available_count"] == 1
        assert anims["outro_sdk_compatible_count"] == 1
        assert anims["loop_pool_size"] == 1
        assert len(anims["items"]) == 1
        assert len(anims["outro_items"]) == 2
        by_name = {it["name"]: it for it in anims["outro_items"]}
        ready = by_name["出场渐隐"]
        assert ready["verified"] is True
        assert ready["cache_available"] is True
        assert ready["cache_status"] == "ready"
        assert ready["cache_source"] == "cache"
        assert ready["manifest_status"] == "unknown"
        assert ready["sdk_compatibility"] == "supported"
        assert by_name["出场未验证"]["verified"] is False
        assert by_name["出场未验证"]["cache_available"] is False
        # 选择预览分别评估 intro/outro,不能用 intro preview 代替 outro
        assert anims["selection_preview"]["selected"]["name"] == "兔子弹跳"
        assert anims["outro_selection_preview"]["selected"]["name"] == "出场渐隐"
        assert anims["outro_selection_preview"]["status"] == "selected"
        assert "cache_root" not in json.dumps(
            anims["outro_selection_preview"], ensure_ascii=False
        )
        # 组指标分组正确,loop 不计入 intro/outro
        assert anims["metrics"]["intro"]["cache_ready"] == 1
        assert anims["metrics"]["outro"]["cache_ready"] == 1
        assert anims["metrics"]["outro"]["cache_missing"] == 1
        assert anims["metrics"]["loop"]["cache_ready"] is None
        view = svc.build_compute_view(snap)
        assert view["metrics"]["animations"]["outro"]["pool_total"] == 2
        assert view["metrics"]["animations"]["loop"]["pool_total"] == 1
        # 无绝对本机路径泄漏
        serialized = json.dumps(snap, ensure_ascii=False)
        assert str(env["tmp"]) not in serialized

    def test_draft_associations_metrics_duplicate_and_refs(self, env, monkeypatch):
        _make_task(env["outputs"], TID)
        zh_dir = env["drafts"] / "zh"
        style = {"id": FLOWER_EFFECT, "path": "cache/artistEffect/placeholder"}
        draft = _draft(
            [
                {
                    "text": "你好",
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "material_id": "text-1",
                    "refs": ["fx-1", "fx-1"],
                    "effect_style": style,
                }
            ],
            effects=[_flower_material("fx-1"), _flower_material("fx-1")],
        )
        _write_branch(zh_dir, draft, _spec())
        draft_path = zh_dir / svc.DRAFT_CONTENT_NAME
        before = _sha(draft_path)
        from web import console_service as cs

        monkeypatch.setattr(
            cs, "_fetch_checkpoint_values", lambda tid: {"draft_path": str(zh_dir)}
        )
        snap = svc.build_snapshot(TID)
        assoc = snap["text_content"]["resource_associations"]
        assert assoc["material_row_count"] == 2
        assert assoc["material_unique_id_count"] == 1
        assert assoc["material_duplicate_id_count"] == 1
        assert assoc["material_same_identity_duplicate_count"] == 1
        assert assoc["material_identity_conflict_count"] == 0
        assert assoc["raw_ref_count"] == 2
        assert assoc["duplicate_ref_count"] == 1
        assert assoc["dangling_ref_count"] == 0
        assert assoc["ambiguous_association_count"] == 0
        assert assoc["association_resolved_count"] == 0
        assert assoc["unique_resource_identities"] == 1
        view = svc.build_compute_view(snap)
        da = view["metrics"]["draft_associations"]
        assert da["materials_present"] == 2
        assert da["unique_material_ids"] == 1
        assert da["duplicate_material_ids"] == 1
        assert da["same_identity_duplicate_materials"] == 1
        assert da["identity_conflicts"] == 0
        assert da["segment_references"] == 2
        assert da["duplicate_refs"] == 1
        assert da["ambiguous_associations"] == 0
        assert da["gui_verified"] == "unknown"
        # 引用无法唯一解析时不会误匹配当前模板库(草稿关联只统计,不改草稿)
        assert da["template_library_matched"] == 0
        assert _sha(draft_path) == before

    def test_flower_cache_unsafe_distinguished_from_missing(self, env, tmp_path):
        # 用符号链接/不安全路径构造不安全缓存,确认不会被归并为普通 cache_missing
        import os

        spell = env["flower_cache"] / "7600000000000000001" / ("c" * 32)
        spell.mkdir(parents=True, exist_ok=True)
        link = spell / "linked.bin"
        target = tmp_path / "outside.bin"
        target.write_text("x", encoding="utf-8")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            pytest.skip("当前环境不允许创建符号链接")
        _write_json(
            env["templates"] / "text_flower_resource_library.json",
            {
                "flowers": [
                    _flower_row(
                        "不安全花字", "7600000000000000001", "c" * 32, manifest_sha="d" * 64
                    )
                ]
            },
        )
        snap = svc.build_snapshot(None)
        item = snap["flowers"]["items"][0]
        assert item["cache_status"] == "unsafe"
        assert item["manifest_status"] == "unsafe"
        assert item["cache_ready"] is False
        view = svc.build_compute_view(snap)
        assert view["metrics"]["flowers"]["unsafe"] == 1
        assert view["metrics"]["flowers"]["cache_missing"] == 0
        assert any(
            i["code"] == "flowers_cache_unsafe" and i["level"] == "error"
            for i in view["issues"]
        )


def test_flower_archive_only_status_exposed_separately_from_client_cache(env, monkeypatch):
    """仅项目归档存在时:客户端缓存未就绪、不可编译,并给出剪映 GUI 下一步提示。"""
    resource_root = env["tmp"] / "resource"
    monkeypatch.setattr(config, "AUTO_VIDEO_RESOURCE_ROOT", str(resource_root))
    sha = _make_flower_cache(
        resource_root / "artistEffect", FLOWER_EFFECT, FLOWER_MD5
    )
    _write_json(
        env["templates"] / "text_flower_resource_library.json",
        {
            "flowers": [
                _flower_row(
                    "仅归档花字", FLOWER_EFFECT, FLOWER_MD5, manifest_sha=sha
                )
            ]
        },
    )
    snap = svc.build_snapshot(None)
    item = snap["flowers"]["items"][0]
    assert item["cache_status"] == "archive_only"
    assert item["cache_source"] == "archive"
    assert item["archive_ready"] is True
    assert item["client_cache_ready"] is False
    assert item["archive_state"] == "ready"
    assert item["client_cache_state"] == "cache_missing"
    assert item["cache_ready"] is False
    assert item["compiler_eligible"] is False
    view = svc.build_compute_view(snap)
    flower_metrics = view["metrics"]["flowers"]
    assert flower_metrics["archive_only"] == 1
    assert flower_metrics["cache_ready"] == 0
    assert flower_metrics["cache_missing"] == 0
    flower_cat = next(c for c in view["categories"] if c["key"] == "flowers")
    assert flower_cat["cache_status"] == "archive_only"
    assert "仅归档存在 1" in flower_cat["summary"]
    assert "剪映客户端缓存缺失" in flower_cat["recovery_hint"]
    unavailable = next(
        i for i in flower_cat["issues"] if i["code"] == "flowers_cache_unavailable"
    )
    assert "仅归档存在 1" in unavailable["message"]
