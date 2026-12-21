"""storyline_capabilities.select_bgm 单测:占位库空壳条目过滤(2026-12-21 事故复盘)。

事故背景(console-196a6f10979c):本机曲库 ``runtime/jianying_music_library.local.jsonl``
本应命中 12 条真实曲目,但该轮运行里 ``select_bgm()`` 实际选中了
``bgm_meta_ref.yaml`` 占位库里 ``path=""`` 的空壳记录 ``bgm_story_warm``。
该条目没有真实音频文件,下游 ``node_05_generate_draft`` 的自动铺轨因
``selection`` 无 ``music_id`` 被静默跳过,组装阶段也只能把它记成
``dropped_audio_segments`` / ``unresolved_audio_refs``,草稿最终落不了地,
且没有任何明确报错 —— 全靠 ``node_12_human_add_bgm`` 的人工兜底兜住。

修复:``select_bgm()`` 在排序/选择前,先把候选库里没有真实音频文件
(``cache_path`` / ``path`` 均为空)的占位条目过滤掉,缺真实素材时直接老实
返回空选择(``method="empty"``),不再把空壳 ID 当作"选中"的结果。
"""
from __future__ import annotations

from pathlib import Path

import pytest

import storyline_capabilities.bgm_selector as bgm_selector_mod
from storyline_capabilities.select_bgm import select_bgm
from storyline_capabilities.vlm_client import StubLLMClient


def _stub_client(bgm_id: str = "") -> StubLLMClient:
    """LLM 决策阶段固定不选(''),逼迫走启发式/兜底路径,便于断言候选池结果。"""
    return StubLLMClient(default_caption=f'{{"bgm_id": "{bgm_id}"}}')


def test_placeholder_only_library_falls_back_to_empty_selection() -> None:
    """候选库里只有 bgm_meta_ref.yaml 式的空壳占位条目(path="") -> 不应被选中。"""
    placeholder_lib = [
        {"bgm_id": "bgm_story_warm", "path": "", "mood": ["warm", "calm"], "duration_ms": 90000},
    ]

    result = select_bgm(
        narration_text="旅行,温暖",
        library=placeholder_lib,
        default_match={"bgm_id": "bgm_story_warm"},
        client=_stub_client(),
    )

    # 不再是 bgm_story_warm 这个空壳 ID,而是老实走空选择
    assert result["bgm_ref"] != "bgm_story_warm"
    assert result["bgm_ref"] == "bgm_none"
    assert result["method"] == "empty"
    assert result["stub"] is True
    assert "music_id" not in result


def test_mixed_library_prefers_real_entry_over_placeholder(tmp_path: Path) -> None:
    """候选库里既有空壳占位条目,也有真实曲库条目 -> 必须选中有真实文件的那条。"""
    real_file = tmp_path / "travel.mp3"
    real_file.write_bytes(b"fake-mp3-bytes")

    mixed_lib = [
        {"bgm_id": "bgm_story_warm", "path": "", "mood": ["warm", "calm"], "duration_ms": 90000},
        {
            "bgm_id": "7553871402870491155",
            "music_id": "7553871402870491155",
            "name": "旅途的风景",
            "cache_path": str(real_file),
            "mood": ["calm", "travel"],
            "duration_ms": 190000,
        },
    ]

    result = select_bgm(
        narration_text="旅行,温暖",
        library=mixed_lib,
        default_match={"bgm_id": "bgm_story_warm"},
        client=_stub_client(),
    )

    assert result["bgm_ref"] == "7553871402870491155"
    assert result.get("music_id") == "7553871402870491155"
    assert result["stub"] is False


def test_real_library_without_placeholders_is_unaffected(tmp_path: Path) -> None:
    """全部是真实曲库条目时,过滤规则不应误删任何候选(无回归)。"""
    real_files = []
    for i in range(3):
        f = tmp_path / f"real_{i}.mp3"
        f.write_bytes(b"fake-mp3-bytes")
        real_files.append(f)

    real_lib = [
        {
            "bgm_id": f"real_{i}",
            "music_id": f"real_{i}",
            "cache_path": str(real_files[i]),
            "duration_ms": 60000,
        }
        for i in range(3)
    ]

    result = select_bgm(
        narration_text="",
        library=real_lib,
        default_match={"bgm_id": "real_0"},
        client=_stub_client(),
    )

    # 没有真实命中时按 default_match 兜底,但必须是三条真实条目之一,
    # 不应因为新增的过滤逻辑而把真实曲库也误判为空。
    assert result["bgm_ref"] in {"real_0", "real_1", "real_2"}
    assert result["stub"] is False


# ---------------------------------------------------------------------------
# 2026-12-21 新增(console-196a6f10979c 事故复盘):曲库判空诊断信息的端到端透传
# ---------------------------------------------------------------------------
def test_all_stale_library_gives_specific_reason_and_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本机曲库索引有记录但全部因缓存失效被剔除时,reason 要点名"all_stale"
    这个具体原因,而不是笼统的"no library";result 里还要带上 library_diagnostics,
    方便 node_select_bgm 落盘后直接看懂,不用再翻代码猜。
    """

    def fake_loader(*, path=None, refresh=False):  # 模拟 load_jianying_music_library
        return {
            "library": [],
            "default_match": {},
            "matching": {"max_candidates_for_llm": 10},
            "diagnostics": {
                "index_status": "all_stale",
                "index_path": "runtime/jianying_music_library.local.jsonl",
                "total_indexed": 12,
                "usable": 0,
                "stale": 12,
            },
        }

    monkeypatch.setattr(bgm_selector_mod, "load_jianying_music_library", fake_loader)

    result = select_bgm(narration_text="旅行", client=_stub_client())

    assert result["bgm_ref"] == "bgm_none"
    assert result["method"] == "empty"
    assert "全部 12 条因缓存文件失效被剔除" in result["reason"]
    assert result["library_diagnostics"]["index_status"] == "all_stale"
    assert result["library_diagnostics"]["total_indexed"] == 12


def test_missing_index_gives_specific_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """索引文件从未生成过(从未 harvest) -> reason 要能和上面的 all_stale 区分开。"""

    def fake_loader(*, path=None, refresh=False):
        return {
            "library": [],
            "default_match": {},
            "matching": {"max_candidates_for_llm": 10},
            "diagnostics": {
                "index_status": "missing",
                "index_path": "runtime/jianying_music_library.local.jsonl",
                "total_indexed": 0,
                "usable": 0,
                "stale": 0,
            },
        }

    monkeypatch.setattr(bgm_selector_mod, "load_jianying_music_library", fake_loader)

    result = select_bgm(narration_text="旅行", client=_stub_client())

    assert result["bgm_ref"] == "bgm_none"
    assert "从未执行过" in result["reason"]
