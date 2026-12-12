"""跨平台进程实例身份识别,避免服务重启后因 PID 复用而误判。

仅探活 PID 只能证明编号当前有人使用,不能证明它还是启动时记录的进程。
本模块把进程创建令牌与命令信息一起返回:

* POSIX/Linux:令牌取自 ``/proc/<pid>/stat`` 的 ``starttime``(字段 22),
  命令优先取自 ``/proc/<pid>/cmdline``;无法读取时回退到 stat 中的 ``comm``。
* Windows:令牌取自 ``GetProcessTimes`` 返回的创建时间(FILETIME,以十进制
  字符串表示),命令优先使用 ``QueryFullProcessImageNameW`` 的可执行文件路径。

令牌是不透明的字符串,调用方应原样保存、原样比较。所有公开函数均遵循
fail-closed 原则:非法参数、不支持的平台或读取失败返回 ``None`` / ``False``,
不向调用方抛出平台异常。命令信息只是辅助证据,不应单独用于进程归属判断。
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

_PROC_ROOT = Path("/proc")
_WINDOWS_MAX_PATH = 32768
_MAX_PID = 0xFFFFFFFF

__all__ = [
    "get_process_identity", "process_matches", "get_process_group_id", "pid_alive",
]


def _validated_pid(pid: object) -> int:
    """返回合法正整数 PID;拒绝 bool、字符串、浮点数及越界值。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or not 0 < pid <= _MAX_PID:
        raise ValueError("invalid pid")
    return pid


def get_process_identity(pid: int) -> dict[str, Any] | None:
    """读取进程实例身份,返回 ``{"pid", "token", "command"}`` 或 ``None``。

    ``token`` 是绑定到本次进程创建过程的非空字符串;``command`` 是字符串
    列表,优先包含完整 argv,不可读时包含可执行文件名 / stat comm 等安全摘要,
    连摘要也不可得时为 ``[]``。PID 不存在、权限不足、平台不支持或任何读取
    异常均返回 ``None``,不会抛出。
    """
    try:
        pid_int = _validated_pid(pid)
        if os.name == "nt":
            return _windows_process_identity(pid_int)
        if sys.platform.startswith("linux"):
            return _linux_process_identity(pid_int)
        # 其他 POSIX 系统没有 Linux /proc 语义,无法可靠取得创建令牌。
        return None
    except Exception:  # noqa: BLE001 — 进程探测必须 fail-closed
        return None


def process_matches(
    pid: int,
    token: str | None,
    command_markers: Sequence[str] = (),
) -> bool:
    """判断 PID 当前是否仍对应保存的进程令牌及预期命令标记。

    令牌必须是非空字符串且与当前进程完全一致。未提供 ``command_markers`` 时,
    仅校验 PID + 创建令牌;提供时,每个非空标记都必须是命令文本的子串(全部
    满足才算匹配),argv 会以空格拼接,因此 ``"-m agent_gate"`` 这类跨参数标记
    也可匹配。Windows 下按文件系统习惯忽略大小写,POSIX 保持大小写敏感。

    非法 PID、缺失/空令牌、空字符串标记、命令不可读或任何异常均返回
    ``False``。该检查用于避免 PID 复用误判,但不构成杀进程时的原子授权。
    """
    try:
        pid_int = _validated_pid(pid)
        if not isinstance(token, str) or not token.strip():
            return False
        if isinstance(command_markers, (str, bytes)) or command_markers is None:
            return False
        markers = list(command_markers)
        if any(not isinstance(marker, str) or not marker.strip() for marker in markers):
            return False

        identity = get_process_identity(pid_int)
        if not isinstance(identity, dict) or identity.get("pid") != pid_int:
            return False
        current_token = identity.get("token")
        if not isinstance(current_token, str) or not current_token:
            return False
        if current_token != token:
            return False
        if not markers:
            return True

        command = identity.get("command")
        if isinstance(command, str):
            command_text = command
        elif isinstance(command, (list, tuple)) and all(
            isinstance(part, str) for part in command
        ):
            command_text = " ".join(command)
        else:
            return False
        if not command_text:
            return False
        if os.name == "nt":
            command_text = command_text.casefold()
            markers = [marker.casefold() for marker in markers]
        return all(marker in command_text for marker in markers)
    except Exception:  # noqa: BLE001 — 不匹配或无法判断都不得放行
        return False


