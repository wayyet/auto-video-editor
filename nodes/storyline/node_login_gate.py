"""第14期 Rev.2:storyline_login_gate —— 中文检索前置的登录人工关卡节点。

职责(修订版设计 §4/§5/§9):
  - 只用独立 checkpoint="login_gate"(禁止已下线的数字③);
  - 非交互预检采证(interactive=False),不在 interrupt 前自动扫码长等;
  - fail-closed:CHECK_ERROR / NOT_CHECKED 不再静默落 unavailable,而是进入
    **可见、可恢复**的人工关卡(带 reason_code / 平台状态 / 动作提示);
  - 决策基于完整 preflight 分类,``required`` 恒人工、``auto_on_fail`` 仅全绿
    自动放行、``off`` no-op、配置错误显式 configuration_error(不诱导扫码);
  - manifest 由 supervisor 持久化(thread+gate+attempt),稳定 nonce:节点重放时
    复用原 manifest 的 nonce/preflight/session_ref,不重跑预检、不重算 nonce;
  - resume 按 action 分支:confirm(五项全 true + 同会话服务端复核)/ retry_check /
    retry_session / retry_gate / cancel,未知 action 422 语义由 API 层映射;
  - 复核失败:更新 attempt + 轮换 nonce + 同一节点再次 interrupt(可恢复,
    非终态);达到 MAX_ATTEMPTS 仍等待,只开放 retry_gate / cancel;
  - 等待期间写 ``login_gate.json`` 与兼容占位 ``search_web_topic.json``
    (status=waiting_login),让内容明细显示真实等待状态而非"等待生成";
  - 只把可序列化验证记录写进 state.login_gate(不存浏览器对象/Cookie/锁)。

依赖注入 seam(模块级函数)便于单测注入 fake,不触碰真实浏览器:
  - _get_supervisor_client() → 带 .call(command, payload) 的对象;
  - _run_noninteractive_preflight() → {"preflight": ..., "verdict": ...}。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Optional

from langgraph.types import interrupt

from state import WorkflowState
from nodes.storyline._common import (
    _resolve_outputs_root,
    append_status_tag,
    emit_node_monitor_event,
)

CHECKPOINT = "login_gate"
GATE_ID = "login_gate"
SCHEMA_VERSION = 1  # state.login_gate 记录版本(verify_human_gate 消费)

# verdict 取值域(state.login_gate 与 manifest 共用)
VERDICT_PENDING = "pending"
VERDICT_PASS = "pass"
VERDICT_EXPIRED = "expired"
VERDICT_UNAVAILABLE = "unavailable"
VERDICT_RECHECK_FAILED = "recheck_failed"
VERDICT_CANCELLED = "cancelled"
VERDICT_CONFIGURATION_ERROR = "configuration_error"

# phase 取值域(manifest)
PHASE_NEW = "new"
PHASE_WAITING_HUMAN = "waiting_human"
PHASE_RECHECKING = "rechecking"
PHASE_PASSED = "passed"
PHASE_CANCELLED = "cancelled"
PHASE_CONFIGURATION_ERROR = "configuration_error"
PHASE_BLOCKED_RETRYABLE = "blocked_retryable"
PHASE_SESSION_UNAVAILABLE = "session_unavailable"
PHASE_TERMINAL = frozenset({PHASE_PASSED, PHASE_CANCELLED, PHASE_CONFIGURATION_ERROR})

# 决策动作(decide_gate_action 返回)
DECISION_NOOP = "noop"
DECISION_AUTO_PASS = "auto_pass"
DECISION_HUMAN = "human"
DECISION_SESSION_RETRY = "session_retry"
DECISION_CONFIGURATION_ERROR = "configuration_error"

# resume 动作
ACTION_CONFIRM = "confirm"
ACTION_RETRY_CHECK = "retry_check"
ACTION_RETRY_SESSION = "retry_session"
ACTION_RETRY_GATE = "retry_gate"
ACTION_CANCEL = "cancel"
VALID_ACTIONS = frozenset(
    {ACTION_CONFIRM, ACTION_RETRY_CHECK, ACTION_RETRY_SESSION,
     ACTION_RETRY_GATE, ACTION_CANCEL}
)

# preflight 分类
CLASS_ALL_LOGGED_IN = "all_logged_in"
CLASS_AUTH_REQUIRED = "authentication_required"
CLASS_CHECK_INCOMPLETE = "check_incomplete"
CLASS_CHECK_ERROR = "check_error"
CLASS_LOCK_CONFLICT = "lock_conflict"
CLASS_SESSION_UNAVAILABLE = "session_unavailable"
CLASS_CONFIGURATION_ERROR = "configuration_error"

# 登录页(后端事实源,前端只展示不改)
PLATFORM_URLS: dict[str, str] = {
    "xhs": "https://www.xiaohongshu.com/explore",
    "dy": "https://www.douyin.com/",
    "ks": "https://www.kuaishou.com/?isHome=1",
    "bili": "https://www.bilibili.com/",
}

CHECKLIST_SCHEMA_VERSION = 1
CHECKLIST_ITEMS: tuple[str, ...] = (
    "域名与落地页正确,未跳转登录/passport/验证页",
    "账号头像/昵称/我的主页等已登录标识可见",
    "无遮挡主要内容的登录弹层或扫码遮罩",
    "个人主页/消息/创作等登录后入口可见",
    "无滑块/验证码/异常流量等风控挑战",
)

STATUS_TAG_PREFIX = "storyline_login_gate"


def _emit(event: str, *, detail: dict | None = None) -> None:
    emit_node_monitor_event(
        "storyline_login_gate",
        monitor_event="progress",
        detail={"event": event, **(detail or {})},
    )


# ---------------------------------------------------------------------------
# 依赖注入 seam
# ---------------------------------------------------------------------------
def _get_supervisor_client():  # pragma: no cover - 由测试 patch
    """返回 supervisor IPC client(带 .call(command, payload))，按需自启动。"""
    from login_gate.session_supervisor import ensure_supervisor
    import config

    base = Path(config.CONSOLE_OUTPUTS_ROOT) / ".login_supervisor"
    return ensure_supervisor(mailbox_dir=base / "mailbox", state_dir=base / "state")


def _run_noninteractive_preflight(platform_chain: tuple[str, ...]) -> dict:  # pragma: no cover
    """非交互采集逐平台三态证据(不在节点内自动扫码)。"""
    from storyline_capabilities.search_web_topic import run_login_preflight
    from storyline_capabilities import mediacrawler_client as mc
    import config

    opts = {
        "project_root": config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT,
        "cdp_port": 9222,
        "login_gate_timeout_seconds": config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT,
        "login_gate_total_timeout_seconds": 0,
    }
    preflight, verdict = run_login_preflight(
        platform_chain=platform_chain,
        verify_login=mc.verify_login,
        opts=opts,
        interactive=False,
    )
    return {"preflight": preflight, "verdict": verdict}


def _effective_platform_chain() -> tuple[str, ...]:
    import config

    primary = str(config.STORYLINE_WEB_TOPIC_MC_PLATFORM)
    fallback = tuple(config.STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS)
    return (primary, *fallback)


def _mode() -> str:
    import config

    return str(getattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "required"))


def _limits() -> tuple[int, int]:
    import config

    return (
        int(getattr(config, "STORYLINE_LOGIN_GATE_MAX_ATTEMPTS", 3)),
        int(getattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)),
    )


def _thread_key(state: WorkflowState) -> str:
    return str(state.get("session_id") or state.get("thread_id") or "unknown")


def _workflow_attempt_id(state: WorkflowState) -> str:
    for key in ("workflow_attempt_id", "attempt_id"):
        value = state.get(key)  # type: ignore[arg-type]
        if value:
            return str(value)
    return os.environ.get("AUTO_VIDEO_RESUME_ATTEMPT_ID", "initial")


def _utc_stamp() -> str:
    import datetime as _dt

    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="microseconds")


def platform_chain_hash(platform_chain: tuple[str, ...]) -> str:
    return hashlib.sha256(",".join(platform_chain).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 纯分类 / 决策函数(单测直接覆盖)
# ---------------------------------------------------------------------------
def categories_from_preflight(preflight: dict) -> list[str]:
    return [str(c) for c in (preflight.get("failure_categories") or [])]


def blocker_check(preflight: dict) -> Optional[str]:
    """兼容 helper:**仅参与原因分类**,绝不单独跳过 interrupt()。

    返回 ``NOT_CHECKED`` / ``CHECK_ERROR`` / None,供 UI 文案与 reason_code 使用;
    控制流不得再据此返回 unavailable(Rev.2 P0-01)。
    """
    states = [
        str(r.get("state") or "")
        for r in (preflight.get("results") or [])
        if isinstance(r, dict)
    ]
    if "NOT_CHECKED" in states:
        return "NOT_CHECKED"
    cats = categories_from_preflight(preflight)
    if any(c in ("runtime", "configuration", "timeout", "lock") for c in cats):
        return "CHECK_ERROR"
    return None


def classify_preflight(preflight: dict) -> str:
    """最少区分 §4.4 的七类;配置/会话优先于认证,避免误诱导扫码。"""
    cats = set(categories_from_preflight(preflight))
    scope = str(preflight.get("failure_scope") or "")
    states = {
        str(r.get("state") or "")
        for r in (preflight.get("results") or [])
        if isinstance(r, dict)
    }
    if "configuration" in cats or not (preflight.get("results") or []):
        if "configuration" in cats:
            return CLASS_CONFIGURATION_ERROR
    if scope == "session" or "session_unavailable" in cats:
        return CLASS_SESSION_UNAVAILABLE
    if "lock" in cats or "lock_conflict" in cats:
        return CLASS_LOCK_CONFLICT
    if "NOT_CHECKED" in states:
        return CLASS_CHECK_INCOMPLETE
    if cats & {"timeout", "runtime"}:
        return CLASS_CHECK_ERROR
    if "CHECK_ERROR" in states:
        return CLASS_CHECK_ERROR
    if states & {"NOT_LOGGED_IN", "LOGIN_EXPIRED"}:
        return CLASS_AUTH_REQUIRED
    if states and states <= {"LOGGED_IN"} and not cats:
        return CLASS_ALL_LOGGED_IN
    verdict = str(preflight.get("verdict") or "")
    if verdict == "pass":
        return CLASS_ALL_LOGGED_IN
    return CLASS_CHECK_INCOMPLETE


def decide_gate_action(mode: str, preflight: dict | str) -> str:
    """返回 auto_pass / human / session_retry / configuration_error / noop。

    ``preflight`` 允许传字符串 verdict(兼容旧调用),此时 classification 退化为
    基于 verdict 的判断;生产路径传完整 preflight。
    """
    if mode == "off":
        return DECISION_NOOP
    if mode not in ("required", "auto_on_fail"):
        # config.py 已 fail-fast;防御式检查不再误转人工关卡
        return DECISION_CONFIGURATION_ERROR
    if isinstance(preflight, str):
        classification = (
            CLASS_ALL_LOGGED_IN if preflight == "pass" else CLASS_AUTH_REQUIRED
        )
    else:
        classification = classify_preflight(preflight)
    if mode == "required":
        return DECISION_HUMAN
    if classification == CLASS_CONFIGURATION_ERROR:
        return DECISION_CONFIGURATION_ERROR
    if classification == CLASS_SESSION_UNAVAILABLE:
        return DECISION_SESSION_RETRY
    if classification == CLASS_ALL_LOGGED_IN:
        return DECISION_AUTO_PASS
    return DECISION_HUMAN


def reason_code_for(classification: str, blocker: Optional[str]) -> str:
    """把分类 + blocker 归一成 UI 可展示的 reason_code(不含敏感信息)。"""
    mapping = {
        CLASS_CONFIGURATION_ERROR: "GATE_CONFIGURATION_ERROR",
        CLASS_SESSION_UNAVAILABLE: "GATE_SESSION_UNAVAILABLE",
        CLASS_LOCK_CONFLICT: "GATE_LOCK_CONFLICT",
        CLASS_CHECK_INCOMPLETE: "GATE_CHECK_INCOMPLETE",
        CLASS_CHECK_ERROR: (
            "GATE_CHECK_ERROR_TIMEOUT" if blocker == "CHECK_ERROR"
            else "GATE_CHECK_ERROR_RUNTIME"
        ),
        CLASS_AUTH_REQUIRED: "GATE_AUTH_REQUIRED",
        CLASS_ALL_LOGGED_IN: "",
    }
    return mapping.get(classification, "GATE_NOT_PASSED")


def available_actions_for(phase: str, attempt_no: int, max_attempts: int) -> list[str]:
    """按 phase / 轮次给出允许的 resume 动作白名单(前端只能提交其中之一)。"""
    if phase == PHASE_CANCELLED or phase == PHASE_PASSED:
        return []
    if phase == PHASE_CONFIGURATION_ERROR:
        return [ACTION_CANCEL]
    if phase == PHASE_SESSION_UNAVAILABLE:
        return [ACTION_RETRY_SESSION, ACTION_CANCEL]
    if attempt_no >= max_attempts:
        return [ACTION_RETRY_GATE, ACTION_CANCEL]
    return [
        ACTION_CONFIRM, ACTION_RETRY_CHECK, ACTION_RETRY_SESSION, ACTION_CANCEL,
    ]


# ---------------------------------------------------------------------------
# resume 动作载荷强校验(按 action 分支,不放松 confirm 的五项硬条件)
# ---------------------------------------------------------------------------
def validate_resume_value(value: Any, *, manifest: dict) -> Optional[str]:
    """服务端 resume 载荷强校验(纯函数);返回错误码或 None 表示通过。

    - 未带 ``action`` 视为 ``confirm``(兼容第14期 Phase 3 前端/存量测试);
    - ``confirm`` 保持五项全 true 硬条件;
    - ``retry_check / retry_session / retry_gate / cancel`` 只接受最小字段,
      不接受 ``checks`` / ``confirmed``,避免混淆;
    - 未知 action / 未知字段一律拒绝。
    """
    if not isinstance(value, dict):
        return "INVALID_TYPE"
    if str(value.get("checkpoint") or "") != CHECKPOINT:
        return "BAD_CHECKPOINT"
    if str(value.get("gate_id") or "") != GATE_ID:
        return "BAD_GATE_ID"
    if str(value.get("gate_nonce") or "") != str(manifest.get("gate_nonce") or ""):
        return "BAD_NONCE"

    action = value.get("action", ACTION_CONFIRM)
    if action not in VALID_ACTIONS:
        return "UNKNOWN_ACTION"

    label = value.get("operator_label")
    if not isinstance(label, str) or not label.strip() or len(label) > 120:
        return "OPERATOR_LABEL_INVALID"
    note = value.get("operator_note", "")
    if not isinstance(note, str) or len(note) > 1000:
        return "OPERATOR_NOTE_INVALID"

    base_allowed = {
        "checkpoint", "gate_id", "gate_nonce", "action",
        "operator_label", "operator_note",
    }
    if action == ACTION_CONFIRM:
        required = list(manifest.get("required_platforms") or [])
        confirmed = value.get("confirmed")
        if not isinstance(confirmed, list) or not all(isinstance(p, str) for p in confirmed):
            return "BAD_CONFIRMED"
        if len(set(confirmed)) != len(confirmed) or set(confirmed) != set(required):
            return "PLATFORM_SET_MISMATCH"
        checks = value.get("checks")
        if not isinstance(checks, dict) or set(checks) != set(required):
            return "CHECKS_SET_MISMATCH"
        for platform in required:
            row = checks.get(platform)
            if not isinstance(row, list) or len(row) != len(CHECKLIST_ITEMS):
                return "CHECKS_SHAPE_INVALID"
            if not all(v is True for v in row):
                return "CHECKS_INCOMPLETE"
        allowed = base_allowed | {"confirmed", "checks"}
    else:
        # 非 confirm 动作:禁止携带五项检查字段(§4.6 严格规则)
        if "checks" in value or "confirmed" in value:
            return "UNEXPECTED_CHECK_FIELDS"
        allowed = base_allowed
    if set(value) - allowed:
        return "UNKNOWN_FIELD"
    return None


def validate_action_resume(value: Any, *, manifest: dict) -> tuple[str, Optional[str]]:
    """校验并返回 (action, err);err 非 None 表示失败。"""
    err = validate_resume_value(value, manifest=manifest)
    action = value.get("action", ACTION_CONFIRM) if isinstance(value, dict) else ""
    return str(action), err


def build_gate_manifest(
    *, platform_chain: tuple[str, ...], preflight: dict, mode: str,
    nonce: str | None = None,
) -> dict:
    """构造展示+校验最小 manifest(权威记录由 supervisor 持久化)。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": nonce or hashlib.sha256(
            f"{_utc_stamp()}|{platform_chain_hash(platform_chain)}".encode()
        ).hexdigest(),
        "verdict": VERDICT_PENDING,
        "mode": mode,
        "platform_chain": list(platform_chain),
        "platform_chain_hash": platform_chain_hash(platform_chain),
        "preflight": {
            "verdict": str(preflight.get("verdict") or "failed"),
            "results": [
                {
                    "platform": str(r.get("platform") or ""),
                    "state": str(r.get("state") or ""),
                    "failure_category": str(r.get("failure_category") or ""),
                    "failure_code": str(r.get("failure_code") or ""),
                }
                for r in (preflight.get("results") or [])
                if isinstance(r, dict)
            ],
            "checked_at": str(preflight.get("checked_at") or ""),
            "interactive": False,
            "failure_categories": categories_from_preflight(preflight),
            "failure_scope": str(preflight.get("failure_scope") or ""),
        },
        "required_platforms": [p for p in platform_chain if p in PLATFORM_URLS],
        "platform_urls": {p: PLATFORM_URLS[p] for p in platform_chain if p in PLATFORM_URLS},
        "checklist_schema_version": CHECKLIST_SCHEMA_VERSION,
        "checklist_items": list(CHECKLIST_ITEMS),
    }


