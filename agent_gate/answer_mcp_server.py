"""只答题的 video-agent MCP 服务(stdio)。

链路 B 的操作员只能领取、读取和提交当前固定 thread 的任务。本入口不注册
启动/恢复运行、状态查询、批量提交或人工放行工具,并在调用业务层之前拒绝
其他 thread_id。stdout 只用于 MCP 协议,日志走 stderr。

启动:python -m agent_gate.answer_mcp_server --outputs-root outputs \\
    --graph-factory graph:build_graph --fixed-thread-id web-thread-1
固定 thread 也可由 AGENT_GATE_FIXED_THREAD_ID 提供(CLI 参数优先)。
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from agent_gate import lease, runner, service
from agent_gate.mailbox import Mailbox
from agent_gate.safety import UnsafeIdentifier, UnsafePath, safe_thread_id

FIXED_THREAD_ID_ENV = "AGENT_GATE_FIXED_THREAD_ID"
MAX_WAIT_S = 90.0
MAX_IMAGES = 12


def build_answer_only_server(
    outputs_root: Path | str,
    graph_factory: str,
    fixed_thread_id: str,
) -> FastMCP:
    """构建只绑定一个 thread 的答题服务。

    ``graph_factory`` 仅为与完整 MCP 入口及 scaffold 配置保持同一启动契约;
    本入口不会加载图或启动 worker。
    """
    del graph_factory
    safe_thread_id(fixed_thread_id)
    mb = Mailbox(runner.gate_root(outputs_root, fixed_thread_id))
    mcp = FastMCP("video-agent-answer-only")
    atexit.register(lease.release_owned_leases)

    def mismatch() -> dict[str, Any]:
        return {
            "ok": False,
            "code": "thread_id_mismatch",
            "message": "thread_id 不匹配:本操作员只能处理服务端固定的 thread。",
        }

    def allowed(thread_id: str) -> bool:
        # 必须先校验归属,再触碰 service / Mailbox;不得根据传入值查询其他信箱。
        return thread_id == fixed_thread_id

    def mismatch_blocks() -> list[Any]:
        return [json.dumps(mismatch(), ensure_ascii=False)]

    def image_blocks(pairs: list[tuple[str, str]]) -> list[Any]:
        out: list[Any] = []
        for tid, path in pairs:
            out.append(f"[任务 {tid} 的画面帧:{Path(path).name}]")
            out.append(Image(path=path))
        return out

    @mcp.tool(structured_output=False)
    def gate_next_tasks(thread_id: str, wait_s: float = 0.0, limit: int = 3) -> list[Any]:
        """取固定 thread 的待办任务(含画面帧)。没有任务时最多等 wait_s 秒(上限 90)。"""
        if not allowed(thread_id):
            return mismatch_blocks()
        res = service.wait_for_work(
            mb,
            thread_id=fixed_thread_id,
            wait_s=min(max(wait_s, 0.0), MAX_WAIT_S),
            limit=limit,
            operator=lease.owner_id(),
        )
        res["tasks"], res["deferred_tasks"], pairs = service.pack_for_images(res["tasks"], MAX_IMAGES)
        return [json.dumps(res, ensure_ascii=False, indent=2), *image_blocks(pairs)]

    @mcp.tool(structured_output=False)
    def gate_get_task(thread_id: str, task_id: str) -> list[Any]:
        """取固定 thread 中单个任务的完整内容(prompt 不截断)。"""
        if not allowed(thread_id):
            return mismatch_blocks()
        view = service.get_task(mb, task_id)
        if view is None:
            return [json.dumps({"ok": False, "code": "unknown_task"}, ensure_ascii=False)]
        _, _, pairs = service.pack_for_images([view], MAX_IMAGES)
        return [json.dumps(view, ensure_ascii=False, indent=2), *image_blocks(pairs)]

    @mcp.tool()
    def gate_submit_result(thread_id: str, task_id: str, answer: str) -> dict[str, Any]:
        """提交固定 thread 中一个任务的答案;JSON 任务的 answer 必须是 JSON 字符串。"""
        if not allowed(thread_id):
            return mismatch()
        return service.submit_result(mb, task_id, answer, operator=lease.owner_id())

    return mcp


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="agent_gate.answer_mcp_server")
    ap.add_argument("--outputs-root", default=os.environ.get("AGENT_GATE_OUTPUTS", "outputs"))
    ap.add_argument("--graph-factory", default=os.environ.get("AGENT_GATE_GRAPH", "graph:build_graph"))
    ap.add_argument("--fixed-thread-id", default=os.environ.get(FIXED_THREAD_ID_ENV))
    a = ap.parse_args(argv)
    if not a.fixed_thread_id:
        ap.error(f"必须提供 --fixed-thread-id 或环境变量 {FIXED_THREAD_ID_ENV}")
    try:
        safe_thread_id(a.fixed_thread_id)
    except (UnsafeIdentifier, UnsafePath):
        ap.error("--fixed-thread-id 不合法")
    build_answer_only_server(a.outputs_root, a.graph_factory, a.fixed_thread_id).run(transport="stdio")


if __name__ == "__main__":
    main()
