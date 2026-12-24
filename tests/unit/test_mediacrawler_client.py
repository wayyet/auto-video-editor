"""单测:MediaCrawler 子进程适配器(2026-11-20 审查修订版阶段2/6.1)。

锁定:normalize_query 逗号规整(P2-05)/ detect_revision 三形态(P2-01)/
preflight 三类缺失(P2-02)/ CDP 互斥锁独占-忙碌-陈旧抢占(P1-04)/
search_notes 全错误分类(NETWORK_ERROR / PARSE_ERROR / NO_RESULTS)/
stdout/stderr 脱敏(P2-06)/ diagnostics 无绝对路径(P2-06)/ 成功即删原始
JSON + TTL 清扫(P1-06/P2-08)/ 超时进程树清理(P2-09)。

全程不访问真实社交平台:monkeypatch ``_run_subprocess``(或 Popen)+ 临时
目录落 JSON 桩;锁文件用独立 lock_dir 防并行测试串扰。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

import pytest

import storyline_capabilities.mediacrawler_client as mc


@pytest.fixture(autouse=True)
def _stub_interpreter_smoke(monkeypatch: Any) -> None:
    """解释器冒烟桩(第13期 §7.5.2):空文件 python.exe 不代表可执行解释器。

    只拦截 ``-c`` 冒烟脚本调用,其余 ``subprocess.run`` 走真实实现,避免影响
    ``_kill_process_tree`` 等既有行为;具体冒烟失败分支由新增用例单独覆盖。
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


# ---------------------------------------------------------------------------
# normalize_query(审查 P2-05)
# ---------------------------------------------------------------------------
def test_normalize_query_replaces_ascii_commas_and_collapses() -> None:
    assert mc.normalize_query("海上清真寺,旅游攻略") == "海上清真寺 旅游攻略"
    assert mc.normalize_query("a, b ,c") == "a b c"
    assert mc.normalize_query("  多   空格  ") == "多 空格"
    # 第19期规范:中文全角逗号同样转成空格分隔(用转义防源码歧义)
    full_width = "夏季\uFF0C防晒"
    assert mc.normalize_query(full_width) == "夏季 防晒"
    assert mc.normalize_query(None) == ""  # type: ignore[arg-type]


def test_normalize_query_is_idempotent() -> None:
    once = mc.normalize_query("a,b c,,d")
    assert mc.normalize_query(once) == once


def test_normalize_query_replaces_all_punctuation_and_symbols() -> None:
    """第19期 §4.4:旧黑名单外的连字符/引号/括号/百分号/Unicode 标点等统一转空格。"""
    raw = '圣诞-市集_活动"引号"\\反斜杠[方括号]{花括号}%百分号～波浪…省略'
    out = mc.normalize_query(raw)
    for ch in '-_"\\[]{}%～…':
        assert ch not in out
    assert "圣诞 市集 活动" in out
    assert mc.normalize_query(out) == out
    assert mc.normalize_query("圣诞\t市集\n活动") == "圣诞 市集 活动"
    assert mc.normalize_query("Christmas, traditions & market!") == (
        "Christmas traditions market"
    )


# ---------------------------------------------------------------------------
# detect_revision(审查 P2-01:上游版本固定)
# ---------------------------------------------------------------------------
def _sha(prefix: str = "a") -> str:
    return prefix * 40


def test_detect_revision_reads_branch_ref(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "refs" / "heads" / "main").write_text(_sha("a") + "\n", encoding="utf-8")
    assert mc.detect_revision(str(tmp_path)) == "a" * 12


def test_detect_revision_reads_packed_refs(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "packed-refs").write_text(
        f"{_sha('b')} refs/heads/other\n{_sha('c')} refs/heads/main\n",
        encoding="utf-8",
    )
    assert mc.detect_revision(str(tmp_path)) == "c" * 12


def test_detect_revision_detached_head(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text(_sha("d") + "\n", encoding="utf-8")
    assert mc.detect_revision(str(tmp_path)) == "d" * 12


def test_detect_revision_missing_git_returns_unknown(tmp_path: Path) -> None:
    assert mc.detect_revision(str(tmp_path)) == "unknown"


def test_detect_revision_falls_back_to_embedded_marker(tmp_path: Path) -> None:
    """2026-12-19 合并方案A:内嵌副本无 .git,回退读 MC_REVISION 标记文件。"""
    (tmp_path / mc.MC_REVISION_FILE).write_text(_sha("e") + "\n", encoding="utf-8")
    assert mc.detect_revision(str(tmp_path)) == "e" * 12


def test_embedded_revision_marker_matches_expected(tmp_path: Path) -> None:
    """内嵌标记文件内容即 MC_EXPECTED_REVISION,启动诊断 startswith 命中 match。"""
    marker = mc.MC_EXPECTED_REVISION
    (tmp_path / mc.MC_REVISION_FILE).write_text(marker + "\n", encoding="utf-8")
    detected = mc.detect_revision(str(tmp_path))
    assert detected == marker[:12]
    assert mc.MC_EXPECTED_REVISION.startswith(detected)


# ---------------------------------------------------------------------------
# preflight(审查 P2-02:三类缺失区分)
# ---------------------------------------------------------------------------
def _make_mc_root(tmp_path: Path) -> Path:
    # 2026-12-19 §10 统一 venv:不再创建 .venv —— 子进程用 sys.executable,
    # 冒烟由 _stub_interpreter_smoke 桩接管。保留 .python-version 仅为兼容旧断言。
    root = tmp_path / "MediaCrawler"
    root.mkdir(parents=True)
    (root / "main.py").write_text("# main\n", encoding="utf-8")
    (root / ".python-version").write_text("3.11\n", encoding="utf-8")
    return root


def test_preflight_ok(tmp_path: Path) -> None:
    root = _make_mc_root(tmp_path)
    ok, reason = mc.preflight(str(root))
    assert ok and reason == ""


def test_preflight_missing_root(tmp_path: Path) -> None:
    ok, reason = mc.preflight(str(tmp_path / "nope"))
    assert not ok and "不存在" in reason


def test_preflight_missing_main_py(tmp_path: Path) -> None:
    root = tmp_path / "MediaCrawler"
    root.mkdir()
    ok, reason = mc.preflight(str(root))
    assert not ok and "main.py" in reason


def test_preflight_without_embedded_venv_passes(tmp_path: Path) -> None:
    """2026-12-19 §10:无内嵌 .venv 也能通过预检(统一解释器 sys.executable)。

    旧契约要求根目录下必须有 .venv/Scripts/python.exe;统一 venv 后 MC 依赖并入
    主 venv,子进程改用 sys.executable,独立 venv 不再是安装完整性的一部分。
    """
    root = tmp_path / "MediaCrawler"
    root.mkdir()
    (root / "main.py").write_text("# main\n", encoding="utf-8")
    assert not (root / ".venv").exists()  # 确实没有独立 venv
    ok, reason = mc.preflight(str(root))
    assert ok and reason == ""


def test_resolve_python_exe_uses_unified_interpreter(tmp_path: Path) -> None:
    """新增契约:子进程解释器恒为 sys.executable,与 MC 根目录内容无关。"""
    import sys as _sys

    root = tmp_path / "MediaCrawler"
    root.mkdir()
    resolved = mc._resolve_python_exe(root)
    assert resolved is not None
    assert str(resolved) == str(_sys.executable)


# ---------------------------------------------------------------------------
# CDP 互斥锁(审查 P1-04)
# ---------------------------------------------------------------------------
def test_cdp_lock_exclusive_and_releasable(tmp_path: Path) -> None:
    lock = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300)
    assert lock is not None and lock.exists()
    # 第二个任务被拒(明确忙碌)
    assert mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300) is None
    mc.release_cdp_lock(lock)
    assert not lock.exists()
    assert mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300) is not None