def build_login_gate_payload(manifest: dict) -> dict:
    """构造 interrupt payload(checkpoint 契约键逐字固定)。"""
    payload = {
        "checkpoint": CHECKPOINT,
        "legacy_id": "login_gate",
        "step": 0,
        "gate_id": GATE_ID,
        "gate_nonce": manifest["gate_nonce"],
        "required_platforms": manifest.get("required_platforms", []),
        "platform_urls": manifest.get("platform_urls", {}),
        "checklist_schema_version": CHECKLIST_SCHEMA_VERSION,
        "checklist_items": list(CHECKLIST_ITEMS),
        "preflight": manifest.get("preflight", {"verdict": "", "results": []}),
        "instructions": "请在任务专用浏览器窗口逐平台完成登录确认并逐项勾选五项检查。",
    }
    # Rev.2:展示/动作字段白名单(不暴露 session_ref/token/profile 路径)
    for key in (
        "phase", "reason_code", "attempt_no", "max_attempts",
        "available_actions", "blocker_platforms",
    ):
        if key in manifest:
            payload[key] = manifest[key]
    return payload


def verify_human_gate(
    state: dict, *, platform_chain: tuple[str, ...]
) -> Optional[str]:
    """搜索节点检索前的 fail-closed 门禁(A-06)。

    细分返回:``GATE_NOT_PASSED`` / ``GATE_CHAIN_MISMATCH`` / ``GATE_EXPIRED`` /
    ``GATE_MODE_UNAVAILABLE`` / ``GATE_CONFIGURATION_ERROR``。``off`` 返回 None。
    """
    mode = _mode()
    if mode == "off":
        return None
    if mode not in ("required", "auto_on_fail"):
        return "GATE_MODE_UNAVAILABLE"

    rec = state.get("login_gate")
    if not isinstance(rec, dict):
        return "GATE_NOT_PASSED"
    verdict = str(rec.get("verdict") or "")
    if verdict == VERDICT_CONFIGURATION_ERROR:
        return "GATE_CONFIGURATION_ERROR"
    if verdict != VERDICT_PASS:
        return "GATE_NOT_PASSED"
    if int(rec.get("schema_version") or 0) != SCHEMA_VERSION:
        return "GATE_NOT_PASSED"
    if str(rec.get("platform_chain_hash") or "") != platform_chain_hash(platform_chain):
        return "GATE_CHAIN_MISMATCH"

    import datetime as _dt
    import config

    checked_at = str(rec.get("checked_at") or "")
    fresh_min = int(getattr(config, "STORYLINE_LOGIN_GATE_FRESH_MIN", 15))
    try:
        stamp = _dt.datetime.fromisoformat(checked_at)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_dt.timezone.utc)
        age_min = (_dt.datetime.now(_dt.timezone.utc) - stamp).total_seconds() / 60.0
    except (ValueError, TypeError):
        return "GATE_EXPIRED"
    if age_min < 0 or age_min > fresh_min:
        return "GATE_EXPIRED"
    return None


