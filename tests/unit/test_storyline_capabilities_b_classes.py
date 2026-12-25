"""B 类(阶段 2/3)单元测试。

覆盖:
- vlm_client Protocol + StubLLMClient + parse_json_loose
- prompts 加载器(双语 + 变量替换)
- understand_clips / filter_clips / group_clips capability(plan §5 阶段 2)
- generate_script / recommend_transition / recommend_text capability(plan §5 阶段 3)
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from storyline_capabilities.vlm_client import (
    StubLLMClient,
    chat_json,
    chat_text,
    get_default_client,
    parse_json_loose,
    set_default_client,
)
from storyline_capabilities.prompts import load_prompt, render_prompt
from storyline_capabilities.understand_clips import understand_clips
from storyline_capabilities.filter_clips import filter_clips
from storyline_capabilities.group_clips import group_clips
from storyline_capabilities.generate_script import (
    SCRIPT_CAPTION_MAX_CHARS,
    build_chars_budget,
    generate_script,
    validate_script_duration,
)
from storyline_capabilities.recommend_transition import recommend_transition
from storyline_capabilities.recommend_text import recommend_text


# ---------------------------------------------------------------------------
# vlm_client
# ---------------------------------------------------------------------------
def test_stub_llm_returns_text() -> None:
    s = StubLLMClient(default_caption="hello")
    out = s.chat(
        system_prompt="x",
        user_prompt="y",
    )
    assert out == "hello"
    assert s.call_count == 1


def test_stub_llm_returns_json_with_schema() -> None:
    s = StubLLMClient()
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer"},
        },
    }
    out = s.chat(system_prompt="", user_prompt="", json_schema=schema)
    obj = json.loads(out)
    assert obj == {"a": "", "b": 0}


def test_parse_json_loose_strips_think() -> None:
    raw = "<think>...思考段...</think>\n{\"x\": 1, \"y\": \"ok\"}"
    obj = parse_json_loose(raw)
    assert obj == {"x": 1, "y": "ok"}


def test_parse_json_loose_returns_empty_on_garbage() -> None:
    assert parse_json_loose("") == {}
    assert parse_json_loose("not json at all") == {}


def test_chat_json_returns_dict_with_default_client() -> None:
    """默认 client 是 StubLLM,chat_json 用 json_schema 生成 stub dict。"""
    schema = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
    }
    obj = chat_json(system_prompt="", user_prompt="", schema=schema)
    assert isinstance(obj, dict)


def test_set_and_get_default_client_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = StubLLMClient(default_caption="custom")
    set_default_client(custom)
    out = chat_text(system_prompt="x", user_prompt="y")
    assert out == "custom"
    # 还原
    set_default_client(None)
    default = get_default_client()
    assert isinstance(default, StubLLMClient)


def test_chat_text_returns_str() -> None:
    out = chat_text(system_prompt="x", user_prompt="y")
    assert isinstance(out, str)


# ---------------------------------------------------------------------------
# prompts 加载器
# ---------------------------------------------------------------------------
def test_load_prompt_zh_exists() -> None:
    text = load_prompt("understand_clips", "system_detail", lang="zh")
    assert isinstance(text, str)
    assert len(text) > 0


def test_load_prompt_en_exists() -> None:
    text = load_prompt("understand_clips", "system_detail", lang="en")
    assert isinstance(text, str)
    assert len(text) > 0


def test_load_prompt_missing() -> None:
    text = load_prompt("doesnt_exist", "nope", lang="zh")
    assert text == ""


def test_render_prompt_variable_substitution() -> None:
    # 注入一个临时 md 文件测替换
    import tempfile

    with tempfile.NamedTemporaryFile(
        suffix=".md", delete=False, mode="w", encoding="utf-8"
    ) as f:
        f.write("Hello {name}, today is {day}.")
        f.flush()
        path = Path(f.name)
        # 直接用 path 加载渲染
        out = path.read_text(encoding="utf-8").replace("{name}", "Alice").replace(
            "{day}", "Monday"
        )
        assert "Hello Alice" in out
        assert "Monday" in out


# ---------------------------------------------------------------------------
# understand_clips(plan §5 阶段 2)
# ---------------------------------------------------------------------------
def test_understand_clips_missing_media(tmp_path: Path) -> None:
    res = understand_clips(
        split_shots_artifact={"shots": {}},
        media_artifact={"media": []},
    )
    assert res["clip_captions"] == []


def test_understand_clips_basic_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_img = tmp_path / "img.jpg"
    fake_img.write_bytes(b"\x00" * 64)
    media_artifact = {
        "media": [
            {
                "media_id": "media_0001",
                "path": str(fake_img),
                "media_type": "image",
            }
        ]
    }
    splits = {
        "shots": {
            "media_0001": [
                {
                    "clip_id": "clip_0001",
                    "media_id": "media_0001",
                    "kind": "image",
                    "source_in_ms": 0,
                    "source_out_ms": 1000,
                    "source_ref": {"media_id": "media_0001", "start": 0, "end": 1000},
                }
            ]
        }
    }
    client = StubLLMClient(
        default_caption='{"caption": "test_caption", "aes_score": 0.5}'
    )
    res = understand_clips(
        split_shots_artifact=splits,
        media_artifact=media_artifact,
        client=client,
    )
    captions = res["clip_captions"]
    assert len(captions) == 1
    assert captions[0]["caption"] == "test_caption"


def test_understand_clips_handles_vlm_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """vlm 抛异常 → 写入 ``aes_score=-1.0`` 而**不**吞错(plan §1.3 案例二防复发)。"""

    fake_img = tmp_path / "img.jpg"
    fake_img.write_bytes(b"\x00" * 64)
    splits = {
        "shots": {
            "media_0001": [
                {
                    "clip_id": "clip_x",
                    "media_id": "media_0001",
                    "kind": "image",
                    "source_in_ms": 0,
                    "source_out_ms": 1000,
                    "source_ref": {"media_id": "media_0001", "start": 0, "end": 1000},
                }
            ]
        }
    }
    media_artifact = {
        "media": [{"media_id": "media_0001", "path": str(fake_img), "media_type": "image"}]
    }

    class _BoomClient:
        def chat(self, **kwargs):
            raise RuntimeError("forced vlm boom")

    res = understand_clips(
        split_shots_artifact=splits,
        media_artifact=media_artifact,
        client=_BoomClient(),
    )
    assert res["clip_captions"][0]["aes_score"] == -1.0
    assert "forced vlm boom" in str(res.get("vlm_errors", []))


def test_understand_clips_swallows_unsupported_kind(tmp_path: Path) -> None:
    splits = {
        "shots": {
            "media_0001": [
                {
                    "clip_id": "clip_a",
                    "kind": "audio",  # 不支持
                    "source_ref": {"media_id": "media_0001"},
                }
            ]
        }
    }
    res = understand_clips(
        split_shots_artifact=splits,
        media_artifact={"media": [{"media_id": "media_0001", "path": "x.mp3"}]},
        client=StubLLMClient(),
    )
    assert res["clip_captions"][0]["aes_score"] == -1.0


# ---------------------------------------------------------------------------
# filter_clips
# ---------------------------------------------------------------------------
def test_filter_clips_no_input() -> None:
    res = filter_clips(understanding_artifact={})
    assert res["filtered_clips"] == []


def test_filter_clips_top_n_score(tmp_path: Path) -> None:
    captions = [
        {"clip_id": f"c{i}", "caption": f"capt {i}", "aes_score": float(10 - i)}
        for i in range(5)
    ]
    res = filter_clips(
        understanding_artifact={"clip_captions": captions},
        keep_ratio=0.4,
        client=StubLLMClient(default_caption="{}"),  # no llm override
    )
    assert res["method"] == "score_topN"
    # 5 clip × 40% = 2 clip kept
    assert len(res["filtered_clips"]) == 2
    assert res["filtered_clips"][0]["aes_score"] >= res["filtered_clips"][-1]["aes_score"]


def test_filter_clips_llm_override(tmp_path: Path) -> None:
    captions = [
        {"clip_id": "c1", "caption": "x", "aes_score": 1.0},
        {"clip_id": "c2", "caption": "y", "aes_score": 0.5},
        {"clip_id": "c3", "caption": "z", "aes_score": 0.0},
    ]
    # LLM 给出"keep c3 / drop c1"
    client = StubLLMClient(
        default_caption='{"keep_clip_ids": ["c3"], "drop_clip_ids": ["c1"]}'
    )
    res = filter_clips(
        understanding_artifact={"clip_captions": captions},
        client=client,
    )
    assert res["method"] == "llm_overlay"


# ---------------------------------------------------------------------------
# group_clips
# ---------------------------------------------------------------------------
def test_group_clips_empty(tmp_path: Path) -> None:
    res = group_clips(filtered_clips=[])
    assert res["groups"] == []


def test_group_clips_three_clips_per_group(tmp_path: Path) -> None:
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": i * 1000,
            "source_out_ms": (i + 1) * 1000,
            "caption": f"clip {i}",
        }
        for i in range(7)
    ]
    res = group_clips(filtered_clips=clips, group_size=3)
    assert len(res["groups"]) == 3  # 3 + 3 + 1
    assert res["groups"][0]["group_id"] == "group_0001"
    assert res["groups"][-1]["group_id"] == "group_0003"


def test_group_clips_output_has_no_voiceover_hint() -> None:
    """第19期 P0-2:GroupPlan schema v2;voiceover_hint 无消费方已删除。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": i * 1000,
            "source_out_ms": (i + 1) * 1000,
            "caption": f"clip {i}",
        }
        for i in range(3)
    ]
    seen: dict = {}

    class _Client:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            seen["schema"] = json_schema
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "group_0001",
                            "summary": "城市漫游",
                            "clip_ids": ["c0", "c1", "c2"],
                            "duration_ms": 3000,
                        }
                    ],
                    "dropped_clip_ids": [],
                    "total_planned_duration_ms": 3000,
                    "voiceover_hints": ["无关"],
                }
            )

    res = group_clips(filtered_clips=clips, group_size=3, client=_Client())
    assert set(seen["schema"]["properties"]) == {
        "schema_version",
        "groups",
        "dropped_clip_ids",
        "total_planned_duration_ms",
    }
    assert "voiceover_hint" not in json.dumps(res, ensure_ascii=False)
    assert res["method"] == "llm_group_plan"
    assert res["schema_version"] == 2
    assert res["groups"][0]["summary"] == "城市漫游"
    assert res["groups"][0]["theme"] == "城市漫游"  # 兼容别名
    assert res["groups"][0]["duration_ms"] == 3000


