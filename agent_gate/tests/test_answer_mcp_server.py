"""answer-only MCP 入口与 scaffold 生成路径测试。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent

from agent_gate import answer_mcp_server, lease, runner, service
from agent_gate.mailbox import Mailbox
from agent_gate.protocol import utc_now
from agent_gate.scaffold import (
    ANSWER_ONLY_RULES_TEXT,
    RULES_TEXT,
    build_mcp_json,
    init_project,
)

GRAPH = "toy_graph:build_graph"
FIXED = "web-thread-1"
TASK_ID = "t_0123456789abcdef"


def _payload(blocks) -> dict:
    if isinstance(blocks, dict):
        return blocks
    if isinstance(blocks, tuple):
        blocks = blocks[0]
    texts = [block.text for block in blocks if isinstance(block, TextContent)]
    assert texts
    return json.loads(texts[0])


def test_stdio_tool_list_has_only_three_answer_tools(tmp_path):
    async def go():
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m", "agent_gate.answer_mcp_server",
                "--outputs-root", str(tmp_path / "outputs"),
                "--graph-factory", GRAPH,
                "--fixed-thread-id", FIXED,
            ],
            env=dict(os.environ, PYTHONUTF8="1"),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return {tool.name for tool in (await session.list_tools()).tools}

    assert asyncio.run(go()) == {"gate_next_tasks", "gate_get_task", "gate_submit_result"}


def test_fixed_thread_mismatch_is_rejected_before_service(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("thread_id 不匹配时不应访问 service")

    monkeypatch.setattr(service, "wait_for_work", unexpected)
    monkeypatch.setattr(service, "get_task", unexpected)
    monkeypatch.setattr(service, "submit_result", unexpected)
    outputs = tmp_path / "outputs"
    mcp = answer_mcp_server.build_answer_only_server(outputs, GRAPH, FIXED)

    async def go():
        for thread_id in ("other-thread", "../other-thread"):
            for name, args in (
                ("gate_next_tasks", {"thread_id": thread_id}),
                ("gate_get_task", {"thread_id": thread_id, "task_id": TASK_ID}),
                ("gate_submit_result", {"thread_id": thread_id, "task_id": TASK_ID, "answer": "x"}),
            ):
                res = await mcp.call_tool(name, args)
                assert _payload(res)["code"] == "thread_id_mismatch"

    asyncio.run(go())
    assert not (outputs / "other-thread").exists()
    assert not (tmp_path / "other-thread").exists()


def test_answer_tools_reuse_service_and_image_packing(tmp_path, monkeypatch):
    outputs = tmp_path / "outputs"
    mb = Mailbox(runner.gate_root(outputs, FIXED))
    frame = mb.frames_dir(TASK_ID) / "frame.jpg"
    frame.parent.mkdir(parents=True, exist_ok=True)
    frame.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII="
    ))
    mb.write_status({
        "thread_id": FIXED,
        "state": "running",
        "started_at": utc_now(),
        "heartbeat_at": utc_now(),
        "interrupts": [],
        "error": None,
    })
    mb.write_task({
        "task_id": TASK_ID,
        "node": "caption",
        "answer_format": "json",
        "system_prompt": "你是画面审核员",
        "user_prompt": "描述画面",
        "json_schema": {
            "type": "object",
            "properties": {"caption": {"type": "string"}},
            "required": ["caption"],
        },
        "frames": [str(frame)],
        "notes": [],
    })
    monkeypatch.setattr(lease, "require_operator", lambda mb, operator=None: {"ok": True})
    mcp = answer_mcp_server.build_answer_only_server(outputs, GRAPH, FIXED)

    async def go():
        nxt = await mcp.call_tool("gate_next_tasks", {"thread_id": FIXED, "limit": 1})
        head = _payload(nxt)
        assert head["next_action"] == "answer_tasks"
        assert head["tasks"][0]["task_id"] == TASK_ID
        assert head["tasks"][0]["images"] == {"shown": 1, "total": 1}
        assert len([block for block in nxt if isinstance(block, ImageContent)]) == 1

        one = await mcp.call_tool("gate_get_task", {"thread_id": FIXED, "task_id": TASK_ID})
        assert _payload(one)["user_prompt"] == "描述画面"

        submitted = await mcp.call_tool("gate_submit_result", {
            "thread_id": FIXED,
            "task_id": TASK_ID,
            "answer": json.dumps({"caption": "测试画面"}, ensure_ascii=False),
        })
        assert _payload(submitted) == {"ok": True}

    asyncio.run(go())
    assert mb.read_result(TASK_ID)["answer"] == {"caption": "测试画面"}


def test_main_cli_fixed_thread_overrides_env(monkeypatch, tmp_path):
    server = Mock()
    build = Mock(return_value=server)
    monkeypatch.setattr(answer_mcp_server, "build_answer_only_server", build)
    monkeypatch.setenv("AGENT_GATE_FIXED_THREAD_ID", "env-thread")
    answer_mcp_server.main([
        "--outputs-root", str(tmp_path / "outputs"),
        "--graph-factory", GRAPH,
        "--fixed-thread-id", FIXED,
    ])
    build.assert_called_once_with(str(tmp_path / "outputs"), GRAPH, FIXED)
    server.run.assert_called_once_with(transport="stdio")


def test_main_reads_fixed_thread_and_paths_from_env(monkeypatch, tmp_path):
    server = Mock()
    build = Mock(return_value=server)
    monkeypatch.setattr(answer_mcp_server, "build_answer_only_server", build)
    monkeypatch.setenv("AGENT_GATE_FIXED_THREAD_ID", FIXED)
    monkeypatch.setenv("AGENT_GATE_OUTPUTS", str(tmp_path / "outputs"))
    monkeypatch.setenv("AGENT_GATE_GRAPH", GRAPH)
    answer_mcp_server.main([])
    build.assert_called_once_with(str(tmp_path / "outputs"), GRAPH, FIXED)
    server.run.assert_called_once_with(transport="stdio")


@pytest.mark.parametrize("fixed", [None, "../bad"])
def test_main_requires_a_valid_fixed_thread(monkeypatch, capsys, fixed):
    build = Mock()
    monkeypatch.setattr(answer_mcp_server, "build_answer_only_server", build)
    if fixed is None:
        monkeypatch.delenv("AGENT_GATE_FIXED_THREAD_ID", raising=False)
    else:
        monkeypatch.setenv("AGENT_GATE_FIXED_THREAD_ID", fixed)
    with pytest.raises(SystemExit) as exc:
        answer_mcp_server.main([])
    assert exc.value.code == 2
    assert "fixed-thread-id" in capsys.readouterr().err
    build.assert_not_called()


def test_scaffold_answer_only_config_and_rules(tmp_path):
    project = tmp_path / "ops"
    res = init_project(
        project_dir=project,
        repo_root=tmp_path / "repo",
        outputs_root=tmp_path / "outputs",
        graph_factory=GRAPH,
        python=sys.executable,
        answer_only=True,
        fixed_thread_id=FIXED,
    )
    assert res["skipped"] == [] and len(res["written"]) == 6
    srv = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["video-agent"]
    assert srv["args"][:2] == ["-m", "agent_gate.answer_mcp_server"]
    assert srv["args"][srv["args"].index("--fixed-thread-id") + 1] == FIXED
    assert srv["env"]["AGENT_GATE_FIXED_THREAD_ID"] == FIXED
    assert "--with-human-tool" not in srv["args"]

    expected = ANSWER_ONLY_RULES_TEXT.replace("{fixed_thread_id}", FIXED)
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == expected
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == expected
    for name in ("gate_next_tasks", "gate_get_task", "gate_submit_result"):
        assert f"`{name}" in expected
    for name in ("run_start", "run_status", "gate_submit_batch", "human_resume"):
        assert name not in expected


def test_scaffold_default_config_is_unchanged(tmp_path):
    srv = build_mcp_json(
        python=sys.executable,
        repo_root=tmp_path / "repo",
        outputs_root=tmp_path / "outputs",
        graph_factory=GRAPH,
    )["mcpServers"]["video-agent"]
    assert srv["args"] == [
        "-m", "agent_gate.mcp_server",
        "--outputs-root", (tmp_path / "outputs").resolve().as_posix(),
        "--graph-factory", GRAPH,
    ]
    assert "AGENT_GATE_FIXED_THREAD_ID" not in srv["env"]
    assert RULES_TEXT != ANSWER_ONLY_RULES_TEXT


@pytest.mark.parametrize("kwargs", [
    {"answer_only": True},
    {"answer_only": True, "fixed_thread_id": FIXED, "with_human_tool": True},
    {"fixed_thread_id": FIXED},
    {"answer_only": True, "fixed_thread_id": "../bad"},
])
def test_scaffold_rejects_invalid_answer_only_options(tmp_path, kwargs):
    with pytest.raises(ValueError):
        init_project(
            project_dir=tmp_path / "ops",
            repo_root=tmp_path / "repo",
            outputs_root=tmp_path / "outputs",
            graph_factory=GRAPH,
            **kwargs,
        )
    assert not (tmp_path / "ops").exists()
