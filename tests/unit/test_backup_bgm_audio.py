"""第17期:backup_bgm_audio 核心/CLI 与 harvest --backup-to-bgms 接线单测。

覆盖:坏行跳过、原子复制+哈希字段、幂等/--force、单曲失败继续且非零退出、
缓存缺失回退旧 project_audio_path、曲名变更归档旧文件、CLI 默认索引与
harvest --backup-to-bgms 等价委托。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from jy_common import jianying_bgm_harvest as core  # noqa: E402
from tests.unit.test_jianying_bgm_harvest_core import (  # noqa: E402
    _entry,
    _env,
    _index_entries,
    _manifest,
    _music,
    _write_draft,
)


def _load_script(module_name: str, filename: str):
    path = REPO_ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


backup_mod = _load_script("test_backup_bgm_audio_script", "backup_bgm_audio.py")
harvest_mod = _load_script("test_harvest_bgm_audio_script", "harvest_jianying_music.py")


def _seed_index(env, entries: list[dict], extra_lines: list[str] | None = None) -> None:
    env["index"].parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e, ensure_ascii=False) for e in entries]
    lines.extend(extra_lines or [])
    env["index"].write_text("\n".join(lines) + "\n", encoding="utf-8")


def _cache_file(env, music_id: str, content: bytes):
    path = env["cache"] / f"{music_id}.mp3"
    path.write_bytes(content)
    return path


def _index_entry(music_id: str, name: str, content_mp3: str, **extra) -> dict:
    entry = {
        "music_id": music_id,
        "name": name,
        "category_id": "cat",
        "category_name": "search_audio",
        "duration_us": 1500000,
        "mood": ["calm"],
        "genre": [],
        "tempo": "medium",
        "beat_period_ms": None,
        "notes": "keep-note",
        "is_default": False,
        "request_id": f"req-{music_id}",
        "cache_relative_path": f"Cache/music/{content_mp3}",
        "raw_material": {"type": "music", "music_id": music_id, "name": name},
        "source_draft": "seed",
        "harvested_at": "2026-12-20T00:00:00+00:00",
    }
    entry.update(extra)
    return entry


def test_backup_copies_atomically_builds_manifest_and_updates_index(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    cache1 = _cache_file(env, "2001", b"AAA")
    cache2 = _cache_file(env, "2002", b"BBBB")
    _seed_index(
        env,
        [
            _index_entry("2001", "旅途的风景", "2001.mp3"),
            _index_entry("2002", "第二首", "2002.mp3"),
        ],
        extra_lines=["{broken", json.dumps({"name": "无ID"})],
    )

    result = core.backup_music_to_project(
        index_path=env["index"],
        bgm_dir=env["bgm"],
        user_data_dir=env["user"],
        repo_root=env["repo"],
    )
    c = result["counts"]
    assert result["status"] == "completed"
    assert c["exported_new"] == 2 and c["exported_updated"] == 0
    assert c["skipped_existing"] == 0 and c["failed_items"] == 0
    assert c["index_invalid_lines"] == 2
    assert c["unique_tracks"] == 2 and c["library_total"] == 2
    assert c["manifest_total"] == 2 and c["total_bytes"] == 7
    assert sorted(result["new_files"]) == ["2001_旅途的风景.mp3", "2002_第二首.mp3"]
    assert (env["bgm"] / "2001_旅途的风景.mp3").read_bytes() == b"AAA"
    assert (env["bgm"] / "2002_第二首.mp3").read_bytes() == b"BBBB"
    assert cache1.read_bytes() == b"AAA" and cache2.read_bytes() == b"BBBB"

    manifest = _manifest(env)
    m1 = next(m for m in manifest if m["music_id"] == "2001")
    assert m1["file_path"] == "resource/bgms/2001_旅途的风景.mp3"
    assert m1["jianying_cache_relative_path"] == "Cache/music/2001.mp3"
    assert m1["duration_ms"] == 1500
    assert m1["mood"] == ["calm"]

    entries = _index_entries(env)
    assert [e["music_id"] for e in entries] == ["2001", "2002"]
    e1 = _entry(entries, "2001")
    assert e1["project_audio_path"] == "resource/bgms/2001_旅途的风景.mp3"
    assert e1["mood"] == ["calm"] and e1["notes"] == "keep-note"
    assert e1["tempo"] == "medium"
    # 无临时 .part 残留
    leftovers = [p.name for p in env["bgm"].iterdir() if p.name.endswith(".part")]
    assert leftovers == []


def test_backup_idempotent_and_force_recopy(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _cache_file(env, "2001", b"AAA")
    _seed_index(env, [_index_entry("2001", "甲", "2001.mp3")])
    first = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
    )
    assert first["counts"]["exported_new"] == 1

    second = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
    )
    assert second["status"] == "completed"
    assert second["counts"]["exported_new"] == 0
    assert second["counts"]["exported_updated"] == 0
    assert second["counts"]["skipped_existing"] == 1
    assert second["counts"]["failed_items"] == 0

    forced = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
        force=True,
    )
    assert forced["counts"]["exported_updated"] == 1
    assert forced["counts"]["skipped_existing"] == 0
    assert (env["bgm"] / "2001_甲.mp3").read_bytes() == b"AAA"
    # --force 覆盖前同样写入回滚快照
    backups = list((env["index"].parent / "bgm_harvest_backups").glob("*/replaced_audio/2001_甲.mp3"))
    assert backups and backups[0].read_bytes() == b"AAA"


def test_backup_single_failure_continues_and_cli_returns_nonzero(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path, monkeypatch)
    _cache_file(env, "2101", b"AAA")
    _cache_file(env, "2103", b"CCC")
    _seed_index(
        env,
        [
            _index_entry("2101", "有效一", "2101.mp3"),
            _index_entry("2102", "缓存缺失", "2102.mp3"),
            _index_entry("2103", "有效二", "2103.mp3"),
        ],
    )

    result = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
    )
    c = result["counts"]
    assert result["status"] == "partial"
    assert c["exported_new"] == 2 and c["failed_items"] == 1
    assert c["manifest_total"] == 2 and c["library_total"] == 3
    assert any(it["code"] == "local_backup_unavailable" for it in result["issues"])
    assert [m["music_id"] for m in _manifest(env)] == ["2101", "2103"]
    assert {e["music_id"] for e in _index_entries(env)} == {"2101", "2102", "2103"}
    assert (env["bgm"] / "2101_有效一.mp3").exists()
    assert (env["bgm"] / "2103_有效二.mp3").exists()
    assert not list(env["bgm"].glob("*.part"))

    capsys.readouterr()
    rc = backup_mod._backup(env["index"], env["bgm"], force=False)
    out = capsys.readouterr().out
    assert rc == 1
    assert "幂等跳过 2" in out
    assert "失败 1 首" in out


def test_backup_cache_missing_uses_local_backup_then_new_cache_archives_old(
    tmp_path, monkeypatch
):
    env = _env(tmp_path, monkeypatch)
    old_file = env["bgm"] / "old_2201.mp3"
    old_file.write_bytes(b"OLD-LOCAL")
    _seed_index(
        env,
        [
            _index_entry(
                "2201", "新名字", "2201.mp3",
                project_audio_path="resource/bgms/old_2201.mp3",
            )
        ],
    )
    # 缓存缺失:保留本地旧备份,manifest 指向实际存在的旧路径
    fallback = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
    )
    assert fallback["status"] == "completed"
    assert fallback["counts"]["skipped_existing"] == 1
    assert fallback["counts"]["failed_items"] == 0
    assert fallback["counts"]["manifest_total"] == 1
    manifest = _manifest(env)
    assert manifest[0]["file_path"] == "resource/bgms/old_2201.mp3"
    assert old_file.read_bytes() == b"OLD-LOCAL"

    # 缓存恢复:按新规范名导出,旧命名文件移入 .archive 并更新 project_audio_path
    _cache_file(env, "2201", b"NEW-CACHE")
    upgraded = core.backup_music_to_project(
        index_path=env["index"], bgm_dir=env["bgm"],
        user_data_dir=env["user"], repo_root=env["repo"],
    )
    assert upgraded["status"] == "completed"
    assert upgraded["counts"]["exported_new"] == 1
    new_file = env["bgm"] / "2201_新名字.mp3"
    assert new_file.read_bytes() == b"NEW-CACHE"
    assert not old_file.exists()
    archived = env["bgm"] / ".archive" / "old_2201.mp3"
    assert archived.read_bytes() == b"OLD-LOCAL"
    entry = _entry(_index_entries(env), "2201")
    assert entry["project_audio_path"] == "resource/bgms/2201_新名字.mp3"
    assert _manifest(env)[0]["file_path"] == "resource/bgms/2201_新名字.mp3"


def test_backup_cli_main_and_empty_index(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(backup_mod, "_REPO_ROOT", env["repo"])
    _cache_file(env, "2301", b"CLI-DATA")
    _seed_index(env, [_index_entry("2301", "CLI曲", "2301.mp3")])

    rc = backup_mod.main(["--index", str(env["index"])])
    out = capsys.readouterr().out
    assert rc == 0
    assert "新拷 1" in out and "bgm_info.json 共 1 首" in out
    assert (env["bgm"] / "2301_CLI曲.mp3").read_bytes() == b"CLI-DATA"
    assert backup_mod.BGMDIR_RELPATH == ("resource", "bgms")
    assert backup_mod._safe_name("CON") == "CON_track"
    assert backup_mod._safe_name("A B") == "A_B"

    capsys.readouterr()
    empty_index = env["index"].parent / "empty.jsonl"
    rc_empty = backup_mod.main(["--index", str(empty_index)])
    out_empty = capsys.readouterr().out
    assert rc_empty == 0
    assert "索引为空" in out_empty


def test_harvest_backup_to_bgms_delegates_to_shared_backup(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(harvest_mod, "_REPO_ROOT", env["repo"])
    _write_draft(env, "D", [_music(env, "2401", name="联动曲", content=b"LINKED")])

    rc = harvest_mod.main(
        [
            "--draft-dir", str(env["drafts"] / "D"),
            "--index", str(env["index"]),
            "--backup-to-bgms",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "[ok] 索引已写盘" in out
    assert "--backup-to-bgms" in out and "bgm_info.json 共 1 首" in out
    assert (env["bgm"] / "2401_联动曲.mp3").read_bytes() == b"LINKED"
    assert _manifest(env)[0]["music_id"] == "2401"
    assert _entry(_index_entries(env), "2401")["project_audio_path"] == "resource/bgms/2401_联动曲.mp3"


def test_harvest_dry_run_ignores_backup_flag(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(harvest_mod, "_REPO_ROOT", env["repo"])
    _write_draft(env, "D", [_music(env, "2402", name="干跑曲", content=b"DRY")])

    rc = harvest_mod.main(
        [
            "--draft-dir", str(env["drafts"] / "D"),
            "--index", str(env["index"]),
            "--dry-run",
            "--backup-to-bgms",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "[dry-run] 不写盘" in out
    assert not env["index"].exists()
    assert not (env["bgm"] / "bgm_info.json").exists()
    assert not (env["bgm"] / "2402_干跑曲.mp3").exists()
    assert (env["cache"] / "2402.mp3").read_bytes() == b"DRY"