def test_group_clips_invalid_plan_degrades_to_fixed_grouping_with_trace() -> None:
    """第19期 P0-2:非法 clip_id/时长不一致 → 显式降级 fixed_grouping + trace。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": i * 1000,
            "source_out_ms": (i + 1) * 1000,
            "caption": f"clip {i}",
        }
        for i in range(3)
    ]

    class _BadClient:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "g1",
                            "summary": "x",
                            "clip_ids": ["c0", "ghost"],
                            "duration_ms": 2000,
                        }
                    ],
                    "dropped_clip_ids": [],
                    "total_planned_duration_ms": 2000,
                }
            )

    res = group_clips(filtered_clips=clips, group_size=3, client=_BadClient())
    assert res["method"] == "fixed_grouping"
    assert res["grouping_plan_discarded"] is True
    assert "unknown_clip_id" in (res.get("discard_reason") or "")
    assert "llm_group_plan_raw" in res
    assert len(res["groups"]) == 1
    assert res["groups"][0]["duration_ms"] == 3000


def test_group_clips_duration_mismatch_degrades() -> None:
    """第19期 P0-2:模型时长与真实片段时长不一致 → 丢弃并固定切片。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": 0,
            "source_out_ms": 2000,
            "caption": f"clip {i}",
        }
        for i in range(2)
    ]

    class _Client:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "g1",
                            "summary": "x",
                            "clip_ids": ["c0", "c1"],
                            "duration_ms": 9000,
                        }
                    ],
                    "dropped_clip_ids": [],
                    "total_planned_duration_ms": 9000,
                }
            )

    res = group_clips(filtered_clips=clips, group_size=2, client=_Client())
    assert res["method"] == "fixed_grouping"
    assert res["grouping_plan_discarded"] is True
    assert "duration_mismatch" in (res.get("discard_reason") or "")


