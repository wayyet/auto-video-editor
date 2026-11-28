"""Linux 环境 CLI 的纯函数与零副作用门禁。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from runtime import linux_env


def test_parse_postgres_uri_and_local_classification() -> None:
    uri = "postgresql://user:secret@127.0.0.1:5432/video_workflow"
    target = linux_env._parse_uri(uri)
    assert target["database"] == "video_workflow"
    assert target["user"] == "user"
    assert linux_env._is_local_managed(uri)
    assert not linux_env._is_local_managed("postgresql://u:p@db.example:5432/app")
    assert "secret" not in linux_env.mask_uri(uri)


@pytest.mark.parametrize("uri", [
    "not-a-uri",
    "postgresql://user:pass@localhost:5432",
    "postgresql://user:pass@localhost:bad/app",
])
def test_parse_postgres_uri_rejects_invalid(uri: str) -> None:
    with pytest.raises(linux_env.LinuxEnvError):
        linux_env._parse_uri(uri)


def test_docker_sudo_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AVE_DOCKER_USE_SUDO", raising=False)
    assert linux_env._docker_argv() == ["docker"]
    monkeypatch.setenv("AVE_DOCKER_USE_SUDO", "1")
    assert linux_env._docker_argv() == ["sudo", "docker"]


def test_heartbeat_override_and_xdg_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AVE_HEARTBEAT_FILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert linux_env._heartbeat_path() == tmp_path / "state" / "auto-video-editor" / "heartbeat.txt"
    override = tmp_path / "custom" / "heartbeat.txt"
    monkeypatch.setenv("AVE_HEARTBEAT_FILE", str(override))
    assert linux_env._heartbeat_path() == override


def test_config_fingerprint_is_stable_and_changes_with_config() -> None:
    uri = "postgresql://u:p@localhost:5432/app"
    first = linux_env._fingerprint(uri, "mcode-cli", "0.0.0.0")
    assert first == linux_env._fingerprint(uri, "mcode-cli", "0.0.0.0")
    assert first != linux_env._fingerprint(uri, "stub", "0.0.0.0")
    assert len(first) == 16


def test_pid_ownership_requires_token_cwd_and_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_env, "_proc_token", lambda pid: "123")
    monkeypatch.setattr(linux_env, "_proc_cwd", lambda pid: linux_env.REPO_ROOT)
    monkeypatch.setattr(linux_env, "_proc_cmdline", lambda pid: "python scripts/run_workflow.py --production")
    assert linux_env._pid_owned(42, ("run_workflow.py",), "123")
    assert not linux_env._pid_owned(42, ("run_workflow.py",), "other")
    assert not linux_env._pid_owned(42, ("monitor_fastapi:app",), "123")


def test_test_env_isolates_postgres_and_bytecode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_GATE_POSTGRES_URI", "postgresql://wrong/db")
    monkeypatch.setenv("AGENT_GATE_TEST_POSTGRES_URI", "postgresql://wrong/db")
    env = linux_env._test_env(tmp_path)
    assert "AGENT_GATE_POSTGRES_URI" not in env
    assert "AGENT_GATE_TEST_POSTGRES_URI" not in env
    assert env["PYTHONPYCACHEPREFIX"] == str(tmp_path / "pycache")
    assert env["POSTGRES_URI"] == env["TEST_POSTGRES_URI"]
    assert (tmp_path / "pytest").is_dir()


def test_prepare_initial_state_uses_native_path_and_disables_delivery_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(linux_env, "REPO_ROOT", tmp_path)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    state_path = linux_env._prepare_initial_state(
        source, tmp_path / "inputs", "30s.mp4", "linux-smoke"
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["session_id"] == "linux-smoke"
    assert Path(state["video_input_path"]).is_absolute()
    assert state["required_features"] and not any(state["required_features"].values())


def test_start_what_if_has_no_filesystem_side_effects(tmp_path: Path, capsys) -> None:
    before = set(tmp_path.rglob("*"))
    args = linux_env.build_parser().parse_args([
        "start", "--what-if", "--thread-id", "linux-smoke",
        "--source-video", str(tmp_path / "missing.mp4"),
        "--postgres-uri", "postgresql://u:p@127.0.0.1:5432/app",
    ])
    assert linux_env.cmd_start(args) == 0
    assert set(tmp_path.rglob("*")) == before
    assert "secret" not in capsys.readouterr().out


def test_start_orchestrates_preflight_monitor_workflow_and_phase3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(linux_env, "REPO_ROOT", tmp_path)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return 0

    monkeypatch.setattr(linux_env, "_run_logged", fake_run)
    monkeypatch.setattr(linux_env, "_start_monitor", lambda *_args: calls.append("monitor"))
    monkeypatch.setattr(linux_env, "_phase3", lambda *_args: calls.append("phase3"))
    args = linux_env.build_parser().parse_args([
        "start", "--thread-id", "linux-smoke", "--source-video", str(source),
        "--inputs-dir", str(tmp_path / "inputs"),
        "--postgres-uri", "postgresql://u:p@127.0.0.1:5432/app",
        "--llm-backend", "stub",
    ])
    assert linux_env.cmd_start(args) == 0
    assert "runtime.preflight" in calls[0]
    assert calls[1] == "monitor"
    assert any("run_workflow.py" in str(part) for part in calls[2])
    assert calls[3] == "phase3"


def test_stop_what_if_does_not_call_process_or_container_helpers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("what-if must not stop anything")

    monkeypatch.setattr(linux_env, "_terminate_owned", forbidden)
    monkeypatch.setattr(linux_env, "cmd_postgres", forbidden)
    args = argparse.Namespace(what_if=True)
    assert linux_env.cmd_stop(args) == 0
