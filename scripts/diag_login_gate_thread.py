#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""第16期 §8 阶段 0/1/6:登录人工关卡现场**只读**诊断。

只读保证:不写 outputs/、不改 checkpoint / manifest / 锁文件,不调用 supervisor / 数据库 / 网络。
输出里不含 gate_nonce / identity_token / Cookie / Profile 路径(只打印白名单字段)。

回答三个问题:
  1. 最后一次登录关卡挂起之后,是否真的启动了中文检索 / 汇合 / 文案(P0 越关嫌疑)?
  2. 该 Thread 的 manifest 里 attempt_no 是否大于**同一条 manifest 自己的** max_attempts(计数异常)?
  3. 操作员做过哪些恢复动作(confirm / retry_session / ...),各几次?

数据来源(都在 outputs/<thread_id>/ 或 outputs/.login_supervisor/ 下):
  - agent_gate/events.jsonl      Agent 任务与 waiting_human 时间线(只含需要 Agent 的节点,
                                  search_web_topic / web_topic_join 这类普通节点不在其中);
  - console_run.json             resumes[]:每次恢复的动作与时间;
  - .login_supervisor/state/gate_manifests.json   关卡 manifest(phase / attempt_no / max_attempts ...);
  - storyline/*.json             产物 mtime(辅助证据,只能与事件时间线配合,不能单独定案)。
可选 --events-file:工作流事件导出(JSON 数组或 JSONL;字段 id / event_type / node_id /
attempt / occurred_at / payload),用于 §8 阶段 1.3 的完整判定矩阵(含 search/join 节点)。

用法(项目根目录,PowerShell):
    .\\.venv\\Scripts\\python.exe scripts\\diag_login_gate_thread.py console-3f9d3a207c6e
    .\\.venv\\Scripts\\python.exe scripts\\diag_login_gate_thread.py console-3f9d3a207c6e --events-file events_export.jsonl

退出码:0=未发现异常;2=Thread 目录不存在;3=发现 P0 越关嫌疑或 attempt_no 超过其 max_attempts。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_NODE = "storyline_login_gate"
GATE_CHECKPOINT = "login_gate"
#: 登录关卡未通过时本轮**不得**启动的下游节点(§8 阶段 1.2 第 5 步)
P0_NODES = (
    "storyline_search_web_topic",
    "storyline_web_topic_join",
    "storyline_generate_script",
)
_PASS_PROGRESS_SUFFIXES = ("_recheck_passed", "_auto_passed")


# ---------------------------------------------------------------------------
# 读取工具(全部只读,失败返回空值)
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _load_events_file(path: Path) -> list[dict]:
    """工作流事件导出:JSON 数组 / {"events": [...]} / JSONL 都接受。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        doc = json.loads(text)
    except ValueError:
        return _read_jsonl(path)
    if isinstance(doc, list):
        return [r for r in doc if isinstance(r, dict)]
    if isinstance(doc, dict) and isinstance(doc.get("events"), list):
        return [r for r in doc["events"] if isinstance(r, dict)]
    return []


def _ts(value: Any) -> Optional[float]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _fmt(ts: Optional[float]) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:%M:%S UTC")


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 判定逻辑(纯函数,便于单测)
# ---------------------------------------------------------------------------
def judge_local(events: list[dict], manifests: list[dict]) -> dict:
    """基于 agent_gate/events.jsonl + manifest 的本地判定(只覆盖 Agent 任务节点)。"""
    waits = [
        e for e in events
        if e.get("event") == "waiting_human" and GATE_CHECKPOINT in (e.get("checkpoints") or [])
    ]
    if not waits:
        return {"verdict": "no_wait", "text": "未找到登录关卡 waiting_human 记录,无需判定越关。"}
    last_wait = _ts(waits[-1].get("ts"))
    passes = [
        _ts(m.get("updated_at")) for m in manifests
        if m.get("verdict") == "pass" and m.get("phase") == "passed"
    ]
    later_passes = [p for p in passes if p is not None and last_wait is not None and p > last_wait]
    started = [
        (_ts(e.get("ts")), str(e.get("node")))
        for e in events
        if e.get("event") == "task_created" and e.get("node") in P0_NODES
        and _ts(e.get("ts")) is not None and last_wait is not None and _ts(e.get("ts")) > last_wait
    ]
    if not started:
        return {
            "verdict": "no_bypass",
            "text": (
                f"最后一次登录关卡挂起({_fmt(last_wait)})之后,没有 {'/'.join(P0_NODES)} 的 Agent 任务被创建 → "
                "未发现越关;监控页 #12+ 的「已完成」更像上一轮遗留(推断 A 成立)。"
                "注意:本判定只覆盖需要 Agent 任务的节点,完整矩阵请用 --events-file。"
            ),
        }
    first_ts, first_node = min(started, key=lambda x: x[0])
    if later_passes and first_ts >= min(later_passes):
        return {
            "verdict": "legit_after_pass",
            "text": f"挂起后 {_fmt(first_ts)} 启动了 {first_node},之前已有合法 pass({_fmt(min(later_passes))})→ 属合法放行。",
        }
    return {
        "verdict": "p0_suspect",
        "text": (
            f"P0 嫌疑:最后一次关卡挂起({_fmt(last_wait)})之后、没有更晚的 pass 记录,却在 {_fmt(first_ts)} "
            f"创建了 {first_node} 的任务。请立刻冻结发布,按 §8 阶段 1.3 检查 STORYLINE_LOGIN_HUMAN_GATE=off / 路由 verdict / 图版本。"
        ),
    }


def _event_name(row: dict) -> str:
    """node.progress 的业务事件名:payload.summary.event 或平铺的 summary.event。"""
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else row
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    return str(summary.get("event") or "")


def judge_events(rows: Iterable[dict]) -> dict:
    """§8 阶段 1.3 判定矩阵(输入=工作流事件导出)。"""
    items = list(rows)
    items.sort(key=lambda r: _int(r.get("id")) if str(r.get("id") or "").isdigit() else 10**18)
    idx = -1
    for i, r in enumerate(items):
        if r.get("node_id") == GATE_NODE and r.get("event_type") == "node.waiting_input":
            idx = i
    if idx < 0:
        for i, r in enumerate(items):
            if r.get("event_type") == "run.interrupted":
                idx = i
    if idx < 0:
        return {"verdict": "no_wait", "text": "事件里没有登录关卡的 node.waiting_input / run.interrupted。"}
    after = items[idx + 1:]
    started = [
        (i, r) for i, r in enumerate(after)
        if r.get("event_type") == "node.started" and r.get("node_id") in P0_NODES
    ]
    if not started:
        return {
            "verdict": "no_bypass",
            "text": "关卡挂起之后没有 search/join/generate_script 的 node.started → 未发现越关,A 成立(状态表混合了历史轮次)。",
        }
    first_i, first = started[0]
    passed_before = any(
        r.get("event_type") == "node.progress" and _event_name(r).endswith(_PASS_PROGRESS_SUFFIXES)
        for r in after[:first_i]
    )
    if passed_before:
        return {
            "verdict": "legit_after_pass",
            "text": f"{first.get('node_id')} 启动前已有 recheck_passed/auto_passed → 合法放行;若页面仍显示等待,检查 SSE cursor / 投影延迟。",
        }
    return {
        "verdict": "p0_suspect",
        "text": (
            f"P0:关卡挂起后启动了 {first.get('node_id')}(事件 id={first.get('id')}),其前没有 pass 事件。"
            "冻结发布,检查 STORYLINE_LOGIN_HUMAN_GATE=off / 路由 verdict / 图版本 / 屏障轮次隔离。"
        ),
    }


def attempt_anomalies(manifests: list[dict]) -> list[str]:
    """attempt_no 必须与**同一条 manifest 的** max_attempts 比较,而不是当前进程配置。"""
    out: list[str] = []
    for m in manifests:
        attempt, limit = _int(m.get("attempt_no")), _int(m.get("max_attempts"))
        if limit and attempt > limit:
            out.append(
                f"workflow_attempt_id={m.get('workflow_attempt_id')} attempt_no={attempt} > max_attempts={limit}"
            )
    return out


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
_MANIFEST_FIELDS = (
    "workflow_attempt_id", "phase", "verdict", "reason_code", "attempt_no", "max_attempts",
    "session_retry_count", "reentry_count", "reentry_max", "created_at", "updated_at",
)


def build_report(thread_id: str, outputs_root: Path, events_file: Optional[Path] = None) -> tuple[list[str], int]:
    lines: list[str] = []
    code = 0
    task_dir = outputs_root / thread_id
    if not task_dir.is_dir():
        return [f"[错误] Thread 目录不存在:{task_dir}"], 2

    lines.append(f"== 登录关卡现场只读诊断:{thread_id} ==")
    lines.append(f"outputs 根目录:{outputs_root}")

    # 1) manifests
    manifests_doc = _read_json(outputs_root / ".login_supervisor" / "state" / "gate_manifests.json") or {}
    all_manifests = manifests_doc.get("manifests") if isinstance(manifests_doc.get("manifests"), dict) else {}
    mine = sorted(
        (m for m in all_manifests.values() if isinstance(m, dict) and m.get("thread_id") == thread_id),
        key=lambda m: str(m.get("created_at") or ""),
    )
    lines.append("")
    lines.append(f"[1] 关卡 manifest({len(mine)} 条;已省略 gate_nonce / session_ref / preflight 明细)")
    for m in mine:
        lines.append("  - " + " ".join(f"{k}={m.get(k)!r}" for k in _MANIFEST_FIELDS if k in m))
    global_max = max((_int(m.get("attempt_no")) for m in all_manifests.values() if isinstance(m, dict)), default=0)
    lines.append(f"  全库 {len(all_manifests)} 条 manifest 中 attempt_no 最大值 = {global_max}")
    anomalies = attempt_anomalies(mine)
    if anomalies:
        code = 3
        lines.append("  [异常] " + "; ".join(anomalies))
        lines.append("  → 追查:旧版本遗留 / retry_gate 重置 / CAS 写回 / 重复 confirm 审计(§7.6)。")
    else:
        lines.append("  attempt_no 均未超过各自 manifest 的 max_attempts(截图里的 attempt_no=19 在本地 manifest 中未复现)。")

    # 2) 恢复动作
    run_doc = _read_json(task_dir / "console_run.json") or {}
    resumes = run_doc.get("resumes") if isinstance(run_doc.get("resumes"), list) else []
    lines.append("")
    lines.append(f"[2] 恢复动作(console_run.json resumes,共 {len(resumes)} 次)")
    actions: Counter[str] = Counter()
    for r in resumes:
        value = r.get("value") if isinstance(r, dict) and isinstance(r.get("value"), dict) else {}
        action = str(value.get("action") or ("(非结构化)" if r.get("value") is not None else ""))
        actions[action] += 1
        lines.append(f"  - {r.get('at')} checkpoint={r.get('checkpoint')} action={action} attempt_id={r.get('attempt_id')}")
    if actions:
        lines.append("  汇总:" + ", ".join(f"{k}×{v}" for k, v in actions.items()))

    # 3) Agent 时间线 + 本地判定
    events = _read_jsonl(task_dir / "agent_gate" / "events.jsonl")
    lines.append("")
    lines.append(f"[3] agent_gate/events.jsonl 关键事件({len(events)} 行)")
    for e in events:
        name = e.get("event")
        if name in ("waiting_human", "worker_started", "drive_finished") or (
            name == "task_created" and e.get("node") in P0_NODES
        ):
            extra = e.get("checkpoints") or e.get("mode") or e.get("node") or e.get("outcome") or ""
            lines.append(f"  - {e.get('ts')} {name} {extra}")
    local = judge_local(events, mine)
    lines.append(f"  本地判定[{local['verdict']}]:{local['text']}")
    if local["verdict"] == "p0_suspect":
        code = 3

    # 4) 工作流事件导出(可选)
    if events_file is not None:
        rows = _load_events_file(events_file)
        lines.append("")
        lines.append(f"[4] 工作流事件导出 {events_file}({len(rows)} 条)")
        full = judge_events(rows)
        lines.append(f"  矩阵判定[{full['verdict']}]:{full['text']}")
        if full["verdict"] == "p0_suspect":
            code = 3
    else:
        lines.append("")
        lines.append("[4] 未提供 --events-file:search/join 节点的 node.started 需从 /api/workflow/runs/<thread>/events 导出后再判定。")

    # 5) 产物 mtime(辅助)
    lines.append("")
    lines.append("[5] storyline 产物 mtime(辅助证据,须结合事件定案)")
    sdir = task_dir / "storyline"
    rows2: list[tuple[float, str, int]] = []
    if sdir.is_dir():
        for p in sdir.glob("*.json"):
            try:
                st = p.stat()
            except OSError:
                continue
            rows2.append((st.st_mtime, p.name, st.st_size))
    for mtime, name, size in sorted(rows2):
        lines.append(f"  - {datetime.fromtimestamp(mtime, tz=timezone.utc).strftime('%m-%d %H:%M:%S UTC')} {name} ({size}B)")

    gate_art = _read_json(sdir / "login_gate.json") or {}
    if gate_art:
        lines.append("")
        lines.append(
            "[6] login_gate.json:" + " ".join(
                f"{k}={gate_art.get(k)!r}"
                for k in ("status", "phase", "reason_code", "attempt_no", "max_attempts", "updated_at")
            )
        )
        states = {
            str(r.get("platform")): str(r.get("state"))
            for r in (gate_art.get("platform_results") or []) if isinstance(r, dict)
        }
        if states:
            lines.append(f"    平台状态:{states}")
    return lines, code


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="登录人工关卡现场只读诊断(第16期)")
    parser.add_argument("thread_id", help="例如 console-3f9d3a207c6e")
    parser.add_argument("--outputs-root", default=str(REPO_ROOT / "outputs"), help="outputs 根目录")
    parser.add_argument("--events-file", default="", help="工作流事件导出文件(JSON/JSONL),可选")
    args = parser.parse_args(argv)
    try:  # Windows 控制台默认编码可能不是 UTF-8
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    events_file = Path(args.events_file) if args.events_file else None
    lines, code = build_report(args.thread_id, Path(args.outputs_root), events_file)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
