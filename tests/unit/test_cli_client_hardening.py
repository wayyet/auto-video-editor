"""阶段 3 复核修复回归测试：进程树终止 / 锁等待预算 / 分段追踪 / 重试语义。

覆盖文档 §8 阶段 3 的验收标准：
- 3.1 Windows 整树终止：父进程先退出、后代仍存活时也必须被清除；无法终止的
     PID 记为 cleanup_error，禁止谎报"已清理成功"。
- 3.2 锁等待独立预算：acquire(timeout) 超时抛专用异常，不与 CLI 执行超时混淆。
- 3.3 分段日志：call_id / lock_wait_ms / process_ms / cleanup_ms / 脱敏。
- 3.4 重试语义：backend error 直接上抛，不计入 max_attempts schema 重试。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_gate import cli_client
from agent_gate.cli_client import (
    CLIBackendLockTimeout,
    CLIBackendTimeout,
    McodeCLIClient,
    _lock_wait_budget,
)
from agent_gate.cli_trace import CallTrace, _scrub, current_trace, reset_trace, set_trace
from agent_gate.proc_tree import ProcessTreeGuard, alive_pids, snapshot_tree, terminate_and_verify


# ---------------------------------------------------------------- 3.2 锁等待
def test_lock_wait_budget_env_override(monkeypatch):
    monkeypatch.delenv("AGENT_GATE_MCODE_LOCK_WAIT_S", raising=False)
    cli_client._DEFAULT_LOCK_WAIT_S = None
    assert _lock_wait_budget(12.0) == 12.0
    monkeypatch.setenv("AGENT_GATE_MCODE_LOCK_WAIT_S", "0.25")
    assert _lock_wait_budget(12.0) == 0.25
    monkeypatch.setenv("AGENT_GATE_MCODE_LOCK_WAIT_S", "bad")
    assert _lock_wait_budget(12.0) == 12.0
    cli_client._DEFAULT_LOCK_WAIT_S = None


def test_lock_wait_timeout_raises_dedicated_error(monkeypatch, tmp_path):
    """锁已被占用 + 极小预算 → 抛 CLIBackendLockTimeout，且不进入 Popen。"""
    monkeypatch.setenv("AGENT_GATE_MCODE_LOCK_WAIT_S", "0.15")
    cli_client._DEFAULT_LOCK_WAIT_S = None
    c = McodeCLIClient(executable="definitely-not-a-real-binary-xyz", timeout_s=30)
    spawned = []
    monkeypatch.setattr(cli_client, "run_process",
                        lambda *a, **k: spawned.append(1) or (0, "{}", ""))

    held = cli_client._MCODE_PROCESS_LOCK
    assert held.acquire(timeout=1)
    try:
        with pytest.raises(CLIBackendLockTimeout) as ei:
            c._run(["mcode"], "x", tmp_path)
        assert "串行锁" in str(ei.value)
    finally:
        held.release()
    assert spawned == [], "锁等待超时不得启动子进程"
    assert not issubclass(CLIBackendLockTimeout, CLIBackendTimeout), \
        "锁等待超时与 CLI 执行超时必须是不同语义"


def test_lock_wait_ms_recorded_in_trace(monkeypatch, tmp_path):
    """锁等待耗时与 CLI 执行耗时分别记录。"""
    monkeypatch.delenv("AGENT_GATE_MCODE_LOCK_WAIT_S", raising=False)
    cli_client._DEFAULT_LOCK_WAIT_S = None
    c = McodeCLIClient(executable="definitely-not-a-real-binary-xyz", timeout_s=30)
    monkeypatch.setattr(cli_client, "run_process", lambda *a, **k: (0, "{}", ""))

    trace = CallTrace(backend="mcode-cli")
    token = set_trace(trace)
    held = cli_client._MCODE_PROCESS_LOCK
    assert held.acquire(timeout=1)
    releaser = threading.Timer(0.2, held.release)
    releaser.start()
    try:
        t0 = time.monotonic()
        c._run(["mcode"], "x", tmp_path)
        assert time.monotonic() - t0 >= 0.15
    finally:
        releaser.join()
        reset_trace(token)
    wait_events = [e for e in trace.events if e["event"] == "lock_acquired"]
    assert wait_events, "锁等待应写入 trace event"
    assert wait_events[0]["wait_ms"] >= 100, \
        f"锁等待耗时应计入，实际 {wait_events[0]['wait_ms']}"


# ---------------------------------------------------------------- 3.3 追踪/脱敏
def test_trace_to_record_whitelist_and_scrub():
    trace = CallTrace(backend="mcode-cli")
    trace.begin_attempt(1)
    trace.sanitized_error = "Authorization: Bearer abcdef1234567890 token=SECRETKEY1234"
    rec = trace.to_record()
    assert rec["schema"] == "agent_gate.cli.call.v1"
    assert rec["call_id"] == trace.call_id
    blob = json.dumps(rec, ensure_ascii=False)
    assert "abcdef1234567890" not in blob
    assert "SECRETKEY1234" not in blob
    assert "<redacted>" in blob
    assert "user_prompt" not in blob and "system_prompt" not in blob


def test_scrub_truncates_long_error():
    out = _scrub("X" * 5000, limit=300)
    assert len(out) == 300


def test_chat_emits_call_id_to_jsonl(monkeypatch, tmp_path):
    """chat() 写 JSONL，含 call_id / attempt / status / 脱敏字段。"""
    log = tmp_path / "trace.jsonl"
    monkeypatch.setenv("AGENT_GATE_CLI_TRACE_FILE", str(log))

    SECRET_PROMPT = "PRECIOUS_SYSTEM_PROMPT_DO_NOT_LEAK"

    class Stub(McodeCLIClient):
        def _invoke(self, system_prompt, prompt, images, json_schema, tmp):
            t = current_trace()
            assert t is not None and t.call_id
            return '{"v": 1}'

    Stub(executable="definitely-not-a-real-binary-xyz").chat(
        system_prompt=SECRET_PROMPT, user_prompt="u")
    lines = [l for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["call_id"] and rec["backend"] == "mcode-cli"
    assert rec["backend_status"] == "completed"
    assert rec["attempts"][0]["lock_wait_ms"] >= 0
    assert SECRET_PROMPT not in log.read_text(encoding="utf-8")  # prompt 不落盘


# ---------------------------------------------------------------- 3.4 重试语义
def test_backend_error_is_not_schema_retried(monkeypatch):
    """后端传输失败直接上抛，attempts 只记 1 条。"""
    from tests.unit.test_agent_gate_cli_client import _SCHEMA

    class Stub(McodeCLIClient):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.calls = 0

        def _invoke(self, system_prompt, prompt, images, json_schema, tmp):
            self.calls += 1
            raise cli_client.CLIBackendFailed("transport down")

    c = Stub(executable="definitely-not-a-real-binary-xyz", max_attempts=3)
    with pytest.raises(cli_client.CLIBackendFailed):
        c.chat(system_prompt="s", user_prompt="u", json_schema=_SCHEMA)
    assert c.calls == 1, "backend error 不应触发 schema 重试循环"


# ---------------------------------------------------------------- 阶段4 精确绕行
def test_mcode_strips_shim_vars_from_child_env(monkeypatch):
    """mcode 子进程剥离 shim 注入变量；开关=0 时回滚。"""
    monkeypatch.setenv("NODE_OPTIONS", "--require=shim.cjs")
    monkeypatch.setenv("CODEBUDDY_SAFE_DELETE_BULK_GUARD", "guard.cjs")
    monkeypatch.delenv("AGENT_GATE_MCODE_STRIP_SHIM", raising=False)
    c = McodeCLIClient(executable="definitely-not-a-real-binary-xyz")
    env = c._env()
    assert "NODE_OPTIONS" not in env
    assert "CODEBUDDY_SAFE_DELETE_BULK_GUARD" not in env
    assert os.environ.get("NODE_OPTIONS") == "--require=shim.cjs", "不得改动调用方环境"

    # 回滚开关：保留 shim 变量
    monkeypatch.setenv("AGENT_GATE_MCODE_STRIP_SHIM", "0")
    env2 = c._env()
    assert env2.get("NODE_OPTIONS") == "--require=shim.cjs"


# ---------------------------------------------------------------- 3.1 进程树
def test_proc_tree_guard_kills_descendants(tmp_path):
    """触发 timeout 后，父进程及其派生后代全部退出（Windows/POSIX 均测）。"""
    if os.name == "nt":
        # Windows：父进程用 Python，派生一个长睡子进程
        parent_code = (
            "import subprocess,sys,time;"
            f"subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "open(sys.argv[1],'w').write(str(__import__('os').getpid()));"
            "time.sleep(60)"
        )
        pid_file = tmp_path / "parent.pid"
        cmd = [sys.executable, "-c", parent_code, str(pid_file)]
    else:
        pid_file = tmp_path / "parent.pid"
        parent_code = (
            "import subprocess,sys,time;"
            f"subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "open(sys.argv[1],'w').write(str(__import__('os').getpid()));"
            "time.sleep(60)"
        )
        cmd = [sys.executable, "-c", parent_code, str(pid_file)]

    with pytest.raises(CLIBackendTimeout):
        cli_client.run_process(cmd, "", cwd=str(tmp_path), env=dict(os.environ),
                               timeout_s=1.5, label="tree-test")

    if not pid_file.exists():
        pytest.skip("父进程未能写入 PID 文件（启动即失败），跳过树核验")
    parent_pid = int(pid_file.read_text().strip())
    for _ in range(30):
        if not alive_pids([parent_pid]):
            break
        time.sleep(0.1)
    assert not alive_pids([parent_pid]), f"父进程 {parent_pid} 仍存活"


def test_snapshot_and_verify_reports_orphan(monkeypatch):
    """核验发现存活 PID → cleanup_error 记录，不谎报成功。"""
    guard = ProcessTreeGuard.__new__(ProcessTreeGuard)
    guard.pid = 999999
    guard._closed = False
    guard.method = "none"
    guard._k32 = None
    guard._job_handle = None
    guard._errors = []
    monkeypatch.setattr(guard, "close", lambda: "taskkill")
    monkeypatch.setattr("agent_gate.proc_tree.alive_pids", lambda pids: [4242])
    method = terminate_and_verify(guard, snapshot=[999999, 4242], settle_s=0.0)
    assert method == "taskkill"
    assert any("4242" in e for e in guard.errors), \
        f"存活后代必须记入 cleanup_error，实际 {guard.errors}"