def _verified_record(manifest: dict, *, session_id: str, profile_id: str) -> dict:
    """resume 复核通过后写进 state 的可序列化记录。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": manifest["gate_nonce"],
        "verdict": VERDICT_PASS,
        "phase": PHASE_PASSED,
        "mode": manifest.get("mode", "required"),
        "platform_chain": list(manifest.get("platform_chain", [])),
        "platform_chain_hash": manifest.get(
            "platform_chain_hash", platform_chain_hash(tuple(manifest.get("platform_chain", [])))
        ),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "session_id": str(session_id),
        "profile_id": str(profile_id),
        "checked_at": _utc_stamp(),
    }


def _state_record_from_manifest(manifest: dict, *, session_id: str = "", profile_id: str = "") -> dict:
    """非 pass 终态的 state 记录(仅可序列化字段)。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": manifest.get("gate_nonce", ""),
        "verdict": manifest.get("verdict", VERDICT_UNAVAILABLE),
        "phase": manifest.get("phase", ""),
        "reason_code": manifest.get("reason_code", ""),
        "mode": manifest.get("mode", "required"),
        "platform_chain": list(manifest.get("platform_chain", [])),
        "platform_chain_hash": manifest.get("platform_chain_hash", ""),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "session_id": str(session_id),
        "profile_id": str(profile_id),
        "checked_at": _utc_stamp(),
    }


