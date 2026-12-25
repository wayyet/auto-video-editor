"""storyline_capabilities.bgm_directory_rotation 单测(2026-12-21 新增)。

覆盖目录扫描 + 跨运行防重复选曲的三条关键纪律:
1. 候选 100% 来自磁盘实时扫描,不缓存、不硬编码;
2. 排除上一次选择后随机挑一首,并把新选择持久化,供下一次运行读取;
3. 目录为空 / 排除上次选择后无剩余候选时,返回明确错误(stub=True),不抛异常。
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from storyline_capabilities.bgm_directory_rotation import (
    _read_last_selection,
    scan_bgm_directory,
    select_bgm_by_directory_rotation,
)


class _FirstChoiceRng:
    """确定性 rng 替身:永远选候选列表的第 1 个,便于断言。"""

    @staticmethod
    def choice(seq):
        return seq[0]


def _touch_mp3(d: Path, name: str, size: int = 10) -> Path:
    p = d / name
    p.write_bytes(b"\x00" * size)
    return p


# ---------------------------------------------------------------------------
# scan_bgm_directory:目录实时扫描 + bgm_info.json 元数据补全
# ---------------------------------------------------------------------------
def test_scan_nonexistent_directory_returns_empty_list(tmp_path: Path) -> None:
    assert scan_bgm_directory(tmp_path / "does_not_exist") == []


def test_scan_ignores_non_audio_files_and_empty_files(tmp_path: Path) -> None:
    _touch_mp3(tmp_path, "111_a.mp3")
    (tmp_path / "bgm_info.json").write_text("[]", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# not audio", encoding="utf-8")
    (tmp_path / "222_empty.mp3").write_bytes(b"")  # 大小为 0,不算可用

    result = scan_bgm_directory(tmp_path)
    assert [c["file_name"] for c in result] == ["111_a.mp3"]


def test_scan_enriches_from_bgm_info_json_and_falls_back_for_unknown_file(
    tmp_path: Path,
) -> None:
    _touch_mp3(tmp_path, "7553871402870491155_旅途的风景.mp3")
    _touch_mp3(tmp_path, "9999999999999999999_未登记曲目.mp3")
    (tmp_path / "bgm_info.json").write_text(
        json.dumps(
            [
                {
                    "name": "旅途的风景",
                    "music_id": "7553871402870491155",
                    "mood": ["calm", "travel"],
                    "duration_ms": 190766,
                    "category_name": "search_audio",
                    "file_path": "resource/bgms/7553871402870491155_旅途的风景.mp3",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = {c["file_name"]: c for c in scan_bgm_directory(tmp_path)}

    enriched = result["7553871402870491155_旅途的风景.mp3"]
    assert enriched["music_id"] == "7553871402870491155"
    assert enriched["duration_ms"] == 190766
    assert enriched["mood"] == ["calm", "travel"]

    fallback = result["9999999999999999999_未登记曲目.mp3"]
    assert fallback["music_id"] == "9999999999999999999"
    assert fallback["duration_ms"] == 0
    assert fallback["tempo"] == "unknown"


def test_scan_handles_malformed_bgm_info_json(tmp_path: Path) -> None:
    _touch_mp3(tmp_path, "111_a.mp3")
    (tmp_path / "bgm_info.json").write_text("{not-json", encoding="utf-8")
    result = scan_bgm_directory(tmp_path)
    assert len(result) == 1
    assert result[0]["music_id"] == "111"


# ---------------------------------------------------------------------------
# select_bgm_by_directory_rotation:错误路径(目录为空 / 无法满足不重复要求)
# ---------------------------------------------------------------------------
def test_select_errors_when_directory_has_no_available_music(tmp_path: Path) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    last_path = tmp_path / "last_selection.json"

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path, voiceover_total_ms=1234
    )

    assert result["stub"] is True
    assert result["asset_available"] is False
    assert "没有可用背景音乐文件" in result["reason"]
    assert result["voiceover_total_ms"] == 1234
    # 出错时不写入"上一次选择"记录
    assert not last_path.exists()


def test_select_errors_when_only_one_file_and_it_matches_last_selection(
    tmp_path: Path,
) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_only.mp3")
    last_path = tmp_path / "last_selection.json"
    last_path.write_text(
        json.dumps({"last_file_name": "111_only.mp3", "last_bgm_id": "111"}),
        encoding="utf-8",
    )

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )

    assert result["stub"] is True
    assert "只有 1 首" in result["reason"]
    assert "111_only.mp3" in result["reason"]


def test_select_succeeds_with_single_file_when_no_last_selection_recorded(
    tmp_path: Path,
) -> None:
    """首次运行(无历史记录)时,哪怕目录只有 1 首,也应该正常选中,不算违反不重复要求。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_only.mp3")
    last_path = tmp_path / "last_selection.json"

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )

    assert result["stub"] is False
    assert result["bgm_ref"] == "111"
    assert last_path.is_file()
    assert _read_last_selection(last_path) == "111_only.mp3"


