"""无人值守驱动:反复拉起 Agent 处理待办任务,直到流水线完成,或停在人工关卡。

为什么要这一层(而不是让一个 Agent 会话一直循环):
    - 每个会话的上下文会越攒越大(每个视频任务带 ~6 张图)。
    - 会话会因为 --max-turns / --max-steps / 超时 / 额度而结束。
    - 任务协议是无状态的(task_id 由请求内容哈希而来),所以「结束了就再拉起一个」天然安全。

退出码(CLI 用):0 完成;1 流水线失败;2 缺少输入;3 超出预算;4 Agent 没进展;
               5 worker 崩溃且不能自动恢复;10 停在人工关卡,等真人;130 已取消。
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from agent_gate import runner, service
from agent_gate.diagnostics import redact_error_detail
from agent_gate.launcher import AgentLauncher, summarize_output
from agent_gate.mailbox import Mailbox, atomic_write_json, read_json
from agent_gate.protocol import utc_now

EXIT_CODES = {"done": 0, "failed": 1, "need_input": 2, "budget": 3, "stalled": 4,
              "crashed": 5, "ask_human": 10, "cancelled": 130}

#: Agent 连续无进展后,给 Worker 优雅降级收敛的时间预算(秒)。
#: 只用于 stalled 后的收敛,不替代 DEFAULT_TIMEOUT_S / session_timeout_s / max_wall_s。
def _drain_grace_default() -> float:
    try:
        value = float(os.environ.get("AGENT_GATE_DEGRADED_DRAIN_GRACE_S", "30"))
    except (TypeError, ValueError):
        return 30.0
    return max(5.0, min(300.0, value))


DEGRADED_DRAIN_GRACE_S = _drain_grace_default()
DEGRADED_TASK_REASON = "agent_unavailable"
DEGRADED_TASK_MESSAGE = "Agent 连续无进展,任务已进入降级处理"

BATCH_PROMPT = (
    "你是 video-agent 流水线的「大模型」。thread_id={thread_id}。\n"
    "只做一件事:答题。步骤:\n"
    "1. 调 gate_next_tasks(thread_id=\"{thread_id}\", wait_s=5, limit={batch}) 取待办任务。\n"
    "2. 对返回的每个任务:读它的 prompt 和图片,按要求产出答案,调 gate_submit_result 提交。\n"
    "3. 本会话累计答完 {batch} 个任务,或者取不到任务,就立刻结束。\n"
    "   返回里 deferred_tasks 大于 0 表示还有任务因为图片太多没给你:累计不到 {batch} 个时,再取一次。\n"
    "不要等人工关卡,不要调用任何 resume,不要启动新运行。\n"
)


def _identity(proc: Any) -> dict[str, Any] | None:
    if proc is None:
        return None
    try:
        from runtime.process_identity import get_process_identity

        return get_process_identity(int(proc.pid))
    except Exception:
        return None


def _terminate_process(proc: Any, *, grace_s: float = 5.0) -> None:
    """先温和终止独立进程组，宽限期后强制整树清理。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.terminate()
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.wait(timeout=max(0.1, grace_s))
        return
    except Exception:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15, check=False)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


#: Agent 会话错误摘要上限(脱敏后);不把完整 stderr / 命令行写进事件与 UI。
_AGENT_ERR_SUMMARY_LIMIT = 300


