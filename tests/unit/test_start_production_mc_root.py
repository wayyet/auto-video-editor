"""MediaCrawler 安装路径在生产启动链上的契约(第13期 P1-02,2026-12-07)。

背景:console-1f75368d8732 的直接原因是 config.py 默认路径指向旧 OneDrive 目录,
而 start_production.ps1 当时既不管理也不诊断该变量 —— 启动日志里看不出
"本次进程会用哪个 MediaCrawler",重启后也无法自证配置已生效。

本文件用纯文本断言锁定三条设计约束(不执行 ps1,先例 test_preflight.py):

1. 启动脚本**不得**给 STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT 赋值 —— 默认路径唯一
   真相在 config.py;脚本再写一套会无条件覆盖操作员的自定义安装位置;
2. 安装诊断必须在所有 Start-Process 之前(子进程只继承创建瞬间的环境快照);
3. .env.example 只能以注释形式给出可选覆盖示例,不得写入有效占位路径。
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PS1 = REPO / "start_production.ps1"
STOP_PS1 = REPO / "stop_production.ps1"
ENV_EXAMPLE = REPO / ".env.example"
_ENV_NAME = "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT"


def _ps1_text() -> str:
    return PS1.read_text(encoding="utf-8")


def test_start_script_does_not_assign_mc_project_root() -> None:
    """P1-02:启动脚本不得赋值该变量(避免第二套默认规则覆盖自定义路径)。"""
    text = _ps1_text()
    assert f"$env:{_ENV_NAME} =" not in text
    assert f"$env:{_ENV_NAME}=" not in text
    # 变量名仍可出现在注释/诊断输出里(说明配置源),但不得进入 envBackup 注入名单
    assert f"'{_ENV_NAME}'" not in text


def _first_executable_start_process_line(text: str) -> int:
    """第一条**可执行**的 Start-Process 所在行号(跳过注释行)。"""
    for lineno, line in enumerate(text.splitlines(), start=1):
        if "Start-Process" in line and not line.lstrip().startswith("#"):
            return lineno
    return -1


def test_start_script_runs_mc_diagnostic_before_any_start_process() -> None:
    text = _ps1_text()
    assert "MediaCrawler 安装诊断" in text
    diag_line = next(
        i
        for i, line in enumerate(text.splitlines(), start=1)
        if "MediaCrawler 安装诊断" in line
    )
    first_start_line = _first_executable_start_process_line(text)
    assert first_start_line > 0
    assert diag_line < first_start_line, "诊断必须在任何 Start-Process 之前"


def test_start_script_diagnostic_checks_install_completeness() -> None:
    text = _ps1_text()
    for token in (
        "MC_CHECK_LOGIN_SCRIPT",
        "MC_WEB_TOPIC_SESSION_SCRIPT",
        "detect_revision",
        "MC_EXPECTED_REVISION",
        "revision_status",
    ):
        assert token in text
    # 软依赖:不完整时只告警,不阻断主视频工作流
    assert "主视频工作流不受影响" in text


def test_start_script_diagnostic_uses_real_install_preflight() -> None:
    """2026-12-20:统一解释器(sys.executable)恒存在,"解释器文件是否存在"恒 True,
    查不出"统一 venv 缺 MC 依赖"。启动诊断必须调用与运行期同一份
    ``preflight_install()``(含两条入口脚本 + 依赖冒烟),并把失败码写进启动日志;
    不得回退成恒真检查。
    """
    text = _ps1_text()
    assert "mc.preflight_install(" in text
    assert "require_login_script=True" in text
    assert "require_session_script=True" in text
    assert "install_failure_code" in text
    assert "Path(sys.executable).is_file()" not in text
    assert "unified_python" not in text


def test_env_example_documents_override_as_comment_only() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    # 有说明
    assert _ENV_NAME in text
    # 但没有任何一行的**有效赋值**(注释行以 # 开头不算)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        assert not stripped.startswith(f"{_ENV_NAME}="), (
            "占位路径一旦被复制为 .env 会覆盖 config.py 的默认推导"
        )


def test_stop_script_uses_embedded_mc_root_as_default() -> None:
    """2026-12-19 合并方案A:停止脚本默认路径必须与 config.py 同源(内嵌 vendor)。

    停机 Phase 2.6 要清理 MC 的 Edge Profile;若这里仍按旧"仓库同级"推导,
    会指向已外置的旧目录,清理失效。禁止再出现 Split-Path -Parent 的旧规则。
    """
    text = STOP_PS1.read_text(encoding="utf-8")
    assert "Join-Path $RepoRoot 'vendor\\MediaCrawler'" in text
    assert "Split-Path -Parent $RepoRoot) 'MediaCrawler'" not in text