def test_select_succeeds_when_last_selection_file_no_longer_exists_on_disk(
    tmp_path: Path,
) -> None:
    """上次选的文件已被删除(目录当前只剩别的曲目)时,不应被"视为仍占着"而报错。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "222_still_here.mp3")
    last_path = tmp_path / "last_selection.json"
    last_path.write_text(
        json.dumps({"last_file_name": "111_deleted.mp3", "last_bgm_id": "111"}),
        encoding="utf-8",
    )

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )

    assert result["stub"] is False
    assert result["bgm_ref"] == "222"


# ---------------------------------------------------------------------------
# select_bgm_by_directory_rotation:正常路径,跨多次运行防重复
# ---------------------------------------------------------------------------
def test_select_excludes_last_selection_from_candidates(tmp_path: Path) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_a.mp3")
    _touch_mp3(bgms_dir, "222_b.mp3")
    last_path = tmp_path / "last_selection.json"
    last_path.write_text(
        json.dumps({"last_file_name": "111_a.mp3", "last_bgm_id": "111"}),
        encoding="utf-8",
    )

    # _FirstChoiceRng 永远选候选里的第 1 个;若排除逻辑生效,候选只剩 222_b,
    # 不会再选回 111_a。
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path, rng=_FirstChoiceRng()
    )

    assert result["bgm_ref"] == "222"
    assert result["stub"] is False


def test_select_persists_new_choice_for_next_run_and_alternates(
    tmp_path: Path,
) -> None:
    """模拟连续两次真实运行(不传 rng,走真随机):第二次结果不应与第一次相同。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_a.mp3")
    _touch_mp3(bgms_dir, "222_b.mp3")
    last_path = tmp_path / "last_selection.json"

    first = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )
    assert first["stub"] is False

    second = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )
    assert second["stub"] is False
    assert second["bgm_ref"] != first["bgm_ref"], "连续两次运行不应选中同一首"


def test_select_output_contract_includes_fields_downstream_needs(
    tmp_path: Path,
) -> None:
    """duration_ms/beats/music_id/voiceover_total_ms 等字段须齐全,供下游消费。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "7553871402870491155_旅途的风景.mp3")
    (bgms_dir / "bgm_info.json").write_text(
        json.dumps(
            [
                {
                    "name": "旅途的风景",
                    "music_id": "7553871402870491155",
                    "duration_ms": 190766,
                    "category_name": "search_audio",
                    "file_path": "resource/bgms/7553871402870491155_旅途的风景.mp3",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    last_path = tmp_path / "last_selection.json"

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        voiceover_total_ms=5500,
        # 兼容旧调用方仍会传入、但新逻辑忽略的参数:
        user_request="",
        groups=[],
        narration_text="",
        lang="zh",
    )

    assert result["music_id"] == "7553871402870491155"
    assert result["music_name"] == "旅途的风景"
    assert result["duration_ms"] == 190766
    assert result["beats"] == list(range(1000, 190766, 1000))
    assert result["asset_available"] is True
    assert result["method"] == "directory_rotation"
    assert result["voiceover_total_ms"] == 5500
    assert result["category_name"] == "search_audio"


@pytest.mark.parametrize("missing", ["directory", "last_selection_file"])
def test_select_defaults_are_safe_when_optional_paths_absent(
    tmp_path: Path, missing: str
) -> None:
    """last_selection_path 指向尚不存在的文件 / 父目录时不应抛异常。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_a.mp3")
    if missing == "directory":
        last_path = tmp_path / "nested" / "does" / "not" / "exist.json"
    else:
        last_path = tmp_path / "last_selection.json"

    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir, last_selection_path=last_path
    )
    assert result["stub"] is False
    assert last_path.is_file()