def test_cdp_lock_different_ports_independent(tmp_path: Path) -> None:
    a = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300)
    b = mc.acquire_cdp_lock(tmp_path, 9333, stale_seconds=300)
    assert a is not None and b is not None


def test_cdp_lock_stale_is_stolen(tmp_path: Path) -> None:
    lock = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300)
    assert lock is not None
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300) is not None


def test_cdp_lock_fresh_busy_not_stolen(tmp_path: Path) -> None:
    lock = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300)
    assert lock is not None  # 刚创建,未陈旧
    assert mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=300) is None


# ---- F5:孤儿锁(持有者已死)立即回收,存活/无法判断仍忙碌 ------------------
def test_cdp_lock_dead_holder_is_reclaimed_immediately(
    tmp_path: Path, monkeypatch
) -> None:
    lock = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=7200)
    assert lock is not None
    # 持有者改为必然不存在的 PID,但锁是"新鲜"的(未超 stale_seconds)
    lock.write_text("pid=4294967294 acquired_at=20261213_001246\n", encoding="utf-8")
    monkeypatch.setattr("runtime.process_identity.pid_alive", lambda pid: False)
    reacquired = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=7200)
    assert reacquired is not None, "持有者已死的孤儿锁必须立即回收"


def test_named_lock_dead_holder_is_reclaimed_immediately(
    tmp_path: Path, monkeypatch
) -> None:
    held = mc._acquire_named_lock(tmp_path, "session.lock", 7200, "holder")
    assert held is not None
    held.write_text("pid=4294967294 token=old acquired_at=1\n", encoding="utf-8")
    monkeypatch.setattr("runtime.process_identity.pid_alive", lambda pid: False)
    again = mc._acquire_named_lock(tmp_path, "session.lock", 7200, "new")
    assert again is not None, "会话锁持有者已死必须立即回收"
    assert "token=new" in again.read_text(encoding="utf-8")


def test_lock_holder_unknown_never_reclaimed(tmp_path: Path, monkeypatch) -> None:
    lock = mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=7200)
    assert lock is not None
    lock.write_text("pid=4294967294 acquired_at=20261213_001246\n", encoding="utf-8")
    # pid_alive 返回 None(权限不足/无法判断) → 保守保留,不回收
    monkeypatch.setattr("runtime.process_identity.pid_alive", lambda pid: None)
    assert mc.acquire_cdp_lock(tmp_path, 9222, stale_seconds=7200) is None


# ---------------------------------------------------------------------------
# search_notes(错误分类 / 脱敏 / 数据最小化 / 互斥)
# ---------------------------------------------------------------------------
def _fake_run(
    records: Any,
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    timeout: bool = False,
    write_results: bool = True,
):
    """构造 _run_subprocess 替身:按 cmd 里的 --save_data_path 落结果 JSON 桩。"""

    def fake_run(cmd, cwd, timeout_seconds):  # noqa: ANN001
        if timeout:
            return subprocess.CompletedProcess(cmd, None, stdout, stderr), (
                f"timeout after {timeout_seconds}s (process tree killed)"
            )
        if write_results:
            platform = cmd[cmd.index("--platform") + 1]
            save_data_path = Path(cmd[cmd.index("--save_data_path") + 1])
            data_dir = save_data_path / platform / "json"
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "search_contents_2026-11-20.json").write_text(
                json.dumps(records, ensure_ascii=False), encoding="utf-8"
            )
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr), None

    return fake_run


def _mc_env(tmp_path: Path) -> dict[str, Any]:
    root = _make_mc_root(tmp_path / "mc")
    return {
        "root": str(root),
        "save_root": str(tmp_path / "runs"),
        "lock_dir": tmp_path / "locks",
    }


def _mc_kwargs(env: dict[str, Any], query: str = "q") -> dict[str, Any]:
    return {
        "query": query,
        "max_results": 10,
        "platform": "xhs",
        "project_root": env["root"],
        "save_root": env["save_root"],
        "timeout_seconds": 600,
        "lock_dir": env["lock_dir"],
    }


def test_search_notes_happy_path_minimizes_and_unlocks(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    records = [{"note_url": "https://www.xiaohongshu.com/explore/1", "title": "t"}]
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run(records))

    items, error, message, diag = mc.search_notes(**_mc_kwargs(env, "夏季防晒"))

    assert error is None and items == records
    assert not message
    # 数据最小化(P1-06):原始 JSON 成功读取后即删
    assert diag["raw_dir_deleted"] is True
    assert not any(Path(env["save_root"]).iterdir())
    # diagnostics 无绝对路径(P2-06):只有 run_id 与相对文件名
    assert "project_root" not in diag and "run_dir" not in diag
    assert diag["output_file"] == "xhs/json/search_contents_2026-11-20.json"
    assert diag["run_id"]
    assert diag["mc_revision"] == "unknown"  # 假根目录无 .git
    assert diag["query_submitted"] == "夏季防晒"
    # 互斥锁已释放
    assert not any(env["lock_dir"].iterdir())


def test_search_notes_busy_lock_returns_network_error(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    held = mc.acquire_cdp_lock(env["lock_dir"], 9222, stale_seconds=300)
    assert held is not None
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run([], write_results=False))

    items, error, message, diag = mc.search_notes(**_mc_kwargs(env))

    assert items == [] and error == "NETWORK_ERROR"
    assert "busy" in message.lower() and diag["cdp_lock_busy"] is True
    mc.release_cdp_lock(held)


def test_search_notes_timeout_classifies_network_error(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run([], timeout=True))

    items, error, message, diag = mc.search_notes(**_mc_kwargs(env))

    assert items == [] and error == "NETWORK_ERROR"
    assert "timeout" in message.lower() and diag["timeout"]