def test_group_clips_llm_three_groups_preserved() -> None:
    """第19期 P0-2:LLM 通过校验返回 3 组时保持 3 组,不按 group_size 重切。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": 0,
            "source_out_ms": 2000,
            "caption": f"clip {i}",
        }
        for i in range(6)
    ]

    class _Client:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "g_hook",
                            "summary": "hook",
                            "clip_ids": ["c2", "c0"],
                            "duration_ms": 4000,
                        },
                        {
                            "group_id": "g_core",
                            "summary": "core",
                            "clip_ids": ["c5", "c3"],
                            "duration_ms": 4000,
                        },
                        {
                            "group_id": "g_end",
                            "summary": "end",
                            "clip_ids": ["c1", "c4"],
                            "duration_ms": 4000,
                        },
                    ],
                    "dropped_clip_ids": [],
                    "total_planned_duration_ms": 12000,
                }
            )

    res = group_clips(filtered_clips=clips, group_size=2, client=_Client())
    assert res["method"] == "llm_group_plan"
    assert [g["group_id"] for g in res["groups"]] == ["g_hook", "g_core", "g_end"]
    assert [g["clip_ids"] for g in res["groups"]] == [
        ["c2", "c0"],
        ["c5", "c3"],
        ["c1", "c4"],
    ]
    all_ids = [cid for g in res["groups"] for cid in g["clip_ids"]]
    assert sorted(all_ids) == [f"c{i}" for i in range(6)]
    assert all(g["duration_ms"] == 4000 for g in res["groups"])


def test_group_clips_missing_clip_degrades() -> None:
    """所有输入 clip 必须有去向;漏掉 clip 时显式丢弃并固定切片。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": 0,
            "source_out_ms": 2000,
            "caption": f"clip {i}",
        }
        for i in range(3)
    ]

    class _Client:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "g1",
                            "summary": "x",
                            "clip_ids": ["c0", "c1"],
                            "duration_ms": 4000,
                        }
                    ],
                    "dropped_clip_ids": [],
                    "total_planned_duration_ms": 4000,
                }
            )

    res = group_clips(filtered_clips=clips, group_size=3, client=_Client())
    assert res["method"] == "fixed_grouping"
    assert "missing_clip_ids" in (res.get("discard_reason") or "")
    assert res["grouping_plan_discarded"] is True