# ---------------------------------------------------------------------------
# 第17期:同一 music_id 多个文件名时的稳定去重(优先 manifest 规范文件)
# ---------------------------------------------------------------------------
def test_scan_dedupes_same_music_id_prefers_manifest_canonical(tmp_path: Path) -> None:
    """升级曲名后旧文件仍在根目录时,只纳入 manifest 指定的规范文件。"""
    _touch_mp3(tmp_path, "7553871402870491155_旧名字.mp3")
    _touch_mp3(tmp_path, "7553871402870491155_新名字.mp3")
    (tmp_path / "bgm_info.json").write_text(
        json.dumps(
            [
                {
                    "name": "新名字",
                    "music_id": "7553871402870491155",
                    "mood": ["calm"],
                    "duration_ms": 123456,
                    "file_path": "resource/bgms/7553871402870491155_新名字.mp3",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = scan_bgm_directory(tmp_path)
    assert len(result) == 1
    assert result[0]["file_name"] == "7553871402870491155_新名字.mp3"
    assert result[0]["music_id"] == "7553871402870491155"
    assert result[0]["music_name"] == "新名字"
    assert result[0]["duration_ms"] == 123456


def test_scan_dedupes_same_music_id_stably_without_manifest(tmp_path: Path) -> None:
    """缺少 manifest 记录时按文件名字典序稳定保留一个,重复扫描结果一致。"""
    _touch_mp3(tmp_path, "7553871402870491155_zzz.mp3")
    _touch_mp3(tmp_path, "7553871402870491155_aaa.mp3")

    first = scan_bgm_directory(tmp_path)
    second = scan_bgm_directory(tmp_path)
    assert [c["file_name"] for c in first] == ["7553871402870491155_aaa.mp3"]
    assert first == second
    assert len({c["music_id"] for c in first}) == len(first)


def test_scan_manifest_canonical_missing_falls_back_to_existing_file(tmp_path: Path) -> None:
    """manifest 指定文件缺失但同 ID 旧文件存在时,回退保留一个可用候选。"""
    _touch_mp3(tmp_path, "7553871402870491155_旧文件.mp3")
    (tmp_path / "bgm_info.json").write_text(
        json.dumps(
            [
                {
                    "name": "规范名",
                    "music_id": "7553871402870491155",
                    "file_path": "resource/bgms/7553871402870491155_不存在.mp3",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = scan_bgm_directory(tmp_path)
    assert len(result) == 1
    assert result[0]["file_name"] == "7553871402870491155_旧文件.mp3"


# ---------------------------------------------------------------------------
# 2026-12-22 第18期:冬至/节日主题优先(console-5be26404f525)
# ---------------------------------------------------------------------------
def test_scan_derives_festival_and_winter_solstice_tags_from_name(tmp_path: Path) -> None:
    _touch_mp3(tmp_path, "222_冬至快乐.mp3")
    (tmp_path / "bgm_info.json").write_text(
        json.dumps([{
            "name": "冬至快乐",
            "music_id": "222",
            "mood": ["happy"],
            "file_path": "resource/bgms/222_冬至快乐.mp3",
        }], ensure_ascii=False),
        encoding="utf-8",
    )
    result = scan_bgm_directory(tmp_path)
    assert result[0]["mood"][:3] == ["happy", "festival", "winter_solstice"]


def test_select_prefers_winter_solstice_theme_over_non_theme_tracks(tmp_path: Path) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_旅途的风景.mp3")
    _touch_mp3(bgms_dir, "222_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "333_冬至大如年.mp3")
    last_path = tmp_path / "last_selection.json"
    last_path.write_text(
        json.dumps({"last_file_name": "111_旅途的风景.mp3", "last_bgm_id": "111"}),
        encoding="utf-8",
    )
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="视频主题：冬至节气的节日氛围日常记录",
        narration_text="冬至出来逛一圈，闹不闹都算过了节",
    )
    assert result["stub"] is False
    assert "冬至" in result["music_name"]
    assert "主题匹配" in result["reason"]
    assert "festival" in result["reason"] and "winter_solstice" in result["reason"]


# ---------------------------------------------------------------------------
# 第19期 BGM 重构:分层主题评分 / 审计字段 / 历史 / 并发
# ---------------------------------------------------------------------------
def _write_bgm_info(d: Path, entries: list[dict]) -> None:
    (d / "bgm_info.json").write_text(
        json.dumps(entries, ensure_ascii=False), encoding="utf-8"
    )


def test_christmas_explicit_theme_beats_winter_solstice_tier(tmp_path: Path) -> None:
    """明确圣诞主题:圣诞候选优先,冬至曲不能仅靠 festival+warm 与其平级。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    _touch_mp3(bgms_dir, "333_暖心日常.mp3")
    _write_bgm_info(bgms_dir, [
        {"name": "冬至快乐", "music_id": "111", "mood": ["warm", "festival", "winter_solstice"],
         "file_path": "resource/bgms/111_冬至快乐.mp3"},
        {"name": "圣诞狂欢", "music_id": "222", "mood": ["warm", "festival", "christmas"],
         "file_path": "resource/bgms/222_圣诞狂欢.mp3"},
        {"name": "暖心日常", "music_id": "333", "mood": ["warm"],
         "file_path": "resource/bgms/333_暖心日常.mp3"},
    ])
    last_path = tmp_path / "last_selection.json"
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        # 用户明确要求圣诞;旁白顺带提冬至,但显式主题优先级必须更高
        user_request="视频主题:圣诞节装饰与圣诞老人氛围",
        narration_text="冬至也快到了,圣诞节一起过",
    )
    assert result["stub"] is False
    assert result["music_id"] == "222"
    assert result["selection_policy"] == "theme_hierarchy_v1"
    assert result["theme_source"] == "explicit_request"
    assert result["requested_theme_tags"] == ["christmas"]
    assert "christmas" in result["selected_theme_tags"]
    assert result["top_pool_count"] == 1
    assert result["fallback_reason"] is None
    assert result["excluded_previous"] is False
    assert "christmas" in result["matched_moods"]
    breakdown = result["score_breakdown"]["222_圣诞狂欢.mp3"]
    assert breakdown["theme_exact"] == 1
    assert breakdown["score"] >= 200
    assert result["candidate_count"] == 3


def test_explicit_theme_without_same_theme_track_falls_back_with_reason(
    tmp_path: Path,
) -> None:
    """明确圣诞但曲库没有圣诞曲 → 明确降级到 festival 池并记录 fallback_reason。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "333_暖心日常.mp3")
    last_path = tmp_path / "last_selection.json"
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="必须使用圣诞节主题背景音乐",
    )
    assert result["stub"] is False
    assert result["music_id"] == "111"  # festival 兜底池,不是仅 warm 的 333
    assert result["fallback_reason"] == "no_candidate_for_requested_theme"
    assert result["theme_source"] == "fallback_festival_class"
    assert result["requested_theme_tags"] == ["christmas"]
    assert "主题回退:no_candidate_for_requested_theme" in result["reason"]
    assert result["selected_theme_tags"] == ["winter_solstice"]


def test_generic_festival_request_does_not_force_christmas_subtag(
    tmp_path: Path,
) -> None:
    """通用节日氛围无子主题时:圣诞/冬至同为 festival 候选,不强行只选圣诞。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    last_path = tmp_path / "last_selection.json"
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="节日氛围日常记录",
    )
    assert result["stub"] is False
    assert result["music_id"] == "111"
    assert result["theme_source"] == "generic_theme"
    assert result["requested_theme_tags"] == []
    assert result["fallback_reason"] is None
    assert result["top_pool_count"] == 2


def test_narration_only_subtag_is_soft_weight_not_hard_filter(tmp_path: Path) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    _touch_mp3(bgms_dir, "333_暖心日常.mp3")
    last_path = tmp_path / "last_selection.json"
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="做一期冬日生活视频",
        narration_text="画面是圣诞节街景的温暖日常",
    )
    assert result["stub"] is False
    assert result["music_id"] == "222"
    assert result["theme_source"] == "narrative_soft"
    assert result["requested_theme_tags"] == ["christmas"]
    assert result["fallback_reason"] is None
    # 软权重:圣诞候选因旁白子主题 +40 胜过 festival 主类 +1,但不硬过滤掉其他候选
    breakdown = result["score_breakdown"]
    assert breakdown["222_圣诞狂欢.mp3"]["soft_theme"] == 1
    assert breakdown["111_冬至快乐.mp3"]["score"] < breakdown["222_圣诞狂欢.mp3"]["score"]


def test_explicit_track_name_in_user_request_wins(tmp_path: Path) -> None:
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_冬至快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    _touch_mp3(bgms_dir, "333_暖心宣传.mp3")
    _write_bgm_info(bgms_dir, [
        {"name": "冬至快乐", "music_id": "111", "mood": ["festival", "winter_solstice"],
         "file_path": "resource/bgms/111_冬至快乐.mp3"},
        {"name": "圣诞狂欢", "music_id": "222", "mood": ["festival", "christmas"],
         "file_path": "resource/bgms/222_圣诞狂欢.mp3"},
        {"name": "暖心宣传", "music_id": "333", "mood": ["warm"],
         "file_path": "resource/bgms/333_暖心宣传.mp3"},
    ])
    last_path = tmp_path / "last_selection.json"
    result = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="背景音乐用《暖心宣传》,圣诞节主题",
    )
    assert result["stub"] is False
    assert result["music_id"] == "333"
    assert result["theme_source"] == "explicit_track"
    assert result["score_breakdown"]["333_暖心宣传.mp3"]["explicit_track"] is True
    assert result["score_breakdown"]["333_暖心宣传.mp3"]["score"] >= 1000


def test_selection_history_records_threads_and_theme_tags(tmp_path: Path) -> None:
    from storyline_capabilities.bgm_directory_rotation import _read_selection_history

    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_圣诞快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    last_path = tmp_path / "last_selection.json"

    first = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="圣诞节主题",
        thread_id="thread-A",
    )
    second = select_bgm_by_directory_rotation(
        bgms_dir=bgms_dir,
        last_selection_path=last_path,
        rng=_FirstChoiceRng(),
        user_request="圣诞节主题",
        thread_id="thread-B",
    )
    assert first["stub"] is False and second["stub"] is False
    assert first["music_id"] != second["music_id"]
    assert second["excluded_previous"] is True
    assert second["requested_theme_tags"] == ["christmas"]
    history = _read_selection_history(last_path)
    assert len(history) == 2
    assert history[0]["thread_id"] == "thread-A"
    assert history[0]["file_name"] == first["bgm_file"]
    assert history[1]["thread_id"] == "thread-B"
    assert history[1]["file_name"] == second["bgm_file"]
    assert history[1]["selected_theme_tags"] == ["christmas"]
    assert history[0]["selected_at"] and history[1]["selected_at"]
    raw = json.loads(last_path.read_text(encoding="utf-8"))
    assert raw["last_file_name"] == second["bgm_file"]
    assert isinstance(raw["history"], list) and len(raw["history"]) == 2


def test_concurrent_selections_do_not_pick_same_track(tmp_path: Path) -> None:
    """两个任务并发读改写同一选择状态:锁保护下不得都选到同一首。"""
    bgms_dir = tmp_path / "bgms"
    bgms_dir.mkdir()
    _touch_mp3(bgms_dir, "111_圣诞快乐.mp3")
    _touch_mp3(bgms_dir, "222_圣诞狂欢.mp3")
    _touch_mp3(bgms_dir, "333_圣诞颂歌.mp3")
    last_path = tmp_path / "last_selection.json"
    barrier = threading.Barrier(2)

    def worker() -> dict:
        barrier.wait(timeout=10)
        return select_bgm_by_directory_rotation(
            bgms_dir=bgms_dir,
            last_selection_path=last_path,
            rng=_FirstChoiceRng(),
            user_request="圣诞节主题",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _i: worker(), range(2)))
    assert all(r["stub"] is False for r in results)
    assert len({r["music_id"] for r in results}) == 2
    raw = json.loads(last_path.read_text(encoding="utf-8"))
    assert len(raw["history"]) == 2
