"""第18期:BGM 主题识别与关键词提炼层单测(规则 / LLM / 校验 / 超时 / 白名单)。"""
from __future__ import annotations

import json
import threading
import time

import pytest

from storyline_capabilities import bgm_keyword_extractor as extractor
from storyline_capabilities.bgm_keyword_extractor import (
    THEME_RULES,
    extract_theme_keywords,
    normalize_and_limit_tracks,
)
from storyline_capabilities.vlm_client import StubLLMClient

CHRISTMAS_TRACKS = [
    {"name": "快乐圣诞节日气氛 Merry Christmas Instrumental", "mood": ["happy", "festival"]},
    {"name": "开心圣诞歌 Jingle Bells Happy Ukulele", "mood": ["happy"]},
    {"name": "热血摇滚圣诞 Christmas Rock Short 1", "mood": []},
    {"name": "Christmas 圣诞", "mood": []},
]


@pytest.fixture(autouse=True)
def _clean_llm_env(monkeypatch):
    monkeypatch.delenv("VIDEO_LLM_BACKEND", raising=False)
    yield


class _FakeLLM:
    def __init__(self, payload=None, *, exc: Exception | None = None, capture: dict | None = None):
        self.payload = payload
        self.exc = exc
        self.capture = capture if capture is not None else {}
        self.calls = 0

    def chat(self, **kwargs):
        self.calls += 1
        self.capture.update(kwargs)
        if self.exc is not None:
            raise self.exc
        if isinstance(self.payload, str):
            return self.payload
        return json.dumps(self.payload or {}, ensure_ascii=False)


class _BlockingLLM:
    def __init__(self):
        self.calls = 0
        self.release = threading.Event()

    def chat(self, **kwargs):
        self.calls += 1
        self.release.wait(10)
        return '{"themes": []}'


# ---------------------------------------------------------------------------
# 规则提炼
# ---------------------------------------------------------------------------
def test_christmas_rule_extraction_and_match_tag():
    themes = extract_theme_keywords(CHRISTMAS_TRACKS)
    by_tag = {t["tag"]: t for t in themes}
    assert "christmas" in by_tag
    xmas = by_tag["christmas"]
    assert xmas["label"] == "圣诞"
    assert xmas["match_tag"] == "festival"
    assert xmas["source"] == "rule"
    assert xmas["evidence_count"] == 4
    for kw in ("圣诞", "圣诞节", "圣诞快乐", "平安夜", "圣诞氛围", "Christmas", "Jingle Bells"):
        assert kw in xmas["keywords"]
    # 样本中确实有摇滚证据时返回第二个主题
    assert "rock" in by_tag
    assert by_tag["rock"]["match_tag"] == "energetic"
    assert by_tag["rock"]["source"] == "rule"
    # 所有 match_tag 必须是受支持 mood 或明确 unmapped
    from storyline_capabilities.bgm_selector import SUPPORTED_MOOD_TAGS

    for theme in themes:
        assert theme["match_tag"] == "unmapped" or theme["match_tag"] in SUPPORTED_MOOD_TAGS


@pytest.mark.parametrize(
    "names,expected_tag",
    [
        (["新年快乐 贺岁", "元旦快乐 跨年"], "new_year"),
        (["夏日海滩轻快", "Summer Beach Vlog"], "summer"),
        (["毕业季 青春回忆", "Graduation Song"], "graduation"),
        (["旅途的风景", "Travel Journey"], "travel"),
        (["热血摇滚现场", "Rock Anthem"], "rock"),
        (["冬至节气音乐", "Winter Solstice"], "winter_solstice"),
    ],
)
def test_other_theme_rules_generalize(names, expected_tag):
    themes = extract_theme_keywords([{"name": n, "mood": []} for n in names])
    tags = {t["tag"] for t in themes}
    assert expected_tag in tags


def test_non_theme_track_names_do_not_hallucinate_keywords():
    assert extract_theme_keywords([{"name": "新曲"}, {"name": "第二首"}]) == []
    assert extract_theme_keywords([{"name": "氛围电子纯音乐"}]) == []


def test_single_non_strong_track_does_not_trigger_theme():
    # 「圣诞音乐」只命中泛词「圣诞」,不构成强特征,单曲不足以成主题
    assert extract_theme_keywords([{"name": "圣诞音乐"}]) == []


def test_single_strong_track_triggers_theme():
    themes = extract_theme_keywords([{"name": "圣诞节快乐 纯音乐"}])
    assert [t["tag"] for t in themes] == ["christmas"]
    assert themes[0]["evidence_count"] == 1