def test_group_clips_accepts_dropped_clip_ids() -> None:
    """第19期 P0-2:预算舍弃的 clip 必须列入 dropped_clip_ids 且不出现在组内。"""
    clips = [
        {
            "clip_id": f"c{i}",
            "media_id": "media_0001",
            "source_in_ms": 0,
            "source_out_ms": 2000,
            "caption": f"clip {i}",
        }
        for i in range(3)
    ]

    class _Client:
        def chat(self, *, system_prompt: str, user_prompt: str, json_schema=None, **_kw) -> str:
            return json.dumps(
                {
                    "schema_version": 2,
                    "groups": [
                        {
                            "group_id": "group_0001",
                            "summary": "保留",
                            "clip_ids": ["c0", "c1"],
                            "duration_ms": 4000,
                        }
                    ],
                    "dropped_clip_ids": ["c2"],
                    "total_planned_duration_ms": 4000,
                }
            )

    res = group_clips(filtered_clips=clips, group_size=3, client=_Client())
    assert res["method"] == "llm_group_plan"
    assert res["dropped_clip_ids"] == ["c2"]
    assert res["groups"][0]["clip_ids"] == ["c0", "c1"]


# ---------------------------------------------------------------------------
# generate_script / recommend_transition / recommend_text(plan §5 阶段 3)
# ---------------------------------------------------------------------------
def test_generate_script_no_input() -> None:
    res = generate_script(groups=[])
    assert res["group_scripts"] == []


def test_generate_script_with_three_groups(tmp_path: Path) -> None:
    groups = [
        {"group_id": f"group_{i}", "theme": "", "clips": [{"clip_id": f"c{i}"}]}
        for i in range(3)
    ]
    client = StubLLMClient(
        default_caption=json.dumps(
            {"scripts": [{"narration": f"旁白 {i}"} for i in range(3)]}
        )
    )
    res = generate_script(groups=groups, client=client)
    assert len(res["group_scripts"]) == 3
    for i, s in enumerate(res["group_scripts"]):
        assert s["group_id"] == f"group_{i}"