def test_search_notes_nonzero_exit(tmp_path: Path, monkeypatch) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess", _fake_run([], returncode=1, stderr="boom")
    )

    _, error, _, diag = mc.search_notes(**_mc_kwargs(env))

    assert error == "NETWORK_ERROR" and diag["returncode"] == 1
    assert "boom" in diag["stderr_tail"]


def test_search_notes_no_result_file(tmp_path: Path, monkeypatch) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run([], write_results=False))

    items, error, _, _ = mc.search_notes(**_mc_kwargs(env))

    assert error == "NO_RESULTS" and items == []


def test_search_notes_invalid_json(tmp_path: Path, monkeypatch) -> None:
    env = _mc_env(tmp_path)

    def fake_run(cmd, cwd, timeout_seconds):  # noqa: ANN001
        platform = cmd[cmd.index("--platform") + 1]
        save_data_path = Path(cmd[cmd.index("--save_data_path") + 1])
        data_dir = save_data_path / platform / "json"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "search_contents_2026-11-20.json").write_text(
            "{broken", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "", ""), None

    monkeypatch.setattr(mc, "_run_subprocess", fake_run)
    _, error, message, _ = mc.search_notes(**_mc_kwargs(env))
    assert error == "PARSE_ERROR" and "unreadable" in message


def test_search_notes_dict_wrapper_tolerated(tmp_path: Path, monkeypatch) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess", _fake_run({"data": [{"note_url": "https://e.com"}]})
    )
    items, error, _, _ = mc.search_notes(**_mc_kwargs(env))
    assert error is None and items == [{"note_url": "https://e.com"}]


def test_search_notes_oversized_file(tmp_path: Path, monkeypatch) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "MC_RAW_MAX_BYTES", 8)
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run([{"a": 123456789}]))
    _, error, message, _ = mc.search_notes(**_mc_kwargs(env))
    assert error == "PARSE_ERROR" and "oversized" in message


def test_search_notes_redacts_secrets_in_output_tails(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run(
            [],
            write_results=False,
            stdout="ok xsec_token: abcdefgh123456 done",
            stderr="cookie=SESSIONABCDEF98765 leaked",
        ),
    )
    _, error, _, diag = mc.search_notes(**_mc_kwargs(env))
    assert error == "NO_RESULTS"  # 无结果文件
    assert "abcdefgh123456" not in diag["stdout_tail"]
    assert "xsec_token" in diag["stdout_tail"] and "***" in diag["stdout_tail"]
    assert "SESSIONABCDEF98765" not in diag["stderr_tail"]
    assert "***" in diag["stderr_tail"]


def test_search_notes_passes_normalized_single_keyword(
    tmp_path: Path, monkeypatch
) -> None:
    """逗号规整(P2-05):提交给 MC 的 --keywords 是单关键词形态。"""
    env = _mc_env(tmp_path)
    captured_cmd: list[str] = []
    inner = _fake_run([], write_results=False)

    def spy_run(cmd, cwd, timeout_seconds):  # noqa: ANN001
        captured_cmd.extend(cmd)
        return inner(cmd, cwd, timeout_seconds)

    monkeypatch.setattr(mc, "_run_subprocess", spy_run)
    mc.search_notes(**_mc_kwargs(env, "海上清真寺,旅游攻略"))
    keywords = captured_cmd[captured_cmd.index("--keywords") + 1]
    assert keywords == "海上清真寺 旅游攻略"


def test_search_notes_preflight_failure_skips_subprocess(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    env["root"] = str(tmp_path / "nope")  # 根目录不存在

    def _no_run(**_kw: Any):  # pragma: no cover - 不应被调用
        raise AssertionError("preflight 失败不应起子进程")

    monkeypatch.setattr(mc, "_run_subprocess", _no_run)
    items, error, message, _ = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "NETWORK_ERROR"
    assert "不存在" in message


def test_sweep_stale_runs_removes_only_old_stamp_dirs(tmp_path: Path) -> None:
    (tmp_path / "20260101_000000_000000").mkdir()
    (tmp_path / "20261120_101010_000000").mkdir()
    (tmp_path / "not-a-run").mkdir()
    old = time.time() - 10 * 86400
    os.utime(tmp_path / "20260101_000000_000000", (old, old))
    cleaned = mc.sweep_stale_runs(tmp_path, ttl_days=3)
    assert cleaned == 1
    assert not (tmp_path / "20260101_000000_000000").exists()
    assert (tmp_path / "20261120_101010_000000").exists()
    assert (tmp_path / "not-a-run").exists()


# ---------------------------------------------------------------------------
# _run_subprocess(P2-09:超时进程树终止)
# ---------------------------------------------------------------------------
class _FakePopen:
    spec: dict[str, Any] = {}

    def __init__(self, cmd, **kwargs):  # noqa: ANN001, ANN003
        self.args = cmd
        self.pid = 4242
        self.returncode = None

    def communicate(self, timeout=None):  # noqa: ANN001
        spec = _FakePopen.spec
        # 只在第一次调用抛超时(真实 Popen 被杀树后第二次 communicate 会返回)
        if spec.pop("timeout", None):
            raise subprocess.TimeoutExpired(self.args, timeout)
        self.returncode = spec.get("returncode", 0)
        return spec.get("stdout", ""), spec.get("stderr", "")


def test_run_subprocess_returns_completed_process(monkeypatch) -> None:
    _FakePopen.spec = {"stdout": "out", "stderr": "err", "returncode": 0}
    monkeypatch.setattr(mc.subprocess, "Popen", _FakePopen)
    proc, flag = mc._run_subprocess(["x"], cwd=".", timeout_seconds=10)
    assert flag is None and proc.returncode == 0 and proc.stdout == "out"


def test_run_subprocess_timeout_kills_tree(monkeypatch) -> None:
    _FakePopen.spec = {"timeout": True, "returncode": 1}
    monkeypatch.setattr(mc.subprocess, "Popen", _FakePopen)
    killed: list[int] = []
    monkeypatch.setattr(mc, "_kill_process_tree", lambda pid: killed.append(pid))
    proc, flag = mc._run_subprocess(["x"], cwd=".", timeout_seconds=10)
    assert flag is not None and killed == [4242]
    assert proc.stdout == ""  # 杀树后回收剩余输出,无有效结果


# ---------------------------------------------------------------------------
# 2026-11-21 审查修订版 P1:平台代码 → 物理输出目录映射(dy → douyin)
# ---------------------------------------------------------------------------
def test_platform_label_douyin() -> None:
    assert mc.platform_label("dy") == "抖音"
    assert mc.platform_label("xhs") == "小红书"


def test_search_notes_douyin_results_live_under_douyin_dir(
    tmp_path: Path, monkeypatch
) -> None:
    """真实 MC 抖音输出目录是 douyin/json(store 用 platform="douyin"),
    适配器按 --platform dy 调用后必须能从 douyin/json 读回结果(审查 §3.2)。"""

    def fake_run_douyin(cmd, cwd, timeout_seconds):  # noqa: ANN001
        records = [
            {
                "aweme_id": "1",
                "title": "t",
                "desc": "d",
                "aweme_url": "https://www.douyin.com/video/1",
            }
        ]
        save_data_path = Path(cmd[cmd.index("--save_data_path") + 1])
        data_dir = save_data_path / "douyin" / "json"  # 真实行为:固定 douyin,非 dy
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "search_contents_2026-11-21.json").write_text(
            json.dumps(records, ensure_ascii=False), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "", ""), None

    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", fake_run_douyin)
    kwargs = _mc_kwargs(env)
    kwargs["platform"] = "dy"
    items, error, _, diag = mc.search_notes(**kwargs)
    assert error is None and len(items) == 1
    assert diag["output_file"] == "douyin/json/search_contents_2026-11-21.json"


