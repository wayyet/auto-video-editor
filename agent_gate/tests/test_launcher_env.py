"""McodeLauncher 子进程 SHIM 剥离(第15期 阶段 3 / §8.3)。

两条 mcode 启动路径必须**各自**有测试:
  - ``McodeCLIClient._env()``:把 mcode 当大模型,一问一答;
  - ``McodeLauncher.env()``:把 mcode 当 Agent Gate 操作员(本次故障链路)。

不调用真实 MCode Runtime,不清理开发机 .minimax 目录。
"""
from __future__ import annotations

import os

from agent_gate.cli_client import McodeCLIClient
from agent_gate.launcher import ClaudeLauncher, McodeLauncher, QoderLauncher

_SHIM_VARS = ("NODE_OPTIONS", "CODEBUDDY_SAFE_DELETE_BULK_GUARD")
_FAKE_BIN = "definitely-not-a-real-binary-xyz"


def _inject(monkeypatch) -> None:
    """只往父进程环境注入哨兵值;不记录完整 NODE_OPTIONS / 用户目录。"""
    for name in _SHIM_VARS:
        monkeypatch.setenv(name, f"sentinel-{name}")
    monkeypatch.delenv("AGENT_GATE_MCODE_STRIP_SHIM", raising=False)


def test_mcode_launcher_strips_shim_vars_by_default(tmp_path, monkeypatch) -> None:
    _inject(monkeypatch)
    env = McodeLauncher(project_dir=tmp_path, executable=_FAKE_BIN).env()
    for name in _SHIM_VARS:
        assert name not in env
        assert os.environ.get(name) == f"sentinel-{name}", "不得改动调用方 os.environ"
    assert env["PYTHONUTF8"] == "1", "既有子进程环境语义不能丢"
    assert env.get("PATH") == os.environ.get("PATH")


def test_mcode_launcher_strip_can_be_rolled_back(tmp_path, monkeypatch) -> None:
    _inject(monkeypatch)
    monkeypatch.setenv("AGENT_GATE_MCODE_STRIP_SHIM", "0")
    env = McodeLauncher(project_dir=tmp_path, executable=_FAKE_BIN).env()
    for name in _SHIM_VARS:
        assert env.get(name) == f"sentinel-{name}"
    assert env["PYTHONUTF8"] == "1"


def test_mcode_cli_client_shares_the_same_helper(monkeypatch) -> None:
    """另一条 mcode 路径沿用同一开关语义,避免两处实现漂移。"""
    _inject(monkeypatch)
    env = McodeCLIClient(executable=_FAKE_BIN)._env()
    for name in _SHIM_VARS:
        assert name not in env
    monkeypatch.setenv("AGENT_GATE_MCODE_STRIP_SHIM", "false")
    env2 = McodeCLIClient(executable=_FAKE_BIN)._env()
    assert env2["NODE_OPTIONS"] == "sentinel-NODE_OPTIONS"
    assert env2["CODEBUDDY_SAFE_DELETE_BULK_GUARD"] == "sentinel-CODEBUDDY_SAFE_DELETE_BULK_GUARD"


def test_other_launchers_env_unchanged(tmp_path, monkeypatch) -> None:
    """Claude / Qoder 不受影响;extra_env 与 PYTHONUTF8 语义保持。"""
    _inject(monkeypatch)
    for cls in (ClaudeLauncher, QoderLauncher):
        env = cls(project_dir=tmp_path, executable=_FAKE_BIN,
                  extra_env={"MY_TEST_FLAG": "on"}).env()
        for name in _SHIM_VARS:
            assert env.get(name) == f"sentinel-{name}"
        assert env["PYTHONUTF8"] == "1" and env["MY_TEST_FLAG"] == "on"
