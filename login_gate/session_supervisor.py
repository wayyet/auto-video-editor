"""登录浏览器会话 Supervisor（第14期 Phase 2 原型）。

解决的核心问题（计划 §4.3 / I-02 / I-04）：
  现有 MCWebTopicSession 把浏览器生命周期绑在 worker 父 PID 上
  （web_topic_session.py::ParentWatch），LangGraph interrupt() 后 worker 重启
  会清理浏览器 → 会话无法跨人工等待恢复，也无法满足 launch_count=1。

设计：
  - 独立进程（CLI: ``python -m login_gate.session_supervisor serve``）持有
    唯一的 MC WebTopicSession 后端；不依赖任何节点调用栈。
  - 文件 mailbox IPC：调用方写 ``<root>/requests/<id>.json``，轮询
    ``<root>/responses/<id>.json``。worker 重启后只凭 mailbox 路径即可重连。
  - 幂等：create_or_get 先查注册表；相同 thread_id+gate_id 若会话存活直接
    返回同一 session_id，绝不启动第二个浏览器。
  - 身份：PID + 随机 identity token 双校验；只凭 PID 相同不足以复用。
  - 状态机：starting→ready→waiting→verified→expired/unavailable→closed。
  - 单一 Profile owner：注册表锁 + token；进程退出/锁被外部占用返回结构化错误。
  - 可序列化：只写 session_id / 脱敏 profile_id / PID / token 摘要，不写
    Cookie / CDP WebSocket 全 URL / 本机绝对路径到 state 或前端载荷。

本模块不 import config（保持可独立 CLI 运行）；参数由调用方显式传入。
后端通过 ``backend_factory`` 注入，测试用 FakeBackend，生产见
``MediacrawlerSessionBackend``（延迟 import，避免单测依赖外部 MC）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import itertools
import json
import os
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

PROTOCOL_VERSION = 1

# 状态机
STATE_STARTING = "starting"
STATE_READY = "ready"
STATE_WAITING = "waiting"
STATE_VERIFIED = "verified"
STATE_EXPIRED = "expired"
STATE_UNAVAILABLE = "unavailable"
STATE_CLOSED = "closed"
ACTIVE_STATES = (STATE_STARTING, STATE_READY, STATE_WAITING, STATE_VERIFIED)

# 结构化错误码
ERR_SESSION_BUSY = "SESSION_LOCK_BUSY"
ERR_INVALID_TOKEN = "SESSION_IDENTITY_MISMATCH"
ERR_SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
ERR_PROFILE_OCCUPIED = "PROFILE_OWNER_CONFLICT"
ERR_BACKEND_FAILED = "SESSION_BACKEND_FAILED"
ERR_CDP_BUSY = "CDP_LOCK_BUSY"
ERR_EXPIRED = "SESSION_EXPIRED"
ERR_UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
# Rev.2 gate manifest CAS 错误码
ERR_GATE_MANIFEST_NOT_FOUND = "GATE_MANIFEST_NOT_FOUND"
ERR_GATE_NONCE_STALE = "GATE_NONCE_STALE"
ERR_SUPERVISOR_UNREACHABLE = "SUPERVISOR_UNREACHABLE"

#: 请求文件存活上限(秒)。超过即视为调用方早已超时放弃的历史请求:只归档不执行。
#: 必须大于最长的一次 IPC 等待(``PRODUCTION_COMMAND_TIMEOUTS`` 最大值),否则排队中的
#: 合法请求会被误丢弃。事故 console-278d934ce278:新管家重放上一事故留下的 2160 个
#: 历史请求,卡在第 6 个 ``create_or_get``(替早已结束的旧线程启动浏览器),ping 无人应答。
REQUEST_TTL_S = 600.0

#: 生产客户端的按命令等待上限(秒)。默认 ``timeout_s``(5 秒)只够轻量命令;
#: 会话启动(上限 420 秒)与登录复核(上限 120 秒)必须给足,否则正常的慢启动会被
#: 误判成 IPC_TIMEOUT。
PRODUCTION_COMMAND_TIMEOUTS: dict[str, float] = {
    "create_or_get": 480.0,
    "verify_login": 150.0,
    "close": 60.0,
    "open_platform_tabs": 30.0,
    "health": 30.0,
    "mark_state": 30.0,
    "mark_gate_terminal": 30.0,
}

GATE_MANIFEST_SCHEMA_VERSION = 2

#: gate 终态 phase —— 到达后节点重放直接复用,不再 interrupt
GATE_PHASE_TERMINAL = frozenset({"passed", "cancelled", "configuration_error"})


def _utc_now() -> str:
    import datetime as _dt

    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _short_id(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


#: 临时文件序号:主循环与 ping 看门狗线程可能并发写同一目标,临时名必须每次唯一
_TMP_SEQ = itertools.count()


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        path.name + f".tmp.{os.getpid()}.{threading.get_ident()}.{next(_TMP_SEQ)}"
    )
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, sort_keys=True, default=str)
        fh.flush()
        os.fsync(fh.fileno())
    # Windows 上目标文件偶发被别的进程短暂打开,os.replace 会抛 PermissionError;
    # 短暂重试,避免某个管家被一次文件占用冲突打死(多管家过渡期风险)。
    last_error: Optional[OSError] = None
    for attempt in range(5):
        try:
            os.replace(str(tmp), str(path))
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.01 * (attempt + 1))
    raise last_error  # type: ignore[misc]


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _instance_lock_path(state_dir: Path) -> Path:
    return Path(state_dir) / "supervisor.instance.lock"


def _acquire_instance_lock(state_dir: Path) -> Optional[tuple[Path, str]]:
    """单实例独占锁:拿到返回 (锁路径, token);已有存活管家返回 None。

    - O_CREAT|O_EXCL 原子创建,内容记 PID + token;
    - 锁已存在时读 PID:存活 → 认定已有管家,放弃本次启动;
      确认死亡 → 删旧锁重试一次(F4 孤儿管家残留自愈)。
    - 无法判断(PID None/权限问题)保守放弃,绝不并发 serve。
    """
    path = _instance_lock_path(state_dir)
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
    token = f"pid={os.getpid()} token={uuid.uuid4().hex}"
    for _ in (1, 2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(token + "\n")
            return path, token
        except FileExistsError:
            # 锁内容为纯文本 pid=... token=...,单独解析
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                return None
            import re as _re
            match = _re.search(r"\bpid=(\d+)", raw)
            holder_pid = int(match.group(1)) if match else None
            if holder_pid is not None:
                from runtime.process_identity import pid_alive
                # 同 PID 或确认存活/无法判断都视为管家仍在,不抢占;
                # 只有确认死亡(或锁内容无有效 PID)才回收。
                if holder_pid == os.getpid() or pid_alive(holder_pid) is not False:
                    return None
            with contextlib.suppress(OSError):
                path.unlink()
            continue
        except OSError:
            return None
    return None


def _release_instance_lock(lock: Optional[tuple[Path, str]]) -> None:
    """仅当锁内容仍是自己写入的 token 时才释放,避免误删他人锁。"""
    if lock is None:
        return
    path, token = lock
    with contextlib.suppress(OSError):
        if token in path.read_text(encoding="utf-8"):
            path.unlink()


def _archive_request(req_path: Path, processed_dir: Path) -> None:
    """把已处理请求移入归档目录,避免被下一轮/新进程重复执行。

    同名冲突时加进程号后缀,保证不覆盖保留旧审计记录;任何失败都保守地
    留在原处(由 done 集合保证本进程不重复处理)。
    """
    with contextlib.suppress(OSError):
        processed_dir.mkdir(parents=True, exist_ok=True)
        target = processed_dir / req_path.name
        if target.exists():
            target = processed_dir / f"{req_path.stem}.{os.getpid()}{req_path.suffix}"
        os.replace(str(req_path), str(target))


class SessionBackend:
    """后端协议（测试可注入 fake；生产对接 MC WebTopicSession）。"""

    def start(self, *, session_id: str, platform_chain: tuple[str, ...],
              headless: bool, cdp_port: int, save_root: str) -> dict[str, Any]:
        raise NotImplementedError

    def health(self, *, session_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def open_tabs(self, *, session_id: str, platforms: list[str],
                  urls: Optional[dict[str, str]] = None) -> dict[str, Any]:
        raise NotImplementedError

    def verify_login(self, *, session_id: str, platform: str,
                     interactive: bool) -> dict[str, Any]:
        raise NotImplementedError

    def close(self, *, session_id: str) -> None:
        raise NotImplementedError


class FakeBackend(SessionBackend):
    """内存后端：证明生命周期/幂等/PID token 契约，不启动真实浏览器。"""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.launch_count = 0

    def start(self, *, session_id, platform_chain, headless, cdp_port, save_root):
        self.launch_count += 1
        self.sessions[session_id] = {
            "pid": os.getpid(),
            "platforms": list(platform_chain),
            "tabs": {},
            "closed": False,
        }
        return {
            "state": STATE_READY,
            "browser_pid": os.getpid(),
            "profile_id": _short_id(save_root),
            "launch_count": self.launch_count,
        }

    def health(self, *, session_id):
        s = self.sessions.get(session_id)
        alive = bool(s and not s["closed"])
        return {
            "state": "active" if alive else "lost",
            "process_alive": alive,
            "cdp_connected": alive,
            "browser_context_usable": alive,
        }

    def open_tabs(self, *, session_id, platforms, urls=None):
        s = self.sessions.get(session_id)
        if not s or s["closed"]:
            return {"ok": False, "error": ERR_SESSION_NOT_FOUND}
        for p in platforms:
            s["tabs"][p] = {"ready": True, "url": f"https://example.invalid/{p}"}
        return {"ok": True, "platforms": {p: s["tabs"][p] for p in platforms}}

    def verify_login(self, *, session_id, platform, interactive):
        s = self.sessions.get(session_id)
        if not s or s["closed"]:
            return {"state": "CHECK_ERROR", "message": ERR_SESSION_NOT_FOUND}
        return {
            "state": s["tabs"].get(platform, {}).get("state", "LOGGED_IN"),
            "login_attempted": bool(interactive),
            "message": "fake verify",
        }

    def close(self, *, session_id):
        s = self.sessions.get(session_id)
        if s is not None:
            s["closed"] = True


class SessionSupervisor:
    """会话注册表 + 状态机（进程内；由 serve() 在独立进程中持有）。"""

    def __init__(self, *, state_dir: Path, backend: SessionBackend,
                 session_ttl_s: int = 1800) -> None:
        self.state_dir = Path(state_dir)
        self.registry_path = self.state_dir / "registry.json"
        self.backend = backend
        self.session_ttl_s = int(session_ttl_s)
        # 进程身份：PID + 随机 token；worker 只凭 PID 不足以复用会话。
        self.owner_pid = os.getpid()
        self.identity_token = secrets.token_hex(16)
        self._registry: dict[str, dict[str, Any]] = self._load_registry()
        # Rev.2:持久化 gate manifest(session 之外独立文件,跨 worker 重放稳定)
        self.manifests_path = self.state_dir / "gate_manifests.json"
        self._manifests: dict[str, dict[str, Any]] = self._load_manifests()

    # ---- gate manifest 持久化(第14期 Rev.2 §4.3) ----
    def _load_manifests(self) -> dict[str, dict[str, Any]]:
        data = _read_json(self.manifests_path)
        if isinstance(data, dict) and isinstance(data.get("manifests"), dict):
            return data["manifests"]
        return {}

    def _persist_manifests(self) -> None:
        _atomic_write(
            self.manifests_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "manifests": self._manifests,
            },
        )

    @staticmethod
    def _manifest_key(thread_id: str, gate_id: str, workflow_attempt_id: str) -> str:
        return f"{thread_id}::{gate_id}::{workflow_attempt_id}"

    def get_or_create_gate_manifest(
        self, *, thread_id: str, gate_id: str, workflow_attempt_id: str,
        platform_chain: list[str], mode: str, max_attempts: int, reentry_max: int,
    ) -> dict[str, Any]:
        """按 thread/gate/attempt 幂等取回 manifest;不存在则创建(安全随机 nonce)。

        首次执行由调用方传入 preflight 通过 ``update_gate_manifest`` 落盘;
        重放时直接复用同一份 nonce/preflight/session_ref,禁止重跑预检。
        """
        key = self._manifest_key(thread_id, gate_id, workflow_attempt_id)
        rec = self._manifests.get(key)
        if isinstance(rec, dict):
            return {"ok": True, "created": False, "manifest": dict(rec)}
        now = _utc_now()
        rec = {
            "schema_version": GATE_MANIFEST_SCHEMA_VERSION,
            "gate_id": gate_id,
            "thread_id": thread_id,
            "workflow_attempt_id": workflow_attempt_id,
            "mode": mode,
            "phase": "new",
            "verdict": "pending",
            "reason_code": "",
            "gate_nonce": secrets.token_urlsafe(24),  # 安全随机,非时间戳
            "attempt_no": 0,
            "max_attempts": int(max_attempts),
            "reentry_count": 0,
            "reentry_max": int(reentry_max),
            "platform_chain": list(platform_chain),
            "platform_chain_hash": hashlib.sha256(
                ",".join(platform_chain).encode("utf-8")
            ).hexdigest()[:16],
            "session_ref": "",
            "preflight": {},
            "created_at": now,
            "updated_at": now,
            "expires_at": None,
        }
        self._manifests[key] = rec
        self._persist_manifests()
        return {"ok": True, "created": True, "manifest": dict(rec)}

    def _resolve_manifest(
        self, *, thread_id: str, gate_id: str, workflow_attempt_id: str
    ) -> tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        key = self._manifest_key(thread_id, gate_id, workflow_attempt_id)
        rec = self._manifests.get(key)
        if not isinstance(rec, dict):
            return key, None, self._err(ERR_GATE_MANIFEST_NOT_FOUND)
        return key, rec, None

    def update_gate_manifest(
        self, *, thread_id: str, gate_id: str, workflow_attempt_id: str,
        expected_nonce: str, patch: dict[str, Any],
    ) -> dict[str, Any]:
        """compare-and-swap:仅当 expected_nonce 与当前 nonce 一致才写 patch。

        旧 nonce 不能覆盖新状态(并发提交/重放陈旧写入防护)。
        """
        key, rec, err = self._resolve_manifest(
            thread_id=thread_id, gate_id=gate_id, workflow_attempt_id=workflow_attempt_id
        )
        if err is not None:
            return err
        if str(rec.get("gate_nonce")) != str(expected_nonce):
            return self._err(ERR_GATE_NONCE_STALE)
        allowed = {
            "phase", "verdict", "reason_code", "attempt_no", "max_attempts",
            "reentry_count", "reentry_max", "session_ref", "preflight",
            "expires_at", "checked_at", "available_actions", "blocker_platforms",
            "required_platforms", "platform_urls",
            # 关卡确认窗口的展示补充:失败原因一句话、登录页是否已自动打开
            "failure_detail", "pages_opened",
            # P0-09:checklist schema 版本与勾选项(新任务 v2 写空数组)
            "checklist_schema_version", "checklist_items",
        }
        for k, v in dict(patch or {}).items():
            if k in allowed:
                rec[k] = v
        rec["updated_at"] = _utc_now()
        self._manifests[key] = rec
        self._persist_manifests()
        return {"ok": True, "manifest": dict(rec)}

    def rotate_gate_nonce(
        self, *, thread_id: str, gate_id: str, workflow_attempt_id: str,
        expected_nonce: str, attempt_no: int | None = None,
    ) -> dict[str, Any]:
        """轮换 nonce(新一轮 interrupt 前调用),可选同步 attempt_no。"""
        key, rec, err = self._resolve_manifest(
            thread_id=thread_id, gate_id=gate_id, workflow_attempt_id=workflow_attempt_id
        )
        if err is not None:
            return err
        if str(rec.get("gate_nonce")) != str(expected_nonce):
            return self._err(ERR_GATE_NONCE_STALE)
        rec["gate_nonce"] = secrets.token_urlsafe(24)
        if attempt_no is not None:
            rec["attempt_no"] = int(attempt_no)
        rec["updated_at"] = _utc_now()
        self._manifests[key] = rec
        self._persist_manifests()
        return {"ok": True, "manifest": dict(rec), "gate_nonce": rec["gate_nonce"]}

    def mark_gate_terminal(
        self, *, thread_id: str, gate_id: str, workflow_attempt_id: str,
        expected_nonce: str, verdict: str, phase: str,
    ) -> dict[str, Any]:
        """标记 gate 终态(pass/cancelled/configuration_error)。"""
        return self.update_gate_manifest(
            thread_id=thread_id, gate_id=gate_id,
            workflow_attempt_id=workflow_attempt_id,
            expected_nonce=expected_nonce,
            patch={"verdict": verdict, "phase": phase},
        )

    # ---- 注册表持久化 ----
    def _load_registry(self) -> dict[str, dict[str, Any]]:
        data = _read_json(self.registry_path)
        if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
            return data["sessions"]
        return {}

    def _persist(self) -> None:
        _atomic_write(
            self.registry_path,
            {
                "protocol_version": PROTOCOL_VERSION,
                "owner_pid": self.owner_pid,
                "owner_token_digest": _short_id(self.identity_token),
                "sessions": self._registry,
            },
        )

    @staticmethod
    def _key(thread_id: str, gate_id: str) -> str:
        return f"{thread_id}::{gate_id}"

    def _expire_if_due(self, rec: dict[str, Any]) -> dict[str, Any]:
        if rec["state"] not in ACTIVE_STATES:
            return rec
        try:
            due = _dt_parse(rec["expires_at"]) <= time.time()
        except (KeyError, ValueError, TypeError):
            due = False
        if due:
            rec["state"] = STATE_EXPIRED
            rec["last_error"] = ERR_EXPIRED
            self._persist()
        return rec

    # ---- 协议方法 ----
    def ping(self) -> dict[str, Any]:
        """存活探测：worker 重启后据此判定 supervisor 是否仍在。"""
        return {
            "ok": True,
            "pong": True,
            "supervisor_pid": self.owner_pid,
            "identity_token_digest": _short_id(self.identity_token),
        }

    def create_or_get(self, *, thread_id: str, gate_id: str,
                      platform_chain: list[str], headless: bool,
                      cdp_port: int, save_root: str,
                      identity_token: Optional[str] = None,
                      allow_rebuild: bool = False) -> dict[str, Any]:
        key = self._key(thread_id, gate_id)
        rec = self._registry.get(key)
        if rec is not None:
            rec = self._expire_if_due(rec)
            if rec["state"] in ACTIVE_STATES and rec.get("process_alive"):
                # 幂等命中：只有 token 校验通过才复用；token 错误一律拒绝，
                # 不启动第二个浏览器（fail-closed，不静默新建）。
                if identity_token is not None and identity_token != rec["identity_token"]:
                    return self._err(ERR_INVALID_TOKEN)
                return {
                    "ok": True,
                    "session_id": rec["session_id"],
                    "reused": True,
                    "launch_count": rec["launch_count"],
                    "state": rec["state"],
                    "identity_token": rec["identity_token"],  # 重连/幂等都返回，便于 worker 重建句柄
                    "profile_id": rec["profile_id"],
                    "browser_pid": rec["browser_pid"],
                }
            if rec["state"] == STATE_CLOSED and not allow_rebuild:
                # 明确关闭后默认不允许同 key 自动重建（避免绕过人工/TTL 规则）。
                # 人工显式点"重启登录会话"时 allow_rebuild=True,允许重建。
                return self._err(ERR_PROFILE_OCCUPIED)

        # 单一 session_id 生成点：backend 与注册表必须持有同一个 id，
        # 否则健康检查查不到会话（Phase 2 集成测试实测发现并修复）。
        session_id = f"{thread_id}-{gate_id}-{uuid.uuid4().hex[:8]}"
        try:
            started = self.backend.start(
                session_id=session_id,
                platform_chain=tuple(platform_chain),
                headless=bool(headless),
                cdp_port=int(cdp_port),
                save_root=str(save_root),
            )
        except Exception as exc:  # noqa: BLE001  后端异常统一结构化
            return self._err(ERR_BACKEND_FAILED, message=f"{type(exc).__name__}")
        if not isinstance(started, dict) or started.get("ok") is False:
            # P0-04:启动失败/未通过健康探测 —— 绝不登记 ready/process_alive=true,
            # 但要留下 unavailable 记录 + 结构化失败原因,供 UI 与诊断读取。
            failure = dict(started) if isinstance(started, dict) else {}
            code = str(failure.get("failure_code") or "")
            if failure.get("lock_busy") or code == "SESSION_LOCK_BUSY":
                err_code = ERR_SESSION_BUSY
            elif failure.get("cdp_lock_busy") or code == "CDP_LOCK_BUSY":
                err_code = ERR_CDP_BUSY
            else:
                err_code = str(failure.get("error") or ERR_BACKEND_FAILED)
            diag = {
                k: failure.get(k)
                for k in (
                    "failure_category",
                    "failure_code",
                    "phase",
                    "returncode",
                    "stderr_tail",
                    "cdp_port",
                    "lock_busy",
                    "cdp_lock_busy",
                    "health",
                )
                if failure.get(k) not in (None, "", [], {})
            }
            self._registry[key] = {
                "schema_version": 1,
                "session_id": session_id,
                "thread_id": thread_id,
                "gate_id": gate_id,
                "state": STATE_UNAVAILABLE,
                "platform_chain": list(platform_chain),
                "profile_id": _short_id(save_root),
                "browser_pid": 0,
                "process_alive": False,
                "launch_count": 1,
                "identity_token": "",
                "owner_pid": self.owner_pid,
                "created_at": _utc_now(),
                "expires_at": None,
                "last_error": str(err_code)[:120],
                "failure": diag,
            }
            self._persist()
            return self._err(
                err_code,
                message=str(failure.get("message") or "session backend not ready"),
                **diag,
            )
        # 后端若显式返回 session_id，以注册表生成为准，避免两者不一致。
        rec = {
            "schema_version": 1,
            "session_id": session_id,
            "thread_id": thread_id,
            "gate_id": gate_id,
            "state": STATE_READY,
            "platform_chain": list(platform_chain),
            "profile_id": _short_id(started.get("profile_id", save_root)),
            "browser_pid": int(started.get("browser_pid", 0)),
            "process_alive": True,
            "launch_count": int(started.get("launch_count", 1)),
            "identity_token": secrets.token_hex(16),
            "owner_pid": self.owner_pid,
            "created_at": _utc_now(),
            "expires_at": _dt_now_plus(self.session_ttl_s),
            "last_error": "",
        }
        self._registry[key] = rec
        self._persist()
        return {
            "ok": True,
            "session_id": session_id,
            "reused": False,
            "launch_count": rec["launch_count"],
            "state": rec["state"],
            "profile_id": rec["profile_id"],
            "browser_pid": rec["browser_pid"],
            "identity_token": rec["identity_token"],
        }

    def _resolve(self, *, thread_id: str, gate_id: str,
                 session_id: str, identity_token: Optional[str]) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        key = self._key(thread_id, gate_id)
        rec = self._registry.get(key)
        if rec is None:
            return None, self._err(ERR_SESSION_NOT_FOUND)
        rec = self._expire_if_due(rec)
        if rec["session_id"] != session_id:
            return None, self._err(ERR_SESSION_NOT_FOUND)
        if identity_token is not None and identity_token != rec["identity_token"]:
            return None, self._err(ERR_INVALID_TOKEN)
        if rec["state"] in (STATE_EXPIRED, STATE_UNAVAILABLE, STATE_CLOSED):
            code = (
                ERR_EXPIRED if rec["state"] == STATE_EXPIRED
                else str(rec.get("last_error") or ERR_PROFILE_OCCUPIED)
            )
            return None, self._err(
                code,
                message=str(rec.get("last_error") or ""),
                **(rec.get("failure") or {}),
            )
        health = self.backend.health(session_id=session_id)
        problems: list[str] = []
        if not health.get("process_alive"):
            problems.append("process_alive=false")
        if health.get("ipc_ok") is False:
            problems.append("ipc_ok=false")
        if health.get("cdp_connected") is False:
            problems.append("cdp_connected=false")
        if health.get("browser_context_usable") is False:
            problems.append("browser_context_usable=false")
        if problems:
            rec["process_alive"] = False
            rec["state"] = STATE_UNAVAILABLE
            rec["last_error"] = str(
                health.get("failure_code") or ERR_BACKEND_FAILED
            )[:120]
            rec["failure"] = {
                k: health.get(k)
                for k in (
                    "failure_category",
                    "failure_code",
                    "phase",
                    "returncode",
                    "stderr_tail",
                )
                if health.get(k) not in (None, "", [], {})
            }
            self._persist()
            return None, self._err(
                ERR_BACKEND_FAILED,
                message=";" .join(problems),
                **rec["failure"],
            )
        return rec, None

    def open_platform_tabs(self, *, thread_id, gate_id, session_id,
                           identity_token, platforms,
                           urls: Optional[dict[str, str]] = None) -> dict[str, Any]:
        _, err = self._resolve(thread_id=thread_id, gate_id=gate_id,
                               session_id=session_id, identity_token=identity_token)
        if err is not None:
            return err
        # urls 由调用方给(平台登录页事实源在节点侧);旧测试替身不认识该参数,缺省不传
        extra = {"urls": dict(urls)} if urls else {}
        result = self.backend.open_tabs(
            session_id=session_id, platforms=list(platforms), **extra
        )
        if not result.get("ok", True):
            return self._err(ERR_BACKEND_FAILED, message=str(result.get("error", "")))
        return {"ok": True, "platforms": result.get("platforms", {})}

    def health(self, *, thread_id, gate_id, session_id,
               identity_token) -> dict[str, Any]:
        rec, err = self._resolve(thread_id=thread_id, gate_id=gate_id,
                                 session_id=session_id, identity_token=identity_token)
        if err is not None:
            return err
        h = self.backend.health(session_id=session_id)
        return {
            "ok": True,
            "state": rec["state"],
            "session_health": h,
            "launch_count": rec["launch_count"],
        }

    def verify_login(self, *, thread_id, gate_id, session_id, identity_token,
                     platform, interactive=False) -> dict[str, Any]:
        rec, err = self._resolve(thread_id=thread_id, gate_id=gate_id,
                                 session_id=session_id, identity_token=identity_token)
        if err is not None:
            return err
        result = self.backend.verify_login(
            session_id=session_id, platform=str(platform), interactive=bool(interactive)
        )
        return {
            "ok": True,
            "state": str(result.get("state", "CHECK_ERROR")),
            "login_attempted": bool(result.get("login_attempted")),
            "message": str(result.get("message", ""))[:500],
        }

    def mark_state(self, *, thread_id, gate_id, session_id, identity_token,
                   state: str) -> dict[str, Any]:
        rec, err = self._resolve(thread_id=thread_id, gate_id=gate_id,
                                 session_id=session_id, identity_token=identity_token)
        if err is not None:
            return err
        if state not in (STATE_WAITING, STATE_VERIFIED, STATE_READY):
            return self._err(ERR_UNKNOWN_COMMAND, message=f"invalid state {state}")
        rec["state"] = state
        self._persist()
        return {"ok": True, "state": state}

    def close(self, *, thread_id, gate_id, session_id,
              identity_token, reason: str = "") -> dict[str, Any]:
        key = self._key(thread_id, gate_id)
        rec = self._registry.get(key)
        if rec is None:
            return {"ok": True, "closed": True, "note": "absent"}
        if identity_token is not None and identity_token != rec["identity_token"]:
            return self._err(ERR_INVALID_TOKEN)
        self.backend.close(session_id=session_id)
        rec["state"] = STATE_CLOSED
        rec["process_alive"] = False
        rec["last_error"] = str(reason)[:200]
        self._persist()
        return {"ok": True, "closed": True}

    @staticmethod
    def _err(code: str, *, message: str = "", **extra: Any) -> dict[str, Any]:
        payload = {"ok": False, "error": code, "message": message[:300]}
        # P0-04:失败诊断(失败码/阶段/returncode/脱敏 stderr)随错误一起透传,
        # 前端可区分"锁被占用"与"账号未登录";不写入 Cookie/token/Profile 路径。
        payload.update({k: v for k, v in extra.items() if v not in (None, "", [], {})})
        return payload


def _dt_now_plus(seconds: int) -> str:
    import datetime as _dt

    return (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=seconds)).isoformat()


def _dt_parse(value: str) -> float:
    import datetime as _dt

    return _dt.datetime.fromisoformat(value).timestamp()


# ---------------------------------------------------------------------------
# 文件 mailbox IPC（进程无关；worker 重启后重新创建 client 即可 attach）
# ---------------------------------------------------------------------------
class SupervisorClient:
    def __init__(self, mailbox_dir: Path, *, timeout_s: float = 30.0,
                 command_timeouts: Optional[Mapping[str, float]] = None) -> None:
        self.mailbox_dir = Path(mailbox_dir)
        self.req_dir = self.mailbox_dir / "requests"
        self.resp_dir = self.mailbox_dir / "responses"
        self.timeout_s = float(timeout_s)
        self.command_timeouts = {
            str(k): float(v) for k, v in (command_timeouts or {}).items()
        }

    def _write_request(self, command: str, payload: dict[str, Any]) -> str:
        self.req_dir.mkdir(parents=True, exist_ok=True)
        self.resp_dir.mkdir(parents=True, exist_ok=True)
        request_id = uuid.uuid4().hex
        _atomic_write(self.req_dir / f"{request_id}.json", {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "command": command,
            "payload": payload,
        })
        return request_id

    def _wait_response(self, request_id: str, timeout: float) -> dict[str, Any]:
        resp_path = self.resp_dir / f"{request_id}.json"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = _read_json(resp_path)
            if data is not None:
                return data
            time.sleep(0.02)
        return {"ok": False, "error": "IPC_TIMEOUT"}

    def call(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        timeout = float(self.command_timeouts.get(command, self.timeout_s))
        if timeout > self.timeout_s:
            # 长耗时命令先探活:管家已死时立即失败,不白等几分钟(ping 自身不递归)
            if not self.call("ping", {}).get("ok"):
                return {"ok": False, "error": ERR_SUPERVISOR_UNREACHABLE}
        request_id = self._write_request(command, payload)
        return self._wait_response(request_id, timeout)


_DISPATCH: dict[str, str] = {
    "ping": "ping",
    "create_or_get": "create_or_get",
    "open_platform_tabs": "open_platform_tabs",
    "health": "health",
    "verify_login": "verify_login",
    "mark_state": "mark_state",
    "close": "close",
    # Rev.2 gate manifest CAS API
    "get_or_create_gate_manifest": "get_or_create_gate_manifest",
    "update_gate_manifest": "update_gate_manifest",
    "rotate_gate_nonce": "rotate_gate_nonce",
    "mark_gate_terminal": "mark_gate_terminal",
}


def _request_age_s(req_path: Path) -> float:
    """请求文件自写入起经过的秒数;取不到 stat 按 0(保守不丢弃)。"""
    try:
        return max(0.0, time.time() - req_path.stat().st_mtime)
    except OSError:
        return 0.0


def _ping_watchdog(
    *,
    req_dir: Path,
    resp_dir: Path,
    processed_dir: Path,
    supervisor: "SessionSupervisor",
    main_busy: threading.Event,
    stop_evt: threading.Event,
) -> None:
    """主循环被长耗时命令(会话启动/登录复核)占住时,代为应答 ping。

    管家是单线程的:``create_or_get`` 最长可阻塞 420 秒,期间 ``ensure_supervisor``
    的 ping 探测得不到应答,调用方会误判管家已死。ping 是只读命令,可安全地由
    旁路线程应答;非 ping 请求一律留给主循环(状态机不是线程安全的)。
    """
    answered: set[str] = set()
    while not stop_evt.wait(0.2):
        if not main_busy.is_set():
            answered.clear()
            continue
        for req_path in sorted(req_dir.glob("*.json")):
            if stop_evt.is_set():
                return
            request_id = req_path.stem
            if request_id in answered:
                continue
            stale = _request_age_s(req_path) > REQUEST_TTL_S
            req = None if stale else _read_json(req_path)
            if req is not None and str(req.get("command") or "") != "ping":
                continue
            if not stale:
                _atomic_write(resp_dir / f"{request_id}.json", {
                    "protocol_version": PROTOCOL_VERSION,
                    "request_id": request_id,
                    **supervisor.ping(),
                })
            _archive_request(req_path, processed_dir)
            answered.add(request_id)


def serve_forever(*, mailbox_dir: Path, state_dir: Path, backend: SessionBackend,
                  session_ttl_s: int = 1800, max_iterations: Optional[int] = None,
                  stop_file: Optional[Path] = None) -> None:
    """独立进程主循环：扫描 requests → 调用 supervisor → 写 responses。

    F4:同名 state_dir 只允许一个存活 serve 实例;已有管家时本进程直接退出,
    杜绝"两个管家各持一份内存状态轮流覆盖文件"。
    """
    mailbox_dir = Path(mailbox_dir)
    state_dir = Path(state_dir)
    req_dir = mailbox_dir / "requests"
    resp_dir = mailbox_dir / "responses"
    req_dir.mkdir(parents=True, exist_ok=True)
    resp_dir.mkdir(parents=True, exist_ok=True)
    instance_lock = _acquire_instance_lock(state_dir)
    if instance_lock is None:
        return  # 已有存活管家:不启动第二个 serve
    stop_evt = threading.Event()  # finally 要用:必须在 try 之前定义
    try:
        supervisor = SessionSupervisor(
            state_dir=state_dir, backend=backend, session_ttl_s=session_ttl_s
        )
        # F3 修复:请求处理后从 requests/ 移走(归档到 processed/),新管家启动时
        # 只看到"尚未处理"的请求,不再重放几天前的 create_or_get 等副作用操作。
        # 归档保留审计轨迹,不直接删除;_read_json 损坏的文件也移走避免永久卡循环。
        processed_dir = req_dir / "processed"
        with contextlib.suppress(OSError):
            processed_dir.mkdir(parents=True, exist_ok=True)
        # ping 看门狗:主循环忙于长耗时命令时保证存活探测仍有人应答
        main_busy = threading.Event()
        threading.Thread(
            target=_ping_watchdog,
            kwargs=dict(req_dir=req_dir, resp_dir=resp_dir, processed_dir=processed_dir,
                        supervisor=supervisor, main_busy=main_busy, stop_evt=stop_evt),
            daemon=True, name="supervisor-ping-watchdog",
        ).start()
        done: set[str] = set()
        iteration = 0
        while True:
            iteration += 1
            if max_iterations is not None and iteration > max_iterations:
                return
            if stop_file is not None and stop_file.exists():
                return
            for req_path in sorted(req_dir.glob("*.json")):
                request_id = req_path.stem
                if request_id in done:
                    continue
                # "忙"标记覆盖单个请求的整个处理过程(含归档):启动时一口气归档上千个
                # 历史请求的那几秒,同样由看门狗代答 ping
                main_busy.set()
                try:
                    # F3 存量:归档机制上线前遗留的历史请求。调用方早已超时放弃,
                    # 只归档不执行 —— 否则新管家会替早已结束的线程启动浏览器并占住
                    # 单会话锁。
                    if _request_age_s(req_path) > REQUEST_TTL_S:
                        _archive_request(req_path, processed_dir)
                        done.add(request_id)
                        continue
                    req = _read_json(req_path)
                    if req is None:
                        _archive_request(req_path, processed_dir)
                        done.add(request_id)
                        continue
                    command = str(req.get("command") or "")
                    payload = req.get("payload") if isinstance(req.get("payload"), dict) else {}
                    method = _DISPATCH.get(command)
                    if method is None:
                        response = SessionSupervisor._err(ERR_UNKNOWN_COMMAND, message=command)
                    else:
                        try:
                            response = getattr(supervisor, method)(**payload)
                        except TypeError as exc:
                            response = SessionSupervisor._err(ERR_UNKNOWN_COMMAND, message=str(exc)[:200])
                        except Exception as exc:  # noqa: BLE001
                            response = SessionSupervisor._err(ERR_BACKEND_FAILED, message=type(exc).__name__)
                    try:
                        _atomic_write(resp_dir / f"{request_id}.json", {
                            "protocol_version": PROTOCOL_VERSION,
                            "request_id": request_id,
                            **response,
                        })
                    except OSError:
                        # 响应写不出(磁盘/占用):丢弃该请求,绝不让管家退出,
                        # 也不留着重放有副作用的命令;调用方按 IPC 超时归一化。
                        pass
                    # 先写响应再归档请求:调用方凭 response 文件取结果,请求移走不影响它。
                    _archive_request(req_path, processed_dir)
                    done.add(request_id)
                finally:
                    main_busy.clear()
            time.sleep(0.02)
    finally:
        stop_evt.set()
        _release_instance_lock(instance_lock)


def ensure_supervisor(*, mailbox_dir: Path, state_dir: Path,
                      timeout_s: float = 15.0) -> SupervisorClient:
    """按需启动 supervisor 独立进程并返回 client（幂等：已存活则直接复用）。

    关键：supervisor 以脱离进程组方式启动（Windows DETACHED_PROCESS），
    生命周期不绑定调用它的 worker；worker 重启后再次调用本函数时，ping 命中
    现有 supervisor 直接返回，不再启动第二个进程。
    """
    import subprocess

    mailbox_dir = Path(mailbox_dir)
    state_dir = Path(state_dir)
    client = SupervisorClient(
        mailbox_dir, timeout_s=min(timeout_s, 5.0),
        command_timeouts=PRODUCTION_COMMAND_TIMEOUTS,
    )
    pong = client.call("ping", {})
    if pong.get("ok") and pong.get("pong"):
        return client  # 已存活，绝不重复启动

    mailbox_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    # F4:ping 5 秒无应答 ≠ 管家已死。管家可能正卡在最长 420 秒的会话启动里,
    # 单线程无暇回 ping。此时若实例锁的持有者仍存活,绝不 Popen 第二个管家,
    # 而是继续等待;否则第二个管家会重放请求并覆盖状态(F3/F4 事故链)。
    lock_path = _instance_lock_path(state_dir)
    if lock_path.exists():
        import re as _re
        from runtime.process_identity import pid_alive
        try:
            raw = lock_path.read_text(encoding="utf-8")
        except OSError:
            raw = ""
        match = _re.search(r"\bpid=(\d+)", raw)
        holder = int(match.group(1)) if match else None
        if holder is not None and holder != os.getpid():
            alive = pid_alive(holder)
            if alive is not False:  # 存活或无法判断:保守认定管家仍在,不重复启动
                busy_deadline = time.monotonic() + max(timeout_s, 30.0)
                while time.monotonic() < busy_deadline:
                    pong = client.call("ping", {})
                    if pong.get("ok") and pong.get("pong"):
                        return client
                    time.sleep(0.2)
                # 管家仍忙:返回 client,让上层请求按 IPC 超时归一化,由关卡挂起等人
                return client

    cmd = [
        sys.executable, "-m", "login_gate.session_supervisor", "serve",
        "--mailbox-dir", str(mailbox_dir),
        "--state-dir", str(state_dir),
    ]
    # 管家输出落盘:此前 stdout/stderr 直接丢弃,两起事故里管家的死因都无从查证。
    # 打不开日志时退回丢弃,不因日志问题影响启动。
    log_fh = None
    with contextlib.suppress(OSError):
        log_path = state_dir.parent / "logs" / "supervisor.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("ab")
    kwargs: dict[str, Any] = {
        "cwd": str(Path(__file__).resolve().parents[1]),
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh if log_fh is not None else subprocess.DEVNULL,
        "stderr": subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    else:  # pragma: no cover - POSIX 分支
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    finally:
        if log_fh is not None:
            log_fh.close()

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        pong = client.call("ping", {})
        if pong.get("ok") and pong.get("pong"):
            return client
        time.sleep(0.1)
    raise RuntimeError("supervisor 启动后 ping 超时")


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Login session supervisor")
    parser.add_argument("command", choices=("serve",))
    parser.add_argument("--mailbox-dir", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--session-ttl-s", type=int, default=1800)
    parser.add_argument("--max-iterations", type=int, default=None,
                        help="测试用：处理完指定轮次后退出")
    args = parser.parse_args(argv)

    # 生产后端延迟 import：外部 MC 未安装时仍可用 FakeBackend 跑生命周期测试。
    print(
        f"[supervisor] serve starting pid={os.getpid()} "
        f"mailbox={args.mailbox_dir}",
        flush=True,
    )
    backend = _build_production_backend()
    serve_forever(
        mailbox_dir=Path(args.mailbox_dir),
        state_dir=Path(args.state_dir),
        backend=backend,
        session_ttl_s=args.session_ttl_s,
        max_iterations=args.max_iterations,
    )
    return 0


def _build_production_backend() -> SessionBackend:
    """生产后端：对接外部 MC WebTopicSession（Phase 3 已接入）。

    用环境变量 ``AVE_LOGIN_SUPERVISOR_BACKEND=fake`` 可在无浏览器环境测试。
    默认生产走真实 MC 后端；该对象在 supervisor 常驻进程内持有，浏览器
    ParentWatch 监控的是 supervisor PID，从而跨 worker/drive 重启存活。
    """
    import os

    if os.environ.get("AVE_LOGIN_SUPERVISOR_BACKEND", "").strip().lower() == "fake":
        return FakeBackend()
    from login_gate.mc_backend import build_production_backend

    return build_production_backend()


if __name__ == "__main__":
    raise SystemExit(_main())
