"""在 PATH 之外解析外部可执行文件(Windows 本机的坑)。

为什么需要这一层
----------------
MiniMax Code 装在 ``C:\\Users\\<user>\\.minimax-code\\`` —— **默认常常不在 PATH**。
少了 PATH 的后果都很隐蔽:

1. kit 测试里 ``@needs_mcode`` 的用例被**静默 skip**。汇总数字
   (``17 skip / 0 failure``)分不出「被 skip」和「真跑通过」,回归会被当成没发生。
2. ``drive`` 拉起 mcode 报 ``WinError 2`` → 连续 2 个会话没进展 → 退出码 4(stalled)。

所以解析顺序固定为:**环境变量 → PATH → 约定俗成的安装目录**。
所有外部工具(mcode / claude / ffmpeg / ffprobe)只认这一个入口,
不许各处各写一份 ``shutil.which`` —— 那样就会出现「一处能找到、另一处找不到」。

**找不到就返回 ``None``,由调用方决定是跳过还是报错 —— 绝不静默降级。**
"""
from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path
from typing import Optional, Sequence

#: Windows 上 PATHEXT 覆盖的可执行后缀(``.ps1`` 不算:CreateProcess 跑不了)。
#: POSIX 只接受无后缀可执行文件,避免把 ``tool.exe`` 误当 Linux 程序。
EXE_SUFFIXES: tuple[str, ...] = (
    (".exe", ".cmd", ".bat", ".com", "") if os.name == "nt" else ("",)
)

#: 各 CLI 自己的安装约定,相对用户目录。不依赖 PATH。
WELL_KNOWN_DIRS: dict[str, tuple[str, ...]] = {
    "mcode": (".minimax-code", ".minimax-code/bin"),
    "claude": (".claude/local", ".claude/bin", ".claude"),
    "qodercli": (".local/bin", ".qoder/bin/qodercli", "AppData/Roaming/npm"),
}

#: ffmpeg 没有统一的安装位置,列几种常见摆法(支持 ``*`` 通配)。
#: 2026-12-06:补 ``~/Downloads/*/.../ffmpeg/*/bin`` —— 本机 ffmpeg 随项目
#: 放在 ``Downloads/<项目组>/<项目>/ffmpeg/<版本>/bin``,旧的 ``~/ffmpeg/*/bin``
#: 完全覆盖不到,导致 ``resolve_executable`` 返回 None、worker PATH 没补,
#: 全量单测出现 20 FAILED + 3 ERROR(全是 ffprobe/ffmpeg 找不到)。
#: 用有限深度 ``*`` 而不是 ``**``:后者递归 Downloads 要 11s,前者 <1ms。
_FFMPEG_DIRS: tuple[str, ...] = (
    "C:/ffmpeg/*/bin", "C:/ffmpeg/bin", "C:/Program Files/ffmpeg/bin",
    "~/ffmpeg/*/bin", "~/ffmpeg/bin",
    "~/Downloads/*/ffmpeg/*/bin",
    "~/Downloads/*/*/ffmpeg/*/bin",
    "~/Downloads/*/*/*/ffmpeg/*/bin",
)
GLOBAL_DIRS: dict[str, tuple[str, ...]] = {
    "ffmpeg": _FFMPEG_DIRS,
    "ffprobe": _FFMPEG_DIRS,
}

#: 工具名 → 操作员可用的环境变量。设了就以它为准。
ENV_VARS: dict[str, str] = {
    "mcode": "AGENT_GATE_MCODE_BIN",
    "claude": "AGENT_GATE_CLAUDE_BIN",
    "qodercli": "AGENT_GATE_QODER_BIN",
    "ffmpeg": "AGENT_GATE_FFMPEG_BIN",
    "ffprobe": "AGENT_GATE_FFPROBE_BIN",
}

#: 额外的搜索目录(所有工具通用),``os.pathsep`` 分隔。
EXTRA_DIRS_ENV = "AGENT_GATE_BIN_DIRS"


