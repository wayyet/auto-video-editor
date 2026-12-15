"""脱敏诊断摘要 —— 供 LLM trace 与 Agent Gate 事件共用。

第15期 阶段 2/4:调用异常与 Agent 会话 stderr 写入 trace / events /
drive_result / UI 之前,一律走本模块的白名单式截断与脱敏,防止 API key、
token、DSN 密码、用户目录或完整命令行外泄。

放在 ``agent_gate`` 下而不是 ``storyline_capabilities.vlm_client`` 内,是因为
``agent_gate/fixtures/storyline_capabilities/`` 会在 agent_gate 测试与 toy graph
worker 里影子覆盖同名包;观测工具必须位于不会被影子覆盖的中立模块。
"""
from __future__ import annotations

import re

#: 摘要最大长度(脱敏后再截断)。
ERROR_DETAIL_LIMIT = 300

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization|bearer|dsn)"
    r"(\s*[=:]\s*)([^\s,;'\"]+)"
)
_DSN_PASSWORD = re.compile(r"(://[^:/\s]+:)([^@\s/]+)(@)")
_USER_DIR = re.compile(r"(?i)([A-Za-z]:\\Users\\|/Users/|/home/)([^\\/\s]+)")


def redact_error_detail(text: str, *, limit: int = ERROR_DETAIL_LIMIT) -> str:
    """截断并脱敏异常/stderr 摘要(敏感片段打码,不使用黑名单穷举)。"""
    s = str(text or "")
    s = _DSN_PASSWORD.sub(r"\1***\3", s)
    s = _SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}***", s)
    s = _USER_DIR.sub(lambda m: f"{m.group(1)}***", s)
    return s[:limit]


__all__ = ["ERROR_DETAIL_LIMIT", "redact_error_detail"]