def test_search_notes_wrong_platform_dir_is_not_read(
    tmp_path: Path, monkeypatch
) -> None:
    """反向守卫:结果写在 <代码>/json(dy/json)时不得被误读 —— 防映射退化为透传。"""

    def fake_run_dy_dir(cmd, cwd, timeout_seconds):  # noqa: ANN001
        save_data_path = Path(cmd[cmd.index("--save_data_path") + 1])
        data_dir = save_data_path / "dy" / "json"  # 错误目录(映射应指向 douyin)
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "search_contents_2026-11-21.json").write_text(
            "[]", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, "", ""), None

    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", fake_run_dy_dir)
    kwargs = _mc_kwargs(env)
    kwargs["platform"] = "dy"
    items, error, _, _ = mc.search_notes(**kwargs)
    assert items == [] and error in ("NO_RESULTS", "AUTH_REQUIRED")


# ---------------------------------------------------------------------------
# 2026-11-21 审查修订版 P1:登录失败诊断(AUTH_REQUIRED)+ 失败现场证据落盘
# ---------------------------------------------------------------------------
def test_search_notes_exit0_no_file_with_login_markers_is_auth_required(
    tmp_path: Path, monkeypatch
) -> None:
    """MC 登录失败走 sys.exit() 退出码 0 + 无结果文件 → AUTH_REQUIRED,不伪装 NO_RESULTS。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run([], write_results=False, stderr="请扫码登录 (qrcode) 后继续"),
    )
    items, error, message, diag = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "AUTH_REQUIRED"
    assert "login" in message.lower() or "登录" in message
    assert diag["data_dir_exists"] is False


def test_search_notes_exit0_no_file_without_markers_stays_no_results(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess", _fake_run([], write_results=False, stderr="all good")
    )
    _, error, _, _ = mc.search_notes(**_mc_kwargs(env))
    assert error == "NO_RESULTS"


def test_search_notes_failure_persists_redacted_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    """非零退出:脱敏 stderr 全文落盘到运行目录(TTL 兜底),诊断只记相对文件名。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run(
            [],
            write_results=False,
            returncode=1,
            stderr="Traceback ...\nCookie: SESSIONABCDEF98765 xsec_token: abcdefgh123456",
        ),
    )
    _, error, _, diag = mc.search_notes(**_mc_kwargs(env))
    assert error == "NETWORK_ERROR"
    assert diag["stderr_file"]
    assert "/" in diag["stderr_file"] and diag["stderr_file"].endswith("stderr_full.txt")
    evidence = Path(env["save_root"]) / diag["stderr_file"]
    text = evidence.read_text(encoding="utf-8")
    assert "SESSIONABCDEF98765" not in text and "***" in text
    assert diag["data_dir_exists"] is False
    assert diag["result_files"] == []
    # 落盘目录在时间戳运行目录内 → TTL 清扫可见
    assert mc.sweep_stale_runs(Path(env["save_root"]), ttl_days=3) == 0


# ---------------------------------------------------------------------------
# 2026-11-21 ks/bili 准入修订版 §5 阶段3.1:目录映射正反向 + B站登录分类双向
# ---------------------------------------------------------------------------
def _fake_run_in_dir(store_dir: str, records, *, returncode: int = 0, stderr: str = ""):
    """按**物理目录名**(非 CLI 代码)落结果 JSON 桩,模拟真实 MC store 行为。"""

    def fake_run(cmd, cwd, timeout_seconds):  # noqa: ANN001
        save_data_path = Path(cmd[cmd.index("--save_data_path") + 1])
        data_dir = save_data_path / store_dir / "json"
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "search_contents_2026-11-21.json").write_text(
            json.dumps(records, ensure_ascii=False), encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, returncode, "", stderr), None

    return fake_run


def _mc_kwargs_platform(env: dict[str, Any], platform: str) -> dict[str, Any]:
    kwargs = _mc_kwargs(env)
    kwargs["platform"] = platform
    return kwargs


def test_search_notes_kuaishou_results_live_under_kuaishou_dir(
    tmp_path: Path, monkeypatch
) -> None:
    """ks CLI 代码的物理输出目录是 kuaishou/json(准入修订版 §2.1 实测)。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run_in_dir(
            "kuaishou",
            [
                {
                    "video_id": "1",
                    "title": "t",
                    "desc": "d",
                    "video_url": "https://www.kuaishou.com/short-video/1",
                }
            ],
        ),
    )
    items, error, _, diag = mc.search_notes(**_mc_kwargs_platform(env, "ks"))
    assert error is None and len(items) == 1
    assert diag["output_file"] == "kuaishou/json/search_contents_2026-11-21.json"


def test_search_notes_ks_json_dir_is_not_read(tmp_path: Path, monkeypatch) -> None:
    """反向守卫:写在 <CLI代码>/json(ks/json)的结果不得被误读。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run_in_dir("ks", []))
    items, error, _, _ = mc.search_notes(**_mc_kwargs_platform(env, "ks"))
    assert items == [] and error in ("NO_RESULTS", "AUTH_REQUIRED")


def test_search_notes_bili_results_live_under_bili_dir(
    tmp_path: Path, monkeypatch
) -> None:
    """bili 的 JSON store 恰好也是 bili(BiliJsonStoreImplement);显式契约锁定。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run_in_dir(
            "bili",
            [
                {
                    "video_id": "9",
                    "title": "t",
                    "desc": "d",
                    "video_url": "https://www.bilibili.com/video/av9",
                }
            ],
        ),
    )
    items, error, _, diag = mc.search_notes(**_mc_kwargs_platform(env, "bili"))
    assert error is None and len(items) == 1
    assert diag["output_file"] == "bili/json/search_contents_2026-11-21.json"


def test_search_notes_bilibili_json_dir_is_not_read(
    tmp_path: Path, monkeypatch
) -> None:
    """反向守卫(准入修订版 §5 阶段3.1):B站正确目录就是 bili/json,
    反向检查针对**错误的 bilibili/json**(未启用的 JSONL store 目录名)。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess", _fake_run_in_dir("bilibili", []))
    items, error, _, _ = mc.search_notes(**_mc_kwargs_platform(env, "bili"))
    assert items == [] and error in ("NO_RESULTS", "AUTH_REQUIRED")