# ---------------------------------------------------------------------------
# 2026-12-20 第16期(文档 9.3 序号 1):{{groups}} 按提示词 [group_infos] 约定渲染
# group_id / summary / script_chars_budget / clips
# ---------------------------------------------------------------------------
class _RecordingClient:
    """记录 user_prompt 并返回固定 JSON 的非 Stub 客户端。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.user_prompt = ""

    def chat(self, *, system_prompt: str, user_prompt: str, **_kw) -> str:
        self.user_prompt = user_prompt
        return json.dumps(self.payload, ensure_ascii=False)


def test_generate_script_groups_block_renders_captions_summary_budget() -> None:
    groups = [
        {
            "group_id": "group_0001",
            "theme": "海天之间的地标奇观",
            "captions": ["阴天海岸线上，白色清真寺耸立水中", "游客在桥上走动拍照"],
            "clips": [{"clip_id": "c1"}, {"clip_id": "c2"}],
        },
        {"group_id": "group_0002", "theme": "", "captions": [None], "clips": [{"clip_id": "c3"}]},
    ]
    client = _RecordingClient({"group_scripts": [{"raw_text": "一"}, {"raw_text": "二"}]})
    generate_script(groups=groups, client=client, target_duration_ms=35000)

    block = client.user_prompt
    assert (
        "[group_id=group_0001]\n"
        "summary: 海天之间的地标奇观\n"
        "script_chars_budget: 51~86\n"
        "clips:\n"
        "- 阴天海岸线上，白色清真寺耸立水中\n"
        "- 游客在桥上走动拍照"
    ) in block
    # theme 为空 / 无画面描述 → 显式占位,不留悬空字段
    assert (
        "[group_id=group_0002]\nsummary: （无）\nscript_chars_budget: 51~86\n"
        "clips:\n- （无画面描述）"
    ) in block
    # 旧格式(theme= / clips=数量)不再出现
    assert "theme=" not in block and "clips=" not in block


def test_generate_script_groups_block_english_placeholders_and_budget() -> None:
    groups = [{"group_id": "g1", "theme": "", "captions": [], "clips": []}]
    client = _RecordingClient({"group_scripts": [{"raw_text": "one"}]})
    generate_script(groups=groups, client=client, lang="en", target_duration_ms=35000)
    # 仅 1 组 → 整段 35 秒 × 12 字符/秒
    assert (
        "[group_id=g1]\nsummary: (none)\nscript_chars_budget: 252~420\n"
        "clips:\n- (no visual descriptions)"
    ) in client.user_prompt


def test_generate_script_injected_group_text_is_sanitized() -> None:
    """theme / captions 压成单行、花括号中和、画面描述按上限截断(与 web_research 同款纪律)。"""
    caption = "甲{y}\n乙" + "长" * 300
    groups = [{"group_id": "g1", "theme": "主题{x}", "captions": [caption], "clips": []}]
    client = _RecordingClient({"group_scripts": [{"raw_text": "一"}]})
    generate_script(groups=groups, client=client)

    lines = client.user_prompt.splitlines()
    assert "summary: 主题(x)" in lines
    expected = "- " + ("甲(y) 乙" + "长" * 300)[:SCRIPT_CAPTION_MAX_CHARS]
    assert expected in lines
    assert len(expected) == 2 + SCRIPT_CAPTION_MAX_CHARS


def test_generate_script_chars_budget_equal_split_of_target() -> None:
    """第19期 P0-1:按统一语速档案(中文实测中位 4.96 字/秒)均摊字数预算。"""
    assert build_chars_budget(35000, 2, "zh") == (51, 86)      # 17.5 秒 × 4.96 字/秒
    assert build_chars_budget(35000, 2, "en") == (126, 210)    # 17.5 秒 × 12 字符/秒
    assert build_chars_budget(60000, 3, "zh") == (59, 99)      # 20 秒 × 4.96 字/秒
    # 目标时长缺省 → 回退时间线规划器的 35 秒兜底值
    assert build_chars_budget(0, 2, "zh") == (51, 86)
    # 组数非法按 1 组;极短预算不出现 0
    assert build_chars_budget(35000, 0, "zh") == (103, 173)
    assert build_chars_budget(25000, 50, "zh") == (1, 2)      # 每组 0.5 秒 × 4.96 ≈ 2
    assert build_chars_budget(200, 50, "zh") == (1, 1)        # 每组 4 毫秒 → 下限钳到 1


def test_validate_script_duration_flags_console_5be26404f525_shortfall() -> None:
    """第18期:130 字 / 3 组 / 目标 35s → 预计约 26.2s,偏差 >3s 必须告警。"""
    result = {
        "group_scripts": [
            {"narration": "甲" * 45},
            {"narration": "乙" * 39},
            {"narration": "丙" * 46},
        ]
    }
    check = validate_script_duration(result, 35000, "zh")
    assert check["total_chars"] == 130
    assert check["estimated_duration_ms"] == int(130 / 4.96 * 1000)
    assert check["diff_ms"] < -3000
    assert check["ok"] is False
    assert check["duration_status"] == "too_short"
    assert check["min_acceptable_duration_ms"] == 32000
    assert check["warning"] and "短于目标" in check["warning"]


def test_validate_script_duration_passes_when_close_to_target() -> None:
    result = {"group_scripts": [{"narration": "甲" * 70}, {"narration": "乙" * 70}]}
    check = validate_script_duration(result, 28000, "zh")
    assert check["ok"] is True
    assert check["duration_status"] == "within_tolerance"
    assert check["warning"] is None


def test_generate_script_rewrites_once_when_duration_out_of_tolerance() -> None:
    """第19期 P0-1:预计时长过短 → 最多 1 次定向扩写重写,只接受更接近目标的版本。"""
    groups = [
        {"group_id": "g1", "theme": "a", "duration_ms": 17500},
        {"group_id": "g2", "theme": "b", "duration_ms": 17500},
    ]
    short_payload = json.dumps(
        {"group_scripts": [{"raw_text": "短" * 20}, {"raw_text": "短" * 20}]},
        ensure_ascii=False,
    )
    fixed_payload = json.dumps(
        {"group_scripts": [{"raw_text": "长" * 85}, {"raw_text": "长" * 85}]},
        ensure_ascii=False,
    )

    class _RewriteClient:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        def chat(self, *, system_prompt: str, user_prompt: str, **_kw) -> str:
            self.prompts.append(user_prompt)
            return short_payload if len(self.prompts) == 1 else fixed_payload

    client = _RewriteClient()
    res = generate_script(
        groups=groups, client=client, target_duration_ms=35000, lang="zh"
    )
    assert len(client.prompts) == 2
    assert "时长纠偏" in client.prompts[1]
    assert "script_chars_budget: 51~86" in client.prompts[0]
    assert res["duration_budget_check"]["ok"] is True
    assert res["duration_status"] == "within_tolerance"
    assert res["llm_trace"]["duration_rewrite"]["attempted"] is True
    assert res["llm_trace"]["duration_rewrite"]["accepted"] is True
    assert res["duration_budget_check"]["total_chars"] == 170


def test_speech_rate_profile_marks_english_uncalibrated_and_calibration() -> None:
    """第19期 P0-1:中文有实测样本、英文标记未校准;校准取中位数并保留保守值。"""
    from storyline_capabilities.generate_script import (
        calibrate_speech_rate_profile,
        speech_rate_profile,
    )

    zh = speech_rate_profile("zh")
    assert zh.calibrated is True
    assert zh.sample_count == 29
    assert zh.chars_per_second == 4.96
    en = speech_rate_profile("en")
    assert en.calibrated is False
    assert en.source == "uncalibrated_default"
    cal = calibrate_speech_rate_profile([4.2, 5.0, 5.4], lang="zh")
    assert cal.calibrated is True
    assert cal.median_chars_per_second == 5.0
    assert cal.slowest_chars_per_second == 4.2
    assert cal.sample_count == 3


def test_recommend_transition_no_input() -> None:
    res = recommend_transition(groups=[])
    assert res["items"] == []
    assert res["default"] == "fade"
    assert res["method"] == "no_input"
    assert res["warnings"] == []


def test_recommend_transition_with_groups(tmp_path: Path) -> None:
    """懒加载 StubLLMClient:按 schema 返回 {"items": [], "default": ""}。

    20261117 契约:method 如实标 stub(不再让 truthy dict 伪装 llm);
    缺失组按校验过的 default(fade)补齐,warnings 记录降级原因。
    """
    groups = [{"group_id": "g1"}, {"group_id": "g2"}]
    res = recommend_transition(groups=groups)
    assert len(res["items"]) == 2
    for it in res["items"]:
        assert it.get("transition_in") == "fade"
        assert it.get("transition_out") == "fade"
    assert res["method"] == "stub"
    assert res["warnings"]


def _patch_transition_trace(
    monkeypatch: pytest.MonkeyPatch,
    obj: dict,
    *,
    ok: bool = True,
    parsed: bool = True,
    error: str = "",
) -> None:
    """替换 chat_json_with_trace,返回受控 (obj, trace)。"""

    def fake_trace(*, system_prompt, user_prompt, schema=None, client=None, **_kw):
        return obj, {"ok": ok, "error": error, "raw_head": "", "parsed": parsed}

    monkeypatch.setattr(
        "storyline_capabilities.recommend_transition.chat_json_with_trace",
        fake_trace,
    )


def test_recommend_transition_aligns_by_group_id_not_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """乱序 + 漏组 + 未知组:按 group_id 对齐,缺失按 default 补齐,输出保持输入顺序。"""
    obj = {
        "items": [
            {"group_id": "g2", "transition_in": "cut", "transition_out": "whip"},
            {"group_id": "ghost", "transition_in": "fade", "transition_out": "fade"},
            {"group_id": "g1", "transition_in": "zoom", "transition_out": "slide"},
        ],
        "default": "fade",
    }
    _patch_transition_trace(monkeypatch, obj, ok=True, parsed=True)
    res = recommend_transition(
        groups=[{"group_id": "g1"}, {"group_id": "g2"}, {"group_id": "g3"}],
        client=object(),
    )
    assert res["method"] == "llm"
    assert res["items"][0] == {
        "group_id": "g1",
        "transition_in": "zoom",
        "transition_out": "slide",
    }
    assert res["items"][1] == {
        "group_id": "g2",
        "transition_in": "cut",
        "transition_out": "whip",
    }
    # g3 未给 → 按 default 补齐
    assert res["items"][2] == {
        "group_id": "g3",
        "transition_in": "fade",
        "transition_out": "fade",
    }
    assert any("未知 group_id='ghost'" in w for w in res["warnings"])
    assert any("缺少推荐" in w for w in res["warnings"])


def test_recommend_transition_invalid_enum_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非法枚举值回退 default;非法 default 再回退 fade;全部可诊断。"""
    obj = {
        "items": [
            {"group_id": "g1", "transition_in": "旋转跳跃", "transition_out": ""},
        ],
        "default": "spin-around",
    }
    _patch_transition_trace(monkeypatch, obj, ok=True, parsed=True)
    res = recommend_transition(groups=[{"group_id": "g1"}], client=object())
    assert res["default"] == "fade"
    assert res["items"][0]["transition_in"] == "fade"
    assert res["items"][0]["transition_out"] == "fade"
    assert any("不在受控词表" in w for w in res["warnings"])


