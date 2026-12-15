"""方案 B(备选):每次 chat() 拉起一次 `claude -p`、`mcode exec` 或 `qodercli -p`,当作「无状态大模型」。

什么时候用:
    - 没有人守着、任务又小,不想让 Agent 自己跑流程。
    - 想把原来的 LLM API 调用「原地」换成本机已登录的 Agent 程序。
代价:
    - 每次调用 = 一次完整的 Agent 会话:慢、贵、有启动开销。
    - temperature / top_p / max_tokens 传不给 CLI,会被忽略。
    - claude 用 `--tools ""` 去掉全部工具;mcode 用 `--mode lightweight`(请求里没有任何工具,0.6.9 沙箱实测)。
      mcode 的 lightweight 会忽略自定义系统提示词,所以适配器把系统提示词并进用户提示。
    - qodercli 没有输出 JSON Schema 的 CLI 参数,适配器把 Schema 写进提示词,再复用基类校验与重试。

三个适配器都继承 Exception:仓库里 11 处 chat 调用外面的 `except Exception` 会接住并降级。
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from agent_gate.agent_bin import mcode_no_ptc_args, resolve_agent_bin, resolve_qoder_cli_bin
from agent_gate.cli_trace import CallTrace, current_trace, reset_trace, set_trace
from agent_gate.media import extract_frames, is_image
from agent_gate.proc_tree import ProcessTreeGuard, snapshot_tree, terminate_and_verify
from agent_gate.validate import NotJSON, parse_json_value, validate_result


class CLIBackendError(Exception):
    """CLI 后端错误基类。"""


class CLIBackendTimeout(CLIBackendError):
    """CLI 进程超时(已杀掉整个进程树)。"""


class CLIBackendLockTimeout(CLIBackendError):
    """等待进程内 mcode 串行锁超时。

    与 :class:`CLIBackendTimeout` 区分：前者在 ``Popen`` 之前排队等锁，
    后者是 CLI 子进程执行超时。两者预算独立，不可混为一谈
    （复核修复阶段 3.2：禁止把锁等待误判成模型响应超时）。
    """


class CLIBackendFailed(CLIBackendError):
    """CLI 非正常结束(退出码非 0、is_error、status 不是 succeeded)。"""


class CLIBackendInvalid(CLIBackendError):
    """答案多次都不合 JSON Schema。

    ``attempts``(可选)携带逐次尝试的结构化摘要(cli_attempt/status/
    validation_error/raw_head),供上层(chat_json_with_trace / 翻译客户端)
    在失败取证里还原"每次尝试到底返回了什么"—— 2026-11-20 形状漂移事故
    (console-011419d9ceec)的实证:CLI 内部重试耗尽时,外层原本只能拿到
    拼接后的异常字符串,四次模型原始输出全部丢失。
    """

    def __init__(self, msg: str, *, attempts: Optional[list[dict[str, Any]]] = None) -> None:
        super().__init__(msg)
        self.attempts: list[dict[str, Any]] = list(attempts or [])


class _BadAnswer(Exception):
    """内部用:这一次的答案不合格,可以带着提示再问一次。

    ``raw_head``(可选)携带本次原始输出的有限摘要(mcode stdout 尾部),
    供 ``chat()`` 的尝试记录在 STRUCTURED_OUTPUT_INVALID 路径上留证。
    """

    def __init__(self, msg: str, *, raw_head: str = "") -> None:
        super().__init__(msg)
        self.raw_head = raw_head


#: 逐次尝试取证的字段上限(2026-11-20 第九期审查 §5.1/§5.5:留痕但不留凭据、
#: 不留完整 payload —— 只取原始输出/错误文本的头部有限字符)
_ATTEMPT_RAW_HEAD_CHARS = 600
_ATTEMPT_ERROR_CHARS = 800


def _clip_raw(out: Any) -> str:
    """单次模型输出的取证摘要:截断到 :data:`_ATTEMPT_RAW_HEAD_CHARS`。"""
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    return (text or "")[:_ATTEMPT_RAW_HEAD_CHARS]


def _clip_error(text: str) -> str:
    """错误文本取证摘要:截断到 :data:`_ATTEMPT_ERROR_CHARS`。"""
    return (text or "")[:_ATTEMPT_ERROR_CHARS]


def _kill_tree(p: "subprocess.Popen[bytes]") -> None:
    """杀掉进程和它的子进程。Windows 用 taskkill /T,其他系统杀进程组。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           capture_output=True, timeout=15)
        else:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            p.kill()
        except OSError:
            pass