def test_bili_nonzero_exit_with_login_marker_is_auth_required(
    tmp_path: Path, monkeypatch
) -> None:
    """B站 start() 登录后二次 pong 失败走 sys.exit(1)(准入修订版 §2.5):
    非零退出 + 登录标记 → AUTH_REQUIRED,不伪装网络故障。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run_in_dir(
            "bili", [], returncode=1, stderr="登录流程结束后仍未登录：请确认扫码已完成"
        ),
    )
    items, error, message, diag = mc.search_notes(**_mc_kwargs_platform(env, "bili"))
    assert items == [] and error == "AUTH_REQUIRED"
    assert "登录" in message or "login" in message.lower()
    assert diag["returncode"] == 1


def test_bili_nonzero_exit_ordinary_error_stays_network_error(
    tmp_path: Path, monkeypatch
) -> None:
    """反向守卫:普通非零退出(无登录标记)仍为 NETWORK_ERROR,不把所有
    非零退出改判为登录失败。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess", _fake_run_in_dir("bili", [], returncode=1, stderr="boom")
    )
    items, error, _, _ = mc.search_notes(**_mc_kwargs_platform(env, "bili"))
    assert items == [] and error == "NETWORK_ERROR"


# ---------------------------------------------------------------------------
# [20261121 收紧] console-1d98fe3a7bec 事故回归:xhs 详情页解析失败曾被
# stderr 里例行 pong 日志("Begin to check login state"/"Login state result:
# True",每次运行必打)命中的裸 "login" 误判为 AUTH_REQUIRED。收紧后:
# 例行成功日志不参与判定,JSONDecodeError → PARSE_ERROR,真实失败信号保留。
# ---------------------------------------------------------------------------
_XHS_ROUTINE_PONG_STDERR = (
    "[XiaoHongShuClient.pong] Begin to check login state...\n"
    "[XiaoHongShuClient.pong] Login state result: True\n"
)


def test_xhs_parse_crash_with_routine_pong_logs_is_parse_error(
    tmp_path: Path, monkeypatch
) -> None:
    """事故还原:登录 pong=True + 搜索成功后详情页 JSONDecodeError 重试耗尽
    exit 1 → PARSE_ERROR(非 AUTH_REQUIRED)。"""
    env = _mc_env(tmp_path)
    stderr = (
        _XHS_ROUTINE_PONG_STDERR
        + "json.decoder.JSONDecodeError: Expecting value: line 1 column 32341\n"
        + "tenacity.RetryError: RetryError[<Future at 0x1 state=finished raised "
        "JSONDecodeError>]\n"
    )
    monkeypatch.setattr(
        mc, "_run_subprocess", _fake_run([], returncode=1, stderr=stderr)
    )
    items, error, message, _ = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "PARSE_ERROR"
    assert "parsing crash" in message


def test_xhs_routine_pong_success_alone_stays_network_error(
    tmp_path: Path, monkeypatch
) -> None:
    """反向守卫:stderr 只有例行 pong 成功日志时,非零退出仍为 NETWORK_ERROR
    (旧裸 "login" 标记会误判 AUTH_REQUIRED)。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run([], returncode=1, stderr=_XHS_ROUTINE_PONG_STDERR),
    )
    items, error, _, _ = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "NETWORK_ERROR"


def test_xhs_pong_false_is_auth_required(tmp_path: Path, monkeypatch) -> None:
    """真实登录失败信号保留:pong 显式 False("Login state result: False")
    → AUTH_REQUIRED。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run(
            [],
            returncode=1,
            stderr="[XiaoHongShuClient.pong] Login state result: False",
        ),
    )
    items, error, _, _ = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "AUTH_REQUIRED"


def test_exit0_no_file_with_routine_pong_success_stays_no_results(
    tmp_path: Path, monkeypatch
) -> None:
    """exit 0 无结果文件 + 例行 pong 成功日志 → NO_RESULTS(非 AUTH_REQUIRED)。"""
    env = _mc_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        _fake_run([], write_results=False, stderr=_XHS_ROUTINE_PONG_STDERR),
    )
    items, error, _, _ = mc.search_notes(**_mc_kwargs(env))
    assert items == [] and error == "NO_RESULTS"


# ---------------------------------------------------------------------------
# 登录预检 verify_login(第10期审查修订版 §4.2;stub 边界=_run_subprocess_streaming)
# ---------------------------------------------------------------------------
def _vl_env(tmp_path: Path) -> dict[str, Any]:
    env = _mc_env(tmp_path)
    # verify_login 额外要求 MC 侧检查脚本存在
    (Path(env["root"]) / mc.MC_CHECK_LOGIN_SCRIPT).write_text(
        "# fake check_login.py stub\n", encoding="utf-8"
    )
    return env


def _vl_kwargs(env: dict[str, Any], platform: str = "xhs", **over: Any) -> dict:
    kw: dict[str, Any] = {
        "platform": platform,
        "project_root": env["root"],
        "timeout_seconds": 750,
        "lock_dir": env["lock_dir"],
    }
    kw.update(over)
    return kw


def _fake_stream(
    result_msg: dict[str, Any] | None,
    *,
    events: list[dict[str, Any]] | None = None,
    stderr: str = "",
    returncode: int = 0,
    timeout: bool = False,
):
    """构造 _run_subprocess_streaming 替身:转发事件 + 返回协议终态。"""

    def fake_stream(cmd, cwd, timeout_seconds, on_event=None):  # noqa: ANN001
        forwarded = [
            ev
            for ev in events or []
            if ev.get("protocol_version") == mc.MC_LOGIN_PROTOCOL_VERSION
        ]
        for ev in forwarded:
            if on_event is not None:
                on_event(ev)
        if timeout:
            return (
                None,
                list(events or []),
                stderr,
                f"timeout after {timeout_seconds}s (process tree killed)",
                None,
            )
        return result_msg, forwarded, stderr, None, returncode

    return fake_stream


def _result_msg(platform: str = "xhs", state: str = "LOGGED_IN", **over: Any) -> dict:
    msg = {
        "protocol_version": mc.MC_LOGIN_PROTOCOL_VERSION,
        "type": "result",
        "platform": platform,
        "state": state,
        "login_attempted": state != "LOGGED_IN",
        "elapsed_ms": 12345,
        "detail": "probe detail",
    }
    msg.update(over)
    return msg


