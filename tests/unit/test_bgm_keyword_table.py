"""第18期:维护关键词表事务合并、持久化 labels、去重与并发安全单测。"""
from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from storyline_capabilities import bgm_selector

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated_keyword_table(tmp_path, monkeypatch):
    path = tmp_path / "bgm_keyword_table.json"
    monkeypatch.setenv(bgm_selector.KEYWORD_TABLE_ENV, str(path))
    return path


def test_keyword_key_normalization_rules():
    assert bgm_selector.keyword_key("  Ｃｈｒｉｓｔｍａｓ　Song ") == "christmas song"
    assert bgm_selector.keyword_key("圣诞   快乐") == bgm_selector.keyword_key("圣诞 快乐")
    assert bgm_selector.keyword_key("Christmas") == bgm_selector.keyword_key("christmas")
    # 仅字符串规范化去重,不做跨语言翻译同义词合并
    assert bgm_selector.keyword_key("圣诞") != bgm_selector.keyword_key("Christmas")
    assert bgm_selector.keyword_key(None) == ""
    assert bgm_selector.keyword_key(True) == ""


def test_merge_dedupes_across_tags_and_preserves_builtin(_isolated_keyword_table):
    path = _isolated_keyword_table
    themes = [{
        "theme": "圣诞",
        "tag": "christmas",
        "label": "圣诞",
        "match_tag": "festival",
        "keywords": ["圣诞", "圣诞节", "圣诞快乐", "平安夜", "Christmas", "Jingle Bells"],
        "source": "rule",
        "evidence_count": 2,
    }]
    res = bgm_selector.merge_harvest_keywords(
        ["快乐圣诞节日气氛 Merry Christmas Instrumental"], themes
    )
    assert res["error"] is None
    assert res["added_track_names"] == ["快乐圣诞节日气氛 Merry Christmas Instrumental"]
    # 「圣诞」已在 festival 中存在,不再重复写入 christmas
    assert "圣诞" not in res["added_theme_keywords"]
    assert "圣诞" not in res["table"]["christmas"]
    assert "圣诞" in res["table"]["festival"]
    assert res["added_theme_keywords"] == [
        "圣诞节", "圣诞快乐", "平安夜", "Christmas", "Jingle Bells",
    ]
    assert "温暖" in res["table"]["warm"]  # 内置关键词完整保留
    assert res["table"]["harvested"][-1] == "快乐圣诞节日气氛 Merry Christmas Instrumental"
    # 全表新增键唯一:每个新增主题词只归属一个分类
    all_keys = [
        bgm_selector.keyword_key(kw)
        for kws in res["table"].values() for kw in kws
    ]
    for kw in res["added_theme_keywords"]:
        assert all_keys.count(bgm_selector.keyword_key(kw)) == 1

    # 重复执行幂等:不新增词、不更新 updated_at
    first_payload = json.loads(path.read_text(encoding="utf-8"))
    res2 = bgm_selector.merge_harvest_keywords(
        ["快乐圣诞节日气氛 Merry Christmas Instrumental"], themes
    )
    assert res2["error"] is None
    assert res2["added_track_names"] == []
    assert res2["added_theme_keywords"] == []
    second_payload = json.loads(path.read_text(encoding="utf-8"))
    assert second_payload["updated_at"] == first_payload["updated_at"]
    assert second_payload["keywords"]["harvested"].count(
        "快乐圣诞节日气氛 Merry Christmas Instrumental"
    ) == 1


def test_legacy_append_harvested_keywords_wrapper_compat():
    res = bgm_selector.append_harvested_keywords(["新曲", "新曲", "第二首"])
    assert res["error"] is None
    assert res["added"] == ["新曲", "第二首"]
    assert res["skipped"] == ["新曲"]
    again = bgm_selector.append_harvested_keywords(["新曲"])
    assert again["added"] == []
    assert again["skipped"] == ["新曲"]


def test_dedupe_normalization_case_width_and_whitespace():
    res = bgm_selector.merge_harvest_keywords(
        [" Christmas  Song ", "christmas song", "Ｃｈｒｉｓｔｍａｓ　Song"], []
    )
    assert res["error"] is None
    assert res["added_track_names"] == ["Christmas  Song"]
    assert len(res["table"]["harvested"]) == 1