def _signal_tree(p: "subprocess.Popen[bytes]", *, force: bool = False) -> None:
    """先温和终止进程树，失败/超时后再强制清理。"""
    try:
        if os.name == "nt":
            if force:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                               capture_output=True, timeout=15)
            else:
                p.terminate()
            return
        os.killpg(os.getpgid(p.pid), signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        try:
            p.kill()
        except OSError:
            pass


def run_process(cmd: list[str], stdin_text: str, *, cwd: str, env: dict[str, str],
                timeout_s: float, label: str = "cli",
                stop_event: Optional[threading.Event] = None,
                on_start: Optional[Callable[["subprocess.Popen[bytes]"], None]] = None,
                ) -> tuple[int, str, str]:
    """起子进程、写 stdin、等结果；支持协作取消与启动回调。

    读取 stdout/stderr 使用独立线程，避免 Agent 大量输出时管道写满死锁。
    ``stop_event`` 被设置时先温和终止，3 秒后升级为整树强制终止。
    """
    kw: dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    t_spawn = time.monotonic()
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=cwd, env=env, **kw)
    except FileNotFoundError as e:
        raise CLIBackendFailed(f"找不到可执行文件 {cmd[0]!r}:{e}") from e
    if on_start is not None:
        on_start(p)
    # 阶段 3.1：Popen 后立刻纳入进程树守护（Windows Job Object / POSIX 进程组）。
    # 无论后续成功、超时还是取消，finally 都会 close() → 整树终止并核验。
    guard = ProcessTreeGuard(p.pid)
    trace = current_trace()
    timing = trace.last_attempt if trace is not None else None
    proc_start = time.monotonic()
    if timing is not None:
        timing.pid = p.pid
        timing.parent_pid = os.getpid()
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _read(pipe: Any, chunks: list[bytes]) -> None:
        try:
            while True:
                block = pipe.read(65536)
                if not block:
                    break
                chunks.append(block)
        except (OSError, ValueError):
            pass

    readers = [
        threading.Thread(target=_read, args=(p.stdout, out_chunks), daemon=True),
        threading.Thread(target=_read, args=(p.stderr, err_chunks), daemon=True),
    ]
    for thread in readers:
        thread.start()
    try:
        if p.stdin is not None:
            p.stdin.write(stdin_text.encode("utf-8"))
            p.stdin.close()
    except (BrokenPipeError, OSError):
        pass

    deadline = time.monotonic() + max(0.1, float(timeout_s))
    cancelled = False
    timed_out = False
    snapshot: list[int] = []
    cleanup_ms = 0.0
    cleanup_error = ""
    cleanup_method = ""
    try:
        while p.poll() is None:
            if stop_event is not None and stop_event.is_set():
                cancelled = True
                snapshot = snapshot_tree(p.pid)          # 先记 PID 树，再整树终止
                cleanup_method = terminate_and_verify(guard, snapshot, settle_s=0.3)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                snapshot = snapshot_tree(p.pid)
                cleanup_method = terminate_and_verify(guard, snapshot, settle_s=0.3)
                break
            if stop_event is not None:
                stop_event.wait(0.1)
            else:
                time.sleep(0.1)
        for thread in readers:
            thread.join(timeout=5)
    finally:
        # 成功路径同样关闭守护：清理 mcode 主进程退出后遗留的孤儿后代。
        # guard.close() 幂等，超时路径已终止时这里是 no-op。
        t_cleanup = time.monotonic()
        if not guard.closed:
            cleanup_method = terminate_and_verify(guard, snapshot, settle_s=0.0)
        cleanup_ms = (time.monotonic() - t_cleanup) * 1000
        cleanup_error = ";".join(guard.errors)
        if timing is not None:
            timing.process_ms = max(0.0, (t_cleanup - proc_start) * 1000)
            timing.spawn_ms = (proc_start - t_spawn) * 1000
            timing.cleanup_ms = cleanup_ms
            timing.cleanup_error = cleanup_error
            timing.descendant_pids = snapshot
            timing.exit_code = p.returncode
            timing.backend_status = timing.backend_status or cleanup_method
        if trace is not None:
            trace.event("tree_cleanup", method=cleanup_method or "none",
                        descendants=len(snapshot),
                        orphan=cleanup_error or None)

    if timed_out:
        raise CLIBackendTimeout(f"{label} 超过 {timeout_s:.0f}s 未结束")
    # 取消不是后端失败：drive 会把自己的 outcome 映射为 cancelled。
    return p.returncode, b"".join(out_chunks).decode("utf-8", "replace"), b"".join(err_chunks).decode("utf-8", "replace")