def test_verify_login_logged_in_passes(tmp_path: Path, monkeypatch) -> None:
    env = _vl_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess_streaming", _fake_stream(_result_msg(state="LOGGED_IN"))
    )
    state, error, message, diag = mc.verify_login(**_vl_kwargs(env))
    assert state == "LOGGED_IN" and error is None
    assert diag["login_attempted"] is False
    assert diag["elapsed_ms"] == 12345


def test_verify_login_not_logged_in_is_auth_required(tmp_path: Path, monkeypatch) -> None:
    env = _vl_env(tmp_path)
    monkeypatch.setattr(
        mc,
        "_run_subprocess_streaming",
        _fake_stream(_result_msg(state="NOT_LOGGED_IN"), returncode=1),
    )
    state, error, _, _ = mc.verify_login(**_vl_kwargs(env))
    assert state == "NOT_LOGGED_IN" and error == "AUTH_REQUIRED"


def test_verify_login_timeout_is_check_error(tmp_path: Path, monkeypatch) -> None:
    env = _vl_env(tmp_path)
    monkeypatch.setattr(mc, "_run_subprocess_streaming", _fake_stream(None, timeout=True))
    state, error, message, diag = mc.verify_login(**_vl_kwargs(env))
    assert state == "CHECK_ERROR" and error == "NETWORK_ERROR"
    assert "timed out" in message and diag["timeout"] is not None


def test_verify_login_missing_terminal_json_is_check_error(
    tmp_path: Path, monkeypatch
) -> None:
    """SystemExit(0) 逃逸/协议缺失:退出码 0 也不得判 PASS(审查修订版 §2.9)。"""
    env = _vl_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess_streaming", _fake_stream(None, returncode=0)
    )
    state, error, message, _ = mc.verify_login(**_vl_kwargs(env))
    assert state == "CHECK_ERROR" and error == "NETWORK_ERROR"
    assert "terminal JSON" in message


def test_verify_login_platform_mismatch_is_check_error(
    tmp_path: Path, monkeypatch
) -> None:
    env = _vl_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess_streaming", _fake_stream(_result_msg(platform="dy"))
    )
    state, _, message, _ = mc.verify_login(**_vl_kwargs(env, platform="xhs"))
    assert state == "CHECK_ERROR" and "mismatch" in message


def test_verify_login_invalid_state_is_check_error(tmp_path: Path, monkeypatch) -> None:
    env = _vl_env(tmp_path)
    monkeypatch.setattr(
        mc, "_run_subprocess_streaming", _fake_stream(_result_msg(state="MAYBE"))
    )
    state, _, message, _ = mc.verify_login(**_vl_kwargs(env))
    assert state == "CHECK_ERROR" and "invalid" in message


def test_verify_login_lock_busy_is_check_error(tmp_path: Path, monkeypatch) -> None:
    env = _vl_env(tmp_path)
    # 预占同一把 CDP 锁
    held = mc.acquire_cdp_lock(Path(env["lock_dir"]), 9222, 3000)
    assert held is not None
    try:
        state, error, message, diag = mc.verify_login(**_vl_kwargs(env))
        assert state == "CHECK_ERROR" and error == "NETWORK_ERROR"
        assert diag["cdp_lock_busy"] is True
        assert "busy" in message
    finally:
        mc.release_cdp_lock(held)


def test_verify_login_preflight_failure_is_check_error(tmp_path: Path) -> None:
    # 空目录:preflight(根目录缺失)失败 → CHECK_ERROR,不启动子进程
    env = {"root": str(tmp_path / "empty_mc"), "lock_dir": tmp_path / "locks"}
    state, error, _, _ = mc.verify_login(**_vl_kwargs(env))
    assert state == "CHECK_ERROR" and error == "NETWORK_ERROR"


def test_verify_login_missing_script_is_check_error(tmp_path: Path) -> None:
    env = _mc_env(tmp_path)  # 不写 check_login.py
    state, error, message, _ = mc.verify_login(**_vl_kwargs(env))
    assert state == "CHECK_ERROR" and "check_login.py" in message


def test_verify_login_passes_interactive_and_event_flags(
    tmp_path: Path, monkeypatch
) -> None:
    env = _vl_env(tmp_path)
    captured: dict[str, Any] = {}

    def fake_stream(cmd, cwd, timeout_seconds, on_event=None):  # noqa: ANN001
        captured["cmd"] = list(cmd)
        captured["interactive_expected"] = "--no-interactive" not in cmd
        for ev in [{"protocol_version": 1, "type": "progress", "event": "login_waiting", "platform": "xhs"}]:
            if on_event is not None:
                on_event(ev)
        return _result_msg(), [], "", None, 0

    monkeypatch.setattr(mc, "_run_subprocess_streaming", fake_stream)
    seen: list[dict] = []
    mc.verify_login(**_vl_kwargs(env, interactive=False, on_event=seen.append))
    assert "--no-interactive" in captured["cmd"]
    assert [e["event"] for e in seen] == ["login_waiting"]


def test_verify_login_records_events_in_diagnostics(
    tmp_path: Path, monkeypatch
) -> None:
    env = _vl_env(tmp_path)
    events = [
        {"protocol_version": 1, "type": "progress", "event": "probing", "platform": "xhs"},
        {"protocol_version": 1, "type": "progress", "event": "login_waiting", "platform": "xhs"},
        {"protocol_version": 2, "type": "progress", "event": "alien", "platform": "xhs"},
    ]
    monkeypatch.setattr(
        mc, "_run_subprocess_streaming", _fake_stream(_result_msg(), events=events)
    )
    _, _, _, diag = mc.verify_login(**_vl_kwargs(env, on_event=lambda ev: None))
    # 协议版本不符的噪音被过滤
    assert diag["events"] == ["probing", "login_waiting"]


def test_streaming_runner_isolates_on_event_exceptions(tmp_path: Path) -> None:
    """on_event 回调异常被吞掉,不阻断协议读取与终态判定(审查修订版 §4.3)。"""
    child_lines = [
        "import sys, json, time",
        "for ev in ('login_waiting', 'boom'):",
        "    sys.stdout.write(json.dumps({'protocol_version':1,'type':'progress','event':ev,'platform':'xhs'}) + chr(10))",
        "    sys.stdout.flush()",
        "    time.sleep(0.05)",
        "sys.stdout.write(json.dumps({'protocol_version':1,'type':'result','platform':'xhs','state':'LOGGED_IN','login_attempted':False,'elapsed_ms':1,'detail':''}) + chr(10))",
        "sys.stdout.flush()",
    ]
    script = tmp_path / "emit_events.py"
    script.write_text(chr(10).join(child_lines) + chr(10), encoding="utf-8")
    result, events, _, timeout_flag, returncode = mc._run_subprocess_streaming(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout_seconds=30,
        on_event=lambda ev: (_ for _ in ()).throw(RuntimeError("callback blew up")),
    )
    assert timeout_flag is None and returncode == 0
    assert [e["event"] for e in events] == ["login_waiting", "boom"]
    assert result is not None and result["state"] == "LOGGED_IN"


