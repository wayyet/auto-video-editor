"""第17期:BGM 收割共享核心 jy_common.jianying_bgm_harvest 单测。

覆盖:草稿扫描/损坏隔离、字段校验与路径边界、music_id 去重、哈希幂等导出、
旧命名归档、缓存失效回退本地备份、原子写盘顺序与快照、跨进程锁、进度单调性。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from jy_common import jianying_bgm_harvest as core  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    repo = tmp_path / "repo"
    bgm = repo / "resource" / "bgms"
    bgm.mkdir(parents=True)
    user = tmp_path / "UserData"
    cache = user / "Cache" / "music"
    cache.mkdir(parents=True)
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    index = repo / "runtime" / "jianying_music_library.local.jsonl"
    monkeypatch.setenv("JY_USER_DATA_DIR", str(user))
    return {
        "repo": repo,
        "bgm": bgm,
        "user": user,
        "cache": cache,
        "drafts": drafts,
        "index": index,
    }


def _run(env: dict[str, Path], **kwargs):
    params = dict(
        draft_root=env["drafts"],
        index_path=env["index"],
        bgm_dir=env["bgm"],
        user_data_dir=env["user"],
        repo_root=env["repo"],
    )
    params.update(kwargs)
    return core.run_bgm_harvest(**params)


def _music(
    env: dict[str, Path],
    music_id,
    *,
    content: bytes = b"ID3audio",
    filename: str | None = None,
    name: str | None = None,
    duration=190766666,
    **extra,
):
    fname = filename or f"{music_id}.mp3"
    path = env["cache"] / fname
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    item = {
        "type": "music",
        "music_id": music_id,
        "name": name or f"曲{music_id}",
        "path": str(path),
        "duration": duration,
        "category_id": "cat-1",
        "category_name": "search_audio",
        "request_id": f"req-{music_id}",
    }
    item.update(extra)
    return item


def _write_draft(env: dict[str, Path], folder: str, audios, materials_extra=None):
    d = env["drafts"] / folder
    d.mkdir(parents=True, exist_ok=True)
    materials = {"audios": audios}
    if materials_extra:
        materials.update(materials_extra)
    (d / "draft_content.json").write_text(
        json.dumps({"materials": materials}, ensure_ascii=False),
        encoding="utf-8",
    )
    return d


def _index_entries(env: dict[str, Path]) -> list[dict]:
    lines = env["index"].read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _manifest(env: dict[str, Path]) -> list[dict]:
    return json.loads((env["bgm"] / "bgm_info.json").read_text(encoding="utf-8"))


def _entry(entries: list[dict], music_id: str) -> dict:
    return next(e for e in entries if e.get("music_id") == music_id)


# ---------------------------------------------------------------------------
# 全流程主路径
# ---------------------------------------------------------------------------
def test_full_harvest_exports_index_manifest_and_progress(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    d1 = _write_draft(
        env,
        "A_草稿",
        [
            _music(env, "1001", name="旅途晨光", content=b"AAA"),
            _music(env, "1002", name="远行", content=b"BBBB"),
            {"type": "extract_music", "music_id": "9999", "name": "非音乐"},
            {
                "type": "music", "music_id": "bad/id", "name": "非法ID",
                "path": str(env["cache"] / "bad.mp3"), "duration": 10,
            },
            {
                "type": "music", "music_id": "1003", "name": "缺失缓存",
                "path": str(env["cache"] / "missing.mp3"), "duration": 10,
            },
        ],
    )
    d2 = _write_draft(env, "B_草稿", [_music(env, "1001", name="旅途晨光新版", content=b"AAA")])
    draft_bytes = (d1 / "draft_content.json").read_bytes()
    events: list[dict] = []

    result = _run(env, progress_callback=events.append)

    c = result["counts"]
    assert result["status"] == "completed"
    assert c["drafts_total"] == 2 and c["drafts_ok"] == 2 and c["drafts_failed"] == 0
    assert c["music_records"] == 5
    assert c["unique_tracks"] == 2
    assert c["new_tracks"] == 2 and c["updated_tracks"] == 0
    assert c["exported_new"] == 2 and c["exported_updated"] == 0
    assert c["skipped_existing"] == 0 and c["failed_items"] == 0
    assert c["library_total"] == 2 and c["manifest_total"] == 2
    assert c["total_bytes"] == len(b"AAA") + len(b"BBBB")
    issue_codes = [it["code"] for it in result["issues"]]
    assert "music_id_invalid" in issue_codes
    assert "cache_unavailable" in issue_codes
    assert sorted(result["new_files"]) == sorted(["1001_旅途晨光新版.mp3", "1002_远行.mp3"])

    entries = _index_entries(env)
    assert [e["music_id"] for e in entries] == ["1001", "1002"]
    e1001 = _entry(entries, "1001")
    assert e1001["name"] == "旅途晨光新版"  # 后者覆盖前者
    assert e1001["cache_relative_path"] == "Cache/music/1001.mp3"
    assert e1001["raw_material"]["music_id"] == "1001"
    assert e1001["project_audio_path"] == "resource/bgms/1001_旅途晨光新版.mp3"
    assert e1001["tempo"] == "unknown"
    assert "travel" in e1001["mood"]
    assert (env["bgm"] / "1001_旅途晨光新版.mp3").read_bytes() == b"AAA"
    assert (env["bgm"] / "1002_远行.mp3").read_bytes() == b"BBBB"

    manifest = _manifest(env)
    m1001 = next(m for m in manifest if m["music_id"] == "1001")
    assert m1001["file_path"] == "resource/bgms/1001_旅途晨光新版.mp3"
    assert m1001["jianying_cache_relative_path"] == "Cache/music/1001.mp3"
    assert m1001["duration_ms"] == 190766
    assert m1001["category_name"] == "search_audio"
    assert m1001["source_draft"] == "B_草稿"
    manifest_text = (env["bgm"] / "bgm_info.json").read_text(encoding="utf-8")
    assert str(env["cache"]) not in manifest_text
    assert str(env["user"]) not in manifest_text

    # 进度事件:阶段齐全、百分比单调不减、终态 100
    stages = [ev["stage"] for ev in events]
    for stage in ("scanning_drafts", "validating_tracks", "exporting_audio", "refreshing_manifest", "done"):
        assert stage in stages
    percents = [int(ev["percent"]) for ev in events]
    assert percents == sorted(percents)
    assert percents[-1] == 100

    # 源草稿与缓存只读
    assert (d1 / "draft_content.json").read_bytes() == draft_bytes
    assert (env["cache"] / "1001.mp3").read_bytes() == b"AAA"
    assert (d2 / "draft_content.json").exists()


def test_second_run_is_idempotent_and_preserves_manual_fields(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="晨光", content=b"AAA")])
    first = _run(env)
    assert first["status"] == "completed"
    old_harvested = _entry(_index_entries(env), "1001")["harvested_at"]

    # 人工写入标签
    line = _index_entries(env)[0]
    line.update(
        {
            "mood": ["calm"],
            "genre": ["piano"],
            "tempo": "slow",
            "notes": "人工备注",
            "is_default": True,
            "manual_custom": "保留字段",
        }
    )
    env["index"].write_text(json.dumps(line, ensure_ascii=False) + "\n", encoding="utf-8")

    # 更新机械字段(category_name)与曲名不变;同名同内容应幂等跳过复制
    _write_draft(
        env, "D",
        [_music(env, "1001", name="晨光", content=b"AAA", category_name="updated_cat")],
    )
    second = _run(env)
    c = second["counts"]
    assert second["status"] == "completed"
    assert c["new_tracks"] == 0 and c["updated_tracks"] == 1
    assert c["exported_new"] == 0 and c["exported_updated"] == 0
    assert c["skipped_existing"] == 1
    assert c["failed_items"] == 0 and c["manifest_total"] == 1
    entry = _entry(_index_entries(env), "1001")
    assert entry["mood"] == ["calm"]
    assert entry["genre"] == ["piano"]
    assert entry["tempo"] == "slow"
    assert entry["notes"] == "人工备注"
    assert entry["is_default"] is True
    assert entry["manual_custom"] == "保留字段"
    assert entry["category_name"] == "updated_cat"
    assert entry["harvested_at"] >= old_harvested
    assert (env["bgm"] / "1001_晨光.mp3").read_bytes() == b"AAA"


def test_renamed_track_archives_legacy_filename(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="旧名字", content=b"AAA")])
    assert _run(env)["status"] == "completed"
    old_file = env["bgm"] / "1001_旧名字.mp3"
    assert old_file.exists()

    _write_draft(env, "D", [_music(env, "1001", name="新名字", content=b"AAA")])
    result = _run(env)
    assert result["status"] == "completed"
    assert result["counts"]["exported_new"] == 1
    assert result["counts"]["exported_updated"] == 0
    new_file = env["bgm"] / "1001_新名字.mp3"
    assert new_file.read_bytes() == b"AAA"
    assert not old_file.exists()
    archived = env["bgm"] / ".archive" / "1001_旧名字.mp3"
    assert archived.read_bytes() == b"AAA"
    entry = _entry(_index_entries(env), "1001")
    assert entry["project_audio_path"] == "resource/bgms/1001_新名字.mp3"
    manifest = _manifest(env)
    assert len(manifest) == 1
    assert manifest[0]["file_path"] == "resource/bgms/1001_新名字.mp3"


def test_changed_content_updates_atomically_and_snapshots_old_file(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="晨光", content=b"AAA")])
    assert _run(env)["status"] == "completed"
    track_file = env["bgm"] / "1001_晨光.mp3"
    assert track_file.read_bytes() == b"AAA"

    # 同名同 ID,内容变化 → 覆盖更新并先备份旧目标
    (env["cache"] / "1001.mp3").write_bytes(b"AAAA-new")
    result = _run(env)
    assert result["status"] == "completed"
    assert result["counts"]["exported_new"] == 0
    assert result["counts"]["exported_updated"] == 1
    assert result["counts"]["skipped_existing"] == 0
    assert track_file.read_bytes() == b"AAAA-new"
    backups = list((env["index"].parent / "bgm_harvest_backups").glob("*/replaced_audio/1001_晨光.mp3"))
    assert backups, "覆盖旧目标前应写入回滚快照"
    assert backups[0].read_bytes() == b"AAA"


def test_cache_unavailable_falls_back_to_local_backup_then_fails_item(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(
        env, "D",
        [
            _music(env, "1001", name="甲", content=b"AAA"),
            _music(env, "1002", name="乙", content=b"BBB"),
        ],
    )
    first = _run(env)
    assert first["status"] == "completed"
    assert first["counts"]["total_bytes"] == 6
    (env["cache"] / "1001.mp3").unlink()
    (env["cache"] / "1002.mp3").unlink()

    # 缓存不可用但本地备份有效:保留本地备份与 manifest
    second = _run(env)
    c2 = second["counts"]
    assert second["status"] == "completed"
    assert c2["unique_tracks"] == 0
    assert c2["skipped_existing"] == 2
    assert c2["failed_items"] == 0
    assert c2["manifest_total"] == 2
    assert c2["total_bytes"] == 6
    codes = [it["code"] for it in second["issues"]]
    assert codes.count("cache_unavailable") == 2
    assert codes.count("cache_unavailable_local_backup_kept") == 2
    manifest = _manifest(env)
    assert all((env["repo"] / m["file_path"]).is_file() for m in manifest)

    # 再删 1002 的本地备份:缓存与本地备份均不可用 → failed_items=1,manifest 仅剩 1001
    entries = _index_entries(env)
    backup_1002 = env["repo"] / _entry(entries, "1002")["project_audio_path"]
    backup_1002.unlink()
    third = _run(env)
    c3 = third["counts"]
    assert third["status"] == "partial"
    assert c3["skipped_existing"] == 1
    assert c3["failed_items"] == 1
    assert c3["manifest_total"] == 1
    assert c3["library_total"] == 2  # 索引记录仍保留
    assert any(it["code"] == "local_backup_unavailable" for it in third["issues"])
    assert [m["music_id"] for m in _manifest(env)] == ["1001"]
    assert {e["music_id"] for e in _index_entries(env)} == {"1001", "1002"}


# ---------------------------------------------------------------------------
# 草稿错误隔离与状态判定
# ---------------------------------------------------------------------------
def test_draft_errors_are_isolated_and_partial(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "Good", [_music(env, "1001", name="好", content=b"AAA")])
    broken = env["drafts"] / "Broken"
    broken.mkdir()
    (broken / "draft_content.json").write_text("{broken", encoding="utf-8")
    _write_draft(env, "BadShape", "not-a-list")  # audios 不是数组
    array_top = env["drafts"] / "ArrayTop"
    array_top.mkdir()
    (array_top / "draft_content.json").write_text("[]", encoding="utf-8")
    snap = env["drafts"] / "snapshots"
    snap.mkdir()
    (snap / "meta.json").write_text("{}", encoding="utf-8")

    result = _run(env)
    c = result["counts"]
    assert result["status"] == "partial"
    assert c["drafts_total"] == 4
    assert c["drafts_ok"] == 1
    assert c["drafts_failed"] == 3
    assert c["music_records"] == 1
    assert c["unique_tracks"] == 1
    assert c["exported_new"] == 1
    assert c["failed_items"] == 0
    assert c["manifest_total"] == 1
    codes = [it["code"] for it in result["issues"]]
    assert codes.count("draft_json_invalid") == 1
    assert codes.count("draft_schema_invalid") == 2


def test_fatal_missing_or_unreadable_root_fails_without_writes(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    missing = _run(env, draft_root=env["drafts"] / "does-not-exist")
    assert missing["status"] == "failed"
    assert missing["fatal_code"] == "fatal_draft_root_missing"
    assert missing["counts"]["drafts_total"] == 0
    assert not env["index"].exists()
    assert not (env["bgm"] / "bgm_info.json").exists()

    def boom(path):
        raise PermissionError("denied")

    monkeypatch.setattr(core.os, "scandir", boom)
    unreadable = _run(env)
    assert unreadable["status"] == "failed"
    assert unreadable["fatal_code"] == "fatal_draft_root_unreadable"
    assert not env["index"].exists()


def test_all_drafts_failed_with_and_without_usable_library(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    broken = env["drafts"] / "Broken"
    broken.mkdir()
    (broken / "draft_content.json").write_text("{broken", encoding="utf-8")
    # 无既有曲库 → failed
    failed = _run(env)
    assert failed["status"] == "failed"
    assert failed["counts"]["drafts_failed"] == 1
    assert failed["counts"]["drafts_ok"] == 0

    # 既有可用曲库 → 保留清单并标记 partial
    env2 = _env(tmp_path / "second", monkeypatch)
    _write_draft(env2, "D", [_music(env2, "1001", name="甲", content=b"AAA")])
    assert _run(env2)["status"] == "completed"
    draft_file = env2["drafts"] / "D" / "draft_content.json"
    draft_file.write_text("{broken", encoding="utf-8")
    # 删掉缓存,验证仍可凭本地备份维持曲库
    (env2["cache"] / "1001.mp3").unlink()
    kept = _run(env2)
    assert kept["status"] == "partial"
    assert kept["counts"]["drafts_failed"] == 1
    assert kept["counts"]["manifest_total"] == 1
    assert kept["counts"]["skipped_existing"] == 1


def test_same_size_different_content_must_update(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="甲", content=b"AAA")])
    assert _run(env)["status"] == "completed"
    target = env["bgm"] / "1001_甲.mp3"
    assert target.read_bytes() == b"AAA"
    # 同大小(3 字节)但哈希不同必须替换,不能因大小相同跳过
    (env["cache"] / "1001.mp3").write_bytes(b"BBB")
    result = _run(env)
    c = result["counts"]
    assert result["status"] == "completed"
    assert c["exported_new"] == 0 and c["exported_updated"] == 1
    assert c["skipped_existing"] == 0 and c["failed_items"] == 0
    assert target.read_bytes() == b"BBB"


def test_export_copy_or_replace_failure_preserves_old_target_and_cleans_part(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="甲", content=b"OLD")])
    assert _run(env)["status"] == "completed"
    target = env["bgm"] / "1001_甲.mp3"
    assert target.read_bytes() == b"OLD"
    (env["cache"] / "1001.mp3").write_bytes(b"NEW-DATA")

    real_replace = core.os.replace

    def bad_replace(src, dst):
        if str(dst) == str(target):
            raise OSError("replace denied")
        return real_replace(src, dst)

    monkeypatch.setattr(core.os, "replace", bad_replace)
    failed = _run(env)
    assert target.read_bytes() == b"OLD"
    assert [p.name for p in env["bgm"].iterdir() if p.name.endswith(".part")] == []
    assert failed["counts"]["failed_items"] == 1
    assert any(it["code"] == "export_failed" for it in failed["issues"])
    assert failed["status"] == "failed"

    # 模拟复制中断:临时文件清理、旧目标不被破坏
    monkeypatch.setattr(core.os, "replace", real_replace)

    def broken_copy(src, dst):
        Path(dst).write_bytes(b"PARTIAL")
        raise OSError("copy interrupted")

    monkeypatch.setattr(core.shutil, "copyfile", broken_copy)
    failed2 = _run(env)
    assert target.read_bytes() == b"OLD"
    assert [p.name for p in env["bgm"].iterdir() if p.name.endswith(".part")] == []
    assert failed2["counts"]["failed_items"] == 1
    assert failed2["status"] == "failed"


def test_later_invalid_candidate_does_not_override_earlier_valid(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "A_valid", [_music(env, "1001", name="好名字", content=b"GOOD")])
    # 后一份草稿同 ID 但缓存缺失 → 无效候选,不能覆盖前一份有效候选
    _write_draft(
        env, "B_bad",
        [
            {
                "type": "music", "music_id": "1001", "name": "坏覆盖",
                "path": str(env["cache"] / "missing.mp3"), "duration": 10,
            }
        ],
    )
    result = _run(env)
    assert result["status"] == "completed"
    assert result["counts"]["unique_tracks"] == 1
    assert result["counts"]["new_tracks"] == 1
    entry = _entry(_index_entries(env), "1001")
    assert entry["name"] == "好名字"
    assert entry["project_audio_path"] == "resource/bgms/1001_好名字.mp3"
    assert (env["bgm"] / "1001_好名字.mp3").read_bytes() == b"GOOD"
    assert any(it["code"] == "cache_unavailable" for it in result["issues"])


def test_unreadable_dir_entry_is_counted_as_failed_draft(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "Good", [_music(env, "1001", name="甲", content=b"AAA")])
    locked = env["drafts"] / "Locked"
    locked.mkdir()
    real_scandir = os.scandir

    class _LockedEntry:
        name = "Locked"
        path = str(locked)

        def is_dir(self, follow_symlinks=False):
            raise PermissionError("denied")

    class _Wrap:
        def __init__(self, iterator):
            self._iterator = iterator

        def __enter__(self):
            self._iterator.__enter__()
            return self

        def __exit__(self, *args):
            return self._iterator.__exit__(*args)

        def __iter__(self):
            yield _LockedEntry()
            yield from self._iterator

    def fake_scandir(path):
        real = real_scandir(path)
        if str(Path(path)) == str(env["drafts"]):
            return _Wrap(real)
        return real

    monkeypatch.setattr(core.os, "scandir", fake_scandir)
    result = _run(env)
    c = result["counts"]
    assert result["status"] == "partial"
    assert c["drafts_total"] == 2
    assert c["drafts_ok"] == 1
    assert c["drafts_failed"] == 1
    assert c["unique_tracks"] == 1
    assert any(it["code"] == "draft_entry_unreadable" for it in result["issues"])


def test_empty_root_completes_with_empty_result(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    events: list[dict] = []
    result = _run(env, progress_callback=events.append)
    assert result["status"] == "completed"
    c = result["counts"]
    assert c["drafts_total"] == 0 and c["unique_tracks"] == 0
    assert c["library_total"] == 0 and c["manifest_total"] == 0
    assert _manifest(env) == []
    assert events[-1]["percent"] == 100


# ---------------------------------------------------------------------------
# 字段校验与路径边界
# ---------------------------------------------------------------------------
def test_music_id_and_cache_path_safety(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    outside_dir = env["user"] / "other"
    outside_dir.mkdir(parents=True)
    outside_file = outside_dir / "outside.mp3"
    outside_file.write_bytes(b"OUTSIDE")
    allowed_parent_file = env["user"] / "Cache" / "stolen.mp3"
    allowed_parent_file.write_bytes(b"STOLEN")
    empty_file = env["cache"] / "empty.mp3"
    empty_file.write_bytes(b"")
    dir_file = env["cache"] / "dir.mp3"
    dir_file.mkdir()
    audios = [
        _music(env, "1001", name="合法1", content=b"AAA"),
        # 相对路径同样合法
        {
            "type": "music", "music_id": "1007", "name": "合法2",
            "path": "Cache/music/1001.mp3", "duration": 5000,
        },
        {"type": "music", "music_id": "a/b", "name": "bad1", "path": str(env["cache"] / "1001.mp3")},
        {"type": "music", "music_id": "..", "name": "bad2", "path": str(env["cache"] / "1001.mp3")},
        {"type": "music", "music_id": "", "name": "bad3", "path": str(env["cache"] / "1001.mp3")},
        {"type": "music", "music_id": "中" * 5, "name": "bad4", "path": str(env["cache"] / "1001.mp3")},
        {"type": "music", "music_id": "x" * 65, "name": "bad5", "path": str(env["cache"] / "1001.mp3")},
        {"type": "music", "music_id": "1002", "name": "越界", "path": str(outside_file), "duration": 1},
        {
            "type": "music", "music_id": "1003", "name": "上跳",
            "path": str(env["cache"] / ".." / "stolen.mp3"), "duration": 1,
        },
        {"type": "music", "music_id": "1004", "name": "空文件", "path": str(empty_file), "duration": 1},
        {"type": "music", "music_id": "1005", "name": "目录", "path": str(dir_file), "duration": 1},
        {"type": "music", "music_id": "1006", "name": "缺失", "path": str(env["cache"] / "none.mp3"), "duration": 1},
        {
            "type": "music", "music_id": "1010", "name": "坏duration",
            "path": str(env["cache"] / "1001.mp3"), "duration": "190",
        },
    ]
    symlink_created = False
    link_path = env["cache"] / "link.mp3"
    try:
        os.symlink(outside_file, link_path)
        symlink_created = True
        audios.append(
            {"type": "music", "music_id": "1008", "name": "符号链接", "path": str(link_path), "duration": 1}
        )
    except (OSError, NotImplementedError):
        pass
    _write_draft(env, "Safety", audios)

    result = _run(env)
    c = result["counts"]
    assert result["status"] == "completed"
    assert c["unique_tracks"] == 3  # 1001 + 1007 + 1010(相对路径合法)
    assert c["new_tracks"] == 3
    assert c["failed_items"] == 0
    assert {e["music_id"] for e in _index_entries(env)} == {"1001", "1007", "1010"}
    assert _manifest(env) and len(_manifest(env)) == 3
    e1010 = _entry(_index_entries(env), "1010")
    assert e1010["duration_us"] == 0
    codes = [it["code"] for it in result["issues"]]
    assert codes.count("music_id_invalid") == 5
    assert codes.count("cache_path_outside_allowlist") >= 2
    assert codes.count("cache_unavailable") >= 3
    assert "duration_invalid" in codes
    if symlink_created:
        assert codes.count("cache_path_outside_allowlist") >= 3
    for bad_id in ("1002", "1003", "1004", "1005", "1006", "1008"):
        assert not any(e["music_id"] == bad_id for e in _index_entries(env))
        assert not any(p.name.startswith(bad_id + "_") for p in env["bgm"].iterdir())


def test_safe_name_and_filename_rules():
    assert core.validate_music_id("1234567890123456789") == "1234567890123456789"
    assert core.validate_music_id(123) == "123"
    assert core.validate_music_id("../evil") is None
    assert core.validate_music_id("a/b") is None
    assert core.validate_music_id("a b") is None
    assert core.validate_music_id("中") is None
    assert core.validate_music_id(True) is None
    assert core.validate_music_id("x" * 65) is None

    assert core.safe_name("CON") == "CON_track"
    assert core.safe_name('a/b:c*?"<>|') == "a_b_c"
    assert core.safe_name("  ...  ") == "track"
    assert core.safe_name("") == "track"
    assert core.safe_name("a\x00b\nc") == "a_b_c"
    long_name = "长" * 300
    filename = core.safe_music_filename("1001", long_name)
    assert filename.startswith("1001_")
    assert len(filename) <= 200
    assert "/" not in filename and "\\" not in filename and ".." not in filename
    # 双空格保留为双下划线,与既有历史文件名兼容
    assert core.safe_name("A  B") == "A__B"


# ---------------------------------------------------------------------------
# 索引 / 写盘 / 快照 / 锁
# ---------------------------------------------------------------------------
def test_corrupt_and_duplicate_index_lines_are_tolerated(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    (env["cache"] / "x.mp3").write_bytes(b"OLD-TRACK")
    env["index"].parent.mkdir(parents=True, exist_ok=True)
    bad_lines = [
        "{broken",
        json.dumps({"name": "无ID"}),
        json.dumps(
            {
                "music_id": "2001", "name": "旧一", "musical": "x",
                "mood": ["old"], "notes": "旧备注", "tempo": "fast",
                "duration_us": 1, "cache_relative_path": "Cache/music/x.mp3",
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "music_id": "2001", "name": "旧二",
                "mood": ["manual"], "notes": "保留备注", "tempo": "slow",
                "duration_us": 1000, "cache_relative_path": "Cache/music/x.mp3",
            },
            ensure_ascii=False,
        ),
        json.dumps({"music_id": "../evil", "name": "bad"}),
    ]
    env["index"].write_text("\n".join(bad_lines) + "\n", encoding="utf-8")
    _write_draft(env, "D", [_music(env, "2002", name="新曲", content=b"NEW")])

    loaded, invalid = core.load_music_index(env["index"])
    assert invalid == 3  # broken + 无ID + ../evil
    assert set(loaded) == {"2001"}
    assert loaded["2001"]["notes"] == "保留备注"

    result = _run(env)
    c = result["counts"]
    assert result["status"] == "completed"
    assert c["index_invalid_lines"] == 3
    assert c["library_total"] == 2
    assert c["new_tracks"] == 1 and c["updated_tracks"] == 0
    # 2001 既有曲目缓存可用 → 也会规范化导出
    assert c["exported_new"] == 2
    entries = _index_entries(env)
    assert [e["music_id"] for e in entries] == ["2001", "2002"]
    e2001 = _entry(entries, "2001")
    assert e2001["name"] == "旧二"
    assert e2001["mood"] == ["manual"]
    assert e2001["notes"] == "保留备注"
    assert e2001["tempo"] == "slow"
    assert e2001["project_audio_path"] == "resource/bgms/2001_旧二.mp3"
    # 写入后的索引不再含坏行
    for line in env["index"].read_text(encoding="utf-8").splitlines():
        json.loads(line)


def test_write_order_index_before_manifest_and_rollback_snapshot(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    old_index = json.dumps(
        {
            "music_id": "3001", "name": "旧曲", "project_audio_path": "resource/bgms/3001_旧曲.mp3",
            "cache_relative_path": "Cache/music/missing.mp3", "duration_us": 2000,
            "mood": ["calm"], "tempo": "unknown",
        },
        ensure_ascii=False,
    )
    env["index"].parent.mkdir(parents=True, exist_ok=True)
    env["index"].write_text(old_index + "\n", encoding="utf-8")
    (env["bgm"] / "3001_旧曲.mp3").write_bytes(b"OLD-LOCAL")
    (env["bgm"] / "bgm_info.json").write_text("old-manifest", encoding="utf-8")
    _write_draft(env, "D", [_music(env, "3002", name="新曲", content=b"NEW")])

    order: list[str] = []
    real_jsonl = core.write_jsonl_atomically
    real_json = core.write_json_atomically

    def spy_jsonl(path, entries):
        order.append("index")
        return real_jsonl(path, entries)

    def spy_json(manifest, data):
        order.append("manifest")
        return real_json(manifest, data)

    monkeypatch.setattr(core, "write_jsonl_atomically", spy_jsonl)
    monkeypatch.setattr(core, "write_json_atomically", spy_json)

    result = _run(env)
    assert result["status"] == "completed"
    assert order == ["index", "manifest"]
    backup_dirs = sorted((env["index"].parent / "bgm_harvest_backups").iterdir())
    assert backup_dirs, "写盘前必须创建回滚快照目录"
    backup_dir = backup_dirs[-1]
    assert (backup_dir / "jianying_music_library.local.jsonl").read_text(encoding="utf-8") == old_index + "\n"
    assert (backup_dir / "bgm_info.json").read_text(encoding="utf-8") == "old-manifest"
    assert (backup_dir / "replaced_audio").is_dir()
    assert result["rollback_snapshot"] == str(backup_dir)


def test_cross_process_lock_blocks_then_releases(tmp_path):
    lock_path = tmp_path / "locks" / "library.lock"
    ready = tmp_path / "ready.txt"
    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from jy_common.jianying_bgm_harvest import InterProcessLock\n"
        f"lock = InterProcessLock({str(lock_path)!r}, owner='child', timeout=10)\n"
        "lock.acquire()\n"
        f"open({str(ready)!r}, 'w').write('1')\n"
        "time.sleep(1.2)\n"
        "lock.release()\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", script])
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "子进程未能获得锁"

        child = core.InterProcessLock(lock_path, owner="parent", timeout=0.25)
        started = time.monotonic()
        with pytest.raises(core.HarvestLockError):
            child.acquire()
        assert time.monotonic() - started >= 0.2

        proc.wait(timeout=10)
        after = core.InterProcessLock(lock_path, owner="parent", timeout=3)
        after.acquire()
        after.release()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_dict_shape_and_atomic_writer_validation(tmp_path):
    # 非法 JSON 行不会被原子写盘写出
    index = tmp_path / "idx.jsonl"
    with pytest.raises(Exception):
        core.write_jsonl_atomically(
            index,
            {
                "a": {"music_id": "a", "name": "A"},
                "b": {"music_id": "a", "name": "重复"},
            },
        )
    assert not index.exists()
    with pytest.raises(Exception):
        core.write_json_atomically(tmp_path / "m.json", {"not": "array"})
    assert not (tmp_path / "m.json").exists()


def test_manifest_query_expiry_semantics(tmp_path, monkeypatch):
    """manifest 只收录实际存在的根目录文件;归档目录不会进入清单。"""
    env = _env(tmp_path, monkeypatch)
    _write_draft(env, "D", [_music(env, "1001", name="甲", content=b"AAA")])
    assert _run(env)["status"] == "completed"
    # 在 .archive 放一个同名旧文件,不应被扫描进入 manifest
    archive = env["bgm"] / ".archive"
    archive.mkdir(exist_ok=True)
    (archive / "9999_归档.mp3").write_bytes(b"ARCHIVE")
    manifest = core.build_bgm_manifest(
        {"1001": {"name": "甲", "duration_us": 1000}},
        {"1001": env["bgm"] / "1001_甲.mp3"},
        repo_root=env["repo"],
        bgm_dir=env["bgm"],
    )
    assert len(manifest) == 1
    assert manifest[0]["file_path"] == "resource/bgms/1001_甲.mp3"
