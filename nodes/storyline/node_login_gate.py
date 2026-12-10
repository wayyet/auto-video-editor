"""第14期 Phase 3:storyline_login_gate —— 中文检索前置的登录人工关卡节点。

职责(计划 §7 Phase 3 / §4.6):
  - 只用独立 checkpoint="login_gate"(禁止已下线的数字③);
  - 非交互预检采证(interactive=False),不在 interrupt 前自动扫码长等;
  - 三种模式:required 每轮人工;auto_on_fail 全绿自动通过、明确未登录才挂起;
    off 节点 no-op(搜索节点走旧技术预检兼容路径);
  - 节点准备可重放:LangGraph interrupt() 前的代码在恢复时会重跑 —— 每次都先按
    thread_id+gate_id 向 supervisor create_or_get 幂等取回同一会话,绝不重复起浏览器;
  - interrupt payload 只含最小展示字段;权威 gate manifest 由 supervisor 持久化;
  - resume 后在**同一 session** 上做轻量 health + 非交互认证复核;不通过绝不写 pass;
  - 只把可序列化的验证记录写进 state.login_gate(不存浏览器对象/Cookie/锁)。

依赖注入 seam(模块级函数)便于单测注入 fake,不触碰真实浏览器:
  - _get_supervisor_client()  → 带 .call(command, payload) 的对象;
  - _run_noninteractive_preflight() → 返回 (preflight, verdict)。

本模块不 import config 到模块顶层副作用之外的行为;模式由调用方显式传入或
从 config 读取(在函数内读,便于 monkeypatch)。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from langgraph.types import interrupt

from state import WorkflowState
from nodes.storyline._common import append_status_tag, emit_node_monitor_event

CHECKPOINT = "login_gate"
GATE_ID = "login_gate"
SCHEMA_VERSION = 1

# verdict 取值域
VERDICT_PENDING = "pending"
VERDICT_PASS = "pass"
VERDICT_EXPIRED = "expired"
VERDICT_UNAVAILABLE = "unavailable"
VERDICT_RECHECK_FAILED = "recheck_failed"

# 平台登录确认页(计划 §4.5;后端事实源,前端只展示不改)
PLATFORM_URLS: dict[str, str] = {
    "xhs": "https://www.xiaohongshu.com/explore",
    "dy": "https://www.douyin.com/",
    "ks": "https://www.kuaishou.com/?isHome=1",
    "bili": "https://www.bilibili.com/",
}

# 五项人工核对项(计划 §4.5;检查说明版本化)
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
    """返回 supervisor IPC client(带 .call(command, payload))，按需自启动。

    supplyvisor 是脱离 worker 的独立进程；worker 重启后 ping 命中即复用，
    不重复启动第二个浏览器。
    """
    from login_gate.session_supervisor import ensure_supervisor
    import config

    base = Path(config.CONSOLE_OUTPUTS_ROOT) / ".login_supervisor"
    return ensure_supervisor(mailbox_dir=base / "mailbox", state_dir=base / "state")


def _run_noninteractive_preflight(platform_chain: tuple[str, ...]) -> dict:  # pragma: no cover
    """非交互采集逐平台三态证据(不在节点内自动扫码)。

    生产实现走 MC 后端;测试 patch 此函数注入伪造证据。返回精简 preflight:
    {platform_chain, results[{platform,state,failure_category,failure_code}],
     verdict, session_id, checked_at}。
    """
    from storyline_capabilities.search_web_topic import run_login_preflight
    from storyline_capabilities import mediacrawler_client as mc
    import config

    opts = {
        "project_root": config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT,
        "cdp_port": 9222,
        "login_gate_timeout_seconds": config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT,
        "login_gate_total_timeout_seconds": 0,  # 采证模式不把人工等待计入预算
    }
    preflight, verdict = run_login_preflight(
        platform_chain=platform_chain,
        verify_login=mc.verify_login,
        opts=opts,
        interactive=False,  # 第14期:只采证不自动扫码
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


# ---------------------------------------------------------------------------
# 纯决策函数(单测直接覆盖)
# ---------------------------------------------------------------------------
def platform_chain_hash(platform_chain: tuple[str, ...]) -> str:
    return hashlib.sha256(",".join(platform_chain).encode("utf-8")).hexdigest()[:16]


def decide_gate_action(mode: str, verdict: str) -> str:
    """返回 next 动作:``pass`` / ``human`` / ``block`` / ``noop``。

    - off → noop(搜索节点走旧路径);
    - required → 永远 human(即便预检全绿也要人工确认);
    - auto_on_fail → verdict==pass 时 pass,明确 NOT_LOGGED_IN(failed 且无
      CHECK_ERROR/NOT_CHECKED)时才 human;CHECK_ERROR/NOT_CHECKED → block。
    fail-closed 优先:只要预检 verdict!=pass 且模式 non-interactive 全绿不成立,
    就不自动放行。
    """
    if mode == "off":
        return "noop"
    if mode == "required":
        return "human"
    if mode == "auto_on_fail":
        if verdict == "pass":
            return "pass"
        return "human"  # 由调用方再按 categories 区分:CHECK_ERROR 必须 block
    return "block"  # 未知模式 fail-closed


def categories_from_preflight(preflight: dict) -> list[str]:
    return [str(c) for c in (preflight.get("failure_categories") or [])]


def blocker_check(preflight: dict) -> Optional[str]:
    """返回阻塞原因码;None 表示可进入人工关卡。CHECK_ERROR/NOT_CHECKED 阻塞。"""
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


def validate_resume_value(value: Any, *, manifest: dict) -> Optional[str]:
    """服务端 resume 载荷强校验(纯函数);返回错误码或 None 表示通过。

    校验点对齐计划 §4.5.1:checkpoint/gate_id/nonce/平台集合精确相等/五项检查
    全 true/operator_label 存在且长度受限。未知字段一律拒绝。
    """
    if not isinstance(value, dict):
        return "INVALID_TYPE"
    if str(value.get("checkpoint") or "") != CHECKPOINT:
        return "BAD_CHECKPOINT"
    if str(value.get("gate_id") or "") != GATE_ID:
        return "BAD_GATE_ID"
    if str(value.get("gate_nonce") or "") != str(manifest.get("gate_nonce") or ""):
        return "BAD_NONCE"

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

    label = value.get("operator_label")
    if not isinstance(label, str) or not label.strip() or len(label) > 120:
        return "OPERATOR_LABEL_INVALID"
    note = value.get("operator_note", "")
    if not isinstance(note, str) or len(note) > 1000:
        return "OPERATOR_NOTE_INVALID"
    allowed = {
        "checkpoint", "gate_id", "gate_nonce", "confirmed", "checks",
        "operator_label", "operator_note",
    }
    if set(value) - allowed:
        return "UNKNOWN_FIELD"
    return None


def build_gate_manifest(
    *, platform_chain: tuple[str, ...], preflight: dict, mode: str
) -> dict:
    """构造可序列化 gate manifest(权威记录由 supervisor 持久化,这里返回展示+校验最小集)。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "gate_id": GATE_ID,
        "gate_nonce": hashlib.sha256(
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
        },
        "required_platforms": [
            p for p in platform_chain if p in PLATFORM_URLS
        ],
        "platform_urls": {p: PLATFORM_URLS[p] for p in platform_chain if p in PLATFORM_URLS},
        "checklist_schema_version": CHECKLIST_SCHEMA_VERSION,
        "checklist_items": list(CHECKLIST_ITEMS),
    }


