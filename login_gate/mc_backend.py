"""生产后端：把 MCWebTopicSession 接入 login session supervisor（第14期 Phase 3）。

核心洞察：MCWebTopicSession 在**哪个进程内构造**，其 web_topic_session.py 子进程的
``--parent-pid`` 就是那个进程（mediacrawler_client._start 传 os.getpid()）。
只要 supervisor 常驻进程持有该对象，浏览器 ParentWatch 监控的就是 supervisor
而非短生命周期的 worker —— 这正是跨 interrupt()/drive 重启存活的关键。

后端协议见 session_supervisor.SessionBackend；这里只做适配，不改变 MC 适配器语义。
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional

from login_gate.session_supervisor import (
    STATE_READY,
    STATE_UNAVAILABLE,
    SessionBackend,
    _short_id,
)

#: 后端启动失败的稳定错误码（supervisor 据此映射为 SESSION_BACKEND_FAILED 等）
BACKEND_FAILED = "SESSION_BACKEND_FAILED"

#: 锁冲突失败码（原样透传，UI 显示"另一会话占用单浏览器资源"而非"账号未登录"）
LOCK_SESSION_BUSY = "SESSION_LOCK_BUSY"
LOCK_CDP_BUSY = "CDP_LOCK_BUSY"

#: health 中必须为真的字段（子进程存活 / IPC / CDP / Browser Context）
_HEALTH_REQUIRED_TRUTHY = ("process_alive", "ipc_ok", "cdp_connected", "browser_context_usable")


def _cdp_open_tab(port: int, url: str, *, timeout: float = 5.0) -> tuple[bool, str]:
    """经 DevTools HTTP 端点在会话浏览器里新开一个标签页,返回 (是否成功, 错误名)。

    Chromium 要求 ``PUT /json/new?<url>``(GET 已被拒绝);URL 原样跟在 ``?`` 后,
    不做百分号编码(端点按原文取地址)。只连回环且不走系统代理,与 MC 侧 CDP
    流量纪律一致。
    """
    import urllib.error
    import urllib.request

    target = f"http://127.0.0.1:{int(port)}/json/new?{url}"
    request = urllib.request.Request(target, method="PUT")
    request.add_header("Connection", "close")
    # ProxyHandler({}) : 127.0.0.1 流量绝不经 HTTP_PROXY 等系统代理
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 300, ""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, type(exc).__name__


class MediacrawlerSessionBackend(SessionBackend):
    """在 supervisor 进程内持有 MCWebTopicSession 实例（每 session_id 一个）。"""

    def __init__(self, *, project_root: str, save_root: str, cdp_port: int = 9222,
                 headless: bool = False, lock_dir: Optional[Path] = None,
                 session_factory: Any = None):
        self.project_root = str(project_root)
        self.save_root = str(save_root)
        self.cdp_port = int(cdp_port)
        self.headless = bool(headless)
        self.lock_dir = lock_dir
        # 注入点：测试传 fake 工厂，生产用真 MCWebTopicSession。
        self._factory = session_factory
        self._sessions: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _new_session(self, session_id: str, platform_chain: tuple[str, ...]) -> Any:
        if self._factory is not None:
            return self._factory(session_id=session_id, platform_chain=platform_chain)
        from storyline_capabilities.mediacrawler_client import MCWebTopicSession

        session = MCWebTopicSession(
            platform_chain=platform_chain,
            project_root=self.project_root,
            save_root=self.save_root,
            cdp_port=self.cdp_port,
            headless=self.headless,
            lock_dir=self.lock_dir,
        )
        # 让外部传入的 session_id 与注册表一致（MC 内部原本自建 uuid）。
        session.session_id = session_id
        return session

    def start(self, *, session_id, platform_chain, headless, cdp_port, save_root):
        with self._lock:
            if session_id in self._sessions:
                existing = self._sessions[session_id]
                failure = self._probe(existing)
                if failure is not None:
                    return failure
                summary = existing.summary() if hasattr(existing, "summary") else {}
                return {
                    "ok": True,
                    "state": STATE_READY,
                    "browser_pid": int(summary.get("browser_pid") or 0),
                    "profile_id": _short_id(str(save_root)),
                    "launch_count": int(summary.get("launch_count", 1)) or 1,
                }
            session = self._new_session(session_id, tuple(platform_chain))
            started = self._launch(session)
            if started is not None:
                # 启动失败:不登记 ready,返回结构化失败并释放已持有的会话/锁
                return started
            self._sessions[session_id] = session
            summary = session.summary() if hasattr(session, "summary") else {}
            return {
                "ok": True,
                "state": STATE_READY,
                "browser_pid": int(summary.get("browser_pid") or 0),
                "profile_id": _short_id(summary.get("profile_id") or str(save_root)),
                "launch_count": int(summary.get("launch_count") or 1),
            }

    # ---- P0-04:启动/健康契约 ------------------------------------------------
    def _launch(self, session: Any) -> Optional[dict[str, Any]]:
        """真正启动会话并做健康探测;成功返回 None,失败返回结构化失败载荷。

        ``MCWebTopicSession.__enter__`` 只返回自身,**不会**启动子进程;必须显式
        调用 ``_start()``(与 ``open_web_topic_session`` 同一纪律)。启动后立刻
        读 ``health()``/``summary()``,只有子进程存活 + IPC + CDP + Browser
        Context 都可用才允许返回 ready。
        """
        try:
            starter = getattr(session, "_start", None)
            if callable(starter):
                starter()
            else:  # 兼容测试替身(只有 __enter__ 契约)
                session.__enter__()
        except Exception as exc:  # noqa: BLE001  启动异常一律结构化失败
            payload = self._failure_payload(
                session,
                health={},
                reason=f"启动异常:{type(exc).__name__}",
                failure_code=type(exc).__name__,
            )
            self._dispose(session)
            return payload
        failure = self._probe(session)
        if failure is not None:
            self._dispose(session)
        return failure

    def _probe(self, session: Any) -> Optional[dict[str, Any]]:
        """健康探测:未就绪返回失败载荷(含脱敏诊断),就绪返回 None。

        硬条件:子进程存活 + IPC 可用 + 未处于 lost/failed/closed + 无启动错误。
        CDP/Browser Context 仅在会话自身给出了对应证据(``browser_ws_id`` /
        ``cdp_port`` / ``launch_count``)时参与判定,避免旧版 MC 的 ready 报文
        缺字段时把可用会话误判为失败。
        """
        health = session.health() if hasattr(session, "health") else {}
        if not isinstance(health, dict):
            health = {}
        summary = session.summary() if hasattr(session, "summary") else {}
        if not isinstance(summary, dict):
            summary = {}
        problems: list[str] = []
        if not bool(health.get("process_alive", False)):
            problems.append("process_alive=false")
        if not bool(health.get("ipc_ok", True)):
            problems.append("ipc_ok=false")
        state = str(health.get("state") or "")
        if state in ("lost", "failed", "closed"):
            problems.append(f"state={state}")
        if bool(summary.get("startup_error")):
            problems.append("startup_error")
        if health.get("cdp_connected") is False and (
            summary.get("browser_ws_id") or summary.get("cdp_port")
        ):
            problems.append("cdp_connected=false")
        if health.get("browser_context_usable") is False and bool(
            health.get("process_alive")
        ):
            problems.append("browser_context_usable=false")
        if not problems:
            return None
        return self._failure_payload(session, health=health, reasons=problems)

    def _failure_payload(
        self,
        session: Any,
        *,
        health: dict[str, Any],
        reasons: Optional[list[str]] = None,
        reason: str = "",
        failure_code: str = "",
    ) -> dict[str, Any]:
        summary = session.summary() if hasattr(session, "summary") else {}
        if not isinstance(summary, dict):
            summary = {}
        code = str(
            failure_code
            or summary.get("failure_code")
            or health.get("failure_code")
            or ""
        )
        category = str(summary.get("failure_category") or health.get("failure_category") or "")
        lock_busy = bool(summary.get("lock_busy")) or code == LOCK_SESSION_BUSY
        cdp_lock_busy = bool(summary.get("cdp_lock_busy")) or code == LOCK_CDP_BUSY
        if lock_busy:
            error = LOCK_SESSION_BUSY
        elif cdp_lock_busy:
            error = LOCK_CDP_BUSY
        else:
            error = BACKEND_FAILED
        message = reason or (
            "会话未就绪:" + ",".join(reasons or []) if reasons else "会话未就绪"
        )
        return {
            "ok": False,
            "state": STATE_UNAVAILABLE,
            "error": error,
            "message": message[:200],
            "failure_category": category[:40],
            "failure_code": code[:60],
            "phase": str(summary.get("phase") or health.get("phase") or "")[:40],
            "returncode": health.get("returncode", summary.get("returncode")),
            # stderr 已由 MC 客户端 _redact 脱敏并限长,不含 Cookie/token/Profile
            "stderr_tail": str(health.get("stderr_tail") or summary.get("stderr_tail") or "")[:1200],
            "cdp_port": int(self.cdp_port),
            "lock_busy": lock_busy,
            "cdp_lock_busy": cdp_lock_busy,
            "health": {
                key: health.get(key)
                for key in ("state", *_HEALTH_REQUIRED_TRUTHY, "loss")
            },
        }

    def _dispose(self, session: Any) -> None:
        """启动失败清理:关闭会话(释放 named lock / CDP lock),失败不掩盖。"""
        try:
            session.close() if hasattr(session, "close") else session.__exit__(None, None, None)
        except Exception:  # noqa: BLE001  清理失败由 summary.cleanup_failed 记录
            pass

    def health(self, *, session_id):
        session = self._sessions.get(session_id)
        if session is None:
            return {"state": "lost", "process_alive": False, "cdp_connected": False}
        h = session.health() if hasattr(session, "health") else {}
        state = str(h.get("state") or "active")
        alive = (
            bool(h.get("process_alive", True))
            and bool(h.get("ipc_ok", True))
            and bool(h.get("cdp_connected", True))
            and bool(h.get("browser_context_usable", True))
            and not bool(h.get("lost", False))
            and state in ("active", "")
        )
        return {
            "state": "active" if alive else "lost",
            "process_alive": alive,
            "ipc_ok": bool(h.get("ipc_ok", True)),
            "cdp_connected": bool(h.get("cdp_connected", True)),
            "browser_context_usable": bool(h.get("browser_context_usable", True)),
            # P0-04:失败原因随健康结果透传,supervisor 不再压成空 message
            "failure_category": str(h.get("failure_category") or "")[:40],
            "failure_code": str(h.get("failure_code") or "")[:60],
            "phase": str(h.get("phase") or "")[:40],
            "returncode": h.get("returncode"),
            "stderr_tail": str(h.get("stderr_tail") or "")[:1200],
        }

    def open_tabs(self, *, session_id, platforms, urls=None):
        """把各平台登录页开进任务专用浏览器窗口(人工登录入口)。

        经会话浏览器的 DevTools HTTP 端点新开标签页并保持打开,供人工登录;
        与 ``verify_login`` 是同一浏览器配置,所以人工登录的结果会被复核看到。
        开页失败(端口未监听/端点拒绝)只逐平台上报,不判定会话不可用 ——
        会话是否可用由 health/verify_login 证明,人工仍可在窗口里手动输入网址。
        """
        session = self._sessions.get(session_id)
        if session is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        summary = session.summary() if hasattr(session, "summary") else {}
        port = int((summary or {}).get("cdp_port") or self.cdp_port)
        result = {}
        for platform in platforms:
            url = str((urls or {}).get(platform) or "")
            opened, error = _cdp_open_tab(port, url) if url else (False, "NO_URL")
            result[platform] = {"ready": opened, "error": error}
        return {"ok": True, "platforms": result}

    def verify_login(self, *, session_id, platform, interactive):
        session = self._sessions.get(session_id)
        if session is None:
            return {"state": "CHECK_ERROR", "message": "SESSION_NOT_FOUND"}
        state, _err, message, diag = session.verify_login(
            platform=platform,
            timeout_seconds=120,
            interactive=bool(interactive),
        )
        return {
            "state": str(state),
            "login_attempted": bool(diag.get("login_attempted")),
            "message": str(message)[:500],
        }

    def close(self, *, session_id):
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return
        try:
            session.__exit__(None, None, None)
        except Exception:  # noqa: BLE001  关闭失败不抛，注册表已标 closed
            pass


def build_production_backend() -> SessionBackend:
    """生产后端工厂：从 config 读取 MC 安装/Profile 事实源。"""
    import config

    return MediacrawlerSessionBackend(
        project_root=config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT,
        save_root=str(Path(config.CONSOLE_OUTPUTS_ROOT) / ".login_supervisor" / "profile"),
        cdp_port=9222,
        headless=False,  # 人工登录关卡必须可见窗口
        lock_dir=Path(config.CONSOLE_OUTPUTS_ROOT) / ".login_supervisor" / "locks",
    )
