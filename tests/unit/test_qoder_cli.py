"""Qoder CLI 接入的纯 mock 单测:不依赖真实 CLI、认证、网络或 PostgreSQL。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_gate import agent_bin
from agent_gate.agent_bin import resolve_qoder_cli_bin
from agent_gate.cli import build_parser
from agent_gate.cli_client import (
    QODER_ENV_KEEP,
    CLIBackendFailed,
    CLIBackendInvalid,
    QoderCLIClient,
    build_agent_env,
)
from agent_gate.factory import build_client
from agent_gate.launcher import QoderLauncher, build_launcher, summarize_output
from scripts import label_script_templates


_CAP = {
    "type": "object",
    "properties": {"caption": {"type": "string"}, "aes_score": {"type": "number"}},
    "required": ["caption", "aes_score"],
    "additionalProperties": False,
}


def _fake_exe(directory: Path, stem: str, suffix: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    exe = directory / f"{stem}{suffix}"
    exe.write_text("#!/bin/sh\n", encoding="ascii")
    exe.chmod(0o755)
    return exe


def _isolate_bin_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    empty = tmp_path / "empty-bin"
    empty.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("AGENT_GATE_BIN_DIRS", "")
    monkeypatch.delenv("AGENT_GATE_QODER_BIN", raising=False)
    monkeypatch.delenv("QODERCLI_BIN", raising=False)
    return home


def test_qoder_resolver_never_falls_back_to_desktop_qoder(tmp_path, monkeypatch):
    _isolate_bin_lookup(tmp_path, monkeypatch)
    _fake_exe(tmp_path / "empty-bin", "qoder")
    assert resolve_qoder_cli_bin() == "qodercli"


def test_qoder_resolver_finds_native_install_outside_path(tmp_path, monkeypatch):
    home = _isolate_bin_lookup(tmp_path, monkeypatch)
    exe = _fake_exe(home / ".local" / "bin", "qodercli")
    assert resolve_qoder_cli_bin() == str(exe)


def test_qoder_resolver_env_priority_and_missing_explicit_fail_closed(tmp_path, monkeypatch):
    home = _isolate_bin_lookup(tmp_path, monkeypatch)
    found = _fake_exe(home / ".local" / "bin", "qodercli")
    monkeypatch.setenv("QODERCLI_BIN", str(found))
    assert resolve_qoder_cli_bin() == str(found)

    explicit = tmp_path / "missing" / "qodercli"
    monkeypatch.setenv("AGENT_GATE_QODER_BIN", str(explicit))
    assert resolve_qoder_cli_bin() == str(explicit)  # 写错不回退到 alias/PATH


def test_qoder_resolver_supports_windows_cmd_suffix(tmp_path, monkeypatch):
    _isolate_bin_lookup(tmp_path, monkeypatch)
    directory = tmp_path / "npm-bin"
    exe = _fake_exe(directory, "qodercli", ".cmd")
    monkeypatch.setenv("AGENT_GATE_BIN_DIRS", str(directory))
    monkeypatch.setattr(agent_bin, "EXE_SUFFIXES", (".cmd",))
    assert resolve_qoder_cli_bin() == str(exe)


@pytest.mark.parametrize("name", ["qoder", "/opt/Qoder/qoder", "qoder.exe", "qoder.cmd"])
def test_qoder_resolver_rejects_desktop_entry(name):
    with pytest.raises(ValueError, match="qodercli"):
        resolve_qoder_cli_bin(name)


def test_qoder_clean_env_preserves_auth_and_extra_env_wins(monkeypatch):
    monkeypatch.setenv("HOME", "/home/qoder")
    monkeypatch.setenv("QODER_PERSONAL_ACCESS_TOKEN", "pat-from-parent")
    monkeypatch.setenv("QODER_CONFIG_DIR", "/config/qoder")
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-leak")
    env = build_agent_env(
        True,
        {"QODER_PERSONAL_ACCESS_TOKEN": "pat-override"},
        preserve_env=QODER_ENV_KEEP,
    )
    assert env["HOME"] == "/home/qoder"
    assert env["QODER_CONFIG_DIR"] == "/config/qoder"
    assert env["QODER_PERSONAL_ACCESS_TOKEN"] == "pat-override"
    assert "UNRELATED_SECRET" not in env
    assert env["PYTHONUTF8"] == "1"

    legacy = build_agent_env(True, {})
    assert "HOME" not in legacy
    assert "QODER_PERSONAL_ACCESS_TOKEN" not in legacy
    assert "PATH" in legacy and "PYTHONUTF8" in legacy


def test_qoder_client_command_and_prompt(tmp_path):
    frame = tmp_path / "frames" / "f01.png"
    client = QoderCLIClient(executable="/opt/qodercli", model="auto")
    cmd = client.build_command([str(frame)])
    assert cmd[:2] == ["/opt/qodercli", "-p"]
    assert cmd[cmd.index("--input-format") + 1] == "text"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert json.loads(cmd[cmd.index("--mcp-config") + 1]) == {"mcpServers": {}}
    assert "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dont_ask"
    assert "--no-session-persistence" in cmd
    assert cmd[cmd.index("--attachment") + 1] == str(frame.resolve())
    assert cmd[cmd.index("--model") + 1] == "auto"
    assert "--output-schema" not in cmd and "--json-schema" not in cmd

    prompt = client.compose_prompt("系统规则", "用户任务", _CAP)
    assert "系统规则" in prompt and "用户任务" in prompt
    assert json.dumps(_CAP, ensure_ascii=False) in prompt


def test_qoder_parse_result_accepts_bom_and_ignores_metadata():
    out = QoderCLIClient.parse_result(
        '\ufeff {"result":"{\\"caption\\":\\"ok\\"}","is_error":false,"session_id":"s1"}'
    )
    assert out == '{"caption":"ok"}'


@pytest.mark.parametrize(
    "stdout",
    ["not-json", "[]", "{}", '{"result":123}', '{"result":"x","is_error":true,"subtype":"error"}'],
)
def test_qoder_parse_result_rejects_bad_envelopes(stdout):
    with pytest.raises(CLIBackendFailed):
        QoderCLIClient.parse_result(stdout)


@pytest.mark.parametrize(
    ("code", "kind"),
    [(1, "一般失败"), (41, "认证失败"), (42, "参数错误"), (52, "配置错误"),
     (53, "turn 限制"), (54, "工具失败"), (130, "已取消"), (99, "未知 CLI 失败")],
)
def test_qoder_invoke_maps_exit_codes(tmp_path, monkeypatch, code, kind):
    client = QoderCLIClient(executable="/opt/qodercli")
    monkeypatch.setattr(client, "_run", lambda *_: (code, '{"partial":', "stderr-text"))
    with pytest.raises(CLIBackendFailed) as exc_info:
        client._invoke("s", "u", [], None, tmp_path)
    message = str(exc_info.value)
    assert f"exit={code}" in message and kind in message
    assert "stderr-text" in message and "stdout_tail=" in message


def test_qoder_invoke_maps_native_not_logged_in_as_auth_failure(tmp_path, monkeypatch):
    client = QoderCLIClient(executable="/opt/qodercli")
    monkeypatch.setattr(client, "_run", lambda *_: (1, "", "Not logged in · Please run /login"))
    with pytest.raises(CLIBackendFailed) as exc_info:
        client._invoke("s", "u", [], None, tmp_path)
    assert "exit=1" in str(exc_info.value)
    assert "认证失败" in str(exc_info.value)


def test_qoder_schema_retry_reuses_base_validation(tmp_path, monkeypatch):
    client = QoderCLIClient(executable="/opt/qodercli", max_attempts=2)
    responses = iter([
        (0, json.dumps({"result": "not-json", "is_error": False}), ""),
        (0, json.dumps({"result": json.dumps({"caption": "ok", "aes_score": 1}),
                        "is_error": False}), ""),
    ])
    prompts: list[str] = []

    def fake_run(cmd, stdin_text, cwd):
        prompts.append(stdin_text)
        return next(responses)

    monkeypatch.setattr(client, "_run", fake_run)
    out = client.chat(system_prompt="sys", user_prompt="task", json_schema=_CAP)
    assert json.loads(out) == {"caption": "ok", "aes_score": 1}
    assert len(prompts) == 2
    assert "上一次的答案不合格" in prompts[1]


def test_qoder_schema_retry_exhaustion_keeps_attempts(tmp_path, monkeypatch):
    client = QoderCLIClient(executable="/opt/qodercli", max_attempts=2)
    monkeypatch.setattr(
        client, "_run",
        lambda *_: (0, json.dumps({"result": "still-not-json", "is_error": False}), ""),
    )
    with pytest.raises(CLIBackendInvalid) as exc_info:
        client.chat(system_prompt="s", user_prompt="u", json_schema=_CAP)
    assert [a["status"] for a in exc_info.value.attempts] == ["not_json", "not_json"]


def test_qoder_backend_error_is_not_retried(tmp_path, monkeypatch):
    client = QoderCLIClient(executable="/opt/qodercli", max_attempts=3)
    calls = []

    def fake_run(*_):
        calls.append(1)
        return 41, "", "authentication required"

    monkeypatch.setattr(client, "_run", fake_run)
    with pytest.raises(CLIBackendFailed) as exc_info:
        client.chat(system_prompt="s", user_prompt="u", json_schema=_CAP)
    assert len(calls) == 1
    assert exc_info.value.attempts[0]["status"] == "backend_error"


def test_qoder_error_does_not_expose_token(tmp_path, monkeypatch):
    monkeypatch.setenv("QODER_PERSONAL_ACCESS_TOKEN", "super-secret-pat")
    client = QoderCLIClient(executable="/opt/qodercli")
    monkeypatch.setattr(client, "_run", lambda *_: (41, "", "authentication required"))
    with pytest.raises(CLIBackendFailed) as exc_info:
        client._invoke("s", "u", [], None, tmp_path)
    assert "super-secret-pat" not in str(exc_info.value)


def test_qoder_launcher_command_env_and_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("QODER_PERSONAL_ACCESS_TOKEN", "pat")
    launcher = QoderLauncher(
        project_dir=tmp_path,
        executable="/opt/qodercli",
        model="auto",
        clean_env=True,
        extra_env={"QODER_CONFIG_DIR": str(tmp_path / "qoder-config")},
    )
    cmd = launcher.command()
    assert cmd[:2] == ["/opt/qodercli", "-p"]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--mcp-config") + 1] == str(tmp_path / ".mcp.json")
    assert "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--allowed-mcp-server-names") + 1] == "video-agent"
    assert cmd[cmd.index("--allowed-tools") + 1] == "mcp__video-agent__*"
    assert cmd[cmd.index("--disallowed-tools") + 1] == "mcp__video-agent__human_resume"
    assert "--no-session-persistence" in cmd
    assert cmd[cmd.index("--model") + 1] == "auto"
    assert launcher.env()["QODER_PERSONAL_ACCESS_TOKEN"] == "pat"
    assert launcher.env()["QODER_CONFIG_DIR"] == str(tmp_path / "qoder-config")

    summary = summarize_output(
        "qoder",
        '\ufeff{"result":"done","is_error":false,"duration_ms":12,"num_turns":2,"usage":{"x":1}}',
    )
    assert summary == {"is_error": False, "duration_ms": 12, "num_turns": 2, "usage": {"x": 1}}
    assert summarize_output("qoder", "not-json") == {}


def test_qoder_factory_and_agent_names_stay_distinct():
    assert isinstance(build_client("qoder-cli"), QoderCLIClient)
    assert isinstance(build_launcher("qoder", project_dir="/tmp/proj", executable="/opt/qodercli"), QoderLauncher)
    with pytest.raises(ValueError):
        build_launcher("qoder-cli", project_dir="/tmp/proj")


def test_agent_gate_parser_accepts_qoder_paths(tmp_path):
    parser = build_parser()
    start = parser.parse_args(["start", "--thread-id", "q1", "--backend", "qoder-cli"])
    assert start.backend == "qoder-cli"
    drive = parser.parse_args([
        "drive", "--thread-id", "q1", "--agent", "qoder", "--project-dir", str(tmp_path),
    ])
    assert drive.agent == "qoder"


def test_label_script_parser_accepts_qoder(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["label_script_templates.py", "--llm-backend", "qoder-cli"])
    assert label_script_templates._parse_args().llm_backend == "qoder-cli"