def _utc_stamp() -> str:
    import datetime as _dt

    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="microseconds")


def build_login_gate_payload(manifest: dict) -> dict:
    """构造 interrupt payload(checkpoint 契约键逐字固定)。"""
    return {
        "checkpoint": CHECKPOINT,
        "legacy_id": "login_gate",  # 新关卡,无旧名;保留字段兼容 payload 形状
        "step": 0,  # 非数字关卡,step 仅作展示占位
        "gate_id": GATE_ID,
        "gate_nonce": manifest["gate_nonce"],
        "required_platforms": manifest["required_platforms"],
        "platform_urls": manifest["platform_urls"],
        "checklist_schema_version": CHECKLIST_SCHEMA_VERSION,
        "checklist_items": list(CHECKLIST_ITEMS),
        "preflight": manifest["preflight"],
        "instructions": "请在可见浏览器页面逐平台完成登录确认并逐项勾选五项检查。",
    }


def verify_human_gate(
    state: dict, *, platform_chain: tuple[str, ...]
) -> Optional[str]:
    """搜索节点检索前的第14期人工关卡门禁(计划 A-06)。

    仅在 ``required`` / ``auto_on_fail`` 模式生效;``off`` 一律放行(走第13期
    旧技术预检兼容路径)。生效时要求 ``state.login_gate`` 是新鲜、同链、
    verdict=pass 的权威记录;否则返回错误码(fail-closed,绝不检索):

    - ``GATE_MODE_UNAVAILABLE``:配置读不到模式(异常,fail-closed);
    - ``GATE_NOT_PASSED``:无 pass 记录 / verdict 非 pass;
    - ``GATE_CHAIN_MISMATCH``:平台链与关卡记录不一致(防绕过);
    - ``GATE_EXPIRED``:超过新鲜度窗口。

    ``off`` 模式返回 None 并额外写 ``_gate_mode_off`` 由调用方自行判定 ——
    这里保持纯函数:不 emit、不改 state,便于单测。
    """
    mode = _mode()
    if mode == "off":
        return None
    if mode not in ("required", "auto_on_fail"):
        return "GATE_MODE_UNAVAILABLE"

    rec = state.get("login_gate")
    if not isinstance(rec, dict) or str(rec.get("verdict") or "") != VERDICT_PASS:
        return "GATE_NOT_PASSED"
    if int(rec.get("schema_version") or 0) != SCHEMA_VERSION:
        return "GATE_NOT_PASSED"
    if str(rec.get("platform_chain_hash") or "") != platform_chain_hash(platform_chain):
        return "GATE_CHAIN_MISMATCH"

    # 新鲜度:checked_at 到现在的分钟数 <= FRESH_MIN;时钟回拨(负数)按过期处理。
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
        "platform_chain": list(manifest["platform_chain"]),
        "platform_chain_hash": manifest["platform_chain_hash"],
        "session_id": str(session_id),
        "profile_id": str(profile_id),
        "checked_at": _utc_stamp(),
    }