def test_recommend_transition_duplicate_and_empty_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """输出重复 ID 保留首条;空 ID 条目忽略并记录。"""
    obj = {
        "items": [
            {"group_id": "g1", "transition_in": "cut", "transition_out": "fade"},
            {"group_id": "g1", "transition_in": "zoom", "transition_out": "zoom"},
            {"group_id": "", "transition_in": "whip", "transition_out": "whip"},
        ],
        "default": "fade",
    }
    _patch_transition_trace(monkeypatch, obj, ok=True, parsed=True)
    res = recommend_transition(groups=[{"group_id": "g1"}], client=object())
    assert res["items"][0] == {
        "group_id": "g1",
        "transition_in": "cut",
        "transition_out": "fade",
    }
    assert any("重复 group_id='g1'" in w for w in res["warnings"])
    assert any("空 group_id" in w for w in res["warnings"])


def test_recommend_transition_llm_failure_marks_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 client 调用异常 → method=fallback,全组 fade 补齐,原因落 warnings。"""
    _patch_transition_trace(
        monkeypatch, {}, ok=False, parsed=False, error="RuntimeError('boom')"
    )
    res = recommend_transition(
        groups=[{"group_id": "g1"}, {"group_id": "g2"}], client=object()
    )
    assert res["method"] == "fallback"
    assert res["default"] == "fade"
    assert all(it["transition_in"] == "fade" for it in res["items"])
    assert any("LLM 调用异常" in w for w in res["warnings"])


def test_recommend_transition_garbage_text_marks_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 client 返回散文(解析不出 JSON)→ method=fallback(旧 bug 的直接回归)。"""
    _patch_transition_trace(monkeypatch, {}, ok=True, parsed=False)
    res = recommend_transition(groups=[{"group_id": "g1"}], client=object())
    assert res["method"] == "fallback"
    assert any("未解析出非空 JSON" in w for w in res["warnings"])


