"""storyline_recommend_text 节点单测(2026-12-20 第16期,文档 9.3 序号 15/19)。

覆盖:
- Stub 客户端下,写进 state 的 ``method`` 如实标 ``stub``(旧实现被
  ``{"items": [], "default": {}}`` 这个非空 dict 伪装成 ``llm``);
- ``text_request`` / ``font_request`` 等预留键(无写入方)不再参与用户要求回退,
  真实写入的 ``storyline_targets.user_request`` 与 ``lang`` 照常下传。
能力层行为在 tests/unit/test_storyline_capabilities_b_classes.py 覆盖。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import nodes.storyline.node_recommend_text as txtn
from nodes.storyline.node_recommend_text import storyline_recommend_text_node
from storyline_capabilities.vlm_client import StubLLMClient


def _artifacts_state(base_state, tmp_path: Path) -> dict:
    """recommend_text 节点的前置输入:分组 artifact + 脚本 artifact(带 narration)。"""
    base_state["storyline_groups_artifact"] = _write_json(
        tmp_path,
        "groups.json",
        {"groups": [{"group_id": "group_0001"}, {"group_id": "group_0002"}]},
    )
    base_state["storyline_script_artifact"] = _write_json(
        tmp_path,
        "script.json",
        {
            "group_scripts": [
                {"group_id": "group_0001", "narration": "旁白一"},
                {"group_id": "group_0002", "narration": "旁白二"},
            ]
        },
    )
    return base_state


def _write_json(tmp_path: Path, name: str, obj) -> str:
    p = tmp_path / name
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_node_marks_stub_method_under_stub_client(
    base_state, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文档 9.3 序号 15:Stub 客户端 → state 里 method=stub;样式仍为默认值。"""
    monkeypatch.setattr(
        "storyline_capabilities.vlm_client._ACTIVE_CLIENT", StubLLMClient()
    )
    delta = storyline_recommend_text_node(_artifacts_state(base_state, tmp_path))

    plan = delta["storyline_text_style_plan"]
    assert plan["method"] == "stub"
    assert [it["group_id"] for it in plan["items"]] == ["group_0001", "group_0002"]
    assert all(it["size"] == 24 and it["position"] == "bottom" for it in plan["items"])
    assert plan["default"]["font_zh"] == "SourceHanSansCN-Bold.otf"
    assert "storyline_recommend_text_done" in delta["status_log"]


def test_node_passes_user_request_and_ignores_reserved_keys(
    base_state, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文档 9.3 序号 19:text_request / font_request 不再参与回退;lang / user_request 照常下传。"""
    _artifacts_state(base_state, tmp_path)
    seen: list[dict] = []

    def fake_recommend_text(**kw):
        seen.append(kw)
        return {"items": [], "default": {}, "method": "fake"}

    monkeypatch.setattr(txtn, "recommend_text", fake_recommend_text)

    base_state["storyline_targets"] = {"text_request": "大字号", "font_request": "宋体"}
    storyline_recommend_text_node(base_state)
    assert seen[0]["user_request"] == "" and seen[0]["lang"] == "zh"

    base_state["storyline_targets"] = {"lang": "en", "user_request": "bold"}
    storyline_recommend_text_node(base_state)
    assert seen[1]["user_request"] == "bold" and seen[1]["lang"] == "en"