# ---------------------------------------------------------------------------
# 统一原子产物写入(§7.3)
# ---------------------------------------------------------------------------
def _write_json_atomic(path: Path, doc: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
        tmp.write_text(
            json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8"
        )
        os.replace(str(tmp), str(path))
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(parsed, dict)
    except (OSError, ValueError):
        return False


def write_waiting_artifacts(state: WorkflowState, manifest: dict) -> None:
    """等待人工期间写 login_gate.json + 兼容占位 search_web_topic.json。

    占位文件必须明确 ``status=waiting_login``,不得伪装成搜索结果;
    search 节点真正执行后覆盖为真实产物 schema。
    """
    root = _resolve_outputs_root(state) / "storyline"
    gate_doc = {
        "schema_version": 1,
        "artifact_type": "login_gate",
        "status": "waiting_login",
        "reason_code": manifest.get("reason_code", ""),
        "attempt_no": int(manifest.get("attempt_no", 0)),
        "max_attempts": int(manifest.get("max_attempts", 3)),
        "phase": manifest.get("phase", PHASE_WAITING_HUMAN),
        "required_platforms": list(manifest.get("required_platforms", [])),
        "platform_results": list((manifest.get("preflight") or {}).get("results", [])),
        "updated_at": _utc_stamp(),
    }
    _write_json_atomic(root / "login_gate.json", gate_doc)
    placeholder = {
        "schema_version": 1,
        "artifact_type": "search_web_topic",
        "status": "waiting_login",
        "blocked_by": "login_gate",
        "reason_code": manifest.get("reason_code", ""),
        "results": [],
    }
    _write_json_atomic(root / "search_web_topic.json", placeholder)


# ---------------------------------------------------------------------------
# supervisor 调用包装(异常归一化 P0-05)
# ---------------------------------------------------------------------------
def _safe_call(client: Any, command: str, payload: dict) -> dict:
    """把可预期的 supervisor/IPC 异常归一化为结构化失败,保留错误码。"""
    try:
        result = client.call(command, payload)
        return result if isinstance(result, dict) else {"ok": False, "error": "BAD_RESPONSE"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def _normalized_preflight_error(exc: Exception, platform_chain: tuple[str, ...]) -> dict:
    """探针异常 → 结构化 preflight;首个平台抛错,其余标 NOT_CHECKED(P0-05)。"""
    first = platform_chain[0] if platform_chain else ""
    return {
        "verdict": "failed",
        "failure_categories": ["runtime"],
        "failure_scope": "session",
        "results": [
            {
                "platform": first,
                "state": "CHECK_ERROR",
                "failure_category": "runtime",
                "failure_code": type(exc).__name__[:60],
                "elapsed_ms": 0,
            },
            *[
                {"platform": p, "state": "NOT_CHECKED", "failure_category": "runtime",
                 "failure_code": "PREFLIGHT_ABORTED", "elapsed_ms": 0}
                for p in platform_chain[1:]
            ],
        ],
        "checked_at": _utc_stamp(),
    }


def _configuration_error_record(reason: str, platform_chain: tuple[str, ...]) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "verdict": VERDICT_CONFIGURATION_ERROR,
        "phase": PHASE_CONFIGURATION_ERROR,
        "reason_code": "GATE_CONFIGURATION_ERROR",
        "reason": reason[:200],
        "platform_chain": list(platform_chain),
        "platform_chain_hash": platform_chain_hash(platform_chain),
        "checked_at": _utc_stamp(),
    }


def _supervisor_error_record(reason: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "verdict": VERDICT_UNAVAILABLE,
        "phase": PHASE_SESSION_UNAVAILABLE,
        "reason_code": "GATE_SESSION_UNAVAILABLE",
        "reason": reason[:200],
        "checked_at": _utc_stamp(),
    }


# ---------------------------------------------------------------------------
# 节点主函数(manifest 驱动的可重放状态机)
# ---------------------------------------------------------------------------
def storyline_login_gate_node(state: WorkflowState) -> dict:
    mode = _mode()
    tags: list[str] = []
    thread_id = _thread_key(state)
    workflow_attempt_id = _workflow_attempt_id(state)

    # off:no-op。搜索节点读不到 pass 记录会走旧技术预检兼容路径。
    if mode == "off":
        tags.append(f"{STATUS_TAG_PREFIX}_noop")
        _emit(STATUS_TAG_PREFIX + "_noop")
        return {"status_log": append_status_tag(state, *tags)}

    platform_chain = _effective_platform_chain()
    # 配置错误:空链 / 未知平台 → 显式 configuration_error,不进入人工扫码
    if not platform_chain or any(p not in PLATFORM_URLS for p in platform_chain):
        reason = "empty_platform_chain" if not platform_chain else "unsupported_platform"
        tags.append(f"{STATUS_TAG_PREFIX}_configuration_error")
        _emit(STATUS_TAG_PREFIX + "_configuration_error", detail={"reason": reason})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _configuration_error_record(reason, platform_chain),
        }

    max_attempts, reentry_max = _limits()
    client = _get_supervisor_client()
    mres = _safe_call(client, "get_or_create_gate_manifest", {
        "thread_id": thread_id,
        "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "platform_chain": list(platform_chain),
        "mode": mode,
        "max_attempts": max_attempts,
        "reentry_max": reentry_max,
    })
    if not mres.get("ok") or not isinstance(mres.get("manifest"), dict):
        err = str(mres.get("error") or "MANIFEST_UNAVAILABLE")
        tags.append(f"{STATUS_TAG_PREFIX}_session_unavailable")
        _emit(STATUS_TAG_PREFIX + "_session_unavailable", detail={"reason": err})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _supervisor_error_record(err),
        }
    manifest: dict = dict(mres["manifest"])
    created = bool(mres.get("created"))

    # 终态重放:直接复用已落盘的终态记录,绝不重新 interrupt
    if manifest.get("phase") in PHASE_TERMINAL:
        rec = _state_record_from_manifest(manifest)
        if manifest.get("verdict") == VERDICT_PASS:
            tags.append(f"{STATUS_TAG_PREFIX}_recheck_passed")
        return {"status_log": append_status_tag(state, *tags), "login_gate": rec}

    session_id = ""
    profile_id = ""
    identity_token = ""

    # 首次执行:建 session + 预检一次,写入 manifest。重放时跳过(稳定 nonce/preflight)。
    if created or not (manifest.get("preflight") or {}).get("results"):
        session = _safe_call(client, "create_or_get", {
            "thread_id": thread_id,
            "gate_id": GATE_ID,
            "platform_chain": list(platform_chain),
            "headless": False,
            "cdp_port": 9222,
            "save_root": str(state.get("storyline_outputs_root") or "outputs"),
        })
        if not session.get("ok"):
            err = str(session.get("error") or "SESSION_ERROR")
            manifest["phase"] = PHASE_SESSION_UNAVAILABLE
            manifest["reason_code"] = "GATE_SESSION_UNAVAILABLE"
            manifest["session_ref"] = ""
            _safe_call(client, "update_gate_manifest", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
                "patch": {"phase": PHASE_SESSION_UNAVAILABLE,
                          "reason_code": "GATE_SESSION_UNAVAILABLE", "session_ref": ""},
            })
            tags.append(f"{STATUS_TAG_PREFIX}_session_unavailable")
            _emit(STATUS_TAG_PREFIX + "_session_unavailable", detail={"reason": err})
            write_waiting_artifacts(state, manifest)
            return {
                "status_log": append_status_tag(state, *tags),
                "login_gate": _state_record_from_manifest(manifest),
            }
        session_id = session.get("session_id", "")
        identity_token = session.get("identity_token", "")
        profile_id = session.get("profile_id", "")
        manifest["session_ref"] = session_id

        try:
            evidence = _run_noninteractive_preflight(platform_chain)
            preflight = dict(evidence.get("preflight") or {})
        except Exception as exc:  # noqa: BLE001
            preflight = _normalized_preflight_error(exc, platform_chain)
        view = build_gate_manifest(
            platform_chain=platform_chain, preflight=preflight, mode=mode,
            nonce=manifest["gate_nonce"],
        )
        classification = classify_preflight(preflight)
        blocker = blocker_check(preflight)
        reason_code = reason_code_for(classification, blocker)
        decision = decide_gate_action(mode, preflight)

        manifest["preflight"] = view["preflight"]
        manifest["required_platforms"] = view["required_platforms"]
        manifest["platform_urls"] = view["platform_urls"]
        manifest["reason_code"] = reason_code
        manifest["blocker_platforms"] = [
            str(r.get("platform") or "")
            for r in (preflight.get("results") or [])
            if isinstance(r, dict)
            and str(r.get("state") or "") in {"NOT_CHECKED", "CHECK_ERROR",
                                              "NOT_LOGGED_IN", "LOGIN_EXPIRED"}
        ]

        # auto_on_fail + 全绿:写 pass 终态,不进入人工
        if decision == DECISION_AUTO_PASS:
            rec = _verified_record(manifest, session_id=session_id, profile_id=profile_id)
            _safe_call(client, "mark_gate_terminal", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
                "verdict": VERDICT_PASS, "phase": PHASE_PASSED,
            })
            tags.append(f"{STATUS_TAG_PREFIX}_auto_passed")
            _emit(STATUS_TAG_PREFIX + "_recheck_passed")
            return {"status_log": append_status_tag(state, *tags), "login_gate": rec}

        # 配置错误:不诱导扫码
        if decision == DECISION_CONFIGURATION_ERROR:
            manifest["phase"] = PHASE_CONFIGURATION_ERROR
            manifest["verdict"] = VERDICT_CONFIGURATION_ERROR
            _safe_call(client, "mark_gate_terminal", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "workflow_attempt_id": workflow_attempt_id,
                "expected_nonce": manifest["gate_nonce"],
                "verdict": VERDICT_CONFIGURATION_ERROR, "phase": PHASE_CONFIGURATION_ERROR,
            })
            tags.append(f"{STATUS_TAG_PREFIX}_configuration_error")
            return {
                "status_log": append_status_tag(state, *tags),
                "login_gate": _state_record_from_manifest(manifest),
            }

        # 需要人工 / 会话重试:打开平台标签页(必须校验返回结果)
        opened = _safe_call(client, "open_platform_tabs", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "session_id": session_id, "identity_token": identity_token,
            "platforms": manifest.get("required_platforms", []),
        })
        if not opened.get("ok"):
            manifest["phase"] = PHASE_SESSION_UNAVAILABLE
            manifest["reason_code"] = "GATE_SESSION_UNAVAILABLE"
        else:
            manifest["phase"] = PHASE_WAITING_HUMAN
        manifest["verdict"] = VERDICT_PENDING

        _safe_call(client, "update_gate_manifest", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
            "patch": {
                "phase": manifest["phase"],
                "verdict": VERDICT_PENDING,
                "reason_code": manifest.get("reason_code", ""),
                "session_ref": session_id,
                "preflight": manifest["preflight"],
                "required_platforms": manifest["required_platforms"],
                "platform_urls": manifest["platform_urls"],
                "blocker_platforms": manifest.get("blocker_platforms", []),
            },
        })
        _emit(STATUS_TAG_PREFIX + "_preflight_completed",
              detail={"verdict": str(preflight.get("verdict") or "failed"),
                      "classification": classification})
    else:
        # 重放:复用 manifest 已持久化的 preflight/nonce/session_ref
        session_id = str(manifest.get("session_ref") or "")
        # create_or_get 幂等取回同一 session(worker 重启后 identity token 由 supervisor 复用)
        session = _safe_call(client, "create_or_get", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "platform_chain": list(platform_chain),
            "headless": False, "cdp_port": 9222,
            "save_root": str(state.get("storyline_outputs_root") or "outputs"),
        })
        if session.get("ok"):
            session_id = str(session.get("session_id") or session_id)
            identity_token = str(session.get("identity_token") or "")
            profile_id = str(session.get("profile_id") or profile_id)

    # 展示字段(服务端从 manifest 派生,前端不可篡改)
    manifest["max_attempts"] = int(manifest.get("max_attempts", max_attempts))
    manifest["available_actions"] = available_actions_for(
        str(manifest.get("phase") or PHASE_WAITING_HUMAN),
        int(manifest.get("attempt_no", 0)), int(manifest.get("max_attempts", max_attempts)),
    )
    if not manifest.get("reason_code"):
        manifest["reason_code"] = "GATE_AUTH_REQUIRED"

    # 等待状态产物:UI 显示"等待登录",而非"等待生成"
    write_waiting_artifacts(state, manifest)
    tags.append(f"{STATUS_TAG_PREFIX}_waiting_human")
    _emit(STATUS_TAG_PREFIX + "_waiting_human",
          detail={"reason_code": manifest.get("reason_code", ""),
                  "attempt_no": int(manifest.get("attempt_no", 0))})

    # interrupt:首次挂起抛 GraphInterrupt;resume 后返回 resume value
    payload = build_login_gate_payload(manifest)
    resume_value = interrupt(payload)

    # ---- resume 后:按 action 分支处理 ----
    action, err = validate_action_resume(resume_value, manifest=manifest)

    if action == ACTION_CANCEL and err is None:
        _safe_call(client, "mark_gate_terminal", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
            "verdict": VERDICT_CANCELLED, "phase": PHASE_CANCELLED,
        })
        tags.append(f"{STATUS_TAG_PREFIX}_cancelled")
        _emit(STATUS_TAG_PREFIX + "_cancelled")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(
                {**manifest, "verdict": VERDICT_CANCELLED, "phase": PHASE_CANCELLED}
            ),
        }

    if err is not None:
        # schema 错误不消耗 attempt;停留在等待态(API 层应先拦 422/409)
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
        _emit(STATUS_TAG_PREFIX + "_recheck_failed", detail={"reason": err})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                **_state_record_from_manifest(manifest),
                "verdict": VERDICT_RECHECK_FAILED,
                "reason": err,
            },
        }

    if action == ACTION_RETRY_GATE:
        # 新一轮人工确认:重置本轮 confirm counter,保留审计(attempt_no 归零)
        rotated = _safe_call(client, "rotate_gate_nonce", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"], "attempt_no": 0,
        })
        if rotated.get("ok"):
            manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
            manifest["attempt_no"] = 0
        manifest["phase"] = PHASE_WAITING_HUMAN
        _emit(STATUS_TAG_PREFIX + "_retry_check", detail={"action": action})
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    if action == ACTION_RETRY_SESSION:
        # 会话不可用/过期:重建 session(close 旧 + create_or_get 新),再开标签页
        _safe_call(client, "close", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "session_id": session_id, "identity_token": identity_token,
            "reason": "retry_session",
        })
        session = _safe_call(client, "create_or_get", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "platform_chain": list(platform_chain),
            "headless": False, "cdp_port": 9222,
            "save_root": str(state.get("storyline_outputs_root") or "outputs"),
        })
        if session.get("ok"):
            session_id = str(session.get("session_id") or "")
            identity_token = str(session.get("identity_token") or "")
            profile_id = str(session.get("profile_id") or profile_id)
            _safe_call(client, "open_platform_tabs", {
                "thread_id": thread_id, "gate_id": GATE_ID,
                "session_id": session_id, "identity_token": identity_token,
                "platforms": manifest.get("required_platforms", []),
            })
        rotated = _safe_call(client, "rotate_gate_nonce", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
        })
        if rotated.get("ok"):
            manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
        manifest["phase"] = PHASE_WAITING_HUMAN
        manifest["session_ref"] = session_id
        manifest["reason_code"] = ""
        _emit(STATUS_TAG_PREFIX + "_retry_session")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    if action == ACTION_RETRY_CHECK:
        # 同 session 重跑非交互预检,不重建浏览器
        try:
            evidence = _run_noninteractive_preflight(platform_chain)
            preflight = dict(evidence.get("preflight") or {})
        except Exception as exc:  # noqa: BLE001
            preflight = _normalized_preflight_error(exc, platform_chain)
        view = build_gate_manifest(
            platform_chain=platform_chain, preflight=preflight, mode=mode,
            nonce=manifest["gate_nonce"],
        )
        classification = classify_preflight(preflight)
        manifest["preflight"] = view["preflight"]
        manifest["reason_code"] = reason_code_for(classification, blocker_check(preflight))
        rotated = _safe_call(client, "rotate_gate_nonce", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
        })
        if rotated.get("ok"):
            manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
        manifest["phase"] = PHASE_WAITING_HUMAN
        _emit(STATUS_TAG_PREFIX + "_retry_check")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": _state_record_from_manifest(manifest),
        }

    # ACTION_CONFIRM:五项检查全 true(已校验) → 同会话服务端逐平台复核
    tags.append(f"{STATUS_TAG_PREFIX}_operator_confirmed")
    _emit(STATUS_TAG_PREFIX + "_operator_confirmed")
    attempt_no = int(manifest.get("attempt_no", 0)) + 1
    manifest["attempt_no"] = attempt_no
    manifest["phase"] = PHASE_RECHECKING
    failed_platforms: list[str] = []
    all_ok = True
    for platform in manifest.get("required_platforms", []):
        check = _safe_call(client, "verify_login", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "session_id": session_id, "identity_token": identity_token,
            "platform": platform, "interactive": False,
        })
        if not check.get("ok") or str(check.get("state") or "") != "LOGGED_IN":
            all_ok = False
            failed_platforms.append(platform)

    if all_ok:
        rec = _verified_record(manifest, session_id=session_id, profile_id=profile_id)
        _safe_call(client, "mark_gate_terminal", {
            "thread_id": thread_id, "gate_id": GATE_ID,
            "workflow_attempt_id": workflow_attempt_id,
            "expected_nonce": manifest["gate_nonce"],
            "verdict": VERDICT_PASS, "phase": PHASE_PASSED,
        })
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_passed")
        _emit(STATUS_TAG_PREFIX + "_recheck_passed")
        return {"status_log": append_status_tag(state, *tags), "login_gate": rec}

    # 复核失败:轮换 nonce + 更新 attempt + 重新 interrupt(非终态)
    _safe_call(client, "update_gate_manifest", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": manifest["gate_nonce"],
        "patch": {"attempt_no": attempt_no, "phase": PHASE_WAITING_HUMAN,
                  "reason_code": "GATE_RECHECK_FAILED"},
    })
    rotated = _safe_call(client, "rotate_gate_nonce", {
        "thread_id": thread_id, "gate_id": GATE_ID,
        "workflow_attempt_id": workflow_attempt_id,
        "expected_nonce": manifest["gate_nonce"], "attempt_no": attempt_no,
    })
    if rotated.get("ok"):
        manifest["gate_nonce"] = rotated.get("gate_nonce", manifest["gate_nonce"])
    manifest["reason_code"] = "GATE_RECHECK_FAILED"
    manifest["blocker_platforms"] = failed_platforms
    manifest["phase"] = (
        PHASE_BLOCKED_RETRYABLE if attempt_no >= max_attempts else PHASE_WAITING_HUMAN
    )
    tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
    _emit(STATUS_TAG_PREFIX + "_recheck_failed",
          detail={"attempt_no": attempt_no, "failed_platforms": failed_platforms})
    return {
        "status_log": append_status_tag(state, *tags),
        "login_gate": _state_record_from_manifest(
            {**manifest, "verdict": VERDICT_RECHECK_FAILED}
        ),
    }


__all__ = [
    "CHECKPOINT", "GATE_ID", "SCHEMA_VERSION", "PLATFORM_URLS", "CHECKLIST_ITEMS",
    "VALID_ACTIONS", "PHASE_TERMINAL", "VERDICT_PASS", "VERDICT_CANCELLED",
    "VERDICT_CONFIGURATION_ERROR", "platform_chain_hash", "decide_gate_action",
    "blocker_check", "categories_from_preflight", "classify_preflight",
    "reason_code_for", "available_actions_for", "validate_resume_value",
    "validate_action_resume", "build_gate_manifest", "build_login_gate_payload",
    "verify_human_gate", "write_waiting_artifacts", "storyline_login_gate_node",
]
