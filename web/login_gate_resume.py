"""login_gate resume 服务端强校验（第14期 Phase 4 / I-03 I-11 I-14）。

计划 §5.3 / §7 Phase 4:resume checkpoint=login_gate 时,服务端必须从
**checkpoint/persisted gate record 读权威** required_platforms / gate_nonce /
schema,不能信任前端。校验失败返回结构化错误码(API 层映射 422/409),
checkpoint 不可读映射到 503,且必须在启动 drive 之前完成。

本模块纯函数,便于单测;不 import FastAPI/config 副作用。
"""
from __future__ import annotations

from typing import Any

from nodes.storyline.node_login_gate import (
    CHECKPOINT,
    validate_resume_value,
)

# HTTP 语义映射(API 层据此选 status_code)
HTTP_BAD_REQUEST = 422   # 载荷 schema/字段错误
HTTP_STALE = 409         # nonce/状态/时效不匹配(客户端需重载 gates)
HTTP_UNAVAILABLE = 503   # checkpoint 不可读


def _extract_manifest(pending_gates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """从挂起关卡中找 login_gate 的权威 manifest。

    兼容两种形态：
      - API 实际传入的 ``build_gate_view`` 输出（字段在顶层，已白名单清洗）；
      - 原始 interrupt item（字段在 ``payload`` 子字典，单测/直接调用用）。
    绝不接受前端传入的 manifest —— 只从服务端 checkpoint 派生的数据取。
    """
    for gate in pending_gates or []:
        if not isinstance(gate, dict):
            continue
        cp = str(gate.get("checkpoint") or "")
        payload = gate.get("payload") if isinstance(gate.get("payload"), dict) else {}
        if cp == CHECKPOINT or str(payload.get("checkpoint") or "") == CHECKPOINT:
            manifest = dict(gate)
            if payload:
                manifest.update(payload)  # payload 权威字段覆盖展示层
            return manifest
    return None


def validate_login_gate_resume(
    *, value: Any, checkpoint: str | None, pending_gates: list[dict[str, Any]]
) -> tuple[int | None, str]:
    """返回 (http_status|None, 错误码)。None 表示通过。

    - checkpoint 不是 login_gate → 不归本函数处理(None, "");
    - 找不到挂起的 login_gate → 409 gate_not_pending;
    - 载荷 schema 错误 → 422 + 具体错误码;
    - nonce 不匹配 → 409 BAD_NONCE(客户端重载后重试)。
    """
    if str(checkpoint or "") != CHECKPOINT:
        return None, ""
    manifest = _extract_manifest(pending_gates)
    if manifest is None:
        return HTTP_STALE, "gate_not_pending"
    err = validate_resume_value(value, manifest=manifest)
    if err is None:
        return None, ""
    # nonce/关卡身份类错误属过期(需重载 gates),其余属请求 schema 错误。
    if err in ("BAD_NONCE", "BAD_GATE_ID", "BAD_CHECKPOINT"):
        return HTTP_STALE, err
    return HTTP_BAD_REQUEST, err


__all__ = [
    "HTTP_BAD_REQUEST", "HTTP_STALE", "HTTP_UNAVAILABLE",
    "validate_login_gate_resume",
]