def test_dynamic_label_persists_after_reload():
    res = bgm_selector.merge_harvest_keywords(
        ["新曲"],
        [{
            "theme": "圣诞",
            "tag": "christmas",
            "label": "圣诞",
            "match_tag": "festival",
            "keywords": ["圣诞节", "Christmas"],
        }],
    )
    assert res["error"] is None
    assert res["labels"]["christmas"] == "圣诞"
    # 路径样/非法标签不落盘
    bad = bgm_selector.merge_harvest_keywords(
        ["第二首"],
        [{
            "theme": "C:\\Users\\alice\\evil",
            "tag": "summer",
            "label": "C:\\Users\\alice\\evil",
            "match_tag": "fresh",
            "keywords": ["夏天", "海滩度假"],
        }],
    )
    assert bad["error"] is None
    assert "summer" not in bad["labels"]
    assert all("alice" not in v for v in bad["labels"].values())
    # 重新从磁盘加载(模拟服务重启)
    labels = bgm_selector.load_keyword_labels()
    assert labels == {"christmas": "圣诞"}
    ui = bgm_selector.keyword_table_for_ui()
    by_tag = {t["tag"]: t for t in ui["tags"]}
    assert by_tag["christmas"]["label"] == "圣诞"
    assert by_tag["warm"]["label"] == "温暖"  # 静态标签优先
    assert ui["total_keywords"] == sum(len(t["keywords"]) for t in ui["tags"])


def test_label_conflict_keeps_existing_and_static_priority():
    bgm_selector.merge_harvest_keywords(
        ["新曲"],
        [{
            "theme": "圣诞",
            "tag": "christmas",
            "label": "圣诞",
            "match_tag": "festival",
            "keywords": ["圣诞节", "Christmas"],
        }],
    )
    # 再次写入不同 label:不静默覆盖已有显示名
    res = bgm_selector.merge_harvest_keywords(
        ["第二首"],
        [{
            "theme": "圣诞",
            "tag": "christmas",
            "label": "另一个名字",
            "match_tag": "festival",
            "keywords": ["Yuletide", "Holiday Cheer"],
        }],
    )
    assert res["error"] is None
    assert res["labels"]["christmas"] == "圣诞"
    # 与静态标签同名 tag:始终以静态 MOOD_TAG_LABELS 为准
    res2 = bgm_selector.merge_harvest_keywords(
        ["第三首"],
        [{
            "theme": "节日",
            "tag": "festival",
            "label": "错误标签",
            "match_tag": "festival",
            "keywords": ["狂欢节", "庆典"],
        }],
    )
    assert res2["error"] is None
    assert "festival" not in res2["labels"]
    ui = bgm_selector.keyword_table_for_ui(res2["table"], res2["labels"])
    by_tag = {t["tag"]: t for t in ui["tags"]}
    assert by_tag["festival"]["label"] == "节日"
    assert by_tag["christmas"]["label"] == "圣诞"


def test_legacy_file_without_labels_is_readable(_isolated_keyword_table):
    path = _isolated_keyword_table
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1,
        "updated_at": "2026-12-23T00:00:00+00:00",
        "keywords": {"warm": ["温暖"], "custom": ["自定义词"]},
    }, ensure_ascii=False), encoding="utf-8")
    table = bgm_selector.load_keyword_table()
    assert "自定义词" in table["custom"]
    assert "温暖" in table["warm"]
    assert bgm_selector.load_keyword_labels() == {}
    ui = bgm_selector.keyword_table_for_ui(table, {})
    by_tag = {t["tag"]: t for t in ui["tags"]}
    assert by_tag["custom"]["label"] == "custom"
    assert by_tag["warm"]["label"] == "温暖"


def test_unknown_top_level_fields_preserved_on_write(_isolated_keyword_table):
    path = _isolated_keyword_table
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 7,
        "updated_at": "old",
        "extra_meta": {"keep": True},
        "keywords": {"warm": ["温暖"]},
    }, ensure_ascii=False), encoding="utf-8")
    res = bgm_selector.merge_harvest_keywords(["新曲"], [])
    assert res["error"] is None
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 7
    assert payload["extra_meta"] == {"keep": True}
    assert payload["updated_at"] != "old"
    assert "新曲" in payload["keywords"]["harvested"]


def test_no_changes_creates_no_file_and_keeps_existing_content(_isolated_keyword_table):
    path = _isolated_keyword_table
    res = bgm_selector.merge_harvest_keywords([], [])
    assert res["error"] is None
    assert not path.exists()
    assert res["added_track_names"] == [] and res["added_theme_keywords"] == []


