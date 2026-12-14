"""config.STORYLINE_LOGIN_GATE_PLATFORMS 解析契约(2026-12-13 人工登录关卡)。

该常量是导入期求值的模块常量,每个用例都在独立子进程里 import config,
避免同进程内已缓存的模块常量污染结果。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_NAME = "STORYLINE_LOGIN_GATE_PLATFORMS"
_PROBE = "import config;print(repr(config.STORYLINE_LOGIN_GATE_PLATFORMS))"


def _import_config(env_value: str | None):
    """在干净子进程里导入 config,返回 CompletedProcess。"""
    env = dict(os.environ)
    env.pop(_ENV_NAME, None)
    if env_value is not None:
        env[_ENV_NAME] = env_value
    return subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _resolve(env_value: str | None) -> str:
    proc = _import_config(env_value)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip().splitlines()[-1].strip()


def test_default_is_whole_chain() -> None:
    """未设置 → 空配置(节点回退为整条检索平台链),第15期默认。"""
    assert _resolve(None) == "()"


def test_explicit_env_overrides_default() -> None:
    assert _resolve("dy, ks") == "('dy', 'ks')"


def test_blank_means_whole_chain() -> None:
    """空串 = 不设子集(节点回退为整条检索平台链)。"""
    assert _resolve("") == "()"


def test_unknown_platform_fails_fast() -> None:
    """未准入平台导入期报错,不延迟到任务运行时。"""
    proc = _import_config("xhs,weibo")
    assert proc.returncode != 0
    assert "STORYLINE_LOGIN_GATE_PLATFORMS" in proc.stderr
    assert "weibo" in proc.stderr