def home_dir() -> Optional[Path]:
    """用户目录。Windows 取 ``USERPROFILE``,POSIX 取 ``HOME``;都没有才算 ``Path.home()``。"""
    order = ("USERPROFILE", "HOME") if os.name == "nt" else ("HOME", "USERPROFILE")
    for var in order:
        raw = os.environ.get(var)
        if raw:
            return Path(raw)
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return None


def _extra_dirs_from_env() -> list[Path]:
    raw = os.environ.get(EXTRA_DIRS_ENV) or ""
    return [Path(p) for p in raw.split(os.pathsep) if p]


def _glob_dirs(patterns: Sequence[str]) -> list[Path]:
    out: list[Path] = []
    for pattern in patterns:
        expanded = os.path.expanduser(pattern)
        for hit in sorted(glob.glob(expanded)):
            out.append(Path(hit))
    return out


def candidate_dirs(name: str, extra_dirs: Sequence[str | Path] = ()) -> list[Path]:
    """这个工具可能被装在哪些目录里(按查找顺序)。"""
    dirs: list[Path] = [Path(d) for d in extra_dirs]
    dirs += _extra_dirs_from_env()
    home = home_dir()
    if home is not None:
        for rel in WELL_KNOWN_DIRS.get(name, ()):
            dirs.append(home / rel)
    dirs += _glob_dirs(GLOBAL_DIRS.get(name, ()))
    return dirs


def _find_in_dir(name: str, directory: Path) -> Optional[str]:
    try:
        if not directory.is_dir():
            return None
    except OSError:
        return None
    for suffix in EXE_SUFFIXES:
        cand = directory / f"{name}{suffix}"
        try:
            if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                return str(cand)
        except OSError:
            continue
    return None


def resolve_executable(
    name: str,
    *,
    env_var: Optional[str] = None,
    extra_dirs: Sequence[str | Path] = (),
) -> Optional[str]:
    """解析外部可执行文件,解析到就返回路径,解析不到返回 ``None``。

    顺序:

    1. **环境变量**(默认按工具名从 :data:`ENV_VARS` 找)—— 操作员的显式设置
       **原样返回、不校验存在性**:写错了要**响亮报错**,不能变成静默跳过。
    2. **PATH** —— ``shutil.which``,Windows 上按 PATHEXT 找到真正的 ``.CMD``/``.EXE``
       (裸名 ``mcode`` 交给 ``CreateProcess`` 一定是 ``WinError 2``)。
    3. **extra_dirs** / :data:`EXTRA_DIRS_ENV`。
    4. **约定俗成的安装目录**(:data:`WELL_KNOWN_DIRS` / :data:`GLOBAL_DIRS`)。
    """
    if not name:
        return None
    var = env_var if env_var is not None else ENV_VARS.get(name)
    if var:
        raw = os.environ.get(var)
        if raw:
            return raw
    found = shutil.which(name)
    if found:
        return found
    for directory in candidate_dirs(name, extra_dirs):
        hit = _find_in_dir(name, directory)
        if hit:
            return hit
    return None


def resolve_agent_bin(name: str) -> str:
    """把 Agent 可执行文件名解析成**能直接交给 CreateProcess** 的路径。

    Windows 上 ``CreateProcess`` 不做 PATHEXT 补全:裸名 ``mcode`` 一定
    ``WinError 2``,即使 ``mcode.CMD`` 就在 PATH 里(本机
    ``C:\\Users\\wayyet\\.minimax-code\\mcode.CMD`` 就是这种情况)。
    ``shutil.which`` 会按 PATHEXT 找到真正的 ``.CMD`` / ``.EXE``;
    PATH 里没有时,再按 :func:`resolve_executable` 去安装目录里找。

    解析不到就原样返回,让调用方看到「找不到可执行文件」的真实错误。
    """
    if not name:
        return name
    if os.path.sep in name or (os.path.altsep and os.path.altsep in name):
        return name
    return resolve_executable(name) or name


#: Qoder Desktop 与 Qoder CLI 的 npm bin 都叫 ``qoder``;本项目只接受 CLI 入口。
_QODER_DESKTOP_NAMES = frozenset({"qoder", "qoder.exe", "qoder.cmd", "qoder.bat", "qoder.com"})