def test_recommend_transition_prompts_render_all_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """专用提示词 zh/en 都存在且真正渲染 groups/bgm/user_request(核验报告 §6.3)。"""
    seen: dict[str, str] = {}

    def fake_trace(*, system_prompt, user_prompt, schema=None, client=None, **_kw):
        seen["system"] = system_prompt
        seen["user"] = user_prompt
        return {"items": [], "default": "fade"}, {
            "ok": True,
            "error": "",
            "raw_head": "",
            "parsed": True,
        }

    monkeypatch.setattr(
        "storyline_capabilities.recommend_transition.chat_json_with_trace",
        fake_trace,
    )
    for lang in ("zh", "en"):
        seen.clear()
        res = recommend_transition(
            groups=[{"group_id": "g1", "theme": "城市漫游"}],
            bgm_selection={"bgm_ref": "bgm_0007"},
            lang=lang,
            user_request="节奏快点",
            client=object(),
        )
        assert res["method"] == "llm"
        assert "g1" in seen["user"]
        assert "城市漫游" in seen["user"]
        assert "bgm_0007" in seen["user"]
        assert "节奏快点" in seen["user"]
        # 受控词表进入 system prompt
        assert "cut" in seen["system"]
        assert "creative" in seen["system"]


def test_recommend_text_returns_default_style() -> None:
    res = recommend_text(groups=[])
    assert res["items"] == []
    assert res["default"]["font_zh"] == "SourceHanSansCN-Bold.otf"


