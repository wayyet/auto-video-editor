"""runtime.process_identity 单测:真实进程、fail-closed 与 Linux /proc 解析。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

import runtime.process_identity as process_identity


def _proc_stat(pid: int, comm: str, starttime: int) -> bytes:
    # ')' 后下标 0 是 field 3(state),下标 19 是 field 22(starttime)。
    fields = ["S", *(["0"] * 18), str(starttime), *(["0"] * 8)]
    return f"{pid} ({comm}) {' '.join(fields)}\n".encode("utf-8")


def _install_proc_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pid: int = 4242
) -> Path:
    monkeypatch.setattr(process_identity, "_PROC_ROOT", tmp_path)
    proc_dir = tmp_path / str(pid)
    proc_dir.mkdir()
    return proc_dir


@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"},
    reason="当前测试平台没有受支持的进程创建令牌来源",
)
def test_real_current_process_identity_and_match() -> None:
    pid = os.getpid()
    identity = process_identity.get_process_identity(pid)

    assert identity is not None
    assert identity["pid"] == pid
    assert isinstance(identity["token"], str) and identity["token"]
    assert isinstance(identity["command"], list)
    assert all(isinstance(part, str) for part in identity["command"])
    assert process_identity.process_matches(pid, identity["token"]) is True
    if identity["command"]:
        marker = identity["command"][0]
        assert marker
        assert process_identity.process_matches(pid, identity["token"], [marker]) is True


@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"},
    reason="当前测试平台没有受支持的进程创建令牌来源",
)
def test_real_current_process_rejects_mismatched_token() -> None:
    pid = os.getpid()
    identity = process_identity.get_process_identity(pid)
    assert identity is not None

    assert process_identity.process_matches(pid, identity["token"] + "-other") is False


@pytest.mark.parametrize("pid", [0, -1, True, False, None, 1.5, "123", 2**40])
def test_invalid_pid_fails_closed(pid: Any) -> None:
    assert process_identity.get_process_identity(pid) is None
    assert process_identity.process_matches(pid, "token") is False
    assert process_identity.get_process_group_id(pid) is None


@pytest.mark.parametrize("token", [None, "", "   ", 123])
def test_process_matches_rejects_missing_or_invalid_token(token: Any) -> None:
    assert process_identity.process_matches(os.getpid(), token) is False


def test_process_matches_requires_all_nonempty_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    identity = {
        "pid": 123,
        "token": "created-token",
        "command": ["python", "-m", "agent_gate", "worker"],
    }
    monkeypatch.setattr(process_identity, "get_process_identity", lambda pid: identity)

    assert process_identity.process_matches(
        123, "created-token", ("python", "-m agent_gate")
    ) is True
    assert process_identity.process_matches(
        123, "created-token", ("python", "drive")
    ) is False
    assert process_identity.process_matches(123, "created-token", ("",)) is False
    assert process_identity.process_matches(123, "created-token", ("   ",)) is False
    assert process_identity.process_matches(123, "created-token", None) is False
    assert process_identity.process_matches(123, "created-token", "python") is False


def test_process_matches_accepts_safe_command_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        process_identity,
        "get_process_identity",
        lambda pid: {"pid": 123, "token": "created-token", "command": "agent_gate.exe"},
    )

    assert process_identity.process_matches(123, "created-token", ["agent_gate"]) is True
    assert process_identity.process_matches(123, "created-token", ["worker"]) is False


def test_process_matches_identity_read_exception_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(pid: int) -> dict[str, Any] | None:
        raise OSError("permission denied")

    monkeypatch.setattr(process_identity, "get_process_identity", fail)
    assert process_identity.process_matches(123, "created-token") is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
def test_linux_proc_identity_parses_starttime_and_argv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pid = 4242
    comm = "drive ) worker"
    proc_dir = _install_proc_dir(monkeypatch, tmp_path, pid)
    (proc_dir / "stat").write_bytes(_proc_stat(pid, comm, 987654))
    (proc_dir / "cmdline").write_bytes(
        b"/usr/bin/python\0-m\0agent_gate\0worker\0--thread-id\0console-abc\0"
    )

    identity = process_identity.get_process_identity(pid)

    assert identity == {
        "pid": pid,
        "token": "987654",
        "command": [
            "/usr/bin/python",
            "-m",
            "agent_gate",
            "worker",
            "--thread-id",
            "console-abc",
        ],
    }
    assert process_identity.process_matches(
        pid, "987654", ("agent_gate", "-m agent_gate", "worker")
    ) is True
    assert process_identity.process_matches(pid, "987654", ("drive",)) is False
    assert process_identity.process_matches(pid, "987655") is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
def test_linux_proc_unreadable_cmdline_uses_comm_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pid = 4242
    proc_dir = _install_proc_dir(monkeypatch, tmp_path, pid)
    (proc_dir / "stat").write_bytes(_proc_stat(pid, "agent_gate", 12345))

    identity = process_identity.get_process_identity(pid)

    assert identity == {"pid": pid, "token": "12345", "command": ["agent_gate"]}
    assert process_identity.process_matches(pid, "12345", ["agent_gate"]) is True


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
def test_linux_proc_missing_or_malformed_stat_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pid = 4242
    proc_dir = _install_proc_dir(monkeypatch, tmp_path, pid)

    assert process_identity.get_process_identity(pid) is None
    assert process_identity.process_matches(pid, "12345") is False

    (proc_dir / "stat").write_bytes(b"4242 (broken) S 1 2 3\n")
    assert process_identity.get_process_identity(pid) is None
    assert process_identity.process_matches(pid, "12345") is False

    (proc_dir / "stat").write_bytes(b"9999 (wrong pid) " + b"0 " * 20)
    assert process_identity.get_process_identity(pid) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
def test_linux_platform_exception_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(pid: int) -> dict[str, Any] | None:
        raise RuntimeError("unexpected platform failure")

    monkeypatch.setattr(process_identity, "_linux_process_identity", fail)
    assert process_identity.get_process_identity(os.getpid()) is None
    assert process_identity.process_matches(os.getpid(), "token") is False


def test_get_process_group_id_for_current_process() -> None:
    pid = os.getpid()
    if os.name == "nt":
        assert process_identity.get_process_group_id(pid) is None
    else:
        assert process_identity.get_process_group_id(pid) == os.getpgrp()


@pytest.mark.skipif(os.name == "nt", reason="POSIX getpgid only")
def test_get_process_group_id_platform_exception_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(pid: int) -> int:
        raise OSError("process disappeared")

    monkeypatch.setattr(process_identity.os, "getpgid", fail)
    assert process_identity.get_process_group_id(os.getpid()) is None


# ---- F5:pid_alive 三态探活(供孤儿锁/单实例锁使用) -----------------------
@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"},
    reason="当前平台没有受支持的探活实现",
)
def test_pid_alive_current_process_is_true() -> None:
    assert process_identity.pid_alive(os.getpid()) is True


def test_pid_alive_invalid_input_is_none() -> None:
    assert process_identity.pid_alive(0) is None
    assert process_identity.pid_alive(-1) is None
    assert process_identity.pid_alive("123") is None
    assert process_identity.pid_alive(True) is None


@pytest.mark.skipif(
    sys.platform not in {"linux", "win32"},
    reason="当前平台没有受支持的探活实现",
)
def test_pid_alive_dead_process_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """构造一个必然不存在的 PID(0xFFFFFFFE),两平台都应确认死亡。"""
    assert process_identity.pid_alive(0xFFFFFFFE) is False


def test_pid_alive_permission_denied_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """无法判断(权限不足)必须返回 None,不能误判为死亡导致误删活锁。"""
    if os.name == "nt":
        def win_alive(_pid: int) -> bool | None:  # type: ignore[return-value]
            return None
        monkeypatch.setattr(process_identity, "_windows_pid_alive", win_alive)
    else:
        def posix_alive(_pid: int) -> bool | None:  # type: ignore[return-value]
            return None
        monkeypatch.setattr(process_identity, "_posix_pid_alive", posix_alive)
    assert process_identity.pid_alive(os.getpid()) is None