def resolve_qoder_cli_bin(name: Optional[str] = None) -> str:
    """解析 Qoder CLI,默认只找 ``qodercli``,避免误拉起 Qoder Desktop。

    优先级:显式参数 → ``AGENT_GATE_QODER_BIN`` → ``QODERCLI_BIN`` →
    PATH / 约定安装目录。显式配置即使写错也原样返回,由子进程启动处响亮报错。
    """
    raw = str(name or os.environ.get("AGENT_GATE_QODER_BIN")
              or os.environ.get("QODERCLI_BIN") or "qodercli").strip()
    if not raw:
        raw = "qodercli"
    if Path(raw).name.lower() in _QODER_DESKTOP_NAMES:
        raise ValueError("qoder 是 Qoder Desktop 入口;请改用 qodercli 或显式配置 AGENT_GATE_QODER_BIN")
    if os.path.sep in raw or (os.path.altsep and os.path.altsep in raw):
        return raw
    # 显式参数/环境变量已经在上面的优先级里处理;这里不再让 resolve_executable
    # 重复读取 AGENT_GATE_QODER_BIN,否则显式 executable 会被环境变量覆盖。
    return resolve_executable(raw, env_var="") or raw


#: mcode 0.8.8 起默认启用 PTC(Programmatic Tool Calling / ``run_code``):
#: MCP 与 bash 等工具不再直接出现在模型请求里,Agent Gate 的 MCP 工具协议
#: (以及 mcode-lock 的工具白名单)全部失效。支持 ``--no-ptc`` 的版本显式关掉,
#: 恢复 0.8.4 的直接工具调用语义;不支持的旧版本不加,避免未知参数报错。
#: ``AGENT_GATE_MCODE_NO_PTC=0`` 可回滚到版本默认行为。
_MCODE_NO_PTC_CACHE: dict[str, bool] = {}


def mcode_no_ptc_args(executable: str) -> list[str]:
    """探测 ``mcode exec --help`` 是否含 --no-ptc,返回要追加的命令行参数。

    探测结果按可执行文件缓存(每个进程只跑一次 help),失败一律返回空列表,
    不静默改变调用方的其它行为。
    """
    if os.environ.get("AGENT_GATE_MCODE_NO_PTC", "1") == "0":
        return []
    key = str(executable or "")
    if key not in _MCODE_NO_PTC_CACHE:
        supported = False
        try:
            import subprocess

            base = {k: v for k, v in os.environ.items()
                    if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP")}
            cp = subprocess.run([key, "exec", "--help"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=15,
                                stdin=subprocess.DEVNULL, env=base, check=False)
            supported = "--no-ptc" in (cp.stdout or "") + (cp.stderr or "")
        except (OSError, ValueError, TypeError):
            supported = False
        except Exception:  # noqa: BLE001 — 探测失败不能影响主流程
            supported = False
        _MCODE_NO_PTC_CACHE[key] = supported
    return ["--no-ptc"] if _MCODE_NO_PTC_CACHE[key] else []


def tool_dirs(names: Sequence[str]) -> list[str]:
    """返回装着这些工具的目录(去重、保持顺序)。"""
    out: list[str] = []
    for name in names:
        path = resolve_executable(name)
        if not path:
            continue
        parent = str(Path(path).parent)
        if parent not in out:
            out.append(parent)
    return out


def augment_path(path_value: Optional[str], names: Sequence[str]) -> str:
    """把解析到的工具目录补到 PATH 前面(已有的不重复加)。

    给**子进程**用:后台 / 子进程的 PATH 常常比交互式 shell 干净,
    少了 ffmpeg 目录,抽帧会**静默失败**(一张图都取不到,而且不报错)。
    """
    current = path_value if path_value is not None else os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    seen = {os.path.normcase(os.path.normpath(p)) for p in parts}
    for directory in tool_dirs(names):
        key = os.path.normcase(os.path.normpath(directory))
        if key not in seen:
            parts.insert(0, directory)
            seen.add(key)
    return os.pathsep.join(parts)
