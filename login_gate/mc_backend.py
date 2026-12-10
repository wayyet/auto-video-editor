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

from login_gate.session_supervisor import SessionBackend, _short_id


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
                summary = existing.summary() if hasattr(existing, "summary") else {}
                return {
                    "state": "ready",
                    "browser_pid": 0,
                    "profile_id": _short_id(str(save_root)),
                    "launch_count": int(summary.get("launch_count", 1)) or 1,
                }
            session = self._new_session(session_id, tuple(platform_chain))
            session.__enter__()  # 等价于 with session: 的启动半边
            self._sessions[session_id] = session
            summary = session.summary() if hasattr(session, "summary") else {}
            return {
                "state": "ready",
                "browser_pid": int(summary.get("browser_pid") or 0),
                "profile_id": _short_id(summary.get("profile_id") or str(save_root)),
                "launch_count": int(summary.get("launch_count") or 1),
            }

    def health(self, *, session_id):
        session = self._sessions.get(session_id)
        if session is None:
            return {"state": "lost", "process_alive": False, "cdp_connected": False}
        h = session.health() if hasattr(session, "health") else {}
        state = str(h.get("state") or "active")
        alive = bool(h.get("process_alive", True)) and not bool(h.get("lost", False))
        return {
            "state": "active" if alive else "lost",
            "process_alive": alive,
            "ipc_ok": bool(h.get("ipc_ok", True)),
            "cdp_connected": bool(h.get("cdp_connected", True)),
            "browser_context_usable": bool(h.get("browser_context_usable", True)),
        }

    def open_tabs(self, *, session_id, platforms):
        """非交互 verify_login 天然打开平台首页标签页并停在登录检查点。

        这里只做轻量 ready 确认：真实页面由 login_gate 的非交互预检打开；
        人工等待期间页面保持可见由 supervisor 会话持有保证。
        """
        session = self._sessions.get(session_id)
        if session is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        result = {}
        for platform in platforms:
            result[platform] = {
                "ready": True,
                "url": None,  # 完整 URL 由前端按 PLATFORM_URLS 展示，不给内部 token
            }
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
