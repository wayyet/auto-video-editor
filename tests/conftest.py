"""共享 pytest fixtures."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# 让 `import config` 等能解析到工作目录
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 2026-11-06 阶段 1(人工关卡与剪映草稿导入):默认关闭"发布注册到剪映草稿库"。
# 测试进程若带着 session_id 跑图(node_05 发布 / fork 注册),会把测试草稿写进
# **本机真实剪映草稿库**(%LOCALAPPDATA%);发布注册属生产路径,测试一律显式
# 开启(monkeypatch config 或设 JY_DRAFT_PUBLISH_ENABLED=1)。
os.environ.setdefault("JY_DRAFT_PUBLISH_ENABLED", "0")

# 第十一期:单元测试默认关闭数据库历史目录(测试全部用 tmp_path 假 FS,
# 不允许连生产库)。需要真实 PG 的集成用例自行 monkeypatch
# ``config.HISTORY_CATALOG_ENABLED = True``。
os.environ.setdefault("HISTORY_CATALOG_ENABLED", "0")

# 第18期:跨任务效果轮换在测试进程及其子进程中默认关闭 —— 否则子进程用例
# (如跨 PYTHONHASHSEED 稳定性)会按 config 默认值访问真实 PostgreSQL 轮换表。
# 轮换专项用例显式 monkeypatch config.EFFECT_ROTATION_ENABLED=True。
os.environ.setdefault("EFFECT_ROTATION_ENABLED", "0")

# 第十四期:登录人工关卡生产默认 required(计划 §6),但测试进程绝不能启动
# 真实 supervisor / 拉起浏览器握手 —— 任何走全图的回归用例都会在 login_gate
# 节点卡死。测试统一隔离为 off(等价于第13期旧路径:节点 no-op、搜索节点自预检)。
# 需要验证 required/auto_on_fail 决策的专项用例显式传 mode 参数给纯函数,
# 或自行 monkeypatch config.STORYLINE_LOGIN_HUMAN_GATE。
os.environ.setdefault("STORYLINE_LOGIN_HUMAN_GATE", "off")

# 第十四期:测试进程把 PG 连接超时压到 1s。事件库 append_event 有降级(失败返回
# None,不影响断言),但本机 Docker/PG 未起时每次写事件默认等 10s,全量套件累积
# 成数十分钟假卡死。降级语义不变,只缩短等待;生产默认 10s 不受影响。
os.environ.setdefault("POSTGRES_CONNECT_TIMEOUT", "1")


@pytest.fixture(autouse=True)
def _isolate_login_human_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """无论 config 何时被 import,测试进程一律把人工关卡钳制为 off。

    ``conftest`` 顶部的 setdefault 只在 config 尚未导入时生效;test 模块可能在
    收集阶段已 import config(模块导入期读环境变量并 fail-fast)。因此这里用
    autouse fixture 直接覆写 config 属性兜底。需要 required 的专项用例在函数
    内再次 monkeypatch 即可覆盖(fixture 先于测试函数执行)。
    """
    import config

    monkeypatch.setattr(config, "STORYLINE_LOGIN_HUMAN_GATE", "off", raising=False)


@pytest.fixture(scope="session", autouse=True)
def _ffmpeg_on_test_path() -> None:
    """测试进程补上 ffmpeg/ffprobe 目录(沙箱 PATH 常是精简版,没有这俩)。

    生产侧 ``agent_gate.runner`` 拉 worker 时会 ``augment_path``;单测直接调
    ``run_proc(["ffmpeg", ...])`` / ``shutil.which("ffprobe")``,没有那层 worker
    启动,所以必须在这里补。解析入口与生产共用 ``agent_bin``,避免"一处能找到、
    另一处找不到"。用例内 ``monkeypatch.setenv("PATH", ...)`` 仍可覆盖本注入。
    """
    from agent_gate.agent_bin import augment_path

    os.environ["PATH"] = augment_path(os.environ.get("PATH"), ("ffmpeg", "ffprobe"))


@pytest.fixture(autouse=True)
def _hermetic_anim_cache(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """入场动画缓存守卫的封闭化(2026-11-19 动画丢失根因修复配套)。

    守卫(node_10/09b)读取本机剪映缓存 ``Cache/effect/<effect_id>/<md5>``,
    不封闭会让全套测试依赖操作机环境(有缓存=写动画,无缓存=降级,结果漂移)。
    这里把缓存根统一指到临时目录,并按真实池 JSON 的 verified 条目 + 标题动画
    候选[0] 伪造缓存目录 —— 行为等价于"资源已下载且可用"。

    ⚠️ 用 ``tmp_path_factory.mktemp`` 而不是测试级 ``tmp_path``:后者会被
    「目录清点」类测试(test_api_console_runs 等)当作环境污染计入。
    """
    import json as _json

    cache_root = tmp_path_factory.mktemp("jy-cache-effect")

    def _fabricate(effect_id: object, md5: object) -> None:
        if effect_id and md5:
            (cache_root / str(effect_id) / str(md5)).mkdir(parents=True, exist_ok=True)

    lib_path = ROOT / "templates" / "text_resource_library.json"
    try:
        text_lib = _json.loads(lib_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        text_lib = {}
    for section in ("intro", "loop", "outro"):
        for row in (text_lib.get(section) or []):
            if isinstance(row, dict) and row.get("verified"):
                _fabricate(row.get("effect_id"), row.get("md5"))

    from jy_common.hook_title import HOOK_ANIMATION_CANDIDATES

    if HOOK_ANIMATION_CANDIDATES:
        _fabricate(
            HOOK_ANIMATION_CANDIDATES[0].get("effect_id"),
            HOOK_ANIMATION_CANDIDATES[0].get("md5"),
        )

    monkeypatch.setattr(
        "nodes.node_10_inject_text_fx.JIANYING_CACHE_ROOT", str(cache_root)
    )
    monkeypatch.setattr("config.JIANYING_CACHE_ROOT", str(cache_root))

    # 花字缓存守卫封闭化(2026-11-21 原生花字通道):Cache/artistEffect 独立根
    # 同样指到临时空目录 —— 否则套件依赖操作机真实花字缓存(有缓存=挂花字,
    # 无缓存=降级,结果漂移);花字相关用例自行 monkeypatch 到伪造缓存。
    flower_cache_root = tmp_path_factory.mktemp("jy-cache-artist-effect")
    monkeypatch.setattr(
        "nodes._text_flower.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(flower_cache_root)
    )
    monkeypatch.setattr("config.JIANYING_ARTIST_EFFECT_CACHE_ROOT", str(flower_cache_root))
    # 第18期:项目资源归档根封闭化,避免读/写真实仓库 resource/ 目录。
    resource_root = tmp_path_factory.mktemp("jy-resource-archive")
    monkeypatch.setattr("config.AUTO_VIDEO_RESOURCE_ROOT", str(resource_root))
    monkeypatch.setattr("config.AUTO_VIDEO_ARCHIVE_POOL_READY_ANIMATIONS", False, raising=False)
    # 第18期:跨任务效果轮换默认关闭,避免既有单测访问真实 PostgreSQL 轮换状态表;
    # 轮换专项用例自行开启并注入 InMemoryEffectRotationStore / 隔离库。
    monkeypatch.setattr("config.EFFECT_ROTATION_ENABLED", False, raising=False)
    return cache_root


@pytest.fixture
def workspace_root() -> Path:
    return ROOT


@pytest.fixture
def tmp_draft_dir(tmp_path: Path) -> Path:
    """为节点 5 与加密检测/原子写入测试准备的临时剪映草稿目录。"""
    draft_dir = tmp_path / "draft"
    draft_dir.mkdir()
    return draft_dir


@pytest.fixture
def initial_state() -> dict:
    """构造一个最小可用的初始 WorkflowState。"""
    return {
        "session_id": "test-session",
        "video_input_path": str(ROOT / "tests" / "fixtures" / "30s.mp4"),
        "error_log": [],
    }
