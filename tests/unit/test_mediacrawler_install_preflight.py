"""MediaCrawler 安装预检完整性 + 失败分类契约(第13期,2026-12-07)。

根因 console-1f75368d8732:config.py 默认路径仍指旧 OneDrive 目录 → 四个平台全部
CHECK_ERROR(pattern: login_attempted=false / elapsed_ms=0 / launch_count=0),但闸门
统一显示"登录预检未通过",把操作员引向无效扫码。本文件锁定两件事:

1. 预检必须覆盖当前运行模式真正依赖的适配器脚本(check_login.py / web_topic_session.py),
   而不是只查根目录 + main.py + venv;
2. 失败必须可分类(failure_category / failure_code)且消息脱敏(不带完整绝对路径),
   同时**不得**在预检失败时启动任何子进程。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from storyline_capabilities import mediacrawler_client as mc


@pytest.fixture(autouse=True)
def _stub_interpreter_smoke(monkeypatch: Any) -> None:
    """第13期 §7.5.2:空文件 python.exe 不再自动代表"解释器可用"。

    冒烟检测走可控桩;具体失败分支由本文件新增用例单独覆盖。
    """
    real_run = subprocess.run

    def fake_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if (
            isinstance(cmd, (list, tuple))
            and len(cmd) >= 2
            and cmd[1] == "-c"
            and "sys.version_info" in str(cmd[2])
        ):
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps({"version": [3, 11], "deps_ok": True}), ""
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(mc.subprocess, "run", fake_run)


def _make_mc_root(base: Path, *, name: str = "MediaCrawler") -> Path:
    # 2026-12-19 §10 统一 venv:不再创建 .venv,冒烟由 _stub_interpreter_smoke 桩接管。
    root = base / name
    root.mkdir(parents=True)
    (root / "main.py").write_text("# main\n", encoding="utf-8")
    (root / ".python-version").write_text("3.11\n", encoding="utf-8")
    return root


def test_preflight_install_requires_login_and_session_scripts(tmp_path: Path) -> None:
    root = _make_mc_root(tmp_path)

    ok, code, message = mc.preflight_install(
        str(root), require_login_script=True, require_session_script=True
    )
    assert not ok
    assert code == mc.MC_FAILURE_LOGIN_SCRIPT_MISSING
    assert mc.MC_CHECK_LOGIN_SCRIPT in message

    (root / mc.MC_CHECK_LOGIN_SCRIPT).write_text("# fake\n", encoding="utf-8")
    ok, code, message = mc.preflight_install(
        str(root), require_login_script=True, require_session_script=True
    )
    assert not ok
    assert code == mc.MC_FAILURE_SESSION_SCRIPT_MISSING
    assert mc.MC_WEB_TOPIC_SESSION_SCRIPT in message

    (root / mc.MC_WEB_TOPIC_SESSION_SCRIPT).write_text("# fake\n", encoding="utf-8")
    ok, code, message = mc.preflight_install(
        str(root), require_login_script=True, require_session_script=True
    )
    assert ok and code == "" and message == ""


def test_preflight_install_failure_codes(tmp_path: Path) -> None:
    ok, code, _ = mc.preflight_install(str(tmp_path / "nope"))
    assert not ok and code == mc.MC_FAILURE_ROOT_NOT_FOUND

    root = tmp_path / "no-main"
    root.mkdir()
    ok, code, _ = mc.preflight_install(str(root))
    assert not ok and code == mc.MC_FAILURE_MAIN_SCRIPT_MISSING

    # 2026-12-19 §10:无独立 .venv 不再是失败项(统一解释器 sys.executable)。
    # 这里验证有 main.py 但缺按需脚本时,按需检查仍能正确报错。
    root = tmp_path / "no-venv"
    root.mkdir()
    (root / "main.py").write_text("# main\n", encoding="utf-8")
    ok, code, _ = mc.preflight_install(str(root), require_login_script=True)
    assert not ok and code == mc.MC_FAILURE_LOGIN_SCRIPT_MISSING


def test_preflight_backward_compatible_signature(tmp_path: Path) -> None:
    """preflight() 仍是 (ok, message):既有调用方与测试不受影响。"""
    root = _make_mc_root(tmp_path)
    ok, message = mc.preflight(str(root))
    assert ok and message == ""

    ok, message = mc.preflight(str(tmp_path / "nope"))
    assert not ok and "不存在" in message


def test_preflight_message_is_path_redacted(tmp_path: Path) -> None:
    """P2-04:公共产物里的错误消息不得带完整绝对路径(用户名/目录布局)。"""
    root = _make_mc_root(tmp_path, name="媒体 目录")
    ok, code, message = mc.preflight_install(str(root), require_login_script=True)
    assert not ok and code == mc.MC_FAILURE_LOGIN_SCRIPT_MISSING
    assert str(root) not in message
    assert str(tmp_path) not in message
    # 仍保留可识别线索(末尾两级目录名)
    assert "媒体 目录" in message


def test_public_path_label_keeps_only_two_levels(tmp_path: Path) -> None:
    deep = tmp_path / "a" / "b" / "MediaCrawler"
    assert mc.public_path_label(deep) == "b/MediaCrawler"
    assert str(tmp_path) not in mc.public_path_label(deep)


def test_verify_login_missing_login_script_is_configuration_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """缺 check_login.py = 配置类 CHECK_ERROR,且绝不起子进程。"""
    root = _make_mc_root(tmp_path)

    def _must_not_launch(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("配置错误不得启动登录子进程")

    monkeypatch.setattr(mc, "_run_subprocess_streaming", _must_not_launch)

    state, error, message, diag = mc.verify_login(
        platform="xhs",
        project_root=str(root),
        timeout_seconds=10,
        lock_dir=tmp_path / "locks",
    )

    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR
    assert error == "NETWORK_ERROR"
    assert diag["failure_category"] == mc.MC_FAILURE_CATEGORY_CONFIGURATION
    assert diag["failure_code"] == mc.MC_FAILURE_LOGIN_SCRIPT_MISSING
    assert diag["login_attempted"] is False
    assert str(root) not in message


def test_verify_login_root_missing_is_configuration_error(tmp_path: Path) -> None:
    state, _, _, diag = mc.verify_login(
        platform="xhs",
        project_root=str(tmp_path / "gone"),
        timeout_seconds=10,
        lock_dir=tmp_path / "locks",
    )
    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR
    assert diag["failure_category"] == mc.MC_FAILURE_CATEGORY_CONFIGURATION
    assert diag["failure_code"] == mc.MC_FAILURE_ROOT_NOT_FOUND


def test_session_missing_session_script_is_configuration_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """单浏览器会话缺 web_topic_session.py:零启动、零锁残留、类别可读。"""
    root = _make_mc_root(tmp_path)

    def _must_not_launch(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("安装预检失败不得启动会话子进程")

    monkeypatch.setattr(mc.subprocess, "Popen", _must_not_launch)

    session = mc.open_web_topic_session(
        platform_chain=("xhs",),
        project_root=str(root),
        save_root=str(tmp_path / "runs"),
        lock_dir=tmp_path / "locks",
        startup_timeout_seconds=5,
    )

    summary = session.summary()
    assert summary["startup_error"] is True
    assert summary["launch_count"] == 0
    assert summary["failure_category"] == mc.MC_FAILURE_CATEGORY_CONFIGURATION
    assert summary["failure_code"] == mc.MC_FAILURE_SESSION_SCRIPT_MISSING

    # 预检在加锁之前,故不遗留 session 锁(能立刻拿到 = 没有残留)
    probe = mc._acquire_named_lock(
        tmp_path / "locks", mc.MC_WEB_TOPIC_SESSION_LOCK, 300, "probe"
    )
    assert probe is not None
    mc._release_named_lock(probe, "probe")

    state, _, _, diag = session.verify_login(platform="xhs", timeout_seconds=5)
    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR
    assert diag["failure_category"] == mc.MC_FAILURE_CATEGORY_CONFIGURATION
    assert diag["failure_code"] == mc.MC_FAILURE_SESSION_SCRIPT_MISSING


def test_expected_revision_is_locked_commit() -> None:
    """固定版本必须是准入核查的完整 commit。

    第九/十期为 09ed1ec6;2026-12-19 合并方案A 内嵌副本基线更新为 72bf11f,
    与 vendor/MediaCrawler/MC_REVISION 标记文件一致。
    """
    assert mc.MC_EXPECTED_REVISION.startswith("72bf11f")
    assert len(mc.MC_EXPECTED_REVISION) == 40


# ---------------------------------------------------------------------------
# 第13期 §7.5.2:解释器冒烟(文件存在 ≠ 可执行)
# ---------------------------------------------------------------------------
def test_preflight_python_file_exists_but_trampoline_broken(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """复现 console-5a2e9347f59a:启动器在,基础 CPython 丢失。"""
    root = _make_mc_root(tmp_path)

    def broken_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(
            args[0],
            1,
            "",
            "error: uv trampoline failed to spawn Python child process\n"
            "  Caused by: entity not found (os error 2)",
        )

    monkeypatch.setattr(mc.subprocess, "run", broken_run)
    ok, code, message = mc.preflight_install(str(root))

    assert not ok and code == mc.MC_FAILURE_VENV_PYTHON_BROKEN
    assert "trampoline" in message
    assert str(root) not in message  # 错误消息不泄露完整本机路径


def test_preflight_python_smoke_timeout_is_configuration_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _make_mc_root(tmp_path)

    def timeout_run(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 5))

    monkeypatch.setattr(mc.subprocess, "run", timeout_run)
    ok, code, message = mc.preflight_install(str(root))

    assert not ok and code == mc.MC_FAILURE_VENV_PYTHON_TIMEOUT
    assert "timed out" in message


def test_preflight_unified_python_3_13_passes(tmp_path: Path, monkeypatch: Any) -> None:
    """2026-12-19 §10:统一解释器 3.13 达 MC 下限(3.11),不再按 .python-version
    精确匹配 —— 旧契约会把 3.13 vs 3.11 判为 mismatch,统一后必须通过。
    """
    root = _make_mc_root(tmp_path)

    def py313_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(
            args[0], 0, json.dumps({"version": [3, 13], "deps_ok": True}), ""
        )

    monkeypatch.setattr(mc.subprocess, "run", py313_run)
    ok, code, message = mc.preflight_install(str(root))
    assert ok and code == "" and message == ""


def test_preflight_python_below_minimum_fails(tmp_path: Path, monkeypatch: Any) -> None:
    """统一解释器低于 MC 下限(3.11)才判 VERSION_MISMATCH,消息带版本号。"""
    root = _make_mc_root(tmp_path)

    def py310_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(
            args[0], 0, json.dumps({"version": [3, 10], "deps_ok": True}), ""
        )

    monkeypatch.setattr(mc.subprocess, "run", py310_run)
    ok, code, message = mc.preflight_install(str(root))
    assert not ok and code == mc.MC_FAILURE_VENV_PYTHON_VERSION_MISMATCH
    assert "3.10" in message and "3.11" in message


def test_preflight_dependency_broken_message_is_diagnosable_and_redacted(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _make_mc_root(tmp_path)

    def dep_fail(*args: Any, **kwargs: Any) -> Any:
        detail = f"ModuleNotFoundError: No module named playwright at {root}"
        return subprocess.CompletedProcess(
            args[0],
            0,
            json.dumps({"version": [3, 11], "deps_ok": False, "deps_error": detail}),
            "",
        )

    monkeypatch.setattr(mc.subprocess, "run", dep_fail)
    ok, code, message = mc.preflight_install(str(root))

    assert not ok and code == mc.MC_FAILURE_VENV_DEPENDENCY_BROKEN
    assert "playwright" in message
    assert str(root) not in message and str(tmp_path) not in message


def test_preflight_smoke_failure_never_starts_login_or_session_subprocess(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """冒烟失败即零子进程:verify_login / session 都在预检处早退。"""
    root = _make_mc_root(tmp_path)
    (root / mc.MC_CHECK_LOGIN_SCRIPT).write_text("# fake\n", encoding="utf-8")
    (root / mc.MC_WEB_TOPIC_SESSION_SCRIPT).write_text("# fake\n", encoding="utf-8")

    def broken_run(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(
            args[0], 1, "", "uv trampoline failed to spawn Python child process"
        )

    monkeypatch.setattr(mc.subprocess, "run", broken_run)
    monkeypatch.setattr(
        mc,
        "_run_subprocess_streaming",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得启动登录子进程")),
    )
    monkeypatch.setattr(
        mc.subprocess,
        "Popen",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得启动会话子进程")),
    )

    state, _, _, diag = mc.verify_login(
        platform="xhs",
        project_root=str(root),
        timeout_seconds=10,
        lock_dir=tmp_path / "locks",
    )
    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR
    assert diag["failure_code"] == mc.MC_FAILURE_VENV_PYTHON_BROKEN
    assert diag["login_attempted"] is False

    session = mc.open_web_topic_session(
        platform_chain=("xhs",),
        project_root=str(root),
        save_root=str(tmp_path / "runs"),
        lock_dir=tmp_path / "locks",
    )
    assert session.summary()["failure_code"] == mc.MC_FAILURE_VENV_PYTHON_BROKEN
    assert session.summary()["launch_count"] == 0
