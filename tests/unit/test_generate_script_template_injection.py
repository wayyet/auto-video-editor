"""generate_script 模板注入单测(2026-11-12 noop 治理阶段1,设计文档 §1.3)。

覆盖:
- 能力层:模板正文真实进入 user prompt(验收标准)、trace 注入证据、
  空模板占位语、注入纪律文案;
- 节点层:模板 artifact 读取与 template_ref 组装(applied/reason)、
  artifact 缺失/状态异常降级、script.json 可追溯;
- 2026-12-20 第16期(文档 9.3 序号 1/6/19):成片目标时长下传、已删除的
  ``custom_script`` 读取不再生效、预留用户要求键不再参与回退。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from config import DEFAULT_TARGET_DURATION_MS
import nodes.storyline.node_generate_script as gs_node_mod
from storyline_capabilities.generate_script import generate_script
from storyline_capabilities.prompts import (
    load_prompt,
    render_prompt,
    unresolved_placeholders,
)

_REPLY = json.dumps(
    {
        "group_scripts": [
            {"group_id": "group_0001", "raw_text": "今天的咖啡有点甜。", "summary": "咖啡店"}
        ]
    },
    ensure_ascii=False,
)


class _CaptureClient:
    """记录 chat kwargs 的最小 client(chat_json_with_trace 只用 chat)。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.call_count = 0

    def chat(self, **kw: object) -> str:
        self.call_count += 1
        self.calls.append(dict(kw))
        return _REPLY


_GROUPS = [{"group_id": "group_0001", "theme": "咖啡店日常", "clips": []}]


# ---------------------------------------------------------------------------
# 能力层:正文进 prompt + 证据
# ---------------------------------------------------------------------------
def test_template_content_enters_user_prompt_with_trace_evidence() -> None:
    client = _CaptureClient()
    result = generate_script(
        groups=_GROUPS,
        script_template="【旅行叙事模板】开头-期待;结尾-带走什么。",
        client=client,
    )
    user_prompt = client.calls[0]["user_prompt"]
    assert "【旅行叙事模板】" in user_prompt, "模板正文必须真实进入 LLM 请求"
    assert "不是事实来源" in user_prompt, "注入纪律必须随模板块出现"
    assert result["llm_trace"]["script_template_injected"] is True


def test_no_template_placeholder_and_flag_false() -> None:
    client = _CaptureClient()
    generate_script(groups=_GROUPS, script_template="", client=client)
    user_prompt = client.calls[0]["user_prompt"]
    assert "没有注入模板" in user_prompt  # zh 占位语,模板块不悬空
    # trace 由 chat_json_with_trace 产生,injected 标志为 False
    # (经 result.llm_trace 透传)
    result = generate_script(groups=_GROUPS, script_template="", client=client)
    assert result["llm_trace"]["script_template_injected"] is False


def test_template_discipline_in_system_prompt() -> None:
    """system prompt 的 [script_template] 纪律段存在(zh 模板已更新)。"""
    client = _CaptureClient()
    generate_script(groups=_GROUPS, script_template="任意正文", client=client)
    sys_prompt = client.calls[0]["system_prompt"]
    assert "[script_template]" in sys_prompt
    assert "严禁把模板中出现的人名" in sys_prompt


# ---------------------------------------------------------------------------
# 2026-12-20 第16期(文档 9.3 序号 3/4/5):② 提示词自身的表述对齐
# ---------------------------------------------------------------------------
_SEGMENT_NAMES = (
    "[user_request]",
    "[style]",
    "[overall]",
    "[group_infos]",
    "[web_research]",
    "[script_template]",
)


def test_system_and_user_prompts_use_same_segment_names() -> None:
    """user 模板各段带 system 的方括号段名(模型不必自行对应),且占位符全部可渲染。"""
    for lang in ("zh", "en"):
        client = _CaptureClient()
        generate_script(groups=_GROUPS, lang=lang, client=client)
        user_prompt = client.calls[0]["user_prompt"]
        for name in _SEGMENT_NAMES:
            assert name in user_prompt, (lang, name)
        rendered = render_prompt(
            "generate_script",
            "user",
            lang=lang,
            user_request="u",
            overall="o",
            groups="g",
            web_research="w",
            script_template="t",
        )
        assert unresolved_placeholders(rendered) == []


def test_input_count_wording_and_duration_field_match_code() -> None:
    """「N 部分」与实际列出的 6 项一致;提示词不再出现代码不读取的 duration 字段。"""
    zh = load_prompt("generate_script", "system", lang="zh")
    en = load_prompt("generate_script", "system", lang="en")
    assert "输入数据包含六部分" in zh and "三部分" not in zh
    assert "consists of six parts" in en and "four parts" not in en
    # 实际列出的条目数(1.~6.)确为 6
    for text in (zh, en):
        listed = [ln for ln in text.splitlines() if re.match(r"^\d\. \*\*\[", ln)]
        assert len(listed) == 6
    assert "duration" not in zh
    assert "duration" not in en


# ---------------------------------------------------------------------------
# 节点层:artifact 读取 + template_ref
# ---------------------------------------------------------------------------
def _write_template_plan(tmp_path: Path, doc: dict) -> str:
    out = tmp_path / "outputs" / "storyline"
    out.mkdir(parents=True, exist_ok=True)
    p = out / "script_template_plan.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _base_state(tmp_path: Path, **over: object) -> dict:
    out_root = tmp_path / "outputs"
    (out_root / "storyline").mkdir(parents=True, exist_ok=True)
    groups_path = out_root / "storyline" / "groups.json"
    groups_path.write_text(
        json.dumps({"groups": _GROUPS}, ensure_ascii=False), encoding="utf-8"
    )
    st: dict = {
        "session_id": "gs-test",
        "status_log": [],
        "error_log": [],
        "storyline_outputs_root": str(out_root),
        "storyline_groups_artifact": str(groups_path),
        "storyline_targets": {"script_request": "日常记录"},
    }
    st.update(over)
    return st