def summarize_agent_session_error(res: Any, *, has_progress: bool) -> dict[str, Any]:
    """第15期 阶段 4:把一次 Agent 会话的失败信号归一成结构化、脱敏摘要。

    只记录白名单字段:错误阶段(startup / execution / shutdown)、错误代码、
    是否有进展,以及有限长度的 stderr 摘要;returncode / timed_out 由
    ``agent_session`` 事件原有字段携带,避免重复键。
    观测写入失败或字段缺失都不得改变 drive 状态机。
    """
    stderr = str(getattr(res, "stderr", "") or "")
    low = stderr.lower()
    rc = int(getattr(res, "returncode", 0) or 0)
    timed_out = bool(getattr(res, "timed_out", False))
    if "startup" in low:
        stage = "startup"
    elif "shutdown" in low or "close failed" in low:
        stage = "shutdown"
    elif rc != 0 or timed_out or stderr.strip():
        stage = "execution"
    else:
        stage = "none"
    if timed_out:
        code = "agent_timeout"
    elif "runtime_shutdown_failed" in low:
        code = "runtime_shutdown_failed"
    elif "startup cleanup failed" in low or "runtime startup" in low:
        code = "runtime_startup_cleanup_failed"
    elif rc != 0 or stderr.strip():
        code = "agent_session_failed"
    else:
        code = ""
    return {
        "error_stage": stage,
        "error_code": code,
        "has_progress": has_progress,
        "stderr_summary": redact_error_detail(stderr[-1000:], limit=_AGENT_ERR_SUMMARY_LIMIT),
    }


