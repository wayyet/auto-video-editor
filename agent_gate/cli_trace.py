"""CLI 调用端到端分段追踪（复核修复阶段 3.3）。

设计约束（决定实现方式，勿轻易改动）：
- **不改变 cli_client 任何现有方法签名**：调用方/测试大量 monkeypatch
  ``_run(cmd, stdin, cwd)``、``_invoke(sys, prompt, images, schema, tmp)``，
  改签名会一次性打破所有桩。故用 contextvars 传播当前调用的 trace。
- **脱敏**：只输出白名单字段，prompt / token / 环境变量值 / 认证内容一律不写；
  ``sanitized_error`` 做有限截断 + token/Bearer 遮蔽。
- **默认关闭**：只有设置 ``AGENT_GATE_CLI_TRACE_FILE`` 才写 JSONL，不影响现有行为。

上层贯穿方式：
    from agent_gate.cli_trace import CallTrace, bind_call_context
    # chat() 入口自动创建 CallTrace；翻译节点可在调用前绑定上下文：
    bind_call_context(workflow_thread_id=thread_id, node_name="storyline_search_web_topic_en")
    # 之后可从 current_trace().call_id 取关联 ID 写进自己的事件日志。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

_TRACE: contextvars.ContextVar[Optional["CallTrace"]] = contextvars.ContextVar(
    "agent_gate_cli_trace", default=None
)


def current_trace() -> Optional["CallTrace"]:
    """返回当前调用链的 trace（无则 None）。"""
    return _TRACE.get()


def set_trace(trace: Optional["CallTrace"]):
    """设置 trace，返回 token 供 reset_trace 使用。"""
    return _TRACE.set(trace)


def reset_trace(token) -> None:
    _TRACE.reset(token)


def bind_call_context(*, workflow_thread_id: str = "", node_name: str = "") -> None:
    """由上层（工作流节点）绑定关联字段；无 trace 时静默忽略。"""
    trace = _TRACE.get()
    if trace is None:
        return
    if workflow_thread_id:
        trace.workflow_thread_id = workflow_thread_id
    if node_name:
        trace.node_name = node_name


_SCRUB_PATTERNS = (
    re.compile(r"(?i)(?P<prefix>bearer\s+)[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(?P<key>token|password|secret|api[_-]?key)"
               r"(?P<sep>[\"'\s:=]{1,4})[A-Za-z0-9._\-]{8,}"),
)


def _scrub(text: str, limit: int = 300) -> str:
    """错误文本脱敏摘要：遮蔽凭据样式串 + 有限截断。"""
    if not text:
        return ""
    for pattern in _SCRUB_PATTERNS:
        def repl(m: "re.Match[str]") -> str:
            prefix = m.groupdict().get("prefix") or ""
            key = m.groupdict().get("key") or ""
            sep = m.groupdict().get("sep") or ""
            return (prefix or key + sep) + "<redacted>"
        text = pattern.sub(repl, text)
    return text[:limit]


@dataclass
class _AttemptTiming:
    attempt: int
    lock_wait_ms: float = 0.0
    spawn_ms: float = 0.0
    process_ms: float = 0.0
    cleanup_ms: float = 0.0
    pid: int = 0
    parent_pid: int = 0
    descendant_pids: list[int] = field(default_factory=list)
    exit_code: Optional[int] = None
    backend_status: str = ""
    cleanup_error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "lock_wait_ms": round(self.lock_wait_ms, 1),
            "spawn_ms": round(self.spawn_ms, 1),
            "process_ms": round(self.process_ms, 1),
            "cleanup_ms": round(self.cleanup_ms, 1),
            "pid": self.pid,
            "parent_pid": self.parent_pid,
            "descendant_pids": sorted(set(self.descendant_pids)),
            "exit_code": self.exit_code,
            "backend_status": self.backend_status,
            "cleanup_error": _scrub(self.cleanup_error),
        }


@dataclass
class CallTrace:
    """一次 ``chat()`` 逻辑调用的分段记录；attempt 区分内部重试。

    顶层字段镜像最后一次 attempt 的取值，``attempts`` 保留每次完整记录，
    便于排查「哪一次 attempt 卡在哪一层」。
    """

    call_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    backend: str = ""
    workflow_thread_id: str = ""
    node_name: str = ""
    attempt: int = 0
    max_attempts: int = 0
    started_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    ended_at_ms: int = 0
    timeout_budget_ms: float = 0.0
    timeout_stage: str = ""
    backend_status: str = ""
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    sanitized_error: str = ""
    attempts: list[_AttemptTiming] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def event(self, name: str, **fields: Any) -> None:
        rec: dict[str, Any] = {
            "at_ms": int(time.time() * 1000),
            "call_id": self.call_id,
            "event": name,
        }
        rec.update({k: v for k, v in fields.items() if v not in (None, "", 0)})
        self.events.append(rec)

    def begin_attempt(self, attempt: int) -> _AttemptTiming:
        rec = _AttemptTiming(attempt=attempt)
        self.attempt = attempt
        self.attempts.append(rec)
        return rec

    @property
    def last_attempt(self) -> Optional[_AttemptTiming]:
        return self.attempts[-1] if self.attempts else None

    def to_record(self) -> dict[str, Any]:
        """白名单序列化；任何新字段必须显式加入此处。"""
        last = self.last_attempt
        return {
            "schema": "agent_gate.cli.call.v1",
            "call_id": self.call_id,
            "backend": self.backend,
            "workflow_thread_id": self.workflow_thread_id,
            "node_name": self.node_name,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "started_at_ms": self.started_at_ms,
            "ended_at_ms": self.ended_at_ms,
            "duration_ms": (self.ended_at_ms - self.started_at_ms) if self.ended_at_ms else 0,
            "lock_wait_ms": round(last.lock_wait_ms, 1) if last else 0.0,
            "spawn_ms": round(last.spawn_ms, 1) if last else 0.0,
            "process_ms": round(last.process_ms, 1) if last else 0.0,
            "cleanup_ms": round(last.cleanup_ms, 1) if last else 0.0,
            "pid": last.pid if last else 0,
            "parent_pid": last.parent_pid if last else 0,
            "descendant_pids": sorted(set(last.descendant_pids)) if last else [],
            "exit_code": last.exit_code if last else None,
            "backend_status": self.backend_status or (last.backend_status if last else ""),
            "timeout_budget_ms": round(self.timeout_budget_ms, 1),
            "timeout_stage": self.timeout_stage,
            "stdout_bytes": self.stdout_bytes,
            "stderr_bytes": self.stderr_bytes,
            "sanitized_error": _scrub(self.sanitized_error),
            "cleanup_error": _scrub(last.cleanup_error) if last else "",
            "attempts": [a.as_dict() for a in self.attempts],
            "events": self.events,
        }

    def emit(self) -> None:
        """可选 JSONL 落盘；日志写入失败绝不阻断业务调用。"""
        target = os.environ.get("AGENT_GATE_CLI_TRACE_FILE", "").strip()
        if not target:
            return
        self.ended_at_ms = self.ended_at_ms or int(time.time() * 1000)
        try:
            path = Path(target)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(self.to_record(), ensure_ascii=False) + "\n")
        except OSError:
            pass
