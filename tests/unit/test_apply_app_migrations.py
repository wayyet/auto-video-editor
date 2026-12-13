"""scripts/apply_app_migrations.py 单元测试(第15期 Phase 0.59)。

验证入口复用 db.migrations.apply_migrations_to_db()、处理两种返回值、
失败脱敏且不泄漏 DSN。纯单元,不连库。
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
    """加载脚本模块(每个用例重新 import,确保 monkeypatch 生效)。"""
    sys.modules.pop("scripts.apply_app_migrations", None)
    mod = importlib.import_module("scripts.apply_app_migrations")
    yield mod
    sys.modules.pop("scripts.apply_app_migrations", None)


def test_applied_versions_are_reported(script, monkeypatch, capsys):
    monkeypatch.setattr(script, "apply_migrations_to_db", lambda: [6, 7])
    assert script.main() == 0
    out = capsys.readouterr().out
    assert "applied migrations: 6, 7" in out


def test_up_to_date_reported(script, monkeypatch, capsys):
    monkeypatch.setattr(script, "apply_migrations_to_db", lambda: [])
    assert script.main() == 0
    out = capsys.readouterr().out
    assert "schema is up to date" in out


def test_failure_returns_1_without_dsn_leak(script, monkeypatch, capsys):
    """迁移异常只打印异常类型,不回显异常文本(避免 DSN/密码泄露)。"""
    secret = "postgresql://postgres:SUPERSECRET@db:5432/name"

    def boom():
        raise RuntimeError(f"connect failed to {secret}")

    monkeypatch.setattr(script, "apply_migrations_to_db", boom)
    assert script.main() == 1
    err = capsys.readouterr().err
    assert "RuntimeError" in err
    assert "SUPERSECRET" not in err
    assert secret not in err