# ---------------------------------------------------------------------------
# 节点主函数
# ---------------------------------------------------------------------------
def storyline_login_gate_node(state: WorkflowState) -> dict:
    mode = _mode()
    tags: list[str] = []

    # off:节点 no-op。搜索节点读不到 pass 记录会走旧技术预检兼容路径。
    if mode == "off":
        tags.append(f"{STATUS_TAG_PREFIX}_noop")
        _emit(STATUS_TAG_PREFIX + "_noop")
        return {"status_log": append_status_tag(state, *tags)}

    platform_chain = _effective_platform_chain()
    if not platform_chain:
        # 无有效平台链:fail-closed,标 unavailable,搜索节点据此阻断。
        tags.append(f"{STATUS_TAG_PREFIX}_unavailable")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                "schema_version": SCHEMA_VERSION,
                "gate_id": GATE_ID,
                "verdict": VERDICT_UNAVAILABLE,
                "reason": "empty_platform_chain",
                "checked_at": _utc_stamp(),
            },
        }

    # 1) 每次执行(含重放)先幂等取回同一个 supervisor 会话。
    client = _get_supervisor_client()
    session = client.call("create_or_get", {
        "thread_id": str(state.get("session_id") or state.get("thread_id") or "unknown"),
        "gate_id": GATE_ID,
        "platform_chain": list(platform_chain),
        "headless": False,
        "cdp_port": 9222,
        "save_root": str(state.get("storyline_outputs_root") or "outputs"),
    })
    if not session.get("ok"):
        tags.append(f"{STATUS_TAG_PREFIX}_unavailable")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                "schema_version": SCHEMA_VERSION,
                "gate_id": GATE_ID,
                "verdict": VERDICT_UNAVAILABLE,
                "reason": session.get("error", "SESSION_ERROR"),
                "checked_at": _utc_stamp(),
            },
        }
    session_id = session["session_id"]
    identity_token = session["identity_token"]

    # 2) 非交互采证(interrupt 前只采集证据,不自动扫码长等)。
    evidence = _run_noninteractive_preflight(platform_chain)
    preflight = evidence.get("preflight") or {}
    verdict = str(evidence.get("verdict") or "failed")
    manifest = build_gate_manifest(
        platform_chain=platform_chain, preflight=preflight, mode=mode
    )
    _emit(STATUS_TAG_PREFIX + "_preflight_completed", detail={"verdict": verdict})

    action = decide_gate_action(mode, verdict)
    blocker = blocker_check(preflight)

    # auto_on_fail + CHECK_ERROR/NOT_CHECKED:阻塞,不进人工也不放行。
    if action == "pass":
        rec = _verified_record(
            manifest,
            session_id=session_id,
            profile_id=session.get("profile_id", ""),
        )
        tags.append(f"{STATUS_TAG_PREFIX}_auto_passed")
        return {"status_log": append_status_tag(state, *tags), "login_gate": rec}

    if action == "block" or blocker is not None:
        tags.append(f"{STATUS_TAG_PREFIX}_blocked")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                "schema_version": SCHEMA_VERSION,
                "gate_id": GATE_ID,
                "verdict": VERDICT_UNAVAILABLE,
                "blocker": blocker or "MODE_BLOCK",
                "checked_at": _utc_stamp(),
            },
        }

    # 3) 打开平台标签页(幂等),构造并挂起人工关卡。
    client.call("open_platform_tabs", {
        "thread_id": str(state.get("session_id") or state.get("thread_id") or "unknown"),
        "gate_id": GATE_ID,
        "session_id": session_id,
        "identity_token": identity_token,
        "platforms": manifest["required_platforms"],
    })
    payload = build_login_gate_payload(manifest)
    tags.append(f"{STATUS_TAG_PREFIX}_waiting_human")
    _emit(STATUS_TAG_PREFIX + "_waiting_human")

    # interrupt():首次挂起返回 None 前抛出 GraphInterrupt;resume 后返回 resume value。
    resume_value = interrupt(payload)

    # 4) resume 后:强校验 + 同会话非交互认证复核(只有全部 LOGGED_IN 才 pass)。
    err = validate_resume_value(resume_value, manifest=manifest)
    if err is not None:
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                "schema_version": SCHEMA_VERSION,
                "gate_id": GATE_ID,
                "verdict": VERDICT_RECHECK_FAILED,
                "reason": err,
                "checked_at": _utc_stamp(),
            },
        }
    tags.append(f"{STATUS_TAG_PREFIX}_operator_confirmed")
    _emit(STATUS_TAG_PREFIX + "_operator_confirmed")

    all_ok = True
    for platform in manifest["required_platforms"]:
        check = client.call("verify_login", {
            "thread_id": str(state.get("session_id") or state.get("thread_id") or "unknown"),
            "gate_id": GATE_ID,
            "session_id": session_id,
            "identity_token": identity_token,
            "platform": platform,
            "interactive": False,
        })
        if not check.get("ok") or str(check.get("state") or "") != "LOGGED_IN":
            all_ok = False
            break

    if not all_ok:
        tags.append(f"{STATUS_TAG_PREFIX}_recheck_failed")
        _emit(STATUS_TAG_PREFIX + "_recheck_failed")
        return {
            "status_log": append_status_tag(state, *tags),
            "login_gate": {
                "schema_version": SCHEMA_VERSION,
                "gate_id": GATE_ID,
                "verdict": VERDICT_RECHECK_FAILED,
                "reason": "recheck_not_all_logged_in",
                "checked_at": _utc_stamp(),
            },
        }

    tags.append(f"{STATUS_TAG_PREFIX}_recheck_passed")
    _emit(STATUS_TAG_PREFIX + "_recheck_passed")
    rec = _verified_record(
        manifest, session_id=session_id, profile_id=session.get("profile_id", "")
    )
    return {"status_log": append_status_tag(state, *tags), "login_gate": rec}


__all__ = [
    "CHECKPOINT", "GATE_ID", "SCHEMA_VERSION", "PLATFORM_URLS", "CHECKLIST_ITEMS",
    "platform_chain_hash", "decide_gate_action", "blocker_check", "categories_from_preflight",
    "validate_resume_value", "build_gate_manifest", "build_login_gate_payload",
    "verify_human_gate", "storyline_login_gate_node",
]
