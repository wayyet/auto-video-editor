"""login_gate resume 服务端强校验(第14期 Rev.2 / I-03 I-11 I-14)。

修订版 §4.6:resume checkpoint=login_gate 时,服务端必须从**checkpoint/pending
gate** 读权威 required_platforms / gate_nonce / schema,不能信任前端。动作白名单
先校验,再按 action 分支 schema 校验(confirm 五项全 true;retry_*/cancel 最小载荷)。
校验失败在启动 drive 前完成,422(schema)/409(nonce 或 gate 状态)/503(checkpoint)。

本模块纯函数,便于单测;不 import FastAPI/config 副作用。
"""
from __future__ import annotations

from typing import Any

from nodes.storyline.node_login_gate import (
    ACTION_CANCEL,
    CHECKPOINT,
    VALID_ACTIONS,
    normalize_operator_label,
    validate_resume_value,
)

# HTTP 语义映射(API 层据此选 status_code)
HTTP_BAD_REQUEST = 422   # 载荷 schema/字段错误
HTTP_STALE = 409         # nonce/状态/时效不匹配(客户端需重载 gates)
HTTP_UNAVAILABLE = 503   # checkpoint 不可读

# nonce/关卡身份类错误 → 409(需重载 gates);其余 → 422(schema)
_STALE_CODES = frozenset({
    "BAD_NONCE", "BAD_GATE_ID", "BAD_CHECKPOINT", "gate_not_pending", "GATE_NONCE_STALE",
})


def _extract_manifest(pending_gates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """从挂起关卡中找 login_gate 的权威 manifest。

    兼容两种形态:
      - API 实际传入的 ``build_gate_view`` 输出(字段在顶层,已白名单清洗);
      - 原始 interrupt item(字段在 ``payload`` 子字典,单测/直接调用用)。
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


def _extract_allowed_actions(manifest: dict[str, Any]) -> list[str] | None:
    """从服务端 manifest 取本次可用的动作白名单。

    P0-07:``available_actions`` **存在即为权威**,空数组表示"当前无可用动作",
    不得回退为默认授权;只有字段整体缺失(极老的 checkpoint)才返回 None,
    由节点侧默认授权语义兜底。
    """
    raw = manifest.get("available_actions")
    if isinstance(raw, list):
        return [str(a) for a in raw if isinstance(a, str) and a in VALID_ACTIONS]
    return None


def validate_login_gate_resume(
    *, value: Any, checkpoint: str | None, pending_gates: list[dict[str, Any]]
) -> tuple[int | None, str]:
    """返回 (http_status|None, 错误码)。None 表示通过。

    - checkpoint 不是 login_gate → 不归本函数处理(None, "");
    - 找不到挂起的 login_gate → 409 gate_not_pending;
    - 未知 action → 422 UNKNOWN_ACTION;
    - action 不在服务端 available_actions 白名单 → 422 ACTION_NOT_ALLOWED;
    - 载荷 schema 错误 → 422 + 具体错误码;
    - nonce/关卡身份类错误 → 409(客户端重载后重试)。
    """
    if str(checkpoint or "") != CHECKPOINT:
        return None, ""
    manifest = _extract_manifest(pending_gates)
    if manifest is None:
        return HTTP_STALE, "gate_not_pending"

    action = str(value.get("action", "confirm")) if isinstance(value, dict) else ""
    if action and action not in VALID_ACTIONS:
        return HTTP_BAD_REQUEST, "UNKNOWN_ACTION"
    allowed = _extract_allowed_actions(manifest)
    if allowed is not None and action and action not in allowed:
        # cancel 永远可用(终态前的逃生阀)
        if not (action == ACTION_CANCEL):
            return HTTP_BAD_REQUEST, "ACTION_NOT_ALLOWED"

    err = validate_resume_value(value, manifest=manifest)
    if err is None:
        return None, ""
    if err in _STALE_CODES:
        return HTTP_STALE, err
    return HTTP_BAD_REQUEST, err


__all__ = [
    "HTTP_BAD_REQUEST", "HTTP_STALE", "HTTP_UNAVAILABLE",
    "normalize_operator_label", "validate_login_gate_resume",
]