@pytest.fixture()
def capture_capability(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """patch 节点模块里 import 进来的 generate_script 绑定(patch 使用方)。"""
    captured: list[dict] = []

    def fake_generate_script(**kw: object) -> dict:
        captured.append(dict(kw))
        return {
            "group_scripts": [
                {
                    "group_id": "group_0001",
                    "narration": "旁白",
                    "summary": "摘要",
                    "lang": "zh",
                    "voiceover_style": "storyteller",
                    "captions": [],
                }
            ],
            "lang": "zh",
            "voiceover_style": "storyteller",
            "llm_trace": {"ok": True, "script_template_injected": bool(kw.get("script_template"))},
        }

    monkeypatch.setattr(gs_node_mod, "generate_script", fake_generate_script)
    return captured


def test_node_injects_template_and_writes_template_ref(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    plan = _write_template_plan(
        tmp_path,
        {
            "status": "ok",
            "template_id": "travel_story_zh_v1",
            "template_version": 1,
            "content_sha256": "a" * 64,
            "selected_template_content": "【模板正文】风格参考 {curly} 片段",
        },
    )
    st = _base_state(tmp_path, storyline_script_template_artifact=plan)
    out = gs_node_mod.storyline_generate_script_node(st)
    assert capture_capability, "能力层应被调用"
    assert capture_capability[0]["script_template"] == "【模板正文】风格参考 (curly) 片段"

    script = json.loads(Path(out["storyline_script_artifact"]).read_text(encoding="utf-8"))
    assert script["template_ref"] == {
        "template_id": "travel_story_zh_v1",
        "version": 1,
        "content_sha256": "a" * 64,
        "applied": True,
        "reason": None,
    }
    trace = json.loads(
        Path(Path(out["storyline_script_artifact"]).parent / "script_llm_trace.json").read_text(
            encoding="utf-8"
        )
    )
    assert trace["template_ref"]["applied"] is True


def test_node_ignores_removed_custom_script_key(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    """2026-12-20(文档 9.3 序号 6):``custom_script`` 全仓库无写入方,读取分支已删 ——
    state 里即使残留该键也不再生效,模板照常注入。"""
    plan = _write_template_plan(
        tmp_path,
        {
            "status": "ok",
            "template_id": "t_v1",
            "template_version": 1,
            "content_sha256": "a" * 64,
            "selected_template_content": "模板正文",
        },
    )
    st = _base_state(
        tmp_path, storyline_script_template_artifact=plan, custom_script="手写文案"
    )
    out = gs_node_mod.storyline_generate_script_node(st)
    assert capture_capability[0]["script_template"] == "模板正文"  # 照常注入
    script = json.loads(Path(out["storyline_script_artifact"]).read_text(encoding="utf-8"))
    assert script["template_ref"]["applied"] is True
    assert script["template_ref"]["reason"] is None


def test_node_passes_target_duration_ms_to_capability(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    """2026-12-20(文档 9.3 序号 1):每组 script_chars_budget 按成片目标总时长均摊,
    节点层把 ``storyline_targets.target_duration_ms`` 下传给能力层。"""
    gs_node_mod.storyline_generate_script_node(
        _base_state(
            tmp_path,
            storyline_targets={"script_request": "日常记录", "target_duration_ms": 60000},
        )
    )
    assert capture_capability[0]["target_duration_ms"] == 60000
    # 缺省 → config.DEFAULT_TARGET_DURATION_MS(与 qa_gate / 时间线规划同口径)
    gs_node_mod.storyline_generate_script_node(_base_state(tmp_path))
    assert capture_capability[1]["target_duration_ms"] == DEFAULT_TARGET_DURATION_MS


def test_node_user_request_ignores_reserved_keys(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    """2026-12-20(文档 9.3 序号 19):``style_request`` 等专用键无写入方,不再参与回退。"""
    gs_node_mod.storyline_generate_script_node(
        _base_state(tmp_path, storyline_targets={"style_request": "文艺抒情"})
    )
    assert capture_capability[0]["user_request"] == ""
    gs_node_mod.storyline_generate_script_node(
        _base_state(
            tmp_path,
            storyline_targets={"script_request": "日常记录", "user_request": "同值"},
        )
    )
    assert capture_capability[1]["user_request"] == "日常记录"


def test_node_without_template_artifact_degrades(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    """旧 checkpoint / 模板节点未产出 → reason=no_artifact,文案照常生成。"""
    st = _base_state(tmp_path)
    out = gs_node_mod.storyline_generate_script_node(st)
    assert capture_capability[0]["script_template"] == ""
    script = json.loads(Path(out["storyline_script_artifact"]).read_text(encoding="utf-8"))
    assert script["template_ref"] == {
        "template_id": None,
        "version": None,
        "content_sha256": None,
        "applied": False,
        "reason": "no_artifact",
    }


def test_node_non_ok_status_records_reason(
    tmp_path: Path, capture_capability: list[dict]
) -> None:
    plan = _write_template_plan(tmp_path, {"status": "no_match", "fallback_reason": "无候选"})
    st = _base_state(tmp_path, storyline_script_template_artifact=plan)
    out = gs_node_mod.storyline_generate_script_node(st)
    script = json.loads(Path(out["storyline_script_artifact"]).read_text(encoding="utf-8"))
    assert script["template_ref"]["applied"] is False
    assert script["template_ref"]["reason"] == "status=no_match"
