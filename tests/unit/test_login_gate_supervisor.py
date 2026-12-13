"""第14期 Phase 2：SessionSupervisor 状态机/幂等/身份契约单测（进程内）。"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from login_gate.session_supervisor import (  # noqa: E402
    ERR_INVALID_TOKEN,
    FakeBackend,
    SessionSupervisor,
    STATE_CLOSED,
    STATE_EXPIRED,
    STATE_UNAVAILABLE,
    STATE_WAITING,
)


def _supervisor(tmp_path, *, ttl=1800):
    return SessionSupervisor(state_dir=tmp_path / "state", backend=FakeBackend(), session_ttl_s=ttl)


def _create(sup, tid="t1"):
    return sup.create_or_get(
        thread_id=tid, gate_id="login_gate",
        platform_chain=["xhs", "dy", "ks", "bili"],
        headless=False, cdp_port=9222, save_root="C:/fake/profile",
    )


def test_create_idempotent_and_launch_count_one(tmp_path):
    sup = _supervisor(tmp_path)
    r1 = _create(sup)
    r2 = _create(sup)
    assert r1["ok"] and r2["reused"] is True
    assert r1["session_id"] == r2["session_id"]
    assert r2["launch_count"] == 1


def test_wrong_token_rejected_and_no_second_browser(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    bad = sup.health(thread_id="t1", gate_id="login_gate",
                     session_id=r["session_id"], identity_token="bad")
    assert bad["ok"] is False and bad["error"] == ERR_INVALID_TOKEN
    # 关键：拒绝后后端 launch_count 不变
    again = _create(sup)
    assert again["reused"] is True and again["launch_count"] == 1


def test_unavailable_when_backend_process_dies(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    sup.backend.sessions[r["session_id"]]["closed"] = True
    h = sup.health(thread_id="t1", gate_id="login_gate",
                   session_id=r["session_id"], identity_token=r["identity_token"])
    assert h["ok"] is False
    assert sup._registry[sup._key("t1", "login_gate")]["state"] == STATE_UNAVAILABLE


def test_ttl_expiry_fails_closed(tmp_path):
    sup = _supervisor(tmp_path, ttl=1)
    r = _create(sup)
    rec = sup._registry[sup._key("t1", "login_gate")]
    # 强制把过期时间调到过去
    import datetime as _dt
    rec["expires_at"] = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=5)).isoformat()
    h = sup.health(thread_id="t1", gate_id="login_gate",
                   session_id=r["session_id"], identity_token=r["identity_token"])
    assert h["ok"] is False
    assert rec["state"] == STATE_EXPIRED


def test_close_is_terminal(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    result = sup.close(thread_id="t1", gate_id="login_gate",
                       session_id=r["session_id"], identity_token=r["identity_token"])
    assert result["ok"] and result["closed"]
    assert sup._registry[sup._key("t1", "login_gate")]["state"] == STATE_CLOSED
    # 关闭后 create 同 key 不自动重建
    again = _create(sup)
    assert again["ok"] is False


def test_state_machine_transitions(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    for state in (STATE_WAITING, "verified"):
        out = sup.mark_state(thread_id="t1", gate_id="login_gate",
                             session_id=r["session_id"],
                             identity_token=r["identity_token"], state=state)
        assert out["ok"] and out["state"] == state
    bad = sup.mark_state(thread_id="t1", gate_id="login_gate",
                         session_id=r["session_id"],
                         identity_token=r["identity_token"], state="bogus")
    assert bad["ok"] is False


def test_registry_persists_identity_without_cookie(tmp_path):
    sup = _supervisor(tmp_path)
    r = _create(sup)
    raw = sup.registry_path.read_text(encoding="utf-8")
    assert r["session_id"] in raw
    assert "cookie" not in raw.lower()
    assert "localstorage" not in raw.lower()
    assert r["identity_token"] in raw  # token 存注册表（进程内），但不进前端载荷


# ---- P0-04:MediaCrawler 启动健康契约 ------------------------------------
from login_gate.mc_backend import MediacrawlerSessionBackend  # noqa: E402


class _FakeSession:
    """最小 MCWebTopicSession 替身:显式暴露 _start/health/summary/close。"""

    def __init__(self, *, health=None, summary=None, start_raises=False):
        self.started = False
        self.closed = False
        self.start_raises = start_raises
        self._health = health or {
            "state": "active",
            "process_alive": True,
            "ipc_ok": True,
            "cdp_connected": True,
            "browser_context_usable": True,
        }
        self._summary = summary if summary is not None else {
            "launch_count": 1,
            "browser_pid": 4242,
            "profile_id": "prof",
            "cdp_port": 9222,
            "browser_ws_id": "ws",
        }

    def _start(self):
        if self.start_raises:
            raise RuntimeError("boom")
        self.started = True

    def health(self):
        return dict(self._health)

    def summary(self):
        return dict(self._summary)

    def close(self):
        self.closed = True


def _backend_supervisor(tmp_path, session):
    backend = MediacrawlerSessionBackend(
        project_root=".", save_root="C:/fake/profile",
        session_factory=lambda **kwargs: session,
    )
    return SessionSupervisor(state_dir=tmp_path / "state", backend=backend)


def test_backend_healthy_start_registers_ready(tmp_path):
    session = _FakeSession()
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is True
    assert session.started is True  # 必须真启动,不能只 __enter__
    rec = sup._registry[sup._key("t1", "login_gate")]
    assert rec["state"] == "ready" and rec["process_alive"] is True


def test_backend_start_failure_never_registered_ready(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False, "ipc_ok": False,
                "cdp_connected": False, "browser_context_usable": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "runtime", "failure_code": "SESSION_START_FAILED",
                 "phase": "wait_ready", "stderr_tail": "boom"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False
    assert out["error"] == "SESSION_BACKEND_FAILED"
    assert out["failure_code"] == "SESSION_START_FAILED"
    assert out["phase"] == "wait_ready"
    assert session.closed is True  # 失败必须清理会话/锁
    rec = sup._registry[sup._key("t1", "login_gate")]
    assert rec["state"] == STATE_UNAVAILABLE and rec["process_alive"] is False


def test_backend_session_lock_busy_has_distinct_code(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "lock", "failure_code": "SESSION_LOCK_BUSY",
                 "lock_busy": True, "phase": "acquire_session_lock"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "SESSION_LOCK_BUSY"
    assert out["lock_busy"] is True
    assert "未登录" not in out.get("message", "")


def test_backend_cdp_lock_busy_has_distinct_code(tmp_path):
    session = _FakeSession(
        health={"state": "failed", "process_alive": False},
        summary={"launch_count": 0, "startup_error": True,
                 "failure_category": "lock", "failure_code": "CDP_LOCK_BUSY",
                 "cdp_lock_busy": True, "phase": "acquire_cdp_lock"},
    )
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "CDP_LOCK_BUSY"
    assert out["cdp_lock_busy"] is True


def test_backend_start_exception_is_structured(tmp_path):
    session = _FakeSession(start_raises=True)
    sup = _backend_supervisor(tmp_path, session)
    out = _create(sup)
    assert out["ok"] is False and out["error"] == "SESSION_BACKEND_FAILED"
    assert "RuntimeError" in out["failure_code"]
    assert session.closed is True


# ---- F3/F4:关闭后显式重建 / 不重放历史 / 单实例 --------------------------
def test_close_then_allow_rebuild_succeeds(tmp_path):
    """人工"重启登录会话":close 置 CLOSED 后,allow_rebuild=True 可重建。"""
    sup = _supervisor(tmp_path)
    first = _create(sup)
    closed = sup.close(thread_id="t1", gate_id="login_gate",
                       session_id=first["session_id"],
                       identity_token=first["identity_token"])
    assert closed["ok"]
    # 默认仍拒绝
    assert _create(sup)["ok"] is False
    # 显式允许重建
    rebuilt = sup.create_or_get(
        thread_id="t1", gate_id="login_gate",
        platform_chain=["xhs"], headless=False, cdp_port=9222,
        save_root="C:/fake/profile", allow_rebuild=True,
    )
    assert rebuilt["ok"] is True
    assert rebuilt["session_id"] != first["session_id"]


def _read_via_lock_fd(fd: int) -> bytes:
    """Windows 强制字节锁:持锁期间其他句柄读锁文件会 PermissionError,须经持锁 fd 读。"""
    import os as _os

    _os.lseek(fd, 0, _os.SEEK_SET)
    return _os.read(fd, 200)


def test_instance_lock_single_and_auto_release(tmp_path):
    """单实例锁由内核持有:存活时拒绝第二个;释放后可重取;全程不删锁文件。"""
    import os as _os
    from login_gate.session_supervisor import (
        _acquire_instance_lock, _instance_lock_held, _release_instance_lock,
    )

    lock_path = tmp_path / "supervisor.instance.lock"
    assert _instance_lock_held(tmp_path) is False  # 没有锁文件 → 无人持锁
    assert not lock_path.exists()  # 探测不创建文件

    first = _acquire_instance_lock(tmp_path)
    assert first is not None
    assert _acquire_instance_lock(tmp_path) is None  # 已有存活管家,拒绝启动第二个
    assert _instance_lock_held(tmp_path) is True
    assert f"pid={_os.getpid()}".encode("utf-8") in _read_via_lock_fd(first[2])

    _release_instance_lock(first)
    assert _instance_lock_held(tmp_path) is False  # 释放后立即可重取
    second = _acquire_instance_lock(tmp_path)
    assert second is not None
    _release_instance_lock(second)
    assert lock_path.exists()  # 锁文件常驻:"存在"≠"有人持有"
    assert f"pid={_os.getpid()}" in lock_path.read_text(encoding="utf-8")


def test_instance_lock_adopt_stale_pid_file_without_unlink(tmp_path, monkeypatch):
    """事故 console-40050ecef844 回归:旧版 PID 文件锁留下的孤儿锁文件,
    新实现直接接管(不 unlink),即便 unlink 会被外部守卫以 SystemExit 拒绝。"""
    import os as _os
    import pathlib
    from login_gate.session_supervisor import _acquire_instance_lock, _release_instance_lock

    lock_path = tmp_path / "supervisor.instance.lock"
    lock_path.write_text("pid=4294967294 token=dead\n", encoding="utf-8")  # 持有者早已死亡

    def _forbidden_unlink(self, *args, **kwargs):
        raise SystemExit(1)  # 与 WorkBuddy safe-delete 守卫同形:BaseException,非 OSError

    monkeypatch.setattr(pathlib.Path, "unlink", _forbidden_unlink)
    lock = _acquire_instance_lock(tmp_path)
    assert lock is not None
    assert f"pid={_os.getpid()}".encode("utf-8") in _read_via_lock_fd(lock[2])  # 内容已被接管
    _release_instance_lock(lock)


def test_instance_lock_released_when_holder_is_killed(tmp_path):
    """持有者被硬杀(不执行 finally)后内核锁自动释放,不留孤儿锁。"""
    import subprocess
    import sys
    import textwrap
    import time
    from pathlib import Path

    from login_gate.session_supervisor import (
        _acquire_instance_lock, _instance_lock_held, _release_instance_lock,
    )

    holder = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent("""
            import sys, time
            from pathlib import Path
            from login_gate.session_supervisor import _acquire_instance_lock
            lock = _acquire_instance_lock(Path(sys.argv[1]))
            assert lock is not None
            print("locked", flush=True)
            time.sleep(60)
        """), str(tmp_path)],
        cwd=str(Path(__file__).resolve().parents[2]),
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert _instance_lock_held(tmp_path) is True
        holder.kill()
        holder.wait(timeout=10)
        # 内核回收是异步的(实测约 50ms):轮询等待,超过 5 秒仍被持有才算失败
        deadline = time.monotonic() + 5.0
        while _instance_lock_held(tmp_path) is not False and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _instance_lock_held(tmp_path) is False
        tail = _acquire_instance_lock(tmp_path)
        assert tail is not None
        _release_instance_lock(tail)
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.stdout.close()


def test_supervisor_log_markers_only_from_new_lines(tmp_path):
    """启动失败诊断只取"本次拉起之后"的日志标记,且不透传路径。"""
    from login_gate.session_supervisor import _supervisor_log_markers

    old_line = ('[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] '
                '{"targets":["C:/old/supervisor.instance.lock"]}')
    new_line = ('[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] '
                '{"count":50,"threshold":50,"targets":["C:/Users/x/supervisor.instance.lock"]}')
    log = tmp_path / "supervisor.log"
    log.write_text("[supervisor] serve starting pid=1\n" + old_line + "\n", encoding="utf-8")
    offset = log.stat().st_size  # 上一次失败留下的旧标记,不应计入本次
    with log.open("ab") as fh:
        fh.write((new_line + "\n").encode("utf-8"))

    text = _supervisor_log_markers(log, offset)
    assert text.count("SAFE_DELETE_BULK_CONFIRM_REQUIRED") == 1
    assert "C:" not in text and "Users" not in text
    assert "supervisor.instance.lock" not in text  # 不透传本机路径
    assert _supervisor_log_markers(tmp_path / "missing.log") == ""


def test_serve_does_not_replay_processed_requests(tmp_path):
    """serve_forever 处理完后请求被归档,新进程启动不再重放(无副作用重跑)。"""
    import json
    from login_gate.session_supervisor import serve_forever

    mailbox = tmp_path / "mailbox"
    req_dir = mailbox / "requests"
    resp_dir = mailbox / "responses"
    req_dir.mkdir(parents=True)
    resp_dir.mkdir(parents=True)
    # 预置一条历史 create_or_get(fake backend),像事故那样
    req_id = "historical-create"
    (req_dir / f"{req_id}.json").write_text(json.dumps({
        "protocol_version": 1, "request_id": req_id, "command": "create_or_get",
        "payload": {"thread_id": "old", "gate_id": "login_gate",
                    "platform_chain": ["xhs"], "headless": False,
                    "cdp_port": 9222, "save_root": "C:/old"},
    }), encoding="utf-8")
    state = tmp_path / "state"
    backend = FakeBackend()
    serve_forever(
        mailbox_dir=mailbox, state_dir=state, backend=backend,
        max_iterations=2,
    )
    # 请求已归档,不在 requests/ 根目录
    assert not (req_dir / f"{req_id}.json").exists()
    assert (req_dir / "processed" / f"{req_id}.json").exists()
    assert backend.launch_count == 1  # 只执行一次
    # 新进程再启动:历史已归档,launch_count 不再增加
    serve_forever(
        mailbox_dir=mailbox, state_dir=state, backend=backend,
        max_iterations=2,
    )
    assert backend.launch_count == 1, "新管家不得重放已归档的历史请求"


# ---------------------------------------------------------------------------
# 2026-12-13 事故 console-278d934ce278:历史积压重放 / 忙时 ping 无应答 /
# 5 秒 IPC 超时不够长耗时命令
# ---------------------------------------------------------------------------
def _write_request(req_dir: Path, req_id: str, command: str, payload: dict | None = None):
    import json

    (req_dir / f"{req_id}.json").write_text(json.dumps({
        "protocol_version": 1, "request_id": req_id, "command": command,
        "payload": payload or {},
    }), encoding="utf-8")


def _backlog(tmp_path: Path) -> tuple[Path, Path]:
    mailbox = tmp_path / "mailbox"
    (mailbox / "requests").mkdir(parents=True)
    (mailbox / "responses").mkdir(parents=True)
    return mailbox, tmp_path / "state"


def test_serve_archives_stale_backlog_without_executing(tmp_path):
    """归档机制上线前遗留的历史请求只归档不执行。

    事故现场:信箱里 2160 个上一事故留下的请求,其中 541 个 create_or_get。新管家
    按文件名顺序重放,卡在第 6 个(替早已结束的线程启动浏览器),ping 无人应答。
    """
    import os
    from login_gate.session_supervisor import REQUEST_TTL_S, serve_forever

    mailbox, state = _backlog(tmp_path)
    req_dir = mailbox / "requests"
    create_payload = {"thread_id": "old", "gate_id": "login_gate",
                      "platform_chain": ["xhs"], "headless": False,
                      "cdp_port": 9222, "save_root": "C:/old"}
    # 文件名排序在前 5 个的是轻量命令,第 6 个起是 create_or_get(与事故顺序一致)
    stale_ids = [f"00{n}-stale" for n in range(8)]
    for index, req_id in enumerate(stale_ids):
        _write_request(req_dir, req_id,
                       "get_or_create_gate_manifest" if index < 5 else "create_or_get",
                       create_payload if index >= 5 else None)
    old = time.time() - REQUEST_TTL_S - 60
    for req_id in stale_ids:
        os.utime(req_dir / f"{req_id}.json", (old, old))

    backend = FakeBackend()
    serve_forever(mailbox_dir=mailbox, state_dir=state, backend=backend, max_iterations=2)

    assert backend.launch_count == 0, "历史 create_or_get 不得被执行"
    for req_id in stale_ids:
        assert not (req_dir / f"{req_id}.json").exists(), "历史请求必须移出 requests/"
        assert (req_dir / "processed" / f"{req_id}.json").exists()


def test_serve_still_executes_fresh_requests(tmp_path):
    """TTL 只清理历史积压;刚写入的请求(含 create_or_get)照常执行。"""
    from login_gate.session_supervisor import serve_forever

    mailbox, state = _backlog(tmp_path)
    _write_request(mailbox / "requests", "fresh-create", "create_or_get", {
        "thread_id": "t", "gate_id": "login_gate", "platform_chain": ["xhs"],
        "headless": False, "cdp_port": 9222, "save_root": "C:/p",
    })
    backend = FakeBackend()
    serve_forever(mailbox_dir=mailbox, state_dir=state, backend=backend, max_iterations=2)
    assert backend.launch_count == 1


class _BlockingBackend(FakeBackend):
    """create 阻塞到 release 置位(10 秒兜底),模拟真实后端最长 420 秒的"等待会话就绪"。"""

    def __init__(self, release: "threading.Event") -> None:
        super().__init__()
        self._release = release

    def start(self, **kwargs):
        deadline = time.monotonic() + 10
        while not self._release.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        return super().start(**kwargs)


def _run_blocking_server(mailbox_dir: str, state_dir: str, stop_file: str) -> None:
    """独立进程入口:每个 create 阻塞 4 秒(模块级函数,spawn 可导入)。"""
    from login_gate.session_supervisor import serve_forever

    release = threading.Event()
    threading.Timer(4.0, release.set).start()
    serve_forever(
        mailbox_dir=Path(mailbox_dir), state_dir=Path(state_dir),
        backend=_BlockingBackend(release), stop_file=Path(stop_file),
    )


def test_ping_answered_while_supervisor_is_busy(tmp_path):
    """主循环被长耗时命令占住时,ping 仍必须有人应答。

    ensure_supervisor 只凭 ping 判定管家是否存活:忙时不应答 → 调用方误判管家
    已死 → 再拉一个,或直接 "supervisor 启动后 ping 超时"。
    """
    import multiprocessing as mp
    import threading
    from login_gate.session_supervisor import SupervisorClient

    mailbox, state = _backlog(tmp_path)
    stop = tmp_path / "stop.flag"
    proc = mp.get_context("spawn").Process(
        target=_run_blocking_server, args=(str(mailbox), str(state), str(stop)), daemon=True
    )
    proc.start()
    client = SupervisorClient(mailbox, timeout_s=5.0)
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if client.call("ping", {}).get("pong"):
                break
            time.sleep(0.05)
        else:  # pragma: no cover - 启动失败兜底
            raise AssertionError("supervisor 未启动")

        # 一条会让主循环阻塞约 4 秒的 create_or_get,与 ping 并发
        slow = threading.Thread(
            target=lambda: client.call("create_or_get", {
                "thread_id": "busy", "gate_id": "login_gate", "platform_chain": ["xhs"],
                "headless": False, "cdp_port": 9222, "save_root": "C:/p",
            }),
            daemon=True,
        )
        slow.start()
        time.sleep(1.0)  # 主循环已进入阻塞的 backend.start
        started = time.monotonic()
        pong = client.call("ping", {})
        elapsed = time.monotonic() - started
        assert pong.get("pong") is True, "管家忙时也必须应答 ping"
        assert elapsed < 3.0, f"ping 等待过久:{elapsed:.1f}s"
        slow.join(timeout=20)
    finally:
        stop.touch()
        proc.join(timeout=10)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2)


def test_long_command_fails_fast_when_supervisor_dead(tmp_path):
    """长耗时命令先探活:管家已死时立即失败,不白等数分钟。"""
    from login_gate.session_supervisor import (
        ERR_SUPERVISOR_UNREACHABLE,
        PRODUCTION_COMMAND_TIMEOUTS,
        SupervisorClient,
    )

    mailbox, _state = _backlog(tmp_path)
    client = SupervisorClient(mailbox, timeout_s=0.3, command_timeouts=PRODUCTION_COMMAND_TIMEOUTS)
    started = time.monotonic()
    res = client.call("create_or_get", {"thread_id": "t", "gate_id": "login_gate",
                                        "platform_chain": ["xhs"], "headless": False,
                                        "cdp_port": 9222, "save_root": "C:/p"})
    assert res["ok"] is False and res["error"] == ERR_SUPERVISOR_UNREACHABLE
    assert time.monotonic() - started < 10


def test_command_timeout_exceeds_default_when_configured(tmp_path):
    """配置了按命令超时后,慢命令的等待上限取该命令的值,而不是默认 5 秒。"""
    from login_gate.session_supervisor import PRODUCTION_COMMAND_TIMEOUTS, SupervisorClient

    mailbox, _state = _backlog(tmp_path)
    client = SupervisorClient(mailbox, timeout_s=5.0, command_timeouts=PRODUCTION_COMMAND_TIMEOUTS)
    assert client.command_timeouts["create_or_get"] > 5.0
    assert client.command_timeouts["verify_login"] > 5.0
    # 未单独配置的命令仍用默认超时
    assert "ping" not in client.command_timeouts
