"""config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT 解析契约(第13期 P1-01)。

背景:该常量原先硬编码旧 OneDrive 绝对路径,仓库搬迁到非 OneDrive 目录后
MediaCrawler 安装预检全部 CHECK_ERROR,中文网页话题检索持续失败
(console-1f75368d8732)。修复后默认值由 config.py 自身位置推导,环境变量仍可覆盖。

因为该常量是**导入期**求值的模块常量,每个用例都在独立子进程里 import config,
避免同进程内已缓存的模块常量污染结果。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_NAME = "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT"
# 读取该常量的最小子进程脚本:只打印目标常量,避免其他配置校验噪声。
_PROBE = (
    "import config;"
    f"print(config.{_ENV_NAME})"
)


def _resolve_root(env_value: str | None) -> str:
    """在干净子进程里导入 config,返回解析后的 MediaCrawler 根路径。"""
    env = dict(os.environ)
    env.pop(_ENV_NAME, None)
    if env_value is not None:
        env[_ENV_NAME] = env_value
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip().splitlines()[-1].strip()


def test_default_derived_from_config_location() -> None:
    """未设置环境变量 → 内嵌 vendor/MediaCrawler 目录(与 git clone 位置无关)。"""
    resolved = _resolve_root(None)
    expected = (REPO_ROOT / "vendor" / "MediaCrawler").resolve()
    assert Path(resolved) == expected
    assert Path(resolved).is_absolute()
    assert resolved.endswith("MediaCrawler")


def test_blank_env_falls_back_to_default() -> None:
    """仅空白的环境变量等同未设置(与平台链空串语义区分)。"""
    assert Path(_resolve_root("   ")) == (REPO_ROOT / "vendor" / "MediaCrawler").resolve()


def test_explicit_env_overrides_default(tmp_path: Path) -> None:
    """显式配置优先于默认推导。"""
    custom = tmp_path / "custom-media-crawler"
    custom.mkdir()
    assert Path(_resolve_root(str(custom))) == custom.resolve()


def test_explicit_missing_dir_is_kept_not_silently_replaced(tmp_path: Path) -> None:
    """显式无效目录必须保留原路径让预检报错,不得静默回退默认目录。"""
    missing = tmp_path / "no-such-mc-root"
    resolved = Path(_resolve_root(str(missing)))
    assert resolved == missing.resolve()
    assert not resolved.exists()
    assert resolved != (REPO_ROOT / "vendor" / "MediaCrawler").resolve()


def test_path_with_spaces_and_cjk(tmp_path: Path) -> None:
    """路径含空格与中文字符(本机真实布局)必须原样解析为绝对路径。"""
    custom = tmp_path / "开发 代码" / "MediaCrawler"
    custom.mkdir(parents=True)
    resolved = _resolve_root(str(custom))
    assert Path(resolved) == custom.resolve()
    assert "开发 代码" in resolved


def test_no_hardcoded_onedrive_path_in_config() -> None:
    """回归护栏:config.py 源码里不得再出现旧 OneDrive MediaCrawler 绝对路径。"""
    source = (REPO_ROOT / "config.py").read_text(encoding="utf-8")
    assert r"OneDrive\Downloads\开发代码\kuaishou\MediaCrawler" not in source


@pytest.mark.parametrize("name", ["STORYLINE_WEB_TOPIC_MC_PLATFORM"])
def test_probe_script_sanity(name: str) -> None:
    """护栏:子进程探测脚本本身能正常跑通(防测试自身失效)。"""
    env = dict(os.environ)
    env.pop(_ENV_NAME, None)
    proc = subprocess.run(
        [sys.executable, "-c", f"import config; print(getattr(config, '{name}', 'MISSING'))"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "xhs"
