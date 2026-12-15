"""Web 创建台的 Agent Gate 控制面。

把链路 B 的 ``drive -> worker -> Agent/MCP`` 生命周期收敛在这里：
完整 initial state 启动、持久控制/结果文件、取消、恢复、重试、接管与状态对账。
本模块只被 Web 创建台调用；命令行 CLI 仍保留原有入口。
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import config
from agent_gate import runner, service
from agent_gate.launcher import build_launcher
from agent_gate.mailbox import Mailbox, atomic_write_json, read_json
from agent_gate.protocol import utc_now

AGENTS: tuple[str, ...] = ("claude", "mcode", "qoder")
_AGENT_LABELS = {"claude": "Claude Agent", "mcode": "MCode Agent", "qoder": "Qoder Agent"}
_LEGACY_BACKEND_TO_AGENT = {
    "claude-cli": "claude",
    "mcode-cli": "mcode",
    "qoder-cli": "qoder",
}
_OUTCOME_TO_STATE = {
    "done": "completed",
    "failed": "failed",
    "need_input": "need_input",
    "budget": "budget_exhausted",
    "stalled": "stalled",
    "crashed": "crashed",
    "ask_human": "waiting_human",
    "cancelled": "cancelled",
}
_EXIT_TO_OUTCOME = {
    0: "done",
    1: "failed",
    2: "need_input",
    3: "budget",
    4: "stalled",
    5: "crashed",
    10: "ask_human",
    130: "cancelled",
}


class GateControlError(Exception):
    """控制面错误；``status_code`` 供 Web API 映射。"""

    def __init__(self, message: str, *, status_code: int = 500) -> None:
        super().__init__(message)
        self.status_code = status_code


def resolve_agent(requested: str | None = None) -> str:
    """解析本次运行的操作员：请求 > 显式服务端配置 > legacy 后端映射。"""
    value = str(requested or "").strip().lower()
    if value:
        if value not in AGENTS:
            raise GateControlError(
                f"agent 非法:{value!r}(允许:{', '.join(AGENTS)})", status_code=400
            )
        return value
    configured = str(config.CONSOLE_AGENT_GATE_AGENT or "").strip().lower()
    if configured:
        if configured not in AGENTS:
            raise GateControlError(
                f"CONSOLE_AGENT_GATE_AGENT 非法:{configured!r}", status_code=503
            )
        return configured
    legacy = str(config.CONSOLE_LLM_BACKEND or "").strip().lower()
    mapped = _LEGACY_BACKEND_TO_AGENT.get(legacy)
    if mapped:
        return mapped
    raise GateControlError(
        "未配置链路 B 操作员：请设置 CONSOLE_AGENT_GATE_AGENT，"
        "或把 CONSOLE_LLM_BACKEND 设为 claude-cli/mcode-cli/qoder-cli",
        status_code=503,
    )


def public_config() -> dict[str, Any]:
    """返回可安全下发给浏览器的 B 配置与预算。"""
    default_agent = resolve_agent()
    return {
        "controller": "agent_gate",
        "worker_backend": "gate",
        "agents": [
            {"value": agent, "label": _AGENT_LABELS[agent]} for agent in AGENTS
        ],
        "default_agent": default_agent,
        "model": config.CONSOLE_AGENT_GATE_MODEL or None,
        "budgets": {
            "batch": int(config.CONSOLE_AGENT_GATE_BATCH),
            "max_sessions": int(config.CONSOLE_AGENT_GATE_MAX_SESSIONS),
            "max_wall_s": float(config.CONSOLE_AGENT_GATE_MAX_WALL_S),
            "session_timeout_s": float(config.CONSOLE_AGENT_GATE_SESSION_TIMEOUT_S),
            "cancel_grace_s": float(config.CONSOLE_AGENT_GATE_CANCEL_GRACE_SEC),
        },
    }


def _load_record(task_dir: Path) -> dict[str, Any]:
    path = Path(task_dir) / "console_run.json"
    record = read_json(path)
    if not isinstance(record, dict):
        raise GateControlError("运行记录不存在或损坏", status_code=404)
    return record


def _gate_root(record: dict[str, Any]) -> Path:
    value = record.get("gate_root")
    if value:
        return Path(str(value)).resolve()
    outputs_root = Path(str(record.get("outputs_root") or config.CONSOLE_OUTPUTS_ROOT))
    return runner.gate_root(outputs_root, str(record["thread_id"]))


def _drive_control_path(record: dict[str, Any]) -> Path:
    return Path(str(record.get("drive_control_path") or (_gate_root(record) / "drive_control.json")))


def _drive_result_path(record: dict[str, Any]) -> Path:
    return Path(str(record.get("drive_result_path") or (_gate_root(record) / "drive_result.json")))


def _validate_initial_state(state_path: Path, task_dir: Path, thread_id: str) -> str:
    try:
        state = json.loads(state_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise GateControlError(f"initial state 不可读:{e}", status_code=500) from e
    if not state_path.resolve().is_relative_to(task_dir.resolve()):
        raise GateControlError("initial state 文件越出本任务目录", status_code=500)
    if not isinstance(state, dict) or state.get("session_id") != thread_id:
        raise GateControlError("initial state.session_id 与 thread_id 不一致", status_code=500)
    task_root = task_dir.resolve()
    outputs = Path(str(state.get("storyline_outputs_root") or "")).resolve()
    if outputs != task_root:
        raise GateControlError("initial state.storyline_outputs_root 不属于本任务", status_code=500)
    videos = state.get("video_input_paths") or [state.get("video_input_path")]
    inputs_root = (task_root / "inputs").resolve()
    for raw in videos:
        path = Path(str(raw or "")).resolve()
        if not path.is_relative_to(inputs_root):
            raise GateControlError("initial state 视频路径越出本任务 inputs 目录", status_code=500)
    return hashlib.sha256(state_path.read_bytes()).hexdigest()


def _prepare_operator_project(
    task_dir: Path, *, thread_id: str, outputs_root: Path, graph_factory: str, python: str
) -> Path:
    from agent_gate.scaffold import init_project

    project_dir = (task_dir / "operator").resolve()
    try:
        init_project(
            project_dir=project_dir,
            repo_root=Path(__file__).resolve().parents[1],
            outputs_root=outputs_root,
            graph_factory=graph_factory,
            python=python,
            with_human_tool=False,
            force=True,
            answer_only=True,
            fixed_thread_id=thread_id,
        )
    except (OSError, ValueError) as e:
        raise GateControlError(f"生成 Agent 操作员目录失败:{e}", status_code=500) from e
    return project_dir


def _current_gate_settings() -> dict[str, Any]:
    return {
        "graph_factory": config.CONSOLE_AGENT_GATE_GRAPH_FACTORY,
        "model": config.CONSOLE_AGENT_GATE_MODEL or None,
        "batch": int(config.CONSOLE_AGENT_GATE_BATCH),
        "max_sessions": int(config.CONSOLE_AGENT_GATE_MAX_SESSIONS),
        "max_wall_s": float(config.CONSOLE_AGENT_GATE_MAX_WALL_S),
        "session_timeout_s": float(config.CONSOLE_AGENT_GATE_SESSION_TIMEOUT_S),
        "permission": config.CONSOLE_AGENT_GATE_PERMISSION,
        "mcode_config": config.CONSOLE_AGENT_GATE_MCODE_CONFIG or None,
        "require_mcode_lock": bool(config.CONSOLE_AGENT_GATE_REQUIRE_MCODE_LOCK),
    }


def _launcher_kwargs(
    agent: str, project_dir: Path, settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    settings = settings or _current_gate_settings()
    kwargs: dict[str, Any] = {
        "project_dir": project_dir,
        "model": settings.get("model"),
        "session_timeout_s": float(settings.get("session_timeout_s") or 900.0),
    }
    if agent == "mcode":
        lock_path = str(settings.get("mcode_config") or "").strip()
        if settings.get("require_mcode_lock", True):
            if not lock_path or not Path(lock_path).is_file():
                raise GateControlError(
                    "MCode 操作员缺少锁定配置：请设置 CONSOLE_AGENT_GATE_MCODE_CONFIG",
                    status_code=503,
                )
        permission = str(settings.get("permission") or "smart")
        if permission not in ("smart", "full", "off"):
            raise ValueError(f"非法 MCode permission:{permission}")
        kwargs.update(
            permission=permission,
            config=lock_path or None,
        )
    return kwargs


def _validate_launcher(
    agent: str, project_dir: Path, settings: dict[str, Any] | None = None
) -> None:
    mcp_path = project_dir / ".mcp.json"
    try:
        mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
        args = (mcp.get("mcpServers") or {}).get("video-agent", {}).get("args") or []
        if "agent_gate.answer_mcp_server" not in args:
            raise ValueError("operator .mcp.json 不是 answer-only 入口")
        build_launcher(agent, **_launcher_kwargs(agent, project_dir, settings))
    except (OSError, ValueError) as e:
        raise GateControlError(f"Agent 可执行文件/配置不可用:{e}", status_code=503) from e


def _drive_argv(
    *,
    python: str,
    thread_id: str,
    outputs_root: Path,
    graph_factory: str,
    agent: str,
    project_dir: Path,
    initial_state_file: Path | None = None,
    resume_file: Path | None = None,
    continue_after_failure: bool = False,
    settings: dict[str, Any] | None = None,
) -> list[str]:
    settings = settings or _current_gate_settings()
    argv = [
        python,
        "-m",
        "agent_gate",
        "drive",
        "--thread-id",
        thread_id,
        "--outputs-root",
        str(outputs_root),
        "--graph-factory",
        graph_factory,
        "--agent",
        agent,
        "--project-dir",
        str(project_dir),
        "--batch",
        str(int(settings.get("batch") or 5)),
        "--max-sessions",
        str(int(settings.get("max_sessions") or 40)),
        "--max-wall-s",
        str(float(settings.get("max_wall_s") or 7200.0)),
        "--session-timeout-s",
        str(float(settings.get("session_timeout_s") or 900.0)),
    ]
    if initial_state_file is not None:
        argv += ["--initial-state-file", str(initial_state_file)]
    if resume_file is not None:
        argv += ["--resume-file", str(resume_file)]
    if continue_after_failure:
        argv.append("--continue-after-failure")
    if settings.get("model"):
        argv += ["--model", str(settings["model"])]
    if agent == "mcode":
        argv += ["--permission", str(settings.get("permission") or "smart")]
        if settings.get("mcode_config"):
            argv += ["--mcode-config", str(settings["mcode_config"])]
    return argv


def _launch_env(task_dir: Path, outputs_root: Path, graph_factory: str, attempt_id: str) -> dict[str, str]:
    from web import console_service as cs

    env = cs._build_launch_env(task_dir, attempt_id=attempt_id)
    env.update(
        AGENT_GATE_OUTPUTS=str(outputs_root),
        AGENT_GATE_GRAPH=graph_factory,
        AGENT_GATE_REPO_ROOT=str(Path(__file__).resolve().parents[1]),
    )
    return env


def _append_attempt(record: dict[str, Any], attempt_id: str, mode: str, **extra: Any) -> None:
    attempts = list(record.get("attempts") or [])
    attempts.append({"attempt_id": attempt_id, "mode": mode, "at": utc_now(), **extra})
    record["attempts"] = attempts


def _identity_token(pid: int) -> str | None:
    from runtime.process_identity import get_process_identity

    identity = get_process_identity(pid)
    return str(identity.get("token")) if identity and identity.get("token") else None


def _emit_controller_event(record: dict[str, Any], event_type: str, payload: dict[str, Any]) -> None:
    """控制器事件走共享 PG 事件表；观测失败不能影响控制状态。"""
    try:
        from monitoring.workflow_event_store import append_event
        from monitoring.workflow_events import make_event

        append_event(
            make_event(
                event_type,
                thread_id=str(record["thread_id"]),
                run_id=str(record.get("run_id") or record["thread_id"]),
                payload={"summary": payload},
            )
        )
    except Exception:
        pass


def start_run(
    task_dir: Path,
    *,
    agent: str | None = None,
    popen: Callable[..., Any] | None = None,
    pg_check: Callable[[], None] | None = None,
    venv_python: str | None = None,
) -> dict[str, Any]:
    """启动一条新的链路 B 运行；绝不构造链路 A argv。"""
    from web import console_service as cs

    task_dir = Path(task_dir).resolve()
    record = _load_record(task_dir)
    tid = str(record.get("thread_id") or "")
    cs.validate_thread_id(tid)
    if record.get("controller") != "agent_gate":
        raise GateControlError("该记录不是链路 B 新运行", status_code=409)
    current_status = str(record.get("status") or "")
    if current_status != "prepared":
        # 第十三期 Phase 3:仅 failed 且 retryable 允许同 Thread 重试;
        # running/starting/waiting_human/completed/cancelled 一律 409,防重复 spawn。
        if not (
            current_status == "failed"
            and record.get("retryable", True) is True
        ):
            raise GateControlError(
                f"任务 {tid} 状态为 {current_status!r},不可启动", status_code=409
            )
    claim_error = cs._try_claim_thread(tid)
    if claim_error:
        raise GateControlError(claim_error, status_code=409)

    # 第十三期 Phase 2/4:attempt_id 提前生成,贯穿日志/事件/PG;phase 逐阶段推进。
    attempt_id = uuid.uuid4().hex[:12]
    phase = "start_requested"
    cs.emit_start_event(
        tid, "start_requested", {"attempt_id": attempt_id, "from_status": current_status}
    )
    try:
        phase = "pg_check"
        (pg_check or cs._check_postgres)()
        phase = "agent_resolve"
        selected = resolve_agent(agent)
        settings = _current_gate_settings()
        python = venv_python or cs._default_venv_python()
        outputs_root = task_dir.parent
        state_path = Path(str(record.get("initial_state_path") or (task_dir / "initial_state.json")))
        phase = "initial_state_validate"
        state_sha = _validate_initial_state(state_path, task_dir, tid)
        phase = "operator_prepare"
        project_dir = _prepare_operator_project(
            task_dir,
            thread_id=tid,
            outputs_root=outputs_root,
            graph_factory=str(settings["graph_factory"]),
            python=python,
        )
        phase = "launcher_validate"
        _validate_launcher(selected, project_dir, settings)
        phase = "argv_resolve"
        argv = _drive_argv(
            python=python,
            thread_id=tid,
            outputs_root=outputs_root,
            graph_factory=str(settings["graph_factory"]),
            agent=selected,
            project_dir=project_dir,
            initial_state_file=state_path,
            settings=settings,
        )
        cs.emit_start_event(tid, "preflight_passed", {"attempt_id": attempt_id})
        phase = "log_open"
        log_path = task_dir / "drive.log"
        spawn = popen or subprocess.Popen
        try:
            with log_path.open("ab") as log_file:
                phase = "spawn"
                proc = spawn(
                    argv,
                    shell=False,
                    cwd=str(Path(__file__).resolve().parents[1]),
                    env=_launch_env(task_dir, outputs_root, str(settings["graph_factory"]), attempt_id),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    **cs._process_group_kwargs(),
                )
        except Exception as e:
            # 不再只写本地 JSON:交给下方统一收敛入口处理 PG + 事件。
            raise GateControlError(f"drive 进程启动失败:{e}", status_code=500) from e
        cs.emit_start_event(
            tid, "spawn_succeeded", {"attempt_id": attempt_id, "pid": proc.pid}
        )
        phase = "state_persist"

        gate_root = runner.gate_root(outputs_root, tid)
        record.update(
            {
                "status": "starting",
                "agent": selected,
                "run_id": f"run-{uuid.uuid4().hex[:12]}",
                "pid": proc.pid,
                "controller_pid": proc.pid,
                "controller_token": _identity_token(proc.pid),
                "process_group_id": proc.pid,
                "worker_pid": None,
                "agent_pid": None,
                "project_dir": str(project_dir),
                "outputs_root": str(outputs_root),
                "gate_root": str(gate_root),
                "graph_factory": str(settings["graph_factory"]),
                "gate_settings": settings,
                "initial_state_file": str(state_path.resolve()),
                "initial_state_sha256": state_sha,
                "drive_control_path": str(gate_root / "drive_control.json"),
                "drive_result_path": str(gate_root / "drive_result.json"),
                "log_path": str(log_path.resolve()),
                "argv": argv,
                "started_at": utc_now(),
                "budgets": {
                    "batch": int(config.CONSOLE_AGENT_GATE_BATCH),
                    "max_sessions": int(config.CONSOLE_AGENT_GATE_MAX_SESSIONS),
                    "max_wall_s": float(config.CONSOLE_AGENT_GATE_MAX_WALL_S),
                    "session_timeout_s": float(config.CONSOLE_AGENT_GATE_SESSION_TIMEOUT_S),
                },
            }
        )
        record.pop("llm_backend", None)
        _append_attempt(record, attempt_id, "start")
        try:
            cs._write_run_json(task_dir, record)
            with cs._ACTIVE_LOCK:
                cs._ACTIVE_PROCS[tid] = proc
                cs._STARTED_AT[tid] = time.monotonic()
        except Exception:
            cs._terminate_process_tree(proc)
            raise
        phase = "worker_ack"
        _emit_controller_event(record, "controller.started", {"attempt_id": attempt_id, "agent": selected})
        return record
    except GateControlError as e:
        # 第十三期 Phase 2:所有启动前异常统一收敛 PG/JSON/事件,再原样抛出。
        cs.mark_start_failed(
            thread_id=tid,
            task_dir=task_dir,
            attempt_id=attempt_id,
            phase=phase,
            error=e,
            record=record,
        )
        raise
    except Exception as e:
        wrapped = GateControlError(
            str(e), status_code=int(getattr(e, "status_code", 500))
        )
        cs.mark_start_failed(
            thread_id=tid,
            task_dir=task_dir,
            attempt_id=attempt_id,
            phase=phase,
            error=wrapped,
            record=record,
        )
        raise wrapped from e
    finally:
        cs._release_claim(tid)


def _status_summary(record: dict[str, Any]) -> dict[str, Any]:
    root = _gate_root(record)
    if not root.exists():
        return {
            "thread_id": str(record["thread_id"]),
            "worker_state": "not_started",
            "pending_tasks": 0,
            "pending_task_ids": [],
            "answered_tasks": 0,
            "degraded_tasks": 0,
            "interrupts": [],
            "error": None,
            "next_action": "start_run",
        }
    mb = Mailbox(root)
    return service.status_summary(mb, thread_id=str(record["thread_id"]))


def _resume_values(
    record: dict[str, Any], checkpoint: str | None, value: Any
) -> tuple[str, dict[str, Any]]:
    """解析本次恢复的(checkpoint, mailbox 载荷)。

    返回**服务端实际挂起的 checkpoint**,调用方必须把该值继续向下传:
    草稿守卫与恢复载荷都以它为准,不能只保留客户端最初传入的 ``None``。
    """
    st = _status_summary(record)
    interrupts = list(st.get("interrupts") or [])
    known = [str(i.get("checkpoint")) for i in interrupts if i.get("checkpoint")]
    asked = str(checkpoint or "").strip()
    if asked:
        if asked not in known:
            raise GateControlError(
                f"checkpoint 不在当前挂起列表，可用:{known}", status_code=409
            )
        return asked, {asked: value}
    if len(known) != 1:
        raise GateControlError(
            "存在多个或零个人工关卡，请明确指定 checkpoint", status_code=409
        )
    return known[0], {known[0]: value}


def _spawn_resume_drive(
    task_dir: Path,
    record: dict[str, Any],
    *,
    mode: str,
    resume_file: Path | None,
    resume_values: dict[str, Any] | None,
    continue_after_failure: bool,
    checkpoint: str | None,
    value: Any,
    popen: Callable[..., Any] | None,
    pg_check: Callable[[], None] | None,
    venv_python: str | None,
    draft_guard: Callable[[str], dict[str, Any]] | None,
) -> dict[str, Any]:
    from web import console_service as cs

    tid = str(record["thread_id"])
    claim_error = cs._try_claim_thread(tid)
    if claim_error:
        raise GateControlError(claim_error, status_code=409)
    try:
        st = _status_summary(record)
        worker_state = str(st.get("worker_state") or "")
        if mode == "resume" and worker_state != "waiting_human":
            raise GateControlError(f"当前状态为 {worker_state!r}，不是 waiting_human", status_code=409)
        if mode == "retry" and worker_state not in ("failed", "crashed"):
            # stalled 的 worker_state 常仍是 running(被强杀后来不及写终态),
            # 不能只把 stalled 加进状态白名单;必须确认进程真的死了。
            if not (reconcile_state(record) == "stalled" and _stalled_retry_safe(record, st)):
                raise GateControlError(f"当前状态为 {worker_state!r}，不可从 checkpoint 重试", status_code=409)
        if mode == "attach" and worker_state not in ("starting", "running", "waiting_human"):
            raise GateControlError(f"当前状态为 {worker_state!r}，没有可接管的 worker", status_code=409)
        if mode in ("attach", "retry"):
            has_checkpoint = runner.checkpoint_exists(tid)
            if has_checkpoint is None:
                raise GateControlError("无法确认 worker checkpoint，拒绝继续", status_code=503)
            if has_checkpoint is False:
                raise GateControlError("没有可恢复的 worker checkpoint", status_code=409)

        # 第15期 §6.1:Agent Gate 所有 resume 路径都要过关卡② 内容预检。
        # checkpoint 由 _resume_values 从服务端挂起关卡解析,不信任调用方 UI;
        # BGM 缺失/草稿不可读时直接拒绝,不写 mailbox、不启动 drive。
        if mode == "resume":
            from web.bgm_gate_resume import is_bgm_checkpoint, validate_bgm_gate_resume

            if is_bgm_checkpoint(checkpoint):
                bgm_error = validate_bgm_gate_resume(
                    thread_id=tid, checkpoint=checkpoint
                )
                if bgm_error is not None:
                    raise GateControlError(
                        f"{bgm_error['code']}: {bgm_error['message']}",
                        status_code=bgm_error["status"],
                    )

        if mode == "attach":
            guard_result = {"ok": True, "problems": [], "hashes": {}}
        elif draft_guard is not None:
            guard_result = draft_guard(tid)
        elif mode == "retry":
            guard_result = cs._resume_draft_guard(tid, allow_missing_draft=True)
        elif str(checkpoint or "").strip() == "login_gate":
            # P0-02:登录关卡在剪映草稿产生**之前**执行。这里不是"跳过守卫",
            # 而是让共用守卫物理扫描 staging/正式草稿库:确认无本任务产物才按
            # 产草稿前失败放行;找到草稿照常全量校验;目录不可读 fail-closed。
            guard_result = cs._resume_draft_guard(tid, allow_missing_draft=True)
        else:
            guard_result = cs._resume_draft_guard(tid)
        if not guard_result.get("ok"):
            raise GateControlError(
                "恢复前检查未通过:" + ";".join(guard_result.get("problems") or []),
                status_code=409,
            )
        (pg_check or cs._check_postgres)()
        selected = str(record.get("agent") or "")
        if selected not in AGENTS:
            raise GateControlError("运行记录缺少有效 agent，无法恢复", status_code=500)
        project_dir = Path(str(record.get("project_dir") or (task_dir / "operator")))
        settings = dict(record.get("gate_settings") or _current_gate_settings())
        _validate_launcher(selected, project_dir, settings)
        outputs_root = Path(str(record.get("outputs_root") or task_dir.parent))
        python = venv_python or cs._default_venv_python()
        attempt_id = uuid.uuid4().hex[:12]
        argv = _drive_argv(
            python=python,
            thread_id=tid,
            outputs_root=outputs_root,
            graph_factory=str(settings.get("graph_factory") or record.get("graph_factory") or config.CONSOLE_AGENT_GATE_GRAPH_FACTORY),
            agent=selected,
            project_dir=project_dir,
            initial_state_file=None,
            resume_file=resume_file,
            continue_after_failure=continue_after_failure,
            settings=settings,
        )
        log_path = task_dir / "drive.log"
        for stale in (_drive_result_path(record), _gate_root(record) / "cancel_request.json"):
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        spawn = popen or subprocess.Popen
        # P0-06:resume mailbox 只在**全部前置校验通过后**才写 —— 守卫/Postgres/
        # launcher 失败时不得留下看似已受理的有效载荷。
        if resume_file is not None:
            atomic_write_json(resume_file, dict(resume_values or {}))
        try:
            with log_path.open("ab") as log_file:
                proc = spawn(
                    argv,
                    shell=False,
                    cwd=str(Path(__file__).resolve().parents[1]),
                    env=_launch_env(task_dir, outputs_root, str(settings.get("graph_factory") or record.get("graph_factory") or config.CONSOLE_AGENT_GATE_GRAPH_FACTORY), attempt_id),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    **cs._process_group_kwargs(),
                )
        except Exception as e:
            if resume_file is not None:
                # 启动失败:作废本次 mailbox,避免"请求已受理"的假象
                try:
                    resume_file.unlink(missing_ok=True)
                except OSError:
                    pass
            raise GateControlError(f"恢复 drive 进程启动失败:{e}", status_code=500) from e

        record.update(
            status="starting",
            pid=proc.pid,
            controller_pid=proc.pid,
            controller_token=_identity_token(proc.pid),
            process_group_id=proc.pid,
            started_at=utc_now(),
            log_path=str(log_path.resolve()),
            argv=argv,
        )
        record.pop("drive_result", None)
        record.pop("finished_at", None)
        entry = {
            "attempt_id": attempt_id,
            "at": utc_now(),
            "mode": mode,
            "checkpoint": checkpoint,
            "value": value,
            "draft_sha256": guard_result.get("hashes") or {},
        }
        resumes = list(record.get("resumes") or [])
        resumes.append(entry)
        record["resumes"] = resumes
        _append_attempt(record, attempt_id, mode)
        try:
            cs._write_run_json(task_dir, record)
            with cs._ACTIVE_LOCK:
                cs._ACTIVE_PROCS[tid] = proc
                cs._STARTED_AT[tid] = time.monotonic()
        except Exception:
            cs._terminate_process_tree(proc)
            raise
        _emit_controller_event(record, "controller.started", {"attempt_id": attempt_id, "mode": mode})
        return record
    finally:
        cs._release_claim(tid)


def resume_run(
    thread_id: str,
    *,
    checkpoint: str | None = None,
    value: Any = True,
    popen: Callable[..., Any] | None = None,
    pg_check: Callable[[], None] | None = None,
    venv_python: str | None = None,
    draft_guard: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """B 人工恢复或 failed/crashed checkpoint 重试，之后重新启动 drive。"""
    from web import console_service as cs

    task_dir = cs._task_dir_for(thread_id)
    record = _load_record(task_dir)
    st = _status_summary(record)
    state = str(st.get("worker_state") or "")
    if state == "waiting_human":
        resolved_checkpoint, values = _resume_values(record, checkpoint, value)
        resume_file = _gate_root(record) / "resume.json"
        return _spawn_resume_drive(
            task_dir,
            record,
            mode="resume",
            resume_file=resume_file,
            resume_values=values,
            continue_after_failure=False,
            checkpoint=resolved_checkpoint,
            value=value,
            popen=popen,
            pg_check=pg_check,
            venv_python=venv_python,
            draft_guard=draft_guard,
        )
    if state in ("failed", "crashed") or (
        reconcile_state(record) == "stalled" and _stalled_retry_safe(record, st)
    ):
        return _spawn_resume_drive(
            task_dir,
            record,
            mode="retry",
            resume_file=None,
            resume_values=None,
            continue_after_failure=True,
            checkpoint=None,
            value=None,
            popen=popen,
            pg_check=pg_check,
            venv_python=venv_python,
            draft_guard=draft_guard,
        )
    raise GateControlError(f"任务未处于可恢复状态(当前:{state})", status_code=409)


def attach_run(
    thread_id: str,
    *,
    popen: Callable[..., Any] | None = None,
    pg_check: Callable[[], None] | None = None,
    venv_python: str | None = None,
    draft_guard: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """drive 已死但 worker 仍存活时，只接管监督，不重新喂 initial state。"""
    from web import console_service as cs

    task_dir = cs._task_dir_for(thread_id)
    record = _load_record(task_dir)
    return _spawn_resume_drive(
        task_dir,
        record,
        mode="attach",
        resume_file=None,
        resume_values=None,
        continue_after_failure=False,
        checkpoint=None,
        value=None,
        popen=popen,
        pg_check=pg_check,
        venv_python=venv_python,
        draft_guard=draft_guard,
    )


def _drive_alive(record: dict[str, Any]) -> bool:
    from runtime.process_identity import process_matches

    pid = record.get("controller_pid") or record.get("pid")
    if not pid:
        return False
    control = read_json(_drive_control_path(record)) or {}
    token = control.get("drive", {}).get("token") or record.get("controller_token")
    markers = () if os.name == "nt" else ("agent_gate", "drive")
    return process_matches(int(pid), token, markers)


def _stalled_retry_safe(record: dict[str, Any], st: dict[str, Any]) -> bool:
    """stalled 开放 checkpoint 重试前的安全校验(防同 Thread 双 Worker)。

    Drive 已退出、Worker 已退出(状态与进程身份双重确认)、checkpoint 可确认存在、
    且没有正在进行中的同 Thread 恢复/复检,才允许重试。
    """
    from web import console_service as cs

    tid = str(record.get("thread_id") or "")
    if not tid or _drive_alive(record):
        return False
    if str(st.get("worker_state") or "") in ("starting", "running"):
        return False
    control = read_json(_drive_control_path(record)) or {}
    worker = control.get("worker") or {}
    pid = worker.get("pid")
    if pid:
        from runtime.process_identity import process_matches

        markers = () if os.name == "nt" else ("agent_gate", "worker")
        try:
            if process_matches(int(pid), worker.get("token"), markers):
                return False
        except (TypeError, ValueError, OSError):
            return False
    if tid in cs._CLAIMED_TIDS or qa_recheck_active(record):
        return False
    try:
        return runner.checkpoint_exists(tid) is True
    except Exception:  # noqa: BLE001 — 无法确认 checkpoint 时一律不开放重试
        return False


def reconcile_state(record: dict[str, Any]) -> str:
    """B 文件状态优先，PG 事件由 console_service 作为辅助事实源。"""
    status = str(record.get("status") or "")
    if status in ("prepared", "failed", "cancelled", "completed"):
        return status
    result = read_json(_drive_result_path(record)) or {}
    outcome = str(result.get("outcome") or "")
    if outcome in _OUTCOME_TO_STATE:
        return _OUTCOME_TO_STATE[outcome]
    if (_gate_root(record) / "cancel_request.json").exists():
        return "cancelling" if _drive_alive(record) else "cancelled"
    st = _status_summary(record)
    worker_state = str(st.get("worker_state") or "")
    if worker_state == "waiting_human":
        return "waiting_human"
    if worker_state == "failed":
        return "failed"
    if worker_state == "completed":
        return "completed"
    if worker_state == "crashed":
        return "crashed"
    if worker_state in ("starting", "running"):
        return "running" if _drive_alive(record) else "orphaned"
    return "starting" if _drive_alive(record) else "unknown"


def qa_recheck_active(record: dict[str, Any]) -> bool:
    """服务重启后仍能判断手动 QA 子进程是否存活。"""
    qa = record.get("qa_recheck") or {}
    if qa.get("status") != "running":
        return False
    from runtime.process_identity import process_matches

    return process_matches(int(qa.get("pid") or 0), qa.get("token"))


def public_record(record: dict[str, Any]) -> dict[str, Any]:
    """剥离内部 argv/路径/配置，返回浏览器可展示的运行记录。"""
    out = dict(record)
    for key in (
        "argv",
        "project_dir",
        "outputs_root",
        "gate_root",
        "drive_control_path",
        "drive_result_path",
        "initial_state_file",
        "initial_state_path",
        "log_path",
        "gate_settings",
        "controller_token",
    ):
        out.pop(key, None)
    if isinstance(out.get("drive_result"), dict):
        from monitoring.workflow_events import sanitize_value

        out["drive_result"] = sanitize_value(out["drive_result"])
    if out.get("error"):
        from monitoring.workflow_events import sanitize_text

        out["error"] = sanitize_text(str(out["error"]), max_len=1000)
    if isinstance(out.get("qa_recheck"), dict):
        qa = dict(out["qa_recheck"])
        qa.pop("token", None)
        if qa.get("status") == "running" and not qa_recheck_active(record):
            qa["status"] = "interrupted"
            qa["finished_at"] = qa.get("finished_at") or utc_now()
        out["qa_recheck"] = qa
    return out


def status_payload(record: dict[str, Any]) -> dict[str, Any]:
    """合并 mailbox、drive 控制/结果与 PG 状态，供详情页和 capabilities 使用。"""
    st = _status_summary(record)
    state = reconcile_state(record)
    control = read_json(_drive_control_path(record)) or {}
    result = read_json(_drive_result_path(record)) or {}
    drive = control.get("drive") or {}
    worker = control.get("worker") or {}
    agent = control.get("agent") or {}
    active = state in ("starting", "running", "cancelling")
    from web import console_service as cs
    from monitoring.workflow_events import sanitize_value

    qa_busy = str(record.get("thread_id")) in cs._CLAIMED_TIDS or qa_recheck_active(record)
    public_drive = dict(drive)
    public_worker = dict(worker)
    public_agent = dict(agent)
    public_drive.pop("token", None)
    public_worker.pop("token", None)
    public_agent.pop("token", None)
    return {
        "state": state,
        "worker": sanitize_value(st),
        "drive": {
            "pid": drive.get("pid") or record.get("controller_pid"),
            "alive": _drive_alive(record),
            "result": sanitize_value(result),
        },
        "worker_process": public_worker,
        "agent_process": public_agent,
        "capabilities": {
            # 第十三期 Phase 3:prepared / 可重试 failed 可由同一 Thread 显式启动
            "start": state == "prepared" or (
                state == "failed" and record.get("retryable", True) is True
            ),
            "cancel": state in ("starting", "running") and _drive_alive(record),
            "resume": state == "waiting_human",
            # stalled 只有在 Drive/Worker 均已退出且 checkpoint 可确认时才开放重试。
            "retry": state in ("failed", "crashed")
            or (state == "stalled" and _stalled_retry_safe(record, st)),
            "attach": state in ("orphaned", "budget_exhausted", "stalled")
            and st.get("worker_state") in ("starting", "running", "waiting_human"),
            "qa_recheck": not active
            and not qa_busy
            and st.get("worker_state") in ("completed", "failed", "waiting_human", "crashed"),
        },
    }


def start_qa_recheck(
    thread_id: str,
    *,
    popen: Callable[..., Any] | None = None,
    pg_check: Callable[[], None] | None = None,
    venv_python: str | None = None,
    draft_guard: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """启动独立 QA 复检子进程；复检失败自动修复，不导出。"""
    from web import console_service as cs

    task_dir = cs._task_dir_for(thread_id)
    record = _load_record(task_dir)
    if record.get("controller") != "agent_gate":
        raise GateControlError("该记录不是链路 B 运行", status_code=409)
    state = reconcile_state(record)
    if state in ("starting", "running", "cancelling"):
        raise GateControlError("运行仍在执行，不能手动 QA 复检", status_code=409)
    st = _status_summary(record)
    if st.get("worker_state") in ("starting", "running"):
        raise GateControlError("worker 仍在执行，不能手动 QA 复检", status_code=409)
    if qa_recheck_active(record):
        raise GateControlError("QA 复检仍在执行，不能重复启动", status_code=409)
    if runner.checkpoint_exists(thread_id) is not True:
        raise GateControlError("无法确认 checkpoint，拒绝 QA 复检", status_code=503)
    claim_error = cs._try_claim_thread(thread_id)
    if claim_error:
        raise GateControlError(claim_error, status_code=409)
    spawned = False
    try:
        guard = draft_guard or cs._resume_draft_guard
        guard_result = guard(thread_id)
        if not guard_result.get("ok"):
            raise GateControlError(
                "QA 复检前检查未通过:" + ";".join(guard_result.get("problems") or []),
                status_code=409,
            )
        (pg_check or cs._check_postgres)()
        attempt_id = uuid.uuid4().hex[:12]
        python = venv_python or cs._default_venv_python()
        outputs_root = Path(str(record.get("outputs_root") or task_dir.parent))
        graph_factory = str(record.get("graph_factory") or config.CONSOLE_AGENT_GATE_GRAPH_FACTORY)
        argv = [
            python, "-m", "agent_gate", "qa-recheck",
            "--thread-id", thread_id,
            "--outputs-root", str(outputs_root),
            "--graph-factory", graph_factory,
            "--attempt-id", attempt_id,
        ]
        log_path = task_dir / "qa_recheck.log"
        spawn = popen or subprocess.Popen
        try:
            with log_path.open("ab") as log_file:
                proc = spawn(
                    argv,
                    shell=False,
                    cwd=str(Path(__file__).resolve().parents[1]),
                    env=_launch_env(task_dir, outputs_root, graph_factory, attempt_id),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    **cs._process_group_kwargs(),
                )
        except Exception as e:
            raise GateControlError(f"QA 复检进程启动失败:{e}", status_code=500) from e
        record["qa_recheck"] = {
            "attempt_id": attempt_id,
            "status": "running",
            "started_at": utc_now(),
            "pid": proc.pid,
            "token": _identity_token(proc.pid),
            "draft_sha256": guard_result.get("hashes") or {},
        }
        try:
            cs._write_run_json(task_dir, record)
        except Exception:
            cs._terminate_process_tree(proc)
            raise
        spawned = True

        def _watch() -> None:
            try:
                timeout = float(getattr(config, "CONSOLE_RUN_TIMEOUT_SEC", 0.0) or 0.0)
                if timeout > 0:
                    try:
                        proc.wait(timeout=timeout)
                    except Exception:
                        cs._terminate_process_tree(proc)
                        proc.wait()
                else:
                    proc.wait()
                latest = _load_record(task_dir)
                qa = dict(latest.get("qa_recheck") or {})
                if qa.get("attempt_id") == attempt_id:
                    qa["status"] = "finished"
                    qa["finished_at"] = utc_now()
                    qa["exit_code"] = proc.poll()
                    latest["qa_recheck"] = qa
                    cs._write_run_json(task_dir, latest)
            finally:
                cs._release_claim(thread_id)

        threading.Thread(target=_watch, daemon=True, name=f"qa-recheck-{thread_id}").start()
        return record
    finally:
        if not spawned:
            cs._release_claim(thread_id)


def _terminate_verified_pid(pid: int, token: str | None) -> bool:
    """只终止身份匹配的进程树；无法确认身份时拒绝。"""
    from runtime.process_identity import get_process_group_id, process_matches

    if not process_matches(pid, token):
        return False
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=30,
                check=False,
            )
            return completed.returncode == 0
        pgid = get_process_group_id(pid) or pid
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and process_matches(pid, token):
            time.sleep(0.1)
        if process_matches(pid, token):
            os.killpg(pgid, signal.SIGKILL)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def cleanup_recorded_children(record: dict[str, Any]) -> None:
    """drive 退出后按控制文件里的创建令牌清理残留 worker/Agent。"""
    control = read_json(_drive_control_path(record)) or {}
    for key in ("worker", "agent"):
        child = control.get(key) or {}
        pid = child.get("pid")
        token = child.get("token")
        if pid and token:
            _terminate_verified_pid(int(pid), str(token))


_FORCE_CANCEL_SCHEDULED: set[str] = set()
_FORCE_CANCEL_LOCK = threading.Lock()


def schedule_cancel_force(thread_id: str) -> None:
    """超时收割只写停止请求；后台在宽限期后强制收尾，避免持锁等待。"""
    with _FORCE_CANCEL_LOCK:
        if thread_id in _FORCE_CANCEL_SCHEDULED:
            return
        _FORCE_CANCEL_SCHEDULED.add(thread_id)

    def _force_later() -> None:
        try:
            time.sleep(max(0.2, float(config.CONSOLE_AGENT_GATE_CANCEL_GRACE_SEC) + 0.5))
            request_cancel(thread_id, force=True)
        except Exception:
            pass
        finally:
            with _FORCE_CANCEL_LOCK:
                _FORCE_CANCEL_SCHEDULED.discard(thread_id)

    threading.Thread(target=_force_later, daemon=True, name=f"gate-force-cancel-{thread_id}").start()


def request_cancel(
    thread_id: str,
    *,
    terminate: Callable[[Any], None] | None = None,
    wait: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """写取消请求并等待 drive 自行收尾；超时才按已验证身份强制清理。

    ``wait=False`` 供持锁的惰性收割路径使用，只写请求，不等待、不取 Web 注册表锁。
    """
    from web import console_service as cs

    task_dir = cs._task_dir_for(thread_id)
    record = _load_record(task_dir)
    if record.get("controller") != "agent_gate":
        raise GateControlError("该记录不是链路 B 运行", status_code=409)
    state = reconcile_state(record)
    if state == "cancelling" and not force:
        raise GateControlError("取消已在进行，请等待 drive 收尾", status_code=409)
    if state in ("completed", "failed", "cancelled", "need_input", "budget_exhausted", "stalled"):
        raise GateControlError(f"当前状态 {state!r} 不可取消", status_code=409)
    attempt_id = uuid.uuid4().hex[:12]
    gate_root = _gate_root(record)
    atomic_write_json(
        gate_root / "cancel_request.json",
        {"attempt_id": attempt_id, "requested_at": utc_now(), "requested_by": "console"},
    )
    record["status"] = "cancelling"
    record["cancel_requested_at"] = utc_now()
    cs._write_run_json(task_dir, record)
    _emit_controller_event(record, "run.cancelled", {"attempt_id": attempt_id, "accepted": True})
    if not wait:
        return record

    proc = cs._ACTIVE_PROCS.get(thread_id)
    grace = max(0.1, float(config.CONSOLE_AGENT_GATE_CANCEL_GRACE_SEC))
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc is not None:
            if proc.poll() is not None:
                break
        elif not _drive_alive(record):
            break
        time.sleep(0.1)
    if proc is not None and proc.poll() is None:
        token = record.get("controller_token")
        if terminate is not None:
            terminate(proc)
        elif _terminate_verified_pid(int(proc.pid), token):
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
    elif proc is None and _drive_alive(record):
        control = read_json(_drive_control_path(record)) or {}
        drive = control.get("drive") or {}
        _terminate_verified_pid(int(drive.get("pid") or record.get("controller_pid")), drive.get("token"))
    if proc is not None and proc.poll() is not None:
        cleanup_recorded_children(record)
        with cs._ACTIVE_LOCK:
            if cs._ACTIVE_PROCS.get(thread_id) is proc:
                cs._ACTIVE_PROCS.pop(thread_id, None)
                cs._STARTED_AT.pop(thread_id, None)
        return finalize_exit(record, proc.poll(), outcome_override="cancelled")
    if proc is None and not _drive_alive(record):
        cleanup_recorded_children(record)
        return finalize_exit(record, None, outcome_override="cancelled")
    return _load_record(task_dir)


def finalize_exit(
    record: dict[str, Any],
    exit_code: int | None,
    *,
    outcome_override: str | None = None,
    task_dir: Path | None = None,
) -> dict[str, Any]:
    """drive 退出后的幂等收尾：映射退出码/结果并写 controller.finished。"""
    from web import console_service as cs

    task_dir = Path(task_dir) if task_dir is not None else cs._task_dir_for(str(record["thread_id"]))
    latest = _load_record(task_dir)
    result = read_json(_drive_result_path(latest)) or {}
    outcome = str(
        outcome_override
        or result.get("outcome")
        or _EXIT_TO_OUTCOME.get(-1 if exit_code is None else exit_code, "failed")
    )
    state = _OUTCOME_TO_STATE.get(outcome, "failed")
    latest["status"] = state
    latest["drive_result"] = result or {"outcome": outcome, "exit_code": exit_code}
    latest["finished_at"] = utc_now()
    if outcome == "cancelled":
        latest["cancelled_at"] = utc_now()
    latest["last_proc_exit"] = {"exit_code": exit_code, "at": utc_now()}
    attempts = list(latest.get("attempts") or [])
    if attempts and isinstance(attempts[-1], dict) and "finished_at" not in attempts[-1]:
        attempts[-1].update(finished_at=utc_now(), exit_code=exit_code, outcome=outcome)
        latest["attempts"] = attempts
    cs._write_run_json(task_dir, latest)
    _emit_controller_event(
        latest,
        "controller.finished",
        {"outcome": outcome, "exit_code": exit_code, "state": state},
    )
    return latest


__all__ = [
    "AGENTS",
    "GateControlError",
    "attach_run",
    "cleanup_recorded_children",
    "finalize_exit",
    "public_config",
    "public_record",
    "qa_recheck_active",
    "reconcile_state",
    "request_cancel",
    "resolve_agent",
    "resume_run",
    "schedule_cancel_force",
    "start_qa_recheck",
    "start_run",
    "status_payload",
]