def drain_worker_after_agent_failure(
    mb: Mailbox,
    *,
    thread_id: str,
    grace_s: float = DEGRADED_DRAIN_GRACE_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    stop_event: Optional[threading.Event] = None,
    wall_deadline: Optional[float] = None,
    session_count: int = 0,
    reason: str = "agent_no_progress",
    last_agent_error: Optional[dict[str, Any]] = None,
    stall_limit: int = 0,
) -> dict[str, Any]:
    """Agent 无进展后的降级收敛:关闭待办任务,让 Worker 自己完成异常降级。

    本函数**不会**启动 Agent 会话,也**不会**终止 Worker。每轮都会重新关闭
    pending 任务,因此下游节点新产生的 LLM 调用也会被及时收敛。
    """
    started = clock()
    deadline = started + max(0.0, grace_s)
    if wall_deadline is not None:
        deadline = min(deadline, wall_deadline)
    closed = 0

    def result(outcome: str, *, why: str, st: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        payload = {
            "outcome": outcome,
            "degraded": True,
            "reason": why,
            "degraded_tasks": closed,
            "answered_tasks": (st or {}).get("answered_tasks", mb.count("result")),
            "worker_state": (st or {}).get("worker_state"),
            "session_count": session_count,
            "duration_ms": int((clock() - started) * 1000),
        }
        mb.log_event("drive_degraded_drain_completed", thread_id=thread_id, **payload)
        return payload

    stalled_payload: dict[str, Any] = {
        "thread_id": thread_id, "reason_code": reason,
        "session_count": session_count, "pending_task_count": len(mb.pending_ids()),
        "stall_limit": stall_limit,
    }
    if last_agent_error:
        stalled_payload["last_agent_error"] = last_agent_error
    mb.log_event("drive_stalled_detected", **stalled_payload)
    mb.log_event("drive_degraded_drain_started", thread_id=thread_id, reason_code=reason,
                 grace_s=grace_s, session_count=session_count)
    while True:
        if stop_event is not None and stop_event.is_set():
            return result("cancelled", why="cancelled")
        pending = mb.pending_ids()
        for tid in pending:
            try:
                outcome = mb.close_task_if_pending(tid, DEGRADED_TASK_REASON, DEGRADED_TASK_MESSAGE)
            except (OSError, ValueError) as e:
                # 损坏的任务文件不能被当成成功关闭,也不能中断整个收敛循环。
                mb.log_event("task_degraded_close_failed", thread_id=thread_id, task_id=tid,
                             reason_code="task_unreadable", error=f"{type(e).__name__}: {e}"[:300])
                continue
            if outcome == "closed":
                closed += 1
                mb.log_event("task_degraded_closed", thread_id=thread_id, task_id=tid,
                             reason_code="agent_task_aborted")
        try:
            st = service.status_summary(mb, thread_id=thread_id)
        except Exception:  # noqa: BLE001 — 状态读取失败不阻塞收敛,继续到期限判定
            st = {}
        state = st.get("worker_state")
        action = st.get("next_action")
        if state == "completed" or action == "done":
            return result("done", why=reason, st=st)
        if state == "waiting_human" or action == "ask_human":
            return result("ask_human", why=reason, st=st)
        if state == "failed" or action == "report_failure":
            return result("failed", why=reason, st=st)
        if state == "crashed":
            return result("crashed", why=reason, st=st)
        now = clock()
        if now >= deadline:
            mb.log_event("drive_degraded_drain_timeout", thread_id=thread_id,
                         reason_code="degraded_drain_timeout", session_count=session_count,
                         pending_task_count=len(mb.pending_ids()), degraded_task_count=closed,
                         worker_state=state)
            return result("stalled", why="degraded_drain_timeout", st=st)
        mb.log_event("drive_degraded_drain_progress", thread_id=thread_id,
                     pending_task_count=len(pending), degraded_task_count=closed,
                     worker_state=state)
        sleep(min(0.25, max(0.0, deadline - now)))


def drive(
    *,
    thread_id: str,
    outputs_root: str | Path,
    graph_factory: str,
    launcher: AgentLauncher,
    initial_state_file: Optional[Path] = None,
    resume_file: Optional[Path] = None,
    continue_after_failure: bool = False,
    batch: int = 5,
    max_sessions: int = 40,
    max_wall_s: float = 7200.0,
    poll_s: float = 2.0,
    stall_limit: int = 2,
    auto_restart: bool = True,
    stop_event: Optional[threading.Event] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    degraded_drain_grace_s: float = DEGRADED_DRAIN_GRACE_S,
) -> dict[str, Any]:
    """监督 worker 与 Agent 会话，并持久化 Web 控制面需要的控制/结果文件。"""
    if sum((initial_state_file is not None, resume_file is not None, continue_after_failure)) > 1:
        return {"outcome": "need_input", "exit_code": 2,
                "message": "initial_state_file / resume_file / continue_after_failure 互斥"}
    mb = Mailbox(runner.gate_root(outputs_root, thread_id))
    stop = stop_event or threading.Event()
    previous_handlers: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        def _request_stop(_signum: int, _frame: Any) -> None:
            stop.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                previous_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _request_stop)
            except (ValueError, OSError):
                pass
    t0 = clock()
    sessions = 0
    stalled = 0
    restarts = 0
    worker_proc: Any = None
    agent_proc: Any = None
    attached_worker_identity: dict[str, Any] | None = None

    def _identity_for_pid(pid: int) -> dict[str, Any] | None:
        try:
            from runtime.process_identity import get_process_identity

            return get_process_identity(pid)
        except Exception:
            return None

    self_identity = _identity_for_pid(os.getpid())

    def write_control(state: str) -> None:
        nonlocal attached_worker_identity
        status = mb.read_status() or {}
        worker_identity = _identity(worker_proc)
        if worker_proc is None and status.get("pid") and (
            attached_worker_identity is None
            or attached_worker_identity.get("pid") != int(status["pid"])
        ):
            attached_worker_identity = _identity_for_pid(int(status["pid"]))
        agent_identity = _identity(agent_proc)
        atomic_write_json(
            mb.root / "drive_control.json",
            {
                "thread_id": thread_id,
                "state": state,
                "updated_at": utc_now(),
                "drive": {
                    "pid": os.getpid(),
                    "token": (self_identity or {}).get("token"),
                },
                "worker": {
                    "pid": (worker_proc.pid if worker_proc is not None else status.get("pid")),
                    "token": (worker_identity or attached_worker_identity or {}).get("token"),
                    "state": status.get("state"),
                    "heartbeat_at": status.get("heartbeat_at"),
                },
                "agent": {
                    "pid": (agent_proc.pid if agent_proc is not None else None),
                    "token": (agent_identity or {}).get("token"),
                },
                "sessions": sessions,
            },
        )

    def watch_cancel() -> None:
        while not stop.wait(0.25):
            try:
                if (mb.root / "cancel_request.json").exists():
                    stop.set()
                    return
            except OSError:
                return

    threading.Thread(target=watch_cancel, daemon=True, name=f"drive-cancel-{thread_id}").start()

    termination_done = False
    keep_worker = False

    def terminate_worker(reason: str = "finish") -> None:
        """幂等的 Worker 清理;只由本方法负责,finish 与 finally 不会重复强杀。"""
        nonlocal termination_done
        if termination_done:
            return
        termination_done = True
        mb.log_event("worker_termination_requested", reason=reason, thread_id=thread_id,
                     worker_pid=(worker_proc.pid if worker_proc is not None
                                 else (attached_worker_identity or {}).get("pid")))
        try:
            if worker_proc is not None:
                _terminate_process(worker_proc)
            elif attached_worker_identity:
                from runtime.process_identity import get_process_group_id, process_matches

                pid = int(attached_worker_identity.get("pid") or 0)
                token = attached_worker_identity.get("token")
                markers = () if os.name == "nt" else ("agent_gate", "worker")
                if pid and process_matches(pid, token, markers):
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                       capture_output=True, timeout=30, check=False)
                    else:
                        pgid = get_process_group_id(pid) or pid
                        os.killpg(pgid, signal.SIGTERM)
                        deadline = time.monotonic() + 5.0
                        while time.monotonic() < deadline and process_matches(pid, token, markers):
                            time.sleep(0.1)
                        if process_matches(pid, token, markers):
                            os.killpg(pgid, signal.SIGKILL)
            mb.log_event("worker_termination_completed", reason=reason, thread_id=thread_id)
        except (OSError, subprocess.SubprocessError) as e:
            # 留痕但不让终止失败覆盖已有的主要运行错误。
            mb.log_event("worker_termination_failed", reason=reason, thread_id=thread_id,
                         error=f"{type(e).__name__}: {e}"[:300])

    def finish(outcome: str, **extra: Any) -> dict[str, Any]:
        nonlocal keep_worker
        if outcome not in ("done", "ask_human"):
            terminate_worker(f"finish:{outcome}")
        else:
            keep_worker = True
        if agent_proc is not None and agent_proc.poll() is None:
            _terminate_process(agent_proc)
        try:
            st = service.status_summary(mb, thread_id=thread_id)
        except Exception:
            st = {}
        result = {"outcome": outcome, "exit_code": EXIT_CODES[outcome], "sessions": sessions,
                  "status": st, "finished_at": utc_now(), **extra}
        atomic_write_json(mb.root / "drive_result.json", result)
        mb.log_event("drive_finished", outcome=outcome, sessions=sessions)
        write_control("finished")
        stop.set()
        return result

    def spawn(mode: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal worker_proc
        res = runner.spawn_worker(
            thread_id=thread_id,
            outputs_root=outputs_root,
            graph_factory=graph_factory,
            mode=mode,
            return_process=True,
            **kwargs,
        )
        if res.get("ok"):
            worker_proc = res.get("process")
            write_control("running")
        elif res.get("code") == "already_running":
            write_control("running")
        return res

    write_control("starting")
    try:
        if resume_file is not None:
            values = read_json(Path(resume_file))
            if not isinstance(values, dict) or not values:
                return finish("need_input", message="resume_file 必须是非空 JSON 对象")
            res = spawn("resume", resume_values=values)
            if not res.get("ok"):
                return finish("failed", message=str(res))
        elif continue_after_failure:
            res = spawn("continue_after_crash")
            if not res.get("ok"):
                return finish("crashed", message=f"续跑被拒:{res}")

        while True:
            if stop.is_set():
                return finish("cancelled")
            st = service.status_summary(mb, thread_id=thread_id)
            action = st["next_action"]

            if action == "done":
                return finish("done")
            if action == "ask_human":
                return finish("ask_human")
            if action == "report_failure":
                return finish("failed")

            if action == "start_run":
                if initial_state_file is None:
                    return finish("need_input", message="还没有这个 thread 的运行记录:请给初始 state 文件或 --video")
                res = spawn("start", initial_state_file=initial_state_file)
                if not res.get("ok") and res.get("code") != "already_running":
                    return finish("failed", message=str(res))
                continue

            if action == "restart_worker":
                if not auto_restart or restarts >= 1:
                    return finish("crashed", message="worker 心跳过期,且已自动恢复过 1 次或被禁用")
                restarts += 1
                mb.log_event("drive_restart_worker")
                res = spawn("continue_after_crash")
                if not res.get("ok"):
                    return finish("crashed", message=f"自动重启被拒:{res}")
                continue

            if clock() - t0 > max_wall_s:
                return finish("budget", message=f"超过 max_wall_s={max_wall_s:.0f}")

            if action == "answer_tasks":
                if sessions >= max_sessions:
                    return finish("budget", message=f"超过 max_sessions={max_sessions}")
                sessions += 1
                before = st["answered_tasks"]
                prompt = BATCH_PROMPT.format(thread_id=thread_id, batch=batch)

                def agent_started(proc: Any) -> None:
                    nonlocal agent_proc
                    agent_proc = proc
                    write_control("answering")

                if isinstance(launcher, AgentLauncher):
                    res = launcher.run(prompt, stop_event=stop, on_start=agent_started)
                else:  # 测试/自定义 launcher 保留旧 run(prompt) 契约
                    res = launcher.run(prompt)
                agent_proc = None
                write_control("running")
                if getattr(res, "cancelled", False) or stop.is_set():
                    return finish("cancelled")
                sdir = mb.root / "agent_sessions"
                sdir.mkdir(parents=True, exist_ok=True)
                (sdir / f"{sessions:03d}.out.txt").write_text(res.stdout[-6000:], encoding="utf-8")
                (sdir / f"{sessions:03d}.err.txt").write_text(res.stderr[-3000:], encoding="utf-8")
                after = service.status_summary(mb, thread_id=thread_id)["answered_tasks"]
                has_progress = after > before
                try:
                    session_error = summarize_agent_session_error(res, has_progress=has_progress)
                except Exception:  # noqa: BLE001 — 观测失败不得改变状态机
                    session_error = {}
                try:
                    mb.log_event("agent_session", n=sessions, returncode=res.returncode,
                                 timed_out=res.timed_out, answered_before=before,
                                 answered_after=after,
                                 **session_error, **summarize_output(launcher.name, res.stdout))
                except Exception:  # noqa: BLE001 — 观测写入失败不改变状态机
                    pass
                stalled = 0 if has_progress else stalled + 1
                if stalled >= stall_limit:
                    # 不再直接 finish("stalled") 杀掉 Worker:先关闭待办任务,
                    # 让 Worker 读到 error 后执行节点已有的异常降级与 checkpoint。
                    write_control("degraded_drain")
                    drain = drain_worker_after_agent_failure(
                        mb,
                        thread_id=thread_id,
                        grace_s=degraded_drain_grace_s,
                        clock=clock,
                        sleep=sleep,
                        stop_event=stop,
                        wall_deadline=t0 + max_wall_s,
                        session_count=sessions,
                        last_agent_error=session_error,
                        stall_limit=stall_limit,
                    )
                    error_hint = ""
                    if session_error.get("error_code"):
                        error_hint = (f",last_agent_error={session_error['error_code']}"
                                      f"/{session_error['error_stage']}")
                    return finish(
                        drain["outcome"],
                        degraded=True,
                        degraded_reason=drain["reason"],
                        degraded_tasks=drain["degraded_tasks"],
                        last_agent_error=session_error,
                        message=(f"连续 {stalled} 个 Agent 会话没有提交任何答案,已进入降级收敛;"
                                 f"worker={drain.get('worker_state')},"
                                 f"degraded_tasks={drain['degraded_tasks']}{error_hint},见 {sdir}"),
                    )
                continue

            write_control("waiting")
            sleep(poll_s)   # action == "wait":worker 在算,没有待办任务
    except BaseException as e:
        return finish("failed", message=f"{type(e).__name__}: {e}"[:2000])
    finally:
        if not keep_worker:
            terminate_worker("finally")
        if agent_proc is not None and agent_proc.poll() is None:
            _terminate_process(agent_proc)
        for sig, handler in previous_handlers.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
