#!/usr/bin/env python3
"""Linux 环境核验、测试、PostgreSQL 与生产生命周期入口。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlparse, urlunparse

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._pg_common import mask_uri

DEFAULT_VENV = Path(
    os.environ.get("AVE_LINUX_VENV") or (Path.home() / ".venvs" / "auto-video-editor-linux-py314")
)
PG_IMAGE = os.environ.get(
    "AVE_PG_IMAGE", "quay.io/enterprisedb/postgresql:16.11-3.5-postgis-multilang"
)
PG_CONTAINER = os.environ.get("AVE_PG_CONTAINER", "ave-linux-test-pg")
PG_VOLUME = os.environ.get("AVE_PG_VOLUME", "ave-linux-test-pgdata")
PG_PORT = int(os.environ.get("AVE_PG_PORT", "5432"))
PG_USER = os.environ.get("AVE_PG_USER", "postgres")
PG_PASSWORD = os.environ.get("AVE_PG_PASSWORD", "devpass")
PRODUCTION_DB = os.environ.get("AVE_PG_DB", "video_workflow")
TEST_DB = os.environ.get("AVE_TEST_PG_DB", "video_workflow_linux_test")
MONITOR_HOST = os.environ.get("AVE_MONITOR_HOST", "0.0.0.0")
MONITOR_PORT = int(os.environ.get("AVE_MONITOR_PORT", "7860"))


class LinuxEnvError(RuntimeError):
    pass


def _production_uri() -> str:
    return os.environ.get(
        "POSTGRES_URI", f"postgresql://{PG_USER}:{PG_PASSWORD}@127.0.0.1:{PG_PORT}/{PRODUCTION_DB}"
    )


def _test_uri() -> str:
    return os.environ.get(
        "TEST_POSTGRES_URI",
        f"postgresql://{PG_USER}:{PG_PASSWORD}@127.0.0.1:{PG_PORT}/{TEST_DB}",
    )


def _admin_uri(uri: str) -> str:
    parsed = urlparse(uri)
    return urlunparse(parsed._replace(path="/postgres"))


def _container_admin_uri() -> str:
    return f"postgresql://{PG_USER}:{PG_PASSWORD}@127.0.0.1:{PG_PORT}/postgres"


def _parse_uri(uri: str) -> dict[str, Any]:
    parsed = urlparse(uri)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise LinuxEnvError("Postgres URI 必须是 postgresql://user:pass@host:port/database")
    if not (parsed.path or "").lstrip("/"):
        raise LinuxEnvError("Postgres URI 缺少数据库名")
    try:
        port = parsed.port or 5432
    except ValueError as exc:
        raise LinuxEnvError("Postgres URI 端口非法") from exc
    return {
        "host": parsed.hostname,
        "port": port,
        "database": (parsed.path or "").lstrip("/"),
        "user": parsed.username or "",
        "password": parsed.password or "",
    }


def _is_local_managed(uri: str) -> bool:
    target = _parse_uri(uri)
    return target["host"] in ("localhost", "127.0.0.1", "::1") and target["port"] == 5432


def _docker_argv() -> list[str]:
    return ["sudo", "docker"] if os.environ.get("AVE_DOCKER_USE_SUDO") == "1" else ["docker"]


def _run(
    cmd: list[str], *, cwd: Optional[Path] = None, env: Optional[dict[str, str]] = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )


def _docker(
    args: list[str], *, timeout: int = 120, capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    cp = _run(_docker_argv() + args, timeout=timeout)
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout or "").strip()[-1200:]
        hint = "" if os.environ.get("AVE_DOCKER_USE_SUDO") == "1" else "；如需 sudo 可设置 AVE_DOCKER_USE_SUDO=1"
        raise LinuxEnvError(f"docker {' '.join(args)} 失败:{detail}{hint}")
    if not capture:
        print((cp.stdout or "").strip())
    return cp


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _heartbeat_path() -> Path:
    if os.environ.get("AVE_HEARTBEAT_FILE"):
        return Path(os.environ["AVE_HEARTBEAT_FILE"])
    state = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    return state / "auto-video-editor" / "heartbeat.txt"


def _proc_token(pid: int) -> Optional[str]:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return text[text.rfind(")") + 2:].split()[19]
    except (OSError, IndexError):
        return None


def _proc_cmdline(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _proc_cwd(pid: int) -> Optional[Path]:
    try:
        return Path(f"/proc/{pid}/cwd").resolve()
    except OSError:
        return None


def _pid_owned(pid: int, markers: Iterable[str], token: Optional[str] = None) -> bool:
    if pid <= 0:
        return False
    current = _proc_token(pid)
    if current is None or (token is not None and current != token):
        return False
    if _proc_cwd(pid) != REPO_ROOT:
        return False
    cmdline = _proc_cmdline(pid)
    return any(marker in cmdline for marker in markers)


def _terminate_owned(pid: int, markers: Iterable[str], token: Optional[str] = None) -> None:
    marker_list = tuple(markers)
    if not _pid_owned(pid, marker_list, token):
        return
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not _pid_owned(pid, marker_list, token):
            return
        time.sleep(0.2)
    if _pid_owned(pid, marker_list, token):
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _iter_pids() -> Iterable[int]:
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            yield int(entry.name)


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def _web_healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as response:
            return response.status == 200
    except OSError:
        return False


def _fingerprint(uri: str, backend: str, host: str) -> str:
    raw = f"{uri}|{backend}|{host}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _latest_monitor_record() -> Optional[dict[str, Any]]:
    records = sorted((REPO_ROOT / "logs").glob("monitor_pids_*.json"), reverse=True)
    for path in records:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data["_path"] = str(path)
            return data
    return None


def _run_logged(
    cmd: list[str], *, env: dict[str, str], log_path: Path, cwd: Optional[Path] = None,
    timeout: Optional[int] = None,
) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd or REPO_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", start_new_session=True,
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                print(line, end="")
                log_file.write(line)
                log_file.flush()
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise


def cmd_check(args: argparse.Namespace) -> int:
    python = Path(sys.executable)
    print(f"python={python}")
    print(f"venv={sys.prefix}")
    if python != DEFAULT_VENV / "bin/python" or sys.prefix == sys.base_prefix:
        raise LinuxEnvError(f"必须使用原虚拟环境 {DEFAULT_VENV}")
    if args.install_deps:
        rc = _run_logged(
            [str(python), "-m", "pip", "install", "-r", str(REPO_ROOT / "requirements.txt")],
            env=os.environ.copy(), log_path=Path.home() / ".cache/auto-video-editor/linux-deps.log",
        )
        if rc != 0:
            raise LinuxEnvError("Python 依赖安装失败")
    checks = [
        ([str(python), "-m", "pip", "check"], "pip check"),
        ([str(python), "-c",
          "import numpy,cv2,pytest,langgraph,psycopg,pymediainfo,jieba; "
          "from jianying_sdk._sdk_loader import sdk; sdk(); "
          "from config import make_checkpointer; from graph import build_graph; "
          "assert pymediainfo.MediaInfo.can_parse(); "
          "assert type(build_graph(make_checkpointer('memory'), start_heartbeat_thread=False)).__name__ == 'CompiledStateGraph'"],
         "imports/graph/media"),
    ]
    for cmd, label in checks:
        cp = _run(cmd, cwd=REPO_ROOT, env=os.environ.copy(), timeout=180)
        if cp.returncode != 0:
            raise LinuxEnvError(f"{label} 失败:{(cp.stderr or cp.stdout)[-1200:]}")
        print(f"ok {label}")
    for tool in ("ffmpeg", "ffprobe", "node", "docker"):
        found = shutil.which(tool)
        if not found:
            raise LinuxEnvError(f"缺少外部前置条件:{tool}")
        print(f"ok {tool}={found}")
    if not (REPO_ROOT / "inputs" / "30s.mp4").is_file():
        raise LinuxEnvError(f"缺少素材:{REPO_ROOT / 'inputs' / '30s.mp4'}")
    info = _run(_docker_argv() + ["info"], timeout=30)
    try:
        import psycopg

        with psycopg.connect(_test_uri(), connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        print("ok existing PostgreSQL; docker daemon access not required")
    except Exception:
        if info.returncode != 0:
            raise LinuxEnvError("Docker daemon 不可用；检查服务或设置 AVE_DOCKER_USE_SUDO=1")
        print("ok docker daemon")
    return 0


def _ensure_postgres(uri: str) -> None:
    target = _parse_uri(uri)
    if not _is_local_managed(uri):
        print(f"外部 Postgres,不操作本地容器:{mask_uri(uri)}")
        return
    try:
        import psycopg

        with psycopg.connect(uri, connect_timeout=3, client_encoding="utf-8") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        print(f"Postgres already reachable:{mask_uri(uri)}")
        return
    except Exception:
        pass
    try:
        import psycopg

        with psycopg.connect(_admin_uri(uri), connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
    except Exception:
        pass
    else:
        cp = _run(
            [sys.executable, str(REPO_ROOT / "scripts" / "align_postgres.py"),
             "--target-uri", uri, "--admin-uri", _admin_uri(uri)],
            cwd=REPO_ROOT, env=os.environ.copy(), timeout=120,
        )
        if cp.returncode != 0:
            raise LinuxEnvError(f"Postgres 角色/库对齐失败:{(cp.stderr or cp.stdout)[-1200:]}")
        print(f"Postgres ready:{mask_uri(uri)}")
        return
    info = _run(_docker_argv() + ["info"], timeout=30)
    if info.returncode != 0:
        raise LinuxEnvError("Docker daemon 不可用；检查服务或设置 AVE_DOCKER_USE_SUDO=1")
    image = _run(_docker_argv() + ["image", "inspect", PG_IMAGE], timeout=30)
    if image.returncode != 0:
        _docker(["pull", PG_IMAGE], timeout=600)
    volume = _run(_docker_argv() + ["volume", "inspect", PG_VOLUME], timeout=30)
    if volume.returncode != 0:
        _docker(["volume", "create", PG_VOLUME])
    existing = _run(
        _docker_argv() + ["inspect", "--format", "{{.Config.Image}}", PG_CONTAINER], timeout=30
    )
    if existing.returncode == 0:
        actual_image = existing.stdout.strip()
        if actual_image != PG_IMAGE:
            raise LinuxEnvError(f"容器 {PG_CONTAINER} 使用镜像 {actual_image},与 {PG_IMAGE} 不一致")
        _docker(["start", PG_CONTAINER], timeout=60)
    else:
        _docker([
            "run", "-d", "--name", PG_CONTAINER,
            "-e", f"POSTGRES_USER={PG_USER}", "-e", f"POSTGRES_PASSWORD={PG_PASSWORD}",
            "-e", f"POSTGRES_DB={target['database']}",
            "-v", f"{PG_VOLUME}:/var/lib/postgresql/data",
            "-p", f"127.0.0.1:{PG_PORT}:5432", "--restart", "unless-stopped",
            "--health-cmd", f"pg_isready -U {PG_USER} -d {target['database']}",
            "--health-interval", "5s", "--health-timeout", "5s", "--health-retries", "20",
            PG_IMAGE,
        ], timeout=120)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        health = _run(
            _docker_argv() + ["inspect", "--format", "{{.State.Health.Status}}", PG_CONTAINER],
            timeout=30,
        )
        if health.returncode == 0 and health.stdout.strip() == "healthy":
            break
        time.sleep(1)
    else:
        raise LinuxEnvError(f"容器 {PG_CONTAINER} 未在 60 秒内 healthy")
    cp = _run(
        [sys.executable, str(REPO_ROOT / "scripts" / "align_postgres.py"),
         "--target-uri", uri, "--admin-uri", _container_admin_uri()],
        cwd=REPO_ROOT, env=os.environ.copy(), timeout=120,
    )
    if cp.returncode != 0:
        raise LinuxEnvError(f"Postgres 角色/库对齐失败:{(cp.stderr or cp.stdout)[-1200:]}")
    print(f"Postgres ready:{mask_uri(uri)}")


def cmd_postgres(args: argparse.Namespace) -> int:
    if args.action == "start":
        _ensure_postgres(args.target_uri or _production_uri())
        return 0
    if args.action == "status":
        uri = args.target_uri or _production_uri()
        try:
            import psycopg

            with psycopg.connect(uri, connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT current_database()")
                    database = cur.fetchone()[0]
                    if isinstance(database, bytes):
                        database = database.decode("utf-8", "replace")
            print(f"Postgres reachable: database={database} uri={mask_uri(uri)}")
            return 0
        except Exception:
            pass
        cp = _run(
            _docker_argv() + ["inspect", "--format",
                              "{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
                              PG_CONTAINER],
            timeout=30,
        )
        if cp.returncode != 0:
            print(f"容器不存在或 Docker 不可用:{PG_CONTAINER}")
            return 1
        print(cp.stdout.strip())
        return 0
    exists = _run(_docker_argv() + ["inspect", PG_CONTAINER], timeout=30)
    if exists.returncode != 0:
        print(f"容器不存在,无需停止:{PG_CONTAINER}")
        return 0
    _docker(["stop", PG_CONTAINER], timeout=60)
    if args.remove:
        _docker(["rm", PG_CONTAINER], timeout=60)
    print(f"容器已停止{'并删除' if args.remove else ''};数据卷 {PG_VOLUME} 保留")
    return 0


def _test_env(run_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(REPO_ROOT), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(run_dir / "pycache"), "PYTHONUTF8": "1",
        "PYTHONUNBUFFERED": "1", "TMPDIR": str(run_dir / "tmp"),
        "XDG_CACHE_HOME": str(run_dir / "cache"), "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "POSTGRES_URI": _test_uri(), "TEST_POSTGRES_URI": _test_uri(),
        "WORKFLOW_ENV": "production",
        "AGENT_GATE_TEST_ADMIN_URI": os.environ.get(
            "AGENT_GATE_TEST_ADMIN_URI", _admin_uri(_test_uri())
        ),
    })
    env.pop("AGENT_GATE_POSTGRES_URI", None)
    env.pop("AGENT_GATE_TEST_POSTGRES_URI", None)
    for name in ("tmp", "cache", "pycache", "pytest"):
        (run_dir / name).mkdir(parents=True, exist_ok=True)
    return env


def cmd_test(args: argparse.Namespace) -> int:
    run_dir = Path(
        os.environ.get("AVE_TEST_RUN_DIR")
        or (Path.home() / ".cache" / "auto-video-editor" / "linux-tests" / time.strftime("%Y%m%d_%H%M%S"))
    )
    env = _test_env(run_dir)
    if args.suite in ("integration", "agent-gate", "all") and _is_local_managed(_test_uri()):
        _ensure_postgres(_test_uri())
    python = sys.executable
    suites = []
    if args.suite in ("unit", "all"):
        suites.append(("unit", [python, "-m", "pytest", "tests/unit", "-ra", "-p", "no:cacheprovider",
                                f"--basetemp={run_dir / 'pytest' / 'unit'}",
                                f"--junitxml={run_dir / 'pytest-unit.xml'}"]))
    if args.suite in ("integration", "all"):
        suites.append(("integration", [python, "-m", "pytest", "tests/integration", "-ra", "-p", "no:cacheprovider",
                                       f"--basetemp={run_dir / 'pytest' / 'integration'}",
                                       f"--junitxml={run_dir / 'pytest-integration.xml'}"]))
    if args.suite in ("agent-gate", "all"):
        suites.append(("agent-gate", [python, "-m", "pytest", "agent_gate/tests", "-ra", "-p", "no:cacheprovider",
                                      f"--basetemp={run_dir / 'pytest' / 'agent-gate'}",
                                      f"--junitxml={run_dir / 'pytest-agent-gate.xml'}"]))
    if args.suite in ("node", "all"):
        suites.append(("node", ["node", "--test", *map(str, sorted((REPO_ROOT / "web" / "tests").glob("*.test.mjs")))]))
    print(f"run_dir={run_dir}")
    imports = _run_logged(
        [python, str(REPO_ROOT / "scripts" / "check_imports.py"), str(REPO_ROOT)],
        env=env, log_path=run_dir / "check-imports.log",
    )
    if imports != 0:
        return imports
    for name, cmd in suites:
        print(f"==> {name}")
        rc = _run_logged(cmd, env=env, log_path=run_dir / f"{name}.log")
        if rc != 0:
            print(f"{name} failed, log={run_dir / f'{name}.log'}")
            return rc
    print(f"all requested suites passed; logs={run_dir}")
    return 0


def _production_env(uri: str, backend: str, thread_id: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "POSTGRES_URI": uri, "APP_ENV": "production", "AGENT_GATE_CKPT_BACKEND": "postgres",
        "CONSOLE_LLM_BACKEND": backend, "TTS_BACKEND": env.get("TTS_BACKEND", "jianying"),
        "STORYLINE_TTS_PROVIDER": env.get("STORYLINE_TTS_PROVIDER", "jianying"),
        "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS": env.get(
            "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS", "dy,ks,bili"
        ),
        "THREAD_ID": thread_id, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "STORYLINE_WEB_TOPIC_ENGINE": "bing_html",
    })
    gate_agent = env.get("CONSOLE_AGENT_GATE_AGENT") or {
        "claude-cli": "claude", "mcode-cli": "mcode", "qoder-cli": "qoder",
    }.get(backend, "")
    if gate_agent:
        env["CONSOLE_AGENT_GATE_AGENT"] = gate_agent
    env.pop("AGENT_GATE_POSTGRES_URI", None)
    env.pop("STORYLINE_MODE", None)
    return env


def _prepare_initial_state(source: Path, inputs_dir: Path, name: str, thread_id: str) -> Path:
    from draft_ops.draft_integrity import REQUIRED_FEATURE_KEYS

    inputs_dir.mkdir(parents=True, exist_ok=True)
    target = inputs_dir / name
    if not target.exists():
        shutil.copy2(source, target)
    state = {
        "session_id": thread_id, "video_input_path": str(target.resolve()),
        "required_features": {key: False for key in REQUIRED_FEATURE_KEYS}, "error_log": [],
    }
    path = REPO_ROOT / "runtime" / f"initial_state_{thread_id}.json"
    _atomic_json(path, state)
    return path


def _start_monitor(env: dict[str, str], uri: str, backend: str, host: str, port: int,
                   timestamp: str, managed_pg: bool) -> None:
    expected = _fingerprint(uri, backend, host)
    healthy = _web_healthy(port)
    owner = _latest_monitor_record()
    owner_pid = int(owner.get("web_pid") or 0) if owner else 0
    if healthy:
        if owner and not owner.get("reused") and _pid_owned(owner_pid, ("monitor_fastapi:app",), owner.get("proc_start_token")):
            if owner.get("config_fingerprint") == expected:
                _atomic_json(REPO_ROOT / "logs" / f"monitor_pids_{timestamp}.json", {
                    "timestamp": timestamp, "reused": True, "os_dir": str(REPO_ROOT),
                    "config_fingerprint": expected, "reused_from": owner.get("_path"),
                    "postgres_managed": managed_pg,
                })
                print("monitor reused")
                return
            _terminate_owned(owner_pid, ("monitor_fastapi:app",), owner.get("proc_start_token"))
            deadline = time.monotonic() + 15
            while _port_open(port) and time.monotonic() < deadline:
                time.sleep(0.2)
        if _port_open(port):
            raise LinuxEnvError(f":{port} 被非本项目进程占用,fail-closed")
    elif _port_open(port):
        raise LinuxEnvError(f":{port} 端口被占用但 HTTP 不健康,fail-closed")
    log_path = REPO_ROOT / "logs" / f"monitor_{timestamp}.log"
    with log_path.open("ab") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "monitor_fastapi:app", "--host", host,
             "--port", str(port)], cwd=str(REPO_ROOT), env=env, stdout=log_file,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise LinuxEnvError(f"monitor 提前退出:{proc.returncode}")
        if _web_healthy(port):
            break
        time.sleep(0.5)
    else:
        _terminate_owned(proc.pid, ("monitor_fastapi:app",), _proc_token(proc.pid))
        raise LinuxEnvError("monitor 60 秒内未健康")
    _atomic_json(REPO_ROOT / "logs" / f"monitor_pids_{timestamp}.json", {
        "timestamp": timestamp, "reused": False, "os_dir": str(REPO_ROOT),
        "web_pid": proc.pid, "web_cmd_pid": proc.pid, "web_log": str(log_path),
        "proc_start_token": _proc_token(proc.pid), "config_fingerprint": expected,
        "postgres_managed": managed_pg,
    })
    print(f"monitor ready pid={proc.pid}")


def _phase3(uri: str, thread_id: str) -> None:
    import psycopg

    hex_id = "\\x" + thread_id.encode("utf-8").hex()
    with psycopg.connect(uri, connect_timeout=10, client_encoding="utf-8") as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = %s", (thread_id,))
            text_count = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id = %s", (hex_id,))
            hex_count = cur.fetchone()[0]
    print(f"checkpoints={text_count + hex_count} (text={text_count}, hex={hex_count})")
    print(f"heartbeat={_heartbeat_path()}")
    print(f"outputs={REPO_ROOT / 'outputs' / thread_id}")


def cmd_start(args: argparse.Namespace) -> int:
    from agent_gate.safety import safe_thread_id

    safe_thread_id(args.thread_id)
    uri = args.postgres_uri or _production_uri()
    _parse_uri(uri)
    source = Path(args.source_video).expanduser().resolve()
    managed_pg = _is_local_managed(uri)
    if args.what_if:
        print("[what-if] 不创建目录、不写日志、不启动进程")
        print(f"thread_id={args.thread_id}")
        print(f"postgres={mask_uri(uri)} ({'local-managed' if managed_pg else 'external'})")
        print(f"source={source}")
        print(f"monitor=http://{args.monitor_host}:{args.monitor_port}/")
        print(f"llm_backend={args.llm_backend}")
        return 0
    if not source.is_file():
        raise LinuxEnvError(f"源视频不存在:{source}")
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    log_path = REPO_ROOT / "logs" / f"start_{timestamp}.log"
    env = _production_env(uri, args.llm_backend, args.thread_id)
    state_path = _prepare_initial_state(
        source, Path(args.inputs_dir).expanduser().resolve(), args.inputs_file_name, args.thread_id
    )
    rc = _run_logged(
        [sys.executable, "-m", "runtime.preflight", "--postgres-uri", uri],
        env=env, log_path=log_path,
    )
    if rc != 0:
        return rc
    _start_monitor(env, uri, args.llm_backend, args.monitor_host, args.monitor_port, timestamp, managed_pg)
    rc = _run_logged(
        [sys.executable, str(REPO_ROOT / "scripts" / "run_workflow.py"), "--production",
         "--skip-preflight", "--thread-id", args.thread_id, "--initial-state-json", str(state_path),
         "--llm-backend", args.llm_backend], env=env, log_path=log_path,
    )
    if rc != 0:
        print(f"workflow failed, log={log_path}")
        return 27
    if not args.skip_phase3:
        _phase3(uri, args.thread_id)
    print(f"start completed; log={log_path}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    if args.what_if:
        print("[what-if] 不终止进程、不停容器、不删除文件")
        print("targets=owned workflow/agent_gate worker/monitor; postgres=only recorded local-managed")
        return 0
    record = _latest_monitor_record()
    if record and not record.get("reused"):
        for key in ("web_pid", "web_cmd_pid"):
            pid = int(record.get(key) or 0)
            _terminate_owned(pid, ("monitor_fastapi:app",), record.get("proc_start_token"))
    for pid in _iter_pids():
        _terminate_owned(pid, ("scripts/run_workflow.py", "-m agent_gate worker"))
    if record and record.get("postgres_managed"):
        cmd_postgres(argparse.Namespace(action="stop", remove=args.remove_container))
    else:
        print("未记录本地托管 Postgres；如需停止请显式运行 scripts/stop_postgres.sh")
    if args.clean_state:
        (REPO_ROOT / "runtime" / f"initial_state_{args.thread_id}.json").unlink(missing_ok=True)
    if args.clean_heartbeat:
        _heartbeat_path().unlink(missing_ok=True)
    print("stop completed; data volumes preserved")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="linux_env")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("--install-deps", action="store_true")
    check.set_defaults(func=cmd_check)
    postgres = sub.add_parser("postgres")
    postgres.add_argument("action", choices=("start", "status", "stop"))
    postgres.add_argument("--target-uri")
    postgres.add_argument("--remove", action="store_true")
    postgres.set_defaults(func=cmd_postgres)
    test = sub.add_parser("test")
    test.add_argument("suite", choices=("unit", "integration", "agent-gate", "node", "all"))
    test.set_defaults(func=cmd_test)
    start = sub.add_parser("start")
    start.add_argument("--thread-id", default="video-001")
    start.add_argument("--source-video", default=str(REPO_ROOT / "inputs" / "30s.mp4"))
    start.add_argument("--inputs-dir", default=str(REPO_ROOT / "inputs"))
    start.add_argument("--inputs-file-name", default="30s.mp4")
    start.add_argument("--postgres-uri")
    start.add_argument("--llm-backend", default=os.environ.get("CONSOLE_LLM_BACKEND", "mcode-cli"))
    start.add_argument("--monitor-host", default=MONITOR_HOST)
    start.add_argument("--monitor-port", type=int, default=MONITOR_PORT)
    start.add_argument("--skip-phase3", action="store_true")
    start.add_argument("--what-if", action="store_true")
    start.set_defaults(func=cmd_start)
    stop = sub.add_parser("stop")
    stop.add_argument("--thread-id", default="video-001")
    stop.add_argument("--remove-container", action="store_true")
    stop.add_argument("--clean-state", action="store_true")
    stop.add_argument("--clean-heartbeat", action="store_true")
    stop.add_argument("--what-if", action="store_true")
    stop.set_defaults(func=cmd_stop)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except LinuxEnvError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