def test_multiple_themes_capped_at_three():
    tracks = [
        {"name": "圣诞快乐 Merry Christmas"},
        {"name": "新年快乐 元旦跨年"},
        {"name": "夏日海滩 Summer Beach"},
        {"name": "毕业季青春 Graduation"},
    ]
    themes = extract_theme_keywords(tracks)
    assert 1 <= len(themes) <= 3
    assert len({t["tag"] for t in themes}) == len(themes)


def test_sanitize_track_name_strips_path_and_control_chars():
    assert extractor.sanitize_track_name("C:\\Users\\alice\\圣诞节快乐") == "圣诞节快乐"
    assert extractor.sanitize_track_name("/home/bob/Jingle Bells.mp3") == "Jingle Bells.mp3"
    assert extractor.sanitize_track_name("  圣诞\t快乐\n ") == "圣诞快乐"
    assert extractor.sanitize_track_name(123) == ""
    track = extractor.normalize_track_context({"name": "C:\\Users\\alice\\圣诞节快乐"})
    assert track is not None
    assert track["name"] == "圣诞节快乐"


def test_normalize_and_limit_tracks_limits_30_with_theme_coverage():
    tracks = [{"name": f"无关曲目{i}"} for i in range(39)]
    tracks.append({"name": "圣诞节快乐 Merry Christmas"})
    normalized = normalize_and_limit_tracks(tracks)
    assert len(normalized) == extractor.MAX_INPUT_TRACKS
    assert any("圣诞节快乐" in t["name"] for t in normalized)


# ---------------------------------------------------------------------------
# LLM 路径:成功 / Schema 校验 / 失败兜底 / 超时 / 数据最小化
# ---------------------------------------------------------------------------
def test_llm_theme_extraction_success_and_schema_validation():
    payload = {
        "themes": [
            {
                "theme": "圣诞",
                "tag": "christmas",
                "label": "圣诞",
                "match_tag": "festival",
                "keywords": [
                    "圣诞节",
                    "Christmas",
                    "C:\\Users\\alice\\secret.mp3",
                    "快乐圣诞节日气氛 Merry Christmas Instrumental",
                    "music",
                    "超长关键词超长关键词超长关键词超长关键词",
                    "christmas",
                ],
            },
            {
                "theme": "摇滚",
                "tag": "rock",
                "label": "摇滚",
                "match_tag": "energetic",
                "keywords": ["摇滚", "rock"],
            },
            {"theme": "非法", "tag": "Bad Tag!", "keywords": ["摇滚", "rock"]},
            {"theme": "毫无依据", "tag": "aliens", "keywords": ["外星人", "UFO"]},
        ],
        # source/evidence 由本地赋值,模型字段应被忽略
        "source": "evil",
    }
    fake = _FakeLLM(payload)
    themes = extract_theme_keywords(CHRISTMAS_TRACKS, client=fake)
    by_tag = {t["tag"]: t for t in themes}
    assert fake.calls == 1
    assert by_tag["christmas"]["source"] == "merged"
    assert by_tag["rock"]["source"] == "merged"
    assert "Bad Tag!" not in by_tag
    assert "aliens" not in by_tag  # 无输入证据的新主题被过滤
    xmas = by_tag["christmas"]
    assert xmas["match_tag"] == "festival"
    assert "圣诞节" in xmas["keywords"] and "Christmas" in xmas["keywords"]
    assert all("alice" not in kw and "secret" not in kw for kw in xmas["keywords"])
    assert "快乐圣诞节日气氛 Merry Christmas Instrumental" not in xmas["keywords"]
    assert "music" not in xmas["keywords"]
    assert all(len(kw) <= 40 for kw in xmas["keywords"])
    assert len(xmas["keywords"]) <= extractor.MAX_KEYWORDS_PER_THEME
    for theme in themes:
        assert "source" in theme and theme["source"] in ("rule", "llm", "merged")
        assert isinstance(theme["evidence_count"], int)


def test_llm_failure_falls_back_to_rules():
    fake = _FakeLLM(exc=RuntimeError("backend down"))
    themes = extract_theme_keywords(CHRISTMAS_TRACKS, client=fake)
    by_tag = {t["tag"]: t for t in themes}
    assert fake.calls == 1
    assert by_tag["christmas"]["source"] == "rule"
    assert "rock" in by_tag


def test_llm_invalid_json_falls_back_to_rules():
    fake = _FakeLLM(payload="not a json at all")
    themes = extract_theme_keywords(CHRISTMAS_TRACKS, client=fake)
    assert {t["tag"] for t in themes} == {"christmas", "rock"}
    assert all(t["source"] == "rule" for t in themes)


def test_stub_client_does_not_call_llm():
    stub = StubLLMClient()
    themes = extract_theme_keywords(CHRISTMAS_TRACKS, client=stub)
    assert stub.call_count == 0
    assert {t["tag"] for t in themes} == {"christmas", "rock"}


