"""scripts/check_console_readiness.py 单元测试(第15期 Phase 0.7)。

验证:无模型调用的就绪预检在配置正常/缺失/CLI 找不到三种场景下的结果;
不输出 lock 路径/密钥;不执行 CLI。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


@pytest.fixture()
def script(monkeypatch):
    sys.modules.pop("scripts.check_console_readiness", None)
    mod = importlib.import_module("scripts.check_console_readiness")
    yield mod
    sys.modules.pop("scripts.check_console_readiness", None)


def test_resolve_agent_error_is_blocking(script, monkeypatch):
    def raise_gate(*a, **k):
        from agent_gate.web_controller import GateControlError

        raise GateControlError("未配置链路 B 操作员", status_code=503)

    monkeypatch.setattr(script, "resolve_agent", raise_gate)
    result = script.check_readiness()
    assert result["ok"] is False
    assert result["agent_resolved"] is False
    assert any("agent 配置错误" in e for e in result["errors"])


def test_mcode_lock_config_error_is_blocking(script, monkeypatch):
    """MCode 缺 lock 配置 → 阻断(mcode_lock_ok 不伪装成功)。"""
    from agent_gate.web_controller import GateControlError

    monkeypatch.setattr(script, "resolve_agent", lambda *a, **k: "mcode")
    monkeypatch.setattr(script, "_current_gate_settings", lambda: {})
    monkeypatch.setattr(
        script,
        "_launcher_kwargs",
        lambda *a, **k: (_ for _ in ()).throw(
            GateControlError("MCode 操作员缺少锁定配置")
        ),
    )
    result = script.check_readiness()
    assert result["ok"] is False
    assert result["default_agent"] == "mcode"
    assert any("launcher 配置错误" in e for e in result["errors"])


def test_no_lock_path_or_secret_in_result(script, monkeypatch):
    """结果字典不得包含 lock 完整路径/密钥(只输出布尔与 agent 名)。"""

    class FakeLauncher:
        executable = "mcode"

    monkeypatch.setattr(script, "resolve_agent", lambda *a, **k: "mcode")
    monkeypatch.setattr(
        script,
        "_current_gate_settings",
        lambda: {"mcode_config": "C:/secret/path/config.locked.json"},
    )
    monkeypatch.setattr(
        script,
        "_launcher_kwargs",
        lambda *a, **k: {"config": "C:/secret/path/config.locked.json", "permission": "smart"},
    )
    monkeypatch.setattr(script, "build_launcher", lambda *a, **k: FakeLauncher())
    monkeypatch.setattr(script, "_executable_found", lambda e: True)
    result = script.check_readiness()
    assert result["ok"] is True
    assert result["mcode_lock_ok"] is True
    serialized = str(result)
    assert "config.locked.json" not in serialized
    assert "C:/secret" not in serialized


def test_executable_not_found_is_blocking(script, monkeypatch):
    class FakeLauncher:
        executable = "mcode"

    monkeypatch.setattr(script, "resolve_agent", lambda *a, **k: "mcode")
    monkeypatch.setattr(script, "_current_gate_settings", lambda: {})
    monkeypatch.setattr(script, "_launcher_kwargs", lambda *a, **k: {})
    monkeypatch.setattr(script, "build_launcher", lambda *a, **k: FakeLauncher())
    monkeypatch.setattr(script, "_executable_found", lambda e: False)
    result = script.check_readiness()
    assert result["ok"] is False
    assert result["executable_found"] is False
    assert any("可执行文件未解析到" in e for e in result["errors"])


def test_executable_found_helper_uses_shutil(script, monkeypatch):
    monkeypatch.setattr(script.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "claude" else None)
    assert script._executable_found("claude") is True
    assert script._executable_found("nonexistent-xyz") is False
    assert script._executable_found("") is False