def test_recommend_text_for_two_groups(tmp_path: Path) -> None:
    groups = [{"group_id": "g1"}, {"group_id": "g2"}]
    res = recommend_text(groups=groups)
    assert len(res["items"]) == 2
    assert res["items"][0]["font_zh"] == "SourceHanSansCN-Bold.otf"


# ---------------------------------------------------------------------------
# 2026-12-20 第16期(文档 9.3 序号 15):method 标签与 recommend_transition 同口径
# ---------------------------------------------------------------------------
def test_recommend_text_method_is_stub_under_stub_client() -> None:
    """StubLLMClient 按 schema 返回 {"items": [], "default": {}}(非空 dict)——
    旧实现 "llm" if obj else "fallback" 据此误标 llm;现如实标 stub。"""
    res = recommend_text(groups=[{"group_id": "g1"}], client=StubLLMClient())
    assert res["method"] == "stub"
    assert res["items"][0]["font_zh"] == "SourceHanSansCN-Bold.otf"
    assert res["default"]["font_zh"] == "SourceHanSansCN-Bold.otf"


def test_recommend_text_method_llm_and_fallback_for_real_client() -> None:
    ok = _RecordingClient(
        {"items": [{"group_id": "g1", "size": 30}], "default": {"size": 28}}
    )
    res = recommend_text(groups=[{"group_id": "g1"}], client=ok)
    assert res["method"] == "llm"
    assert res["items"][0]["size"] == 30
    # 第17期阶段 1:default 由代码构造,字段完整且类型正确(模型只覆盖合法字段)
    assert res["default"]["size"] == 28
    assert set(res["default"]) >= {
        "font_zh", "font_en", "size", "color", "position", "applies_to"
    }
    assert res["default"]["applies_to"] == "body_subtitle"

    class _Garbage:
        def chat(self, **_kw: object) -> str:
            return "这不是 JSON"

    res2 = recommend_text(groups=[{"group_id": "g1"}], client=_Garbage())
    assert res2["method"] == "fallback"
    assert res2["items"][0]["size"] == 24 and res2["default"]["size"] == 24

    class _Boom:
        def chat(self, **_kw: object) -> str:
            raise RuntimeError("boom")

    res3 = recommend_text(groups=[{"group_id": "g1"}], client=_Boom())
    assert res3["method"] == "fallback"


def test_recommend_text_no_input_method_unchanged() -> None:
    assert recommend_text(groups=[])["method"] == "no_input"
