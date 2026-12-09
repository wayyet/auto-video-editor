"""跨平台进程树终止（复核修复阶段 3.1）。

修复的原始缺口：Windows 超时路径先 ``p.terminate()``，只有父进程 3 秒未退出
才 ``taskkill /F /T``；父进程先退出、Node 后代仍存活时无法清除整树。

方案（按可用性降级）：
1. **Job Object**（Windows 首选）：Popen 后立即把进程纳入带
   ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` 的作业对象。内核按树归属记账，
   即使父进程先退出，关闭作业句柄也会带走全部后代。
2. **无条件整树强制终止**（兜底）：超时/取消时始终执行 ``taskkill /F /T``，
   不再以「父进程是否已退出」为前提。
3. **后代核验**：终止前后快照 PID 树，仍存活的 PID 记为 cleanup_error，
   禁止返回「已清理成功」的假象。

所有 Windows API 调用均 best-effort：失败时降级，不影响业务调用本身。
"""
from __future__ import annotations

import os
import subprocess
import time
from typing import Optional


class ProcessTreeGuard:
    """Popen 之后立即构造；``close()`` 保证整树终止（幂等）。

    ``method`` 取值：``job_object`` / ``taskkill`` / ``killpg`` / ``none``，
    供分段日志记载实际使用的清理方式。
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.method = "none"
        self._closed = False
        self._k32 = None
        self._job_handle = None
        if os.name == "nt":
            self._try_job_object()

    @property
    def closed(self) -> bool:
        return self._closed

    # ---- Windows Job Object ----
    def _try_job_object(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                return

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE：关闭作业句柄即杀掉作业内所有进程
            info.BasicLimitInformation.LimitFlags = 0x2000
            k32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            ok = k32.SetInformationJobObject(
                handle, 9, ctypes.byref(info), ctypes.sizeof(info))  # 9 = ExtendedLimitInformation
            if not ok:
                k32.CloseHandle(handle)
                return

            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            # PROCESS_SET_QUOTA(0x100) | PROCESS_TERMINATE(0x001)
            proc = k32.OpenProcess(0x0100 | 0x0001, False, self.pid)
            if not proc:
                k32.CloseHandle(handle)
                return

            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            assigned = k32.AssignProcessToJobObject(handle, proc)
            k32.CloseHandle(proc)
            if not assigned:
                k32.CloseHandle(handle)
                return

            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            self._k32 = k32
            self._job_handle = handle
            self.method = "job_object"
        except Exception:  # noqa: BLE001 — Job Object 是增强，失败必须降级
            self.method = "none"

    # ---- 统一关闭入口 ----
    def close(self) -> str:
        """终止整树并核验；返回实际使用的方法名（幂等）。"""
        if self._closed:
            return self.method
        self._closed = True
        errors: list[str] = []
        if os.name == "nt":
            had_job = self._job_handle is not None
            if had_job and self._k32 is not None:
                try:
                    self._k32.CloseHandle(self._job_handle)  # KILL_ON_JOB_CLOSE → 整树终止
                except Exception as e:  # noqa: BLE001
                    errors.append(f"job_close:{type(e).__name__}")
                self._job_handle = None
            # 无条件强制整树终止：即使父进程已先退出也尝试（兜底 Job Object 未生效）
            self._taskkill_force()
            self.method = "job_object+taskkill" if had_job else "taskkill"
        else:
            try:
                os.killpg(os.getpgid(self.pid), 9)
                self.method = "killpg"
            except (OSError, ProcessLookupError):
                pass
        self._errors = errors
        return self.method

    def _taskkill_force(self) -> None:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(self.pid)],
                capture_output=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    @property
    def errors(self) -> list[str]:
        return getattr(self, "_errors", [])


def snapshot_tree(root_pid: int) -> list[int]:
    """快照 root 及其全部后代 PID（只读，best-effort）。

    Windows 用 PowerShell CIM 递归解析父子关系；POSIX 读 /proc。
    失败时返回空列表，不让取证逻辑阻断业务。
    """
    if os.name == "nt":
        try:
            ps = f"""
$map = @{{}}
foreach ($p in (Get-CimInstance Win32_Process)) {{
  $pp = [int]$p.ParentProcessId; $cp = [int]$p.ProcessId
  if (-not $map.ContainsKey($pp)) {{ $map[$pp] = @() }}
  $map[$pp] = @($map[$pp] + $cp)
}}
$out = New-Object System.Collections.Generic.List[int]
$q = New-Object System.Collections.Generic.Queue[int]
$q.Enqueue({int(root_pid)})
while ($q.Count -gt 0) {{
  $cur = $q.Dequeue()
  $out.Add($cur)
  if ($map.ContainsKey($cur)) {{ foreach ($c in $map[$cur]) {{ $q.Enqueue($c) }} }}
}}
$out -join ','
"""
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, timeout=20,
            )
            return [int(x) for x in r.stdout.strip().split(",") if x.strip().isdigit()]
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
    result = [root_pid]
    try:
        from pathlib import Path
        children: dict[int, list[int]] = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text(encoding="utf-8", errors="replace")
                ppid = 0
                for line in status.splitlines():
                    if line.startswith("PPid:"):
                        ppid = int(line.split()[1])
                        break
                children.setdefault(ppid, []).append(int(entry.name))
            except OSError:
                continue
        queue = [root_pid]
        while queue:
            cur = queue.pop(0)
            for child in children.get(cur, []):
                result.append(child)
                queue.append(child)
    except OSError:
        pass
    return sorted(set(result))


def alive_pids(pids: list[int]) -> list[int]:
    """返回仍存活的 PID 子集（核验用）。"""
    alive: list[int] = []
    for pid in pids:
        if pid <= 0:
            continue
        if os.name == "nt":
            try:
                r = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=10,
                )
                if r.stdout and f'"{pid}"' in r.stdout:
                    alive.append(pid)
            except (OSError, subprocess.SubprocessError):
                continue
        else:
            try:
                os.kill(pid, 0)
                alive.append(pid)
            except (OSError, ProcessLookupError):
                continue
    return alive


def terminate_and_verify(guard: ProcessTreeGuard, snapshot: Optional[list[int]] = None,
                         settle_s: float = 1.0) -> str:
    """关闭 guard（整树终止），核验快照中的 PID 是否全部退出。

    返回清理方式名；存活 PID 记入 guard.errors（上层写入 cleanup_error）。
    """
    method = guard.close()
    if settle_s > 0:
        time.sleep(settle_s)
    targets = [p for p in (snapshot or []) if p != guard.pid]
    if targets:
        still = alive_pids(targets)
        if still:
            guard.errors.append(f"orphan_pids={sorted(still)}")
    return method