def test_corrupt_file_backed_up_before_recovery(_isolated_keyword_table):
    path = _isolated_keyword_table
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken json", encoding="utf-8")
    res = bgm_selector.merge_harvest_keywords(["新曲"], [])
    assert res["error"] is None
    assert res["warning"] == "corrupt_file_backed_up"
    backups = sorted(path.parent.glob(f"{path.name}.corrupt-*"))
    assert backups, "损坏文件必须先备份隔离,不允许静默覆盖"
    assert backups[0].read_text(encoding="utf-8") == "{broken json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "新曲" in payload["keywords"]["harvested"]


def test_write_failure_preserves_existing_file(monkeypatch, _isolated_keyword_table):
    path = _isolated_keyword_table
    first = bgm_selector.merge_harvest_keywords(["旧曲"], [])
    assert first["error"] is None
    before = path.read_text(encoding="utf-8")

    def boom(target, payload):
        raise OSError("disk full")

    monkeypatch.setattr(bgm_selector, "_atomic_write_json", boom)
    res = bgm_selector.merge_harvest_keywords(
        ["新曲"],
        [{
            "theme": "圣诞",
            "tag": "christmas",
            "label": "圣诞",
            "keywords": ["圣诞节", "Christmas"],
        }],
    )
    assert res["error"] == "write_failed"
    assert res["added_track_names"] == []
    assert res["added_theme_keywords"] == []
    assert path.read_text(encoding="utf-8") == before
    table = bgm_selector.load_keyword_table()
    assert "旧曲" in table["harvested"]
    assert "新曲" not in table["harvested"]


def test_concurrent_threads_preserve_all_appends():
    def worker(i: int):
        return bgm_selector.merge_harvest_keywords([f"并发曲名{i}"], [])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    assert all(r["error"] is None for r in results)
    table = bgm_selector.load_keyword_table()
    harvested = table["harvested"]
    for i in range(8):
        assert f"并发曲名{i}" in harvested


def test_concurrent_processes_preserve_all_appends(tmp_path):
    table_path = tmp_path / "mp_bgm_keyword_table.json"
    script = (
        "import sys\n"
        "from storyline_capabilities import bgm_selector as s\n"
        "res = s.merge_harvest_keywords([sys.argv[1]], [], path=sys.argv[2])\n"
        "assert res['error'] is None, res\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, name, str(table_path)],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name in ("多进程曲A", "多进程曲B", "多进程曲C")
    ]
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, f"{out}\n{err}"
    payload = json.loads(table_path.read_text(encoding="utf-8"))
    harvested = payload["keywords"]["harvested"]
    for name in ("多进程曲A", "多进程曲B", "多进程曲C"):
        assert name in harvested


def test_match_tag_maps_theme_to_supported_mood(monkeypatch):
    # 第19期:christmas 命中后同时保留子主题标签与 festival 主类映射(不再完全折叠)
    res = bgm_selector.merge_harvest_keywords(
        ["新曲"],
        [{
            "theme": "圣诞",
            "tag": "christmas",
            "label": "圣诞",
            "match_tag": "festival",
            "keywords": ["Yuletide", "Holiday Cheer"],
        }],
    )
    assert res["error"] is None
    tags = bgm_selector._match_mood_tags("Merry Yuletide")
    assert "festival" in tags
    assert "christmas" in tags
    library = [
        {"bgm_id": "festival_track", "mood": ["festival"], "name": "节日曲"},
        {"bgm_id": "sad_track", "mood": ["sad"], "name": "伤感曲"},
    ]
    ranked = bgm_selector.rank_candidates(
        library=library, user_request="Merry Yuletide", narration_text="", top_n=2
    )
    assert ranked[0]["bgm_id"] == "festival_track"

    # 未映射动态 tag 仅作为展示分类,不伪造选曲 mood 命中
    res_unknown = bgm_selector.merge_harvest_keywords(
        ["第二首"],
        [{
            "theme": "赛博",
            "tag": "cyberpunk",
            "label": "赛博",
            "match_tag": "unmapped",
            "keywords": ["赛博朋克", "Cyberpunk"],
        }],
    )
    assert res_unknown["error"] is None
    unknown_tags = bgm_selector._match_mood_tags("赛博朋克")
    assert "cyberpunk" in unknown_tags
    assert "festival" not in unknown_tags