def _mime(path: str) -> str:
    return mimetypes.guess_type(path)[0] or "image/jpeg"


#: ``clean_env=True`` 时子进程只继承这些环境变量。
CLEAN_ENV_KEEP = frozenset({"PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "LANG", "LC_ALL"})

#: Qoder 需要用户目录/登录态;只在 Qoder 链路追加,不扩大其它 Agent 的隔离面。
QODER_ENV_KEEP = frozenset({
    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
    "QODER_PERSONAL_ACCESS_TOKEN", "QODER_CONFIG_DIR",
})

#: WorkBuddy 注入到 Node 进程的 safe-delete shim 变量。mcode runtime 退出时
#: 会清理大量短期 .lock/.owner，shim 的 bulk guard 达到阈值即拒绝，导致
#: local-runtime-v2 close failed（2026-12-08/09 启动阻塞事件）。
#: 复核修复阶段 4 的**精确绕行**：只对 mcode 子进程剥离这两个变量，
#: 不关闭全局 shim、不调阈值、不改用户/系统环境变量。
#: 开关 AGENT_GATE_MCODE_STRIP_SHIM=0 可关闭此绕行（回滚用）。
_SHIM_INJECT_VARS = frozenset({"NODE_OPTIONS", "CODEBUDDY_SAFE_DELETE_BULK_GUARD"})


def _mcode_strip_shim_enabled() -> bool:
    return os.environ.get("AGENT_GATE_MCODE_STRIP_SHIM", "1").strip() not in ("0", "false", "False")


def strip_mcode_shim_vars(env: dict[str, str]) -> dict[str, str]:
    """精确剥离 mcode **子进程**环境里的 shim 注入变量,返回同一个 dict。

    两条 mcode 启动路径共用本 helper:
      - ``McodeCLIClient._env()``(把 mcode 当大模型,一问一答);
      - ``agent_gate.launcher.McodeLauncher.env()``(把 mcode 当 Agent Gate 操作员)。

    只作用于调用方传入的环境字典:不改 ``os.environ``、不关全局 shim、不调
    bulk guard 阈值、不影响 Claude/Qoder。开关
    ``AGENT_GATE_MCODE_STRIP_SHIM=0``(或 ``false``/``False``)时原样返回,
    用于回滚。
    """
    if _mcode_strip_shim_enabled():
        for name in _SHIM_INJECT_VARS:
            env.pop(name, None)
    return env


#: mcode 0.8 的多个进程共享同一 HOME/runtime SQLite；并行启动会互相争用迁移锁。
#: 这是**进程内**线程锁，不是跨 Python 进程的互斥（复核修复阶段 3.2 明确此边界）。
_MCODE_PROCESS_LOCK = threading.Lock()

#: 等待进程内串行锁的独立预算（与 CLI 执行 timeout 分开）。
#: 默认等于 CLI timeout，可用 AGENT_GATE_MCODE_LOCK_WAIT_S 覆盖。
_DEFAULT_LOCK_WAIT_S: Optional[float] = None


def _lock_wait_budget(cli_timeout_s: float) -> float:
    if _DEFAULT_LOCK_WAIT_S is not None:
        return float(_DEFAULT_LOCK_WAIT_S)
    raw = os.environ.get("AGENT_GATE_MCODE_LOCK_WAIT_S")
    if raw:
        try:
            return max(0.1, float(raw))
        except ValueError:
            pass
    return max(0.1, float(cli_timeout_s))


def build_agent_env(
    clean_env: bool,
    extra_env: Mapping[str, str],
    *,
    preserve_env: Sequence[str] = (),
) -> dict[str, str]:
    """构造 agent 子进程的环境变量(``_CLIClient`` 与 ``AgentLauncher`` 共用)。

    ``clean_env=False`` 继承当前进程全部环境变量;``True`` 只保留
    :data:`CLEAN_ENV_KEEP` 及调用方显式追加的 ``preserve_env``,其余靠
    ``extra_env`` 显式给。两种情况都强制 ``PYTHONUTF8=1``,最后叠加
    ``extra_env``(同名时 ``extra_env`` 优先)。
    """
    if clean_env:
        keep = CLEAN_ENV_KEEP | frozenset(preserve_env)
        env = {k: v for k, v in os.environ.items() if k in keep}
    else:
        env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env.update(extra_env)
    return env


class _CLIClient:
    backend_name = "cli"
    env_bin = ""        # 子类:指定可执行文件的环境变量名
    default_bin = ""    # 子类:默认可执行文件名

    def __init__(
        self,
        *,
        executable: Optional[str] = None,
        model: Optional[str] = None,
        timeout_s: Optional[float] = None,
        max_attempts: int = 2,
        frames_per_clip: int = 4,
        workdir: Optional[str] = None,
        extra_args: Sequence[str] = (),
        extra_env: Optional[dict[str, str]] = None,
        clean_env: bool = False,
    ) -> None:
        # 裸名("mcode"/"claude")交给 CreateProcess 一定 WinError 2 ——
        # 走统一的解析入口:环境变量 → PATH → 约定俗成的安装目录(见 agent_gate.agent_bin)。
        self.executable = resolve_agent_bin(
            executable or os.environ.get(self.env_bin) or self.default_bin
        )
        self.model = model or os.environ.get("AGENT_GATE_CLI_MODEL") or None
        self.timeout_s = float(timeout_s if timeout_s is not None
                               else os.environ.get("AGENT_GATE_CLI_TIMEOUT_S", "600"))
        self.max_attempts = max(1, max_attempts)
        self.frames_per_clip = frames_per_clip
        self.workdir = workdir
        self.extra_args = list(extra_args)
        self.extra_env = dict(extra_env or {})
        self.clean_env = clean_env   # True:子进程只继承 PATH 等最小环境,其余用 extra_env 显式给

    # ---- LLMClient 协议 ----
    def chat(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        media: Optional[list[dict[str, Any]]] = None,
        json_schema: Optional[dict[str, Any]] = None,
        temperature: float = 0.3,   # CLI 不支持,忽略
        top_p: float = 0.9,         # CLI 不支持,忽略
        max_tokens: int = 4096,     # CLI 不支持,忽略
    ) -> str:
        tmp = Path(tempfile.mkdtemp(prefix="agent_gate_cli_"))
        # 阶段 3.3：每次调用一个 call_id，贯穿 attempt / PID / 超时阶段；
        # 只有设置 AGENT_GATE_CLI_TRACE_FILE 才落 JSONL，默认零开销对外无感。
        trace = CallTrace(backend=self.backend_name, max_attempts=self.max_attempts,
                          timeout_budget_ms=self.timeout_s * 1000)
        trace_ctx = set_trace(trace)
        try:
            images = self._collect_images(media or [], tmp / "frames")
            hint = ""
            last = ""
            # 逐次尝试取证(2026-11-20 审查 §5.1):每次循环记一条
            # {cli_attempt, status, validation_error, raw_head} —— 模型输出/错误
            # 文本截断留证;凭据、环境变量、完整命令行一律不入记录。
            attempts: list[dict[str, Any]] = []
            for i in range(self.max_attempts):
                rec: dict[str, Any] = {"cli_attempt": i + 1}
                attempts.append(rec)
                trace.begin_attempt(i + 1)   # 与 run_process 的 timing 槽位对齐
                try:
                    out = self._invoke(system_prompt, user_prompt + hint, images, json_schema, tmp)
                    rec["status"] = "returned"
                    rec["raw_head"] = _clip_raw(out)
                    if not json_schema:
                        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                    value = parse_json_value(out) if isinstance(out, str) else out
                    errors = validate_result(json_schema, value)
                    if not errors:
                        return json.dumps(value, ensure_ascii=False)
                    last = "; ".join(errors)
                    rec["status"] = "schema_invalid"
                    rec["validation_error"] = _clip_error(last)
                except NotJSON as e:
                    # _invoke 已成功返回(out 已捕获),解析阶段失败 → raw_head 已留证
                    last = str(e)
                    rec["status"] = "not_json"
                    rec["validation_error"] = _clip_error(last)
                except _BadAnswer as e:
                    last = str(e)
                    rec["status"] = "invalid_structured_output"
                    rec["validation_error"] = _clip_error(last)
                    raw = getattr(e, "raw_head", "") or ""
                    if raw:
                        rec["raw_head"] = raw[:_ATTEMPT_RAW_HEAD_CHARS]
                except CLIBackendError as e:
                    # 传播路径(mcode transport 失败 / claude 结构化重试耗尽等):
                    # 记录本次尝试后原样上抛 —— 控制流与历史行为一致,只是多了取证。
                    # 阶段 3.4：后端传输/超时/锁等待不属于 schema 重试，
                    # 原样上抛而非再等下一轮，状态按类型细分。
                    rec["status"] = ("lock_wait_timeout"
                                     if isinstance(e, CLIBackendLockTimeout)
                                     else "backend_error")
                    rec["validation_error"] = _clip_error(str(e))
                    e.attempts = attempts  # type: ignore[attr-defined]
                    if isinstance(e, CLIBackendTimeout):
                        trace.timeout_stage = trace.timeout_stage or "cli_process"
                    trace.backend_status = rec["status"]
                    trace.sanitized_error = str(e)
                    raise
                hint = f"\n\n【上一次的答案不合格:{last}。请只输出符合 JSON Schema 的 JSON。】"
            raise CLIBackendInvalid(
                f"{self.backend_name}:{self.max_attempts} 次答案都不合格:{last}",
                attempts=attempts,
            )
        finally:
            trace.backend_status = trace.backend_status or "completed"
            trace.emit()
            reset_trace(trace_ctx)
            shutil.rmtree(tmp, ignore_errors=True)

    # ---- 内部 ----
    def _collect_images(self, media: list[dict[str, Any]], frames_dir: Path) -> list[str]:
        images: list[str] = []
        for m in media:
            path = str(m.get("path") or "")
            if not path:
                continue
            if is_image(path):
                images.append(path)
                continue
            try:
                images += extract_frames(path, m.get("in_sec"), m.get("out_sec"),
                                         frames_dir, n=self.frames_per_clip)
            except Exception:  # noqa: BLE001 — 抽不出帧就当没有图,任务照样发
                pass
        return images

    def _env(self) -> dict[str, str]:
        return build_agent_env(self.clean_env, self.extra_env)

    def _run(self, cmd: list[str], stdin_text: str, cwd: Path) -> tuple[int, str, str]:
        return run_process(cmd, stdin_text, cwd=str(self.workdir or cwd), env=self._env(),
                           timeout_s=self.timeout_s, label=self.backend_name)

    def _invoke(self, system_prompt: str, prompt: str, images: list[str],
                json_schema: Optional[dict[str, Any]], tmp: Path) -> Any:
        raise NotImplementedError


class ClaudeCLIClient(_CLIClient):
    """`claude -p`:stdin 和 stdout 都用 stream-json(图片作为内容块直接塞进首条消息)。"""

    backend_name = "claude-cli"
    env_bin = "AGENT_GATE_CLAUDE_BIN"
    default_bin = "claude"

    def __init__(self, *, max_turns: int = 6, **kw: Any) -> None:
        super().__init__(**kw)
        self.max_turns = max_turns

    def build_command(self, system_prompt: str, json_schema: Optional[dict[str, Any]]) -> list[str]:
        cmd = [self.executable, "-p",
               "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--tools", "",                       # 纯问答:不给任何内置工具
               "--strict-mcp-config",               # 不加载任何 MCP 服务
               "--disable-slash-commands",
               "--no-session-persistence",
               "--permission-mode", "dontAsk",
               "--max-turns", str(self.max_turns)]
        if system_prompt:
            cmd += ["--system-prompt", system_prompt]
        if json_schema:
            cmd += ["--json-schema", json.dumps(json_schema, ensure_ascii=False)]
        if self.model:
            cmd += ["--model", self.model]
        return cmd + self.extra_args

    def _env(self) -> dict[str, str]:
        env = super()._env()
        env.setdefault("CLAUDE_CODE_DISABLE_CLAUDE_MDS", "1")   # 不读 CLAUDE.md(沙箱实测有效)
        return env

    @staticmethod
    def build_stdin(prompt: str, images: list[str]) -> str:
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for p in images:
            try:
                data = base64.b64encode(Path(p).read_bytes()).decode("ascii")
            except OSError:
                continue
            content.append({"type": "image",
                            "source": {"type": "base64", "media_type": _mime(p), "data": data}})
        return json.dumps({"type": "user", "message": {"role": "user", "content": content}},
                          ensure_ascii=False) + "\n"

    @staticmethod
    def parse_result(stdout: str) -> dict[str, Any]:
        """stream-json 输出是逐行 JSON;最后一个 type=result 的就是结果。"""
        result: Optional[dict[str, Any]] = None
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "result":
                result = obj
        if result is None:
            raise CLIBackendFailed("claude 输出里没有 result 事件")
        return result

    def _invoke(self, system_prompt: str, prompt: str, images: list[str],
                json_schema: Optional[dict[str, Any]], tmp: Path) -> Any:
        code, out, err = self._run(self.build_command(system_prompt, json_schema),
                                   self.build_stdin(prompt, images), tmp)
        res = self.parse_result(out)
        if res.get("is_error"):
            sub = res.get("subtype")
            msg = f"claude 失败:subtype={sub} terminal_reason={res.get('terminal_reason')} " \
                  f"errors={res.get('errors')} exit={code} stderr={err.strip()[:300]}"
            if sub == "error_max_structured_output_retries":
                raise CLIBackendInvalid(msg)   # claude 自己已经重试 5 次,不再叠加重试
            raise CLIBackendFailed(msg)
        if json_schema:
            so = res.get("structured_output")
            if so is not None:
                return so
            # 实测:模型只回纯文本 JSON 时 structured_output 为空,答案在 result 里
            return str(res.get("result") or "")
        return str(res.get("result") or "")


class McodeCLIClient(_CLIClient):
    """`mcode exec`:提示词走 stdin,schema 走文件(避开 Windows 引号问题)。

    lightweight=True(默认):`--mode lightweight`,请求里没有任何工具(硬隔离)。
        代价:mcode 会忽略 --system-prompt-file,所以系统提示词被并进用户提示。
    lightweight=False:标准模式,系统提示词走 --system-prompt-file,但模型带着 bash / 读写文件等内置工具。
    """

    backend_name = "mcode-cli"
    env_bin = "AGENT_GATE_MCODE_BIN"
    default_bin = "mcode"

    def __init__(self, *, permission: str = "smart", max_steps: int = 8, lightweight: bool = True,
                 **kw: Any) -> None:
        super().__init__(**kw)
        self.permission = permission
        self.max_steps = max_steps
        self.lightweight = lightweight

    def _env(self) -> dict[str, str]:
        """阶段 4 精确绕行：仅剥离 mcode 子进程的 shim 注入变量。

        生产脚本用默认环境（clean_env=False）启动 mcode，会继承 WorkBuddy
        注入的 NODE_OPTIONS / CODEBUDDY_SAFE_DELETE_BULK_GUARD，触发 bulk guard
        拒绝 runtime 清理。这里只从 mcode 子进程环境里移除这两个变量；
        全局 shim、阈值、调用方进程环境均不变。
        """
        env = super()._env()
        return strip_mcode_shim_vars(env)

    def compose_prompt(self, system_prompt: str, prompt: str) -> str:
        if self.lightweight and system_prompt:
            return f"【角色与规则】\n{system_prompt}\n\n【任务】\n{prompt}"
        return prompt

    def build_command(self, tmp: Path, system_prompt: str, images: list[str],
                      json_schema: Optional[dict[str, Any]]) -> list[str]:
        cmd = [self.executable, "exec", "--input", "-", "--output-format", "json",
               "--permission", self.permission, "--max-steps", str(self.max_steps),
               "--timeout", f"{max(1, int(self.timeout_s))}s", "--cwd", str(tmp)]
        if self.lightweight:
            cmd += ["--mode", "lightweight"]
        elif system_prompt:
            sp = tmp / "system_prompt.txt"
            sp.write_text(system_prompt, encoding="utf-8")
            cmd += ["--system-prompt-file", str(sp)]
        if json_schema:
            sf = tmp / "output_schema.json"
            sf.write_text(json.dumps(json_schema, ensure_ascii=False), encoding="utf-8")
            cmd += ["--output-schema", str(sf)]
        for p in images:
            cmd += ["--file", p]
        if self.model:
            cmd += ["--model", self.model]
        # 标准模式带工具;mcode 0.8.8 的 PTC 会改成 run_code,恢复直接工具面。
        # lightweight 本来就没有工具,命令保持原样。
        if not self.lightweight:
            cmd += mcode_no_ptc_args(self.executable)
        return cmd + self.extra_args

    def _run(self, cmd: list[str], stdin_text: str, cwd: Path) -> tuple[int, str, str]:
        # 阶段 3.2：锁等待有独立预算，超时抛专用异常，不计入 CLI 执行 timeout。
        budget = _lock_wait_budget(self.timeout_s)
        t_acquire = time.monotonic()
        acquired = _MCODE_PROCESS_LOCK.acquire(timeout=budget)
        lock_wait_ms = (time.monotonic() - t_acquire) * 1000
        timing = current_trace()
        if timing is not None:
            if timing.last_attempt is not None:
                timing.last_attempt.lock_wait_ms = lock_wait_ms
            timing.event("lock_acquired", wait_ms=round(lock_wait_ms, 1))
        if not acquired:
            if timing is not None:
                timing.event("lock_wait_timeout", budget_ms=round(budget * 1000, 1))
                timing.timeout_stage = "mcode_lock_wait"
            raise CLIBackendLockTimeout(
                f"mcode 进程内串行锁等待超过 {budget:.1f}s 未获取")
        try:
            return super()._run(cmd, stdin_text, cwd)
        finally:
            _MCODE_PROCESS_LOCK.release()

    def _invoke(self, system_prompt: str, prompt: str, images: list[str],
                json_schema: Optional[dict[str, Any]], tmp: Path) -> Any:
        code, out, err = self._run(self.build_command(tmp, system_prompt, images, json_schema),
                                   self.compose_prompt(system_prompt, prompt), tmp)
        # 状态 envelope 不一定是最后一行:20261115 console-32312f69d6da 实证,模型
        # 成功跑完(96.5s/6215 tokens),但 mcode 打印结果后又向 stdout 追加了一行
        # eval-capture WARN,末行-only 提取把整份成功结果误杀成 status=None。
        # 改成从末尾向前扫描,取第一条能解析成 dict 且含 status 键的行
        # (写法对齐 ClaudeCLIClient.parse_result 的逐行扫描)。
        res: dict[str, Any] = {}
        for line in reversed(out.strip().splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                cand = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(cand, dict) and "status" in cand:
                res = cand
                break
        status = res.get("status")
        if status == "succeeded":
            return res.get("output")
        out_flat = out.strip()
        if "structured output did not match --output-schema" in (err + "\n" + out_flat).lower():
            raise _BadAnswer("结构化输出不合格", raw_head=out_flat[-_ATTEMPT_RAW_HEAD_CHARS:])
        error = res.get("error") or {}
        if error.get("code") == "STRUCTURED_OUTPUT_INVALID":
            # 2026-11-20 审查 §5.1:结构化输出被拒时把 stdout 尾部随 _BadAnswer
            # 带回,chat() 的尝试记录才能留到"模型这次到底输出了什么"的证据
            out_flat = out.strip()
            raise _BadAnswer(
                str(error.get("message") or "结构化输出不合格"),
                raw_head=(out_flat[-_ATTEMPT_RAW_HEAD_CHARS:] if out_flat else ""),
            )
        # 2026-11-13 留痕:exit=0 但 status 解析不到时 stderr 常为空,stdout 尾部是区分
        # 「真空返回」与「payload 在但无可解析状态行」的唯一证据(console-d7e06b50ca98
        # 复盘:当时 stdout 整个被丢弃,raw_head='' 无法定因;20261115 stdout_tail
        # 首次实证到 WARN 污染末行,提取逻辑随即改成向前扫描)。
        out_flat = out.strip()
        raise CLIBackendFailed(f"mcode 失败:exit={code} status={status} error={error or None} "
                               f"stderr={err.strip()[:300]} "
                               f"stdout_tail={(out_flat[-600:] if out_flat else '<空>')!r}")


_QODER_EXIT_ERRORS: dict[int, str] = {
    1: "一般失败",
    41: "认证失败",
    42: "参数错误",
    52: "配置错误",
    53: "turn 限制",
    54: "工具失败",
    130: "已取消",
}


class QoderCLIClient(_CLIClient):
    """`qodercli -p`:无工具、无 MCP、无会话持久化的无状态 LLM 后端。

    Qoder CLI 的 ``-o json`` 只负责输出 JSON envelope,不能约束 envelope 里的
    ``result`` 符合业务 JSON Schema;因此 Schema 被写进 stdin,解析/校验/重试
    仍由 :class:`_CLIClient` 统一完成。
    """

    backend_name = "qoder-cli"
    env_bin = "AGENT_GATE_QODER_BIN"
    default_bin = "qodercli"

    def __init__(self, *, executable: Optional[str] = None, **kw: Any) -> None:
        resolved = resolve_qoder_cli_bin(
            executable or os.environ.get(self.env_bin) or os.environ.get("QODERCLI_BIN") or self.default_bin
        )
        super().__init__(executable=resolved, **kw)

    def _env(self) -> dict[str, str]:
        return build_agent_env(self.clean_env, self.extra_env, preserve_env=QODER_ENV_KEEP)

    @staticmethod
    def compose_prompt(system_prompt: str, prompt: str, json_schema: Optional[dict[str, Any]]) -> str:
        parts: list[str] = []
        if system_prompt:
            parts.append(f"【角色与规则】\n{system_prompt}")
        if json_schema:
            parts.append(
                "【输出 JSON Schema】\n"
                + json.dumps(json_schema, ensure_ascii=False)
                + "\n只输出符合上述 Schema 的 JSON,不要解释,不要使用 Markdown 代码围栏。"
            )
        parts.append(f"【任务】\n{prompt}")
        return "\n\n".join(parts)

    def build_command(self, images: Sequence[str]) -> list[str]:
        cmd = [
            self.executable, "-p",
            "--input-format", "text", "--output-format", "json",
            "--tools", "",                       # 纯问答:不给任何内置工具
            "--mcp-config", '{"mcpServers":{}}',  # 不加载项目或用户 MCP
            "--strict-mcp-config",
            "--permission-mode", "dont_ask",
            "--no-session-persistence",
        ]
        for path in images:
            cmd += ["--attachment", str(Path(path).resolve())]
        if self.model:
            cmd += ["--model", self.model]
        return cmd + self.extra_args

    @staticmethod
    def parse_result(stdout: str) -> str:
        text = stdout.lstrip("\ufeff").strip()
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            raise CLIBackendFailed(f"qoder 输出不是单个 JSON 对象:{e}") from e
        if not isinstance(obj, dict):
            raise CLIBackendFailed("qoder 输出 JSON 顶层不是对象")
        result = obj.get("result")
        if not isinstance(result, str):
            raise CLIBackendFailed("qoder 输出缺少字符串 result 字段")
        if obj.get("is_error"):
            detail = f"subtype={obj.get('subtype')} error_code={obj.get('error_code')}"
            raise CLIBackendFailed(f"qoder 失败:{detail}")
        return result

    def _invoke(self, system_prompt: str, prompt: str, images: list[str],
                json_schema: Optional[dict[str, Any]], tmp: Path) -> Any:
        code, out, err = self._run(
            self.build_command(images),
            self.compose_prompt(system_prompt, prompt, json_schema),
            tmp,
        )
        if code != 0:
            kind = _QODER_EXIT_ERRORS.get(code, "未知 CLI 失败")
            # 1.1.100 原生 CLI 未登录实测 exit=1 + "Not logged in";SDK 文档则列出
            # exit=41。两种都按认证失败归类,避免操作员看到误导性的"一般失败"。
            if code == 1 and "not logged in" in err.lower():
                kind = "认证失败"
            raise CLIBackendFailed(
                f"qoder 失败:exit={code} kind={kind} "
                f"stderr={err.strip()[:300]} stdout_tail={(out.strip()[-600:] if out.strip() else '<空>')!r}"
            )
        return self.parse_result(out)