# ---------------------------------------------------------------------------
# 单浏览器会话适配器(NDJSON v2)
# ---------------------------------------------------------------------------
class _FakeSessionProc:
    def __init__(self) -> None:
        self.args = ["python", "web_topic_session.py"]
        self.stdin = io.StringIO()
        self.stdout = None
        self.stderr = None
        self.returncode = None

    def poll(self) -> Optional[int]:
        return self.returncode

    def wait(self, timeout: Optional[float] = None) -> int:
        self.returncode = 0
        return 0


def _session(tmp_path: Path) -> tuple[mc.MCWebTopicSession, dict[str, Any]]:
    env = _mc_env(tmp_path)
    (Path(env["root"]) / mc.MC_WEB_TOPIC_SESSION_SCRIPT).write_text(
        "# fake session\n", encoding="utf-8"
    )
    session = mc.MCWebTopicSession(
        platform_chain=("xhs", "dy"),
        project_root=env["root"],
        save_root=env["save_root"],
        lock_dir=Path(env["lock_dir"]),
    )
    session._proc = _FakeSessionProc()
    session._summary.update({"launch_count": 1, "cdp_port": 9333, "browser_ws_id": "stable"})
    return session, env


def test_session_verify_login_uses_one_protocol_stream_and_forwards_progress(
    tmp_path: Path,
) -> None:
    session, _ = _session(tmp_path)
    seen: list[dict] = []
    session._stdout_q.put(
        {
            "protocol_version": 2,
            "type": "progress",
            "event": "login_waiting",
            "platform": "xhs",
        }
    )
    session._stdout_q.put(
        {
            "protocol_version": 2,
            "type": "result",
            "request_id": 1,
            "command": "verify_login",
            "platform": "xhs",
            "state": "LOGGED_IN",
            "login_attempted": True,
            "elapsed_ms": 12,
            "detail": "ok",
        }
    )

    state, error, message, diag = session.verify_login(
        platform="xhs", timeout_seconds=30, on_event=seen.append
    )

    assert state == mc.MC_LOGIN_STATE_LOGGED_IN and error is None
    assert message == "ok" and diag["login_attempted"] is True
    assert diag["events"] == ["login_waiting"]
    assert seen[0]["event"] == "login_waiting"
    sent = session._proc.stdin.getvalue()
    assert '"command": "verify_login"' in sent
    assert session.summary()["browser_ws_id"] == "stable"


def test_session_search_reuses_result_reader_and_deletes_raw_dir(
    tmp_path: Path, monkeypatch
) -> None:
    session, env = _session(tmp_path)

    def fake_command(**kwargs: Any) -> tuple[dict, None]:
        run_dir = Path(kwargs["payload"]["run_dir"])
        data_dir = run_dir / "xhs" / "json"
        data_dir.mkdir(parents=True)
        (data_dir / "search_contents_20261129.json").write_text(
            json.dumps([{"note_id": "1", "title": "夏季防晒"}]), encoding="utf-8"
        )
        return (
            {
                "type": "result",
                "request_id": 1,
                "command": "search",
                "platform": "xhs",
                "ok": True,
                "elapsed_ms": 5,
            },
            None,
        )

    monkeypatch.setattr(session, "_command", fake_command)
    records, error, _, diag = session.search_notes(
        query="夏季防晒", max_results=10, platform="xhs", timeout_seconds=30
    )

    assert error is None and records[0]["note_id"] == "1"
    assert diag["raw_dir_deleted"] is True
    assert not (Path(env["save_root"]) / diag["run_id"]).exists()


def test_session_protocol_eof_fails_closed(tmp_path: Path) -> None:
    session, _ = _session(tmp_path)
    session._stdout_q.put(None)

    state, error, _, diag = session.verify_login(platform="xhs", timeout_seconds=30)

    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR
    assert error == "NETWORK_ERROR"
    assert session.summary()["startup_error"] is True
    assert diag["events"] == []


def test_session_lock_busy_does_not_launch_process(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    (Path(env["root"]) / mc.MC_WEB_TOPIC_SESSION_SCRIPT).write_text(
        "# fake session\n", encoding="utf-8"
    )
    held = mc._acquire_named_lock(
        Path(env["lock_dir"]), mc.MC_WEB_TOPIC_SESSION_LOCK, 300, "other"
    )
    assert held is not None
    monkeypatch.setattr(
        mc.subprocess,
        "Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not launch")),
    )
    try:
        session = mc.open_web_topic_session(
            platform_chain=("xhs",),
            project_root=env["root"],
            save_root=env["save_root"],
            lock_dir=Path(env["lock_dir"]),
        )
        assert session.summary()["lock_busy"] is True
        state, error, _, _ = session.verify_login(platform="xhs", timeout_seconds=1)
        assert state == mc.MC_LOGIN_STATE_CHECK_ERROR and error == "NETWORK_ERROR"
    finally:
        mc._release_named_lock(held, "other")


def test_session_close_releases_locks_and_runs_profile_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    session, env = _session(tmp_path)
    session_lock = mc._acquire_named_lock(
        Path(env["lock_dir"]), mc.MC_WEB_TOPIC_SESSION_LOCK, 300, session._token
    )
    cdp_lock = mc.acquire_cdp_lock(Path(env["lock_dir"]), 9222, 300)
    session._session_lock = session_lock
    session._cdp_lock = cdp_lock
    session._stdout_q.put(
        {"protocol_version": 2, "type": "session_closed", "closed": True}
    )
    cleanup_calls: list[list[str]] = []
    monkeypatch.setattr(
        mc,
        "_run_subprocess",
        lambda cmd, cwd, timeout_seconds: (
            cleanup_calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")
        ),
    )

    session.close()

    assert session.summary()["closed"] is True
    assert not session_lock.exists()
    assert not cdp_lock.exists()
    assert cleanup_calls and "--cleanup-profile" in cleanup_calls[0]