def pid_alive(pid: object) -> Optional[bool]:
    """粗粒度探活:``True`` 存活 / ``False`` 确定不存在 / ``None`` 无法判断。

    供锁持有者存活检测使用:只有 ``False`` 才允许回收孤儿锁;``None``(权限
    不足、平台不支持、参数非法)一律按"仍存活"保守处理,避免误删活锁。
    """
    try:
        pid_int = _validated_pid(pid)
    except (ValueError, TypeError):
        return None
    if os.name == "nt":
        return _windows_pid_alive(pid_int)
    if sys.platform.startswith("linux"):
        return _posix_pid_alive(pid_int)
    return None


def _posix_pid_alive(pid: int) -> Optional[bool]:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    except OSError:
        return None


def _windows_pid_alive(pid: int) -> Optional[bool]:
    """OpenProcess + WaitForSingleObject(0) 判断进程是否仍在运行。

    - 进程不存在(ERROR_INVALID_PARAMETER) → False;
    - 权限不足打不开 → None(保守,不回收);
    - 打开成功 → 用等待句柄判断:已退出 False / 仍运行 True / 调用失败 None。
    """
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD

    process_query_limited_information = 0x1000
    synchronize = 0x00100000
    handle = kernel32.OpenProcess(
        process_query_limited_information | synchronize, False, pid
    )
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER — 通常意味着 PID 不存在
            return False
        return None  # 权限不足(5)等:无法判断
    try:
        result = kernel32.WaitForSingleObject(handle, 0)
        if result == 0x102:  # WAIT_TIMEOUT(258) — 仍在运行
            return True
        if result == 0:  # WAIT_OBJECT_0 — 已退出
            return False
        return None  # WAIT_FAILED(0xFFFFFFFF)等
    finally:
        with contextlib.suppress(Exception):
            kernel32.CloseHandle(handle)


def get_process_group_id(pid: int) -> int | None:
    """返回进程组 ID;Windows、非法 PID 或平台调用失败时返回 ``None``。"""
    try:
        pid_int = _validated_pid(pid)
        if os.name == "nt":
            return None
        group_id = os.getpgid(pid_int)
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id <= 0:
            return None
        return group_id
    except Exception:  # noqa: BLE001 — 包含缺失的 os.getpgid 和权限错误
        return None


def _parse_proc_stat(raw: bytes, pid: int) -> tuple[str, str]:
    """从 stat 字节流解析 ``(starttime, comm)``,正确处理 comm 中的括号。"""
    text = raw.decode("utf-8", "replace")
    prefix = f"{pid} ("
    if not text.startswith(prefix):
        raise ValueError("unexpected /proc stat pid")
    close_paren = text.rfind(")")
    if close_paren < len(prefix) - 1:
        raise ValueError("malformed /proc stat comm")
    # ')' 后第一个字段是 field 3(state),因此 field 22(starttime)是下标 19。
    fields = text[close_paren + 1 :].split()
    if len(fields) < 20 or not fields[19].isdigit():
        raise ValueError("missing /proc stat starttime")
    comm = text[len(prefix) : close_paren]
    return fields[19], comm


def _linux_process_identity(pid: int) -> dict[str, Any] | None:
    proc_dir = _PROC_ROOT / str(pid)
    token, comm = _parse_proc_stat((proc_dir / "stat").read_bytes(), pid)
    try:
        raw_cmdline = (proc_dir / "cmdline").read_bytes()
    except Exception:  # noqa: BLE001 — 命令不可读时仍可返回令牌和 comm 摘要
        raw_cmdline = b""
    parts = raw_cmdline.split(b"\0")
    if parts and parts[-1] == b"":
        parts.pop()  # 去掉 argv 末尾的分隔符,同时保留中间的合法空参数。
    argv = [part.decode("utf-8", "replace") for part in parts]
    command = argv or ([comm] if comm else [])
    return {"pid": pid, "token": token, "command": command}


def _windows_process_identity(pid: int) -> dict[str, Any] | None:
    """通过 kernel32 读取创建 FILETIME 与镜像路径,不依赖 psutil/WMI。"""
    from ctypes import wintypes

    class FileTime(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return None
    try:
        creation_time = FileTime()
        exit_time = FileTime()
        kernel_time = FileTime()
        user_time = FileTime()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation_time),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        filetime = (creation_time.dwHighDateTime << 32) | creation_time.dwLowDateTime
        if filetime <= 0:
            return None

        command: list[str] = []
        buffer = ctypes.create_unicode_buffer(_WINDOWS_MAX_PATH)
        size = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            image_path = buffer.value
            if image_path:
                command = [image_path]
        return {"pid": pid, "token": str(filetime), "command": command}
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 — 关闭失败不掩盖已取得的身份
            pass