def test_llm_timeout_degrades_to_rules_without_blocking():
    blocking = _BlockingLLM()
    started = time.monotonic()
    try:
        themes = extract_theme_keywords(CHRISTMAS_TRACKS, client=blocking, llm_timeout_s=0.1)
    finally:
        blocking.release.set()
    elapsed = time.monotonic() - started
    assert elapsed < 2.0
    assert blocking.calls == 1
    assert {t["tag"] for t in themes} == {"christmas", "rock"}
    assert all(t["source"] == "rule" for t in themes)


def test_llm_prompt_uses_whitelist_fields_only():
    capture: dict = {}
    fake = _FakeLLM({"themes": []}, capture=capture)
    tracks = [{
        "name": "圣诞节快乐",
        "mood": ["happy", "festival"],
        "genre": ["pop"],
        "category_name": "search_audio",
        "file_path": "C:\\Users\\alice\\Cache\\secret.mp3",
        "new_id": "7433506398824237095",
        "notes": "alice private note",
        "cache_relative_path": "Cache/music/x.mp3",
    }]
    extract_theme_keywords(
        tracks,
        client=fake,
        existing_tags=["festival", "harvested"],
        existing_labels={"christmas": "圣诞"},
    )
    user_prompt = capture.get("user_prompt", "")
    assert "圣诞节快乐" in user_prompt
    assert "search_audio" in user_prompt
    assert "alice" not in user_prompt
    assert "secret.mp3" not in user_prompt
    assert "7433506398824237095" not in user_prompt
    assert "private note" not in user_prompt
    assert "Cache/music" not in user_prompt
    assert "file_path" not in user_prompt
    assert "new_id" not in user_prompt
    assert "notes" not in user_prompt
    schema = capture.get("json_schema")
    assert isinstance(schema, dict)
    assert schema["properties"]["themes"]["items"]["required"] == ["theme", "tag", "keywords"]


def test_subprocess_backend_success_path(monkeypatch):
    import subprocess as sp

    monkeypatch.setenv("VIDEO_LLM_BACKEND", "gate")
    captured = {}

    class _Proc:
        returncode = 0
        stdout = json.dumps({
            "status": "ok",
            "obj": {"themes": [{
                "theme": "圣诞",
                "tag": "christmas",
                "label": "圣诞",
                "match_tag": "festival",
                "keywords": ["节日气氛", "平安夜"],
            }]},
        }, ensure_ascii=False)
        stderr = ""

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = kwargs.get("input", "")
        captured["timeout"] = kwargs.get("timeout")
        return _Proc()

    monkeypatch.setattr(extractor.subprocess, "run", fake_run)
    themes = extract_theme_keywords(CHRISTMAS_TRACKS)
    by_tag = {t["tag"]: t for t in themes}
    assert by_tag["christmas"]["source"] == "merged"
    assert "节日气氛" in by_tag["christmas"]["keywords"]
    assert captured["cmd"][-2:] == ["-m", "storyline_capabilities.bgm_keyword_extractor"]
    assert captured["timeout"] == extractor.DEFAULT_LLM_TIMEOUT_SEC
    # 输入只含白名单曲目摘要
    assert "file_path" not in captured["input"]
    payload = json.loads(captured["input"])
    assert "tracks" in json.loads(payload["user_prompt"].split("\n", 1)[1])


def test_subprocess_backend_timeout_degrades_to_rules(monkeypatch):
    import subprocess as sp

    monkeypatch.setenv("VIDEO_LLM_BACKEND", "gate")
    started = time.monotonic()

    def fake_run(cmd, **kwargs):
        raise sp.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))

    monkeypatch.setattr(extractor.subprocess, "run", fake_run)
    themes = extract_theme_keywords(CHRISTMAS_TRACKS, llm_timeout_s=0.2)
    assert time.monotonic() - started < 2.0
    assert {t["tag"] for t in themes} == {"christmas", "rock"}
    assert all(t["source"] == "rule" for t in themes)


def test_llm_new_unknown_tag_requires_two_track_evidence():
    tracks = [
        {"name": "赛博朋克电子夜 Cyberpunk Night"},
        {"name": "赛博朋克未来 Cyberpunk Future"},
    ]
    payload = {
        "themes": [{
            "theme": "赛博",
            "tag": "cyberpunk",
            "label": "赛博",
            "match_tag": "not-a-real-mood",
            "keywords": ["赛博朋克", "Cyberpunk"],
        }]
    }
    themes = extract_theme_keywords(tracks, client=_FakeLLM(payload))
    assert len(themes) == 1
    assert themes[0]["tag"] == "cyberpunk"
    assert themes[0]["match_tag"] == "unmapped"
    assert themes[0]["source"] == "llm"
    assert themes[0]["evidence_count"] == 2