def test_session_real_pipe_protocol_start_verify_search_close(
    tmp_path: Path, monkeypatch
) -> None:
    env = _mc_env(tmp_path)
    root = Path(env["root"])
    script = root / mc.MC_WEB_TOPIC_SESSION_SCRIPT
    script.write_text(
        "import json, pathlib, sys\n"
        "def send(payload):\n"
        "    payload['protocol_version'] = 2\n"
        "    sys.stdout.write(json.dumps(payload) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "if '--cleanup-profile' in sys.argv:\n"
        "    raise SystemExit(0)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg['type'] == 'init':\n"
        "        send({'type':'ready','launch_count':1,'cdp_port':9333,'browser_ws_id':'pipe','closed':False})\n"
        "    elif msg['type'] == 'command' and msg['command'] == 'verify_login':\n"
        "        send({'type':'progress','event':'probing','platform':msg['platform']})\n"
        "        send({'type':'result','request_id':msg['request_id'],'command':'verify_login','platform':msg['platform'],'state':'LOGGED_IN','login_attempted':False,'elapsed_ms':1,'detail':'ok'})\n"
        "    elif msg['type'] == 'command' and msg['command'] == 'search':\n"
        "        run = pathlib.Path(msg['run_dir'])\n"
        "        data = run / 'xhs' / 'json'\n"
        "        data.mkdir(parents=True)\n"
        "        (data / 'search_contents_pipe.json').write_text(json.dumps([{'note_id':'pipe'}]), encoding='utf-8')\n"
        "        send({'type':'result','request_id':msg['request_id'],'command':'search','platform':'xhs','ok':True,'elapsed_ms':1})\n"
        "    elif msg['type'] == 'close':\n"
        "        send({'type':'session_closed','closed':True})\n"
        "        break\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mc, "_resolve_python_exe", lambda root: Path(sys.executable))

    session = mc.open_web_topic_session(
        platform_chain=("xhs",),
        project_root=env["root"],
        save_root=env["save_root"],
        lock_dir=Path(env["lock_dir"]),
        startup_timeout_seconds=10,
    )
    try:
        state, error, _, _ = session.verify_login(platform="xhs", timeout_seconds=10)
        records, search_error, _, diag = session.search_notes(
            query="q", max_results=1, platform="xhs", timeout_seconds=10
        )
    finally:
        session.close()

    assert state == mc.MC_LOGIN_STATE_LOGGED_IN and error is None
    assert search_error is None and records == [{"note_id": "pipe"}]
    assert diag["raw_dir_deleted"] is True
    assert session.summary()["closed"] is True


# ---------------------------------------------------------------------------
# 第13期 §7.5.3:会话启动失败诊断(stderr / returncode / phase / 有界等待)
# ---------------------------------------------------------------------------
def _startup_failed_session(tmp_path: Path) -> mc.MCWebTopicSession:
    session, _ = _session(tmp_path)
    session._startup_error = (
        "NETWORK_ERROR",
        "MediaCrawler single-browser session startup failed",
    )
    session._startup_failure = {
        "failure_category": mc.MC_FAILURE_CATEGORY_RUNTIME,
        "failure_code": mc.MC_FAILURE_SESSION_START_FAILED,
        "phase": "wait_ready",
    }
    session._proc.returncode = 1  # type: ignore[union-attr]
    session._summary["launch_count"] = 0
    return session


def test_session_startup_error_diag_has_redacted_stderr_and_returncode(
    tmp_path: Path,
) -> None:
    session = _startup_failed_session(tmp_path)
    session._stderr_chunks.append(
        "token=abcdefghijklmnop error: uv trampoline failed to spawn Python child process\n"
    )

    state, error, message, diag = session.verify_login(
        platform="xhs", timeout_seconds=5
    )

    assert state == mc.MC_LOGIN_STATE_CHECK_ERROR and error == "NETWORK_ERROR"
    assert diag["failure_category"] == mc.MC_FAILURE_CATEGORY_RUNTIME
    assert diag["failure_code"] == mc.MC_FAILURE_SESSION_START_FAILED
    assert diag["phase"] == "wait_ready"
    assert diag["returncode"] == 1
    assert diag["login_attempted"] is False
    assert "trampoline" in diag["stderr_tail"]
    assert "abcdefghijklmnop" not in diag["stderr_tail"]
    assert diag["browser_session"]["launch_count"] == 0
    # 会话启动故障不得伪装成认证失败/引导扫码
    assert "扫码" not in message and "二维码" not in message
    assert diag["failure_code"] != mc.MC_FAILURE_AUTH_REQUIRED


def test_session_startup_stderr_tail_is_bounded(tmp_path: Path) -> None:
    session = _startup_failed_session(tmp_path)
    session._stderr_chunks.append("x" * 10000)

    _, _, _, diag = session.verify_login(platform="xhs", timeout_seconds=5)

    assert len(diag["stderr_tail"]) == mc.MC_LOGIN_DIAG_TAIL_CHARS


def test_session_startup_returncode_none_when_process_still_alive(
    tmp_path: Path,
) -> None:
    session, _ = _session(tmp_path)  # _FakeSessionProc.returncode 默认 None
    session._startup_error = ("NETWORK_ERROR", "session still running")
    session._startup_failure = {
        "failure_category": mc.MC_FAILURE_CATEGORY_RUNTIME,
        "failure_code": mc.MC_FAILURE_SESSION_START_FAILED,
        "phase": "wait_ready",
    }

    _, _, _, diag = session.verify_login(platform="xhs", timeout_seconds=5)

    assert diag["returncode"] is None


def test_collect_startup_diagnostics_joins_stderr_reader_only_briefly(
    tmp_path: Path,
) -> None:
    """reader 尚未读完时有界等待,绝不无限 join。"""
    session = _startup_failed_session(tmp_path)
    release = threading.Event()
    blocker = threading.Thread(target=lambda: release.wait(10), daemon=True)
    blocker.start()
    session._threads = [blocker]
    try:
        started = time.monotonic()
        diag = session._collect_startup_diagnostics()
        assert time.monotonic() - started < 2.0
        assert diag["returncode"] == 1
    finally:
        release.set()
        blocker.join(timeout=2)


def test_session_start_timeout_phase_is_wait_ready(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """等待 ready 超时必须标 wait_ready,不能误标成 session_spawn。"""
    session, _ = _session(tmp_path)
    monkeypatch.setattr(mc, "_resolve_python_exe", lambda root: Path(sys.executable))

    class _PopenStub:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.returncode: Optional[int] = None

        def poll(self) -> Optional[int]:
            return self.returncode

    monkeypatch.setattr(mc.subprocess, "Popen", _PopenStub)
    monkeypatch.setattr(
        mc.MCWebTopicSession,
        "_wait_message",
        lambda self, *_a, **_k: (None, "timed out waiting for ready"),
    )

    session._start()

    failure = session._startup_failure
    assert failure["failure_category"] == mc.MC_FAILURE_CATEGORY_TIMEOUT
    assert failure["failure_code"] == mc.MC_FAILURE_SESSION_START_TIMEOUT
    assert failure["phase"] == "wait_ready"
