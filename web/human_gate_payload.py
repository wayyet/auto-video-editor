"""人工关卡展示载荷统一构造(2026-11-06 人工关卡与剪映草稿导入 阶段 2)。

计划 §8 阶段 2:创建台等待卡片要显示**真实 payload**——具体关卡名称、节点、
操作指引、草稿路径、issues、预览与证据 —— 而不是通用"等待人工"。

数据来源:
- interrupt payload(``scripts.resume_workflow.describe_interrupts`` 的归一形态):
  ①/② 带 ``draft_path`` / ``instructions``;
- checkpoint state values:``draft_path`` / ``draft_dir_en_branch`` 等不进
  payload 的展示字段。(2026-11-15 第六期:关卡③删除,preview/evidence/issues
  三类 QC 展示字段随 16a qc 链一并下线,本模块不再输出。)

⚠️ 契约纪律:payload 字段名不能改(nodes/_checkpoint.py 的取值匹配依赖
``checkpoint`` / ``legacy_id``);本模块只**读**payload,不回写。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: 每道关卡的展示元数据(标题 / 节点 / 专属操作提示)。
#: checkpoint 键与 interrupt payload 逐字一致(①/②)。
GATE_META: dict[str, dict[str, str]] = {
    "①": {
        "title": "① QC 降级复核",
        "node": "node_06_human_reorder",
        "action_hint": (
            "assembly QC 修复重试后仍未达标(非结构性降级);请打开 QC 报告与"
            "预览确认问题,可接受则回创建台放行(恢复值 true),需要终止则输入"
            "恢复值 reject。放行后工作流继续 node_07 时长护栏。"
        ),
    },
    "②": {
        "title": "② 添加 BGM",
        "node": "node_12_human_add_bgm",
        "action_hint": (
            "本关卡唯一检测对象是当前 Thread 的中文主草稿 AutoVideo_<thread_id>,"
            "只需在其中添加一次 BGM 并保存;en_branch_* 是英文输出分支、其他 Thread "
            "草稿都不是本关卡输入。放行后节点会尝试把音轨镜像到英文分支草稿"
            "(人工不必在两份草稿里重复添加),英文镜像结果需单独验收。"
        ),
    },
    # 第14期 Phase 4:登录人工关卡(独立 checkpoint,不是已下线的③)。
    "login_gate": {
        "title": "登录态人工确认",
        "node": "storyline_login_gate",
        "action_hint": (
            "在任务专用浏览器窗口逐平台完成登录后点击「确认恢复」;"
            "服务端会在同一会话复核全部平台登录状态,复核通过才继续检索。"
        ),
    },
}

#: 未知 checkpoint 的兜底元数据(payload 契约字段被改动时 UI 不至于全空)
_FALLBACK_META = {
    "title": "人工关卡",
    "node": "",
    "action_hint": "请按操作指引完成剪映编辑,保存并关闭剪映后确认恢复。",
}


#: login_gate 按 phase 给出的操作指引(P1:不再提示"逐项勾选五项")
_LOGIN_HINTS: dict[str, str] = {
    "waiting_human": (
        "请在已弹出的任务专用浏览器窗口完成登录(登录页已为你打开),"
        "可点「重新检测登录态」刷新状态;全部显示已登录后再点「确认恢复」。"
        "服务端会在同一浏览器会话中逐平台复核,复核通过才继续下一个节点。"
    ),
    "session_unavailable": (
        "当前没有可用的登录浏览器会话(可能是另一任务占用、浏览器异常或启动失败)。"
        "请先点击「重启登录会话」,确认浏览器窗口真正打开并出现登录页后再登录。"
    ),
    "blocked_retryable": (
        "确认轮次已达上限,不能继续提交确认。"
        "请重新开始登录确认(重置轮次)或终止任务。"
    ),
    "configuration_error": (
        "环境/配置错误导致登录检查无法执行,这不代表账号未登录;"
        "请先修复运行环境,不要反复扫码。"
    ),
    "passed": "登录关卡已通过,无需操作。",
    "cancelled": "登录关卡已取消,无需操作。",
}


def login_gate_action_hint(phase: str, schema_version: int, reason_code: str = "") -> str:
    """按 phase/schema 生成 login_gate 操作指引(纯函数,供 UI 展示)。"""
    base = _LOGIN_HINTS.get(str(phase or ""), _LOGIN_HINTS["waiting_human"])
    if schema_version < 2:
        return (
            "旧任务(schema v1):仍需逐平台勾选五项检查后提交;"
            "放行仍以服务端同一会话的登录复核为准。"
        )
    return base


_LOGIN_ACTIONS = frozenset(
    {"confirm", "retry_check", "retry_session", "retry_gate", "cancel"}
)


def _as_nonneg_int(raw: Any) -> int:
    try:
        value = int(raw or 0)
        return value if value >= 0 else 0
    except (ValueError, TypeError):
        return 0


def _as_path_str(raw: Any) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    return str(raw)


def _dir_of(draft_file: str | None) -> str | None:
    """草稿文件路径 → 其所在目录(打开草稿目录用)。"""
    if not draft_file:
        return None
    p = Path(draft_file)
    return str(p.parent if p.suffix == ".json" else p)


#: 第20期:QA 时长重试重入登录关卡时,「自动复用人工确认」被拒的原因码 → 给操作者的
#: 一句话解释。只解释为什么没能自动通过,不含会话 ID / Profile 路径 / 账号信息。
APPROVAL_REUSE_REJECT_HINTS: dict[str, str] = {
    "APPROVAL_MISSING": "本任务没有可复用的人工确认记录(确认发生在本功能上线前,或检查点较旧)",
    "APPROVAL_EXPIRED": "之前的人工确认已超过有效期(有效期自确认通过起算,不自动续期)",
    "APPROVAL_CLOCK_SKEW": "确认记录的通过时刻晚于当前时钟(服务器时钟可能发生过回拨)",
    "APPROVAL_REVOKED": "之前的确认已被撤销",
    "APPROVAL_THREAD_MISMATCH": "确认记录不属于当前任务",
    "APPROVAL_MODE_MISMATCH": "登录关卡模式与确认时不一致",
    "APPROVAL_CHAIN_MISMATCH": "检索平台链与确认时不一致",
    "APPROVAL_SCOPE_MISMATCH": "登录关卡覆盖的平台范围与确认时不一致",
    "APPROVAL_SCHEMA_MISMATCH": "确认记录的数据格式版本与当前不一致",
    "APPROVAL_POLICY_MISMATCH": "确认记录的授权策略版本与当前不一致",
    "APPROVAL_INVALID": "确认记录不完整或已损坏",
    "APPROVAL_PROFILE_UNKNOWN": "确认通过时未能识别任务专用浏览器的身份,无法证明是同一登录环境",
    "PROFILE_MISMATCH": "当前任务专用浏览器与确认通过时的不是同一个,之前的确认不再适用",
    "SESSION_UNAVAILABLE": "登录浏览器会话不可用",
    "SESSION_UNHEALTHY": "登录浏览器会话健康检查未通过",
    "FRESH_PREFLIGHT_FAILED": "重新检测登录态时并非全部平台都已登录(请看下方各平台最新状态)",
}

#: 节点写进 payload 的合法枚举值(其余一律归一为 unknown / 空,不把任意字符串渲染到页面)
_QA_REENTRY_REASONS = frozenset({"qa_duration_retry"})
#: qa_gate 判定重试时写入的 reason 文案(nodes/storyline/qa_gate.py)
_QA_RETRY_REASONS = frozenset({"总时长超限", "总时长不足"})
_QA_DURATION_STATUSES = frozenset({
    "within_tolerance", "too_long", "too_short", "unreachable", "unknown",
})
#: reason 文案缺失(旧检查点)时用时长状态枚举兜底,不把英文枚举直接甩给操作者
_QA_DURATION_STATUS_LABELS = {
    "within_tolerance": "时长在可接受区间内", "too_long": "总时长超限", "too_short": "总时长不足",
    "unreachable": "时长不可达", "unknown": "时长状态未知",
}
_REUSE_REJECT_CODES = frozenset(APPROVAL_REUSE_REJECT_HINTS)


def _fmt_seconds(ms: int) -> str:
    return f"{ms / 1000:.1f} 秒"


def _qa_reentry_explanation(v: dict[str, Any]) -> list[str]:
    """「为什么又回到登录关卡」的解释行(服务端生成,前端只渲染)。"""
    last = v["last_qa"]
    retry, limit = v["qa_retry_count"], v["qa_retry_limit"]
    if retry and limit:
        progress = f"第 {retry}/{limit} 次时长重试"
    elif retry:
        progress = f"第 {retry} 次时长重试"
    else:
        progress = "时长重试"
    if last["actual_ms"] and last["max_acceptable_ms"]:
        verdict = last["reason"] or _QA_DURATION_STATUS_LABELS.get(last["duration_status"], "时长状态未知")
        lines = [
            f"为什么又回到登录关卡:上一轮成片 {_fmt_seconds(last['actual_ms'])}不在可接受区间 "
            f"{_fmt_seconds(last['min_acceptable_ms'])}~{_fmt_seconds(last['max_acceptable_ms'])}"
            f"(目标 {_fmt_seconds(last['target_ms'])}),QA 关卡判定「{verdict}」,"
            f"安排{progress}。"
        ]
    else:
        lines = [
            f"为什么又回到登录关卡:上一轮未通过 QA 时长检查,安排{progress}。"
        ]
    lines.append(
        "时长重试要从「画面分组」重新生成文案和配音,而这条路径会再次经过登录关卡;"
        "再次停下不代表登录已失效,以关卡里各平台的最新检测状态为准。"
    )
    if v["login_gate_pass_count"] >= 1:
        lines.append(
            f"你已在本任务确认通过 {v['login_gate_pass_count']} 次;"
            "每次经过登录关卡都需要一份有效的通过记录,上一次的通过只对上一轮生效。"
        )
    reject = v["approval_reuse_rejected_reason"]
    if not v["approval_reuse_enabled"]:
        lines.append(
            "当前未开启「时长重试自动复用人工确认」(STORYLINE_LOGIN_GATE_REUSE_ON_QA_RETRY),"
            "每一轮时长重试都会再次停下等你确认。"
        )
    elif reject:
        lines.append(
            "本次已尝试自动复用你之前的确认,但未通过:"
            f"{APPROVAL_REUSE_REJECT_HINTS[reject]}({reject}),所以仍需要你再次确认。"
        )
    else:
        lines.append("本次不满足自动复用条件,仍需要你再次确认。")
    return lines


def qa_reentry_view(payload: dict[str, Any]) -> dict[str, Any] | None:
    """第20期:把节点平铺在 payload 顶层的「QA 时长重试重入」上下文归一成展示形态。

    返回 ``None`` = 不是 QA 时长重试重入,或旧检查点没有这些字段 —— 前端不展示
    解释块。所有字段按白名单 / 非负整数清洗;解释文案在服务端生成,前端不自行推断原因。
    """
    raw_reason = str(payload.get("reentry_reason") or "").strip()
    if not raw_reason:
        return None
    reason = raw_reason if raw_reason in _QA_REENTRY_REASONS else "unknown"
    raw_status = str(payload.get("last_qa_duration_status") or "").strip()
    last_reason = str(payload.get("last_qa_reason") or "").strip()
    reject = str(payload.get("approval_reuse_rejected_reason") or "").strip()
    view: dict[str, Any] = {
        "reentry_reason": reason,
        "workflow_cycle_id": _as_nonneg_int(payload.get("workflow_cycle_id")),
        "qa_retry_count": _as_nonneg_int(payload.get("qa_retry_count")),
        "qa_retry_limit": _as_nonneg_int(payload.get("qa_retry_limit")),
        "login_gate_pass_count": _as_nonneg_int(payload.get("login_gate_pass_count")),
        "last_qa": {
            "reason": last_reason if last_reason in _QA_RETRY_REASONS else "",
            "duration_status": (
                raw_status if raw_status in _QA_DURATION_STATUSES
                else ("unknown" if raw_status else "")
            ),
            "actual_ms": _as_nonneg_int(payload.get("last_qa_actual_ms")),
            "target_ms": _as_nonneg_int(payload.get("last_qa_target_ms")),
            "min_acceptable_ms": _as_nonneg_int(payload.get("last_qa_min_acceptable_ms")),
            "max_acceptable_ms": _as_nonneg_int(payload.get("last_qa_max_acceptable_ms")),
        },
        "approval_reuse_enabled": payload.get("approval_reuse_enabled") is True,
        "approval_reuse_rejected_reason": reject if reject in _REUSE_REJECT_CODES else "",
    }
    view["explanation"] = _qa_reentry_explanation(view)
    return view


def build_gate_view(item: dict[str, Any], state_values: dict[str, Any]) -> dict[str, Any]:
    """把一个挂起 interrupt 归一成 UI 展示形态(纯函数;不抛异常)。

    Args:
        item: ``describe_interrupts`` 形态 {id, checkpoint, legacy_id, step,
            instructions, payload}。
        state_values: checkpoint state values(供 payload 缺路径字段时兜底)。
    """
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    cp = str(item.get("checkpoint") or "")
    meta = GATE_META.get(cp, _FALLBACK_META)

    draft_paths: list[str] = []
    if _as_path_str(payload.get("draft_path")):
        draft_paths.append(str(payload["draft_path"]))
    if _as_path_str(payload.get("draft_dir")):
        draft_paths.append(str(payload["draft_dir"]))
    # state 兜底(payload 缺 draft_path 的旧 checkpoint)
    if not draft_paths:
        for key in ("draft_path", "draft_dir_en_branch"):
            v = _as_path_str(state_values.get(key))
            if v:
                draft_paths.append(v)

    gate: dict[str, Any] = {
        "checkpoint": cp or None,
        "legacy_id": item.get("legacy_id"),
        "step": item.get("step"),
        "interrupt_id": item.get("id"),
        "node": meta.get("node") or "",
        "title": meta.get("title") or _FALLBACK_META["title"],
        # payload 缺 instructions 键 → 用 payload.reason 兜底(历史 ③ 契约,
        # 保留为通用兜底;未知 checkpoint 由 _FALLBACK_META 接住)
        "instructions": item.get("instructions") or payload.get("reason") or "",
        "action_hint": meta.get("action_hint") or _FALLBACK_META["action_hint"],
        "draft_paths": draft_paths,
        "draft_dirs": sorted({_dir_of(p) for p in draft_paths if _dir_of(p)}),
    }

    # P1-7(2026-11-15):assembly 报告/预览/QC 状态 —— 关卡① 挂起时即可见。
    # payload 优先(① 的 extra_payload 携带),旧 checkpoint 缺字段回落 state
    # 值;① 之外关卡(②)payload 无这些键 → 走 state 兜底(通常也缺 → None,
    # UI 按缺省隐藏入口)。恢复旧的"QC 报告可从恢复面板打开"能力。
    assembly_report_path = _as_path_str(payload.get("assembly_report_path")) or _as_path_str(
        state_values.get("assembly_report_path")
    )
    assembly_preview_path = _as_path_str(payload.get("assembly_preview_path")) or _as_path_str(
        state_values.get("assembly_preview_path")
    )
    assembly_qc_status = _as_path_str(payload.get("assembly_qc_status")) or _as_path_str(
        state_values.get("assembly_qc_status")
    )
    gate["assembly_report_path"] = assembly_report_path
    gate["assembly_preview_path"] = assembly_preview_path
    gate["assembly_qc_status"] = assembly_qc_status
    warnings = payload.get("assembly_qc_warnings")
    gate["assembly_qc_warnings"] = [
        str(w) for w in warnings if isinstance(w, (str, int, float)) and str(w).strip()
    ] if isinstance(warnings, list) else []
    # assembly 产物目录(受控 open 端点用;report.md/preview.mp4 都是文件,
    # 恒取父目录 —— 与 _dir_of 的 .json 特判无关)
    artifact_dirs: list[str] = []
    for p in (assembly_report_path, assembly_preview_path):
        if not p:
            continue
        try:
            artifact_dirs.append(str(Path(p).parent))
        except OSError:  # pragma: no cover — 非法路径直接忽略
            continue
    gate["assembly_artifact_dirs"] = sorted(set(artifact_dirs))

    # 第14期 Phase 4:login_gate 专用字段白名单。只透传展示所需字段,
    # 并对未知平台/错误类型/过长文案清洗,绝不传 Cookie/凭据/Profile 绝对路径。
    if cp == "login_gate":
        from nodes.storyline.node_login_gate import (
            CHECKLIST_SCHEMA_VERSION_V1,
            PLATFORM_URLS,
            available_actions_for,
        )

        gate["gate_kind"] = "login_gate"
        gate["gate_id"] = str(payload.get("gate_id") or "login_gate")[:64]
        # nonce 只送到前端用于回传校验,不参与授权(服务端从 checkpoint 读权威值)
        gate["gate_nonce"] = str(payload.get("gate_nonce") or "")[:128]
        required = payload.get("required_platforms")
        required_clean = [
            str(p) for p in required
            if isinstance(p, str) and p in PLATFORM_URLS
        ] if isinstance(required, list) else []
        gate["required_platforms"] = required_clean
        gate["platform_urls"] = {p: PLATFORM_URLS[p] for p in required_clean}
        # P0-09:schema 版本从 payload 透传;旧 checkpoint 缺字段按 v1 处理
        try:
            schema_version = int(
                payload.get("checklist_schema_version") or CHECKLIST_SCHEMA_VERSION_V1
            )
        except (TypeError, ValueError):
            schema_version = CHECKLIST_SCHEMA_VERSION_V1
        gate["checklist_schema_version"] = schema_version
        raw_items = payload.get("checklist_items")
        gate["checklist_items"] = [
            str(i)[:160] for i in raw_items if isinstance(i, str)
        ] if isinstance(raw_items, list) else []
        if schema_version < 2 and not gate["checklist_items"]:
            # v1 存量任务字段缺失 → 按 v1 默认五项(兼容旧 checkpoint)
            from nodes.storyline.node_login_gate import CHECKLIST_ITEMS

            gate["checklist_items"] = list(CHECKLIST_ITEMS)
        preflight = payload.get("preflight")
        if isinstance(preflight, dict):
            gate["preflight"] = {
                "verdict": str(preflight.get("verdict") or "")[:40],
                "interactive": bool(preflight.get("interactive", False)),
                "checked_at": str(preflight.get("checked_at") or "")[:40],
                "results": [
                    {
                        "platform": str(r.get("platform") or "")[:20],
                        "state": str(r.get("state") or "")[:20],
                        "failure_category": str(r.get("failure_category") or "")[:40],
                        "failure_code": str(r.get("failure_code") or "")[:60],
                        # 平台侧一句话原因(MC 侧已脱敏限长),只用于展示
                        "message": str(r.get("message") or "")[:200],
                    }
                    for r in (preflight.get("results") or [])
                    if isinstance(r, dict)
                ][:20],
            }
        else:
            gate["preflight"] = {"verdict": "", "results": []}
        # 失败原因一句话(如会话管家拉不起来 / 会话启动失败),不含凭据
        gate["failure_detail"] = str(payload.get("failure_detail") or "")[:200]
        # 登录页是否已自动开进任务专用浏览器窗口(逐平台;缺字段按未知处理)
        pages_opened = payload.get("pages_opened")
        gate["pages_opened"] = {
            str(p): bool(v)
            for p, v in pages_opened.items()
            if isinstance(p, str) and p in PLATFORM_URLS
        } if isinstance(pages_opened, dict) else {}
        # Rev.2:展示 reason_code / 平台状态摘要 / 轮次 / 可用动作(全部白名单+清洗)
        gate["reason_code"] = str(payload.get("reason_code") or "")[:60]
        gate["phase"] = str(payload.get("phase") or "")[:40]
        gate["attempt_no"] = _as_nonneg_int(payload.get("attempt_no"))
        gate["max_attempts"] = _as_nonneg_int(payload.get("max_attempts"))
        # 第16期 §7.5:会话重启次数(与确认轮次独立;缺字段按 0)
        gate["session_retry_count"] = _as_nonneg_int(payload.get("session_retry_count"))
        # P0-07:动作白名单是**服务端授权**。payload 缺字段(极老 checkpoint)时
        # 由节点侧同一函数按 phase 派生,绝不由前端或空列表推导。
        available = payload.get("available_actions")
        if isinstance(available, list):
            allowed_actions = [
                str(a) for a in available
                if isinstance(a, str) and a in _LOGIN_ACTIONS
            ]
        else:
            allowed_actions = available_actions_for(
                gate["phase"] or "waiting_human",
                gate["attempt_no"],
                gate["max_attempts"] or 3,
            )
        gate["available_actions"] = allowed_actions
        blockers = payload.get("blocker_platforms")
        gate["blocker_platforms"] = [
            str(p) for p in blockers
            if isinstance(p, str) and p in PLATFORM_URLS
        ] if isinstance(blockers, list) else []
        # 平台状态行:仅服务端白名单平台,字段限长
        gate["platform_states"] = {
            str(r.get("platform")): str(r.get("state") or "")[:24]
            for r in (gate.get("preflight", {}).get("results") or [])
            if isinstance(r, dict) and str(r.get("platform") or "") in PLATFORM_URLS
        }
        # P1(2026-12-12):action_hint 按 phase/schema 生成,不再提示"五项勾选"
        gate["action_hint"] = login_gate_action_hint(
            gate["phase"], schema_version, gate["reason_code"]
        )
        # 第20期:QA 时长重试重入时「为什么又回到登录关卡」的解释(None = 不展示)
        gate["qa_reentry"] = qa_reentry_view(payload)
        # 不展示草稿路径等无关字段(登录关卡无草稿)
        gate["draft_paths"] = []
        gate["draft_dirs"] = []
    return gate


def build_gate_views(
    interrupts: list[dict[str, Any]], state_values: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """批量构造(顺序保持 snapshot.interrupts 原序,UI 单挂起自动选中依赖它)。"""
    values = state_values or {}
    return [build_gate_view(item, values) for item in (interrupts or [])]


#: 创建台恢复面板的全局提示(计划 §8 阶段 2:恢复值固定默认 JSON true,
#: 页面必须说明"该操作只恢复工作流,不会自动完成剪辑"。2026-11-20 关卡①
#: 改条件挂起后,关卡动作不再默认是"剪映编辑",改为按各关卡指引处理)
COMMON_RESUME_NOTE = (
    "确认恢复只负责继续工作流;请先按当前关卡的操作指引完成处理"
    "(如需在剪映中编辑,先保存并关闭剪映),再点击恢复。放行值保持 true 即可。"
)


__all__ = [
    "COMMON_RESUME_NOTE",
    "GATE_META",
    "build_gate_view",
    "build_gate_views",
    "login_gate_action_hint",
    "qa_reentry_view",
]
