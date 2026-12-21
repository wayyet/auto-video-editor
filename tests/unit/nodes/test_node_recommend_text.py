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
import logging
from pathlib import Path

import pytest

import nodes.storyline.node_recommend_text as txtn
from nodes.storyline.node_recommend_text import storyline_recommend_text_node
from storyline_capabilities.recommend_text import recommend_text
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


# ---------------------------------------------------------------------------
# 第17期 阶段 1:上游按 group_id 键控的数据契约(方案 §7 阶段 1 / §9.2)
# ---------------------------------------------------------------------------
class _PayloadClient:
    """返回固定 payload 并记录调用参数的非 Stub 客户端。"""

    def __init__(self, payload) -> None:
        self.payload = payload
        self.kwargs: dict = {}

    def chat(self, **kw) -> str:
        self.kwargs = kw
        return json.dumps(self.payload, ensure_ascii=False)


def _two_groups() -> list[dict]:
    return [{"group_id": "group_0001"}, {"group_id": "group_0002"}]


def _scripts() -> list[dict]:
    return [
        {"group_id": "group_0001", "narration": "旁白一"},
        {"group_id": "group_0002", "narration": "旁白二"},
    ]


def _item(gid: str, **over) -> dict:
    base = {
        "group_id": gid,
        "font_zh": "SourceHanSansCN-Bold.otf",
        "font_en": "Roboto-Bold.ttf",
        "size": 24,
        "color": "#FFFFFF",
        "position": "bottom",
        "applies_to": "body_subtitle",
    }
    base.update(over)
    return base


def test_recommend_text_keys_items_by_group_id_when_model_order_is_reversed() -> None:
    """A/B 输入、B/A 输出:B 的推荐仍归 B,A 的推荐仍归 A。"""
    c = _PayloadClient(
        {
            "items": [
                _item("group_0002", size=28, color="#00FF00"),
                _item("group_0001", size=20),
            ],
            "default": _item("default", size=24),
        }
    )
    res = recommend_text(groups=_two_groups(), group_scripts=_scripts(), client=c)
    by_id = {it["group_id"]: it for it in res["items"]}
    assert by_id["group_0001"]["size"] == 20
    assert by_id["group_0002"]["size"] == 28 and by_id["group_0002"]["color"] == "#00FF00"
    assert [it["group_id"] for it in res["items"]] == ["group_0001", "group_0002"]
    assert res["method"] == "llm"
    # prompt 显式带上组 ID 与正文摘要;schema 具体到 item 字段/枚举/必需键
    assert "group_0001" in c.kwargs["user_prompt"]
    assert "旁白一" in c.kwargs["user_prompt"]
    schema = c.kwargs["json_schema"]
    item_schema = schema["properties"]["items"]["items"]
    assert item_schema["required"] == ["group_id"]
    assert item_schema["properties"]["position"]["enum"] == ["bottom"]
    assert item_schema["properties"]["size"]["maximum"] == 32
    assert item_schema["properties"]["applies_to"]["enum"] == ["body_subtitle"]


def test_recommend_text_missing_group_falls_back_to_default_not_other_group() -> None:
    """缺项组只能回落 default,不能继承别组 item。"""
    c = _PayloadClient(
        {"items": [_item("group_0002", size=30)], "default": {"size": 26}}
    )
    res = recommend_text(groups=_two_groups(), client=c)
    by_id = {it["group_id"]: it for it in res["items"]}
    assert by_id["group_0002"]["size"] == 30
    assert by_id["group_0001"]["size"] == 26 == res["default"]["size"]
    assert by_id["group_0001"]["applies_to"] == "body_subtitle"
    assert {"font_zh", "font_en", "color", "position"} <= set(res["default"])


@pytest.mark.parametrize(
    "bad_items,reason",
    [
        ([_item("group_0001", size=20), _item("group_0001", size=30)], "duplicate_group_id"),
        ([_item("group_9999", size=30)], "unknown_group_id"),
        ([{"size": 30}], "item_missing_group_id"),
        (["not-an-object"], "item_not_object"),
    ],
)
def test_recommend_text_rejects_bad_items_with_explicit_warning(
    bad_items, reason, caplog: pytest.LogCaptureFixture
) -> None:
    """重复/未知/缺 ID/非对象 item 都拒绝,并记录明确警告。"""
    c = _PayloadClient({"items": bad_items, "default": {"size": 24}})
    with caplog.at_level(logging.WARNING, logger="storyline_capabilities.recommend_text"):
        res = recommend_text(groups=_two_groups(), client=c)
    assert reason in caplog.text
    sizes = {it["group_id"]: it["size"] for it in res["items"]}
    # 重复 ID 按「保留首条 + 明确降级警告」处理;其余坏项一律回落 default。
    expected = {"group_0001": 20, "group_0002": 24} if reason == "duplicate_group_id" else {
        "group_0001": 24, "group_0002": 24
    }
    assert sizes == expected


@pytest.mark.parametrize(
    ("size", "expected"),
    [("30", 24), (-5, 18), (0, 18), (9999, 32), (30, 30), (None, 24)],
)
def test_recommend_text_body_size_guard(size, expected, caplog: pytest.LogCaptureFixture) -> None:
    """能力层正文护栏:字符串/负数/0/极端值/缺失均安全,合法值原样保留。"""
    item = _item("group_0001")
    if size is None:
        item.pop("size", None)
    else:
        item["size"] = size
    c = _PayloadClient({"items": [item], "default": {"size": 24}})
    with caplog.at_level(logging.WARNING):
        res = recommend_text(groups=_two_groups(), client=c)
    assert res["items"][0]["size"] == expected
    if size in (-5, 0, 9999):
        assert "超出正文允许范围" in caplog.text


def test_recommend_text_illegal_position_and_role_are_rejected(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """position 非法回落正文白名单;标题角色的 item 整条拒绝。"""
    c = _PayloadClient({
        "items": [
            _item("group_0001", position="center"),
            _item("group_0002", applies_to="hook_title", size=72),
        ],
        "default": {"size": 24},
    })
    with caplog.at_level(logging.WARNING):
        res = recommend_text(groups=_two_groups(), client=c)
    by_id = {it["group_id"]: it for it in res["items"]}
    assert by_id["group_0001"]["position"] == "bottom"
    assert by_id["group_0002"]["size"] == 24  # 标题语义不能进入正文
    assert "正文位置" in caplog.text and "role_rejected" in caplog.text


def test_recommend_text_default_always_complete_when_model_omits_it() -> None:
    """模型不输出 default 时 plan 仍带完整、类型正确的 default。"""
    c = _PayloadClient({"items": [_item("group_0001")]})
    res = recommend_text(groups=_two_groups(), client=c)
    assert set(res["default"]) == {
        "font_zh", "font_en", "size", "color", "position", "applies_to"
    }
    assert res["default"]["size"] == 24 and res["default"]["position"] == "bottom"
