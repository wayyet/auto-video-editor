"""关卡②(人工添加 BGM)恢复前服务端内容预检(第15期 §5.2/§6.1)。

背景:关卡②只认当前 Thread 的中文主草稿 ``state.draft_path``。此前恢复链路
只做通用文件安全门禁(剪映进程/草稿可解析/mtime/占用),不检查 BGM 内容,
"草稿合法但没有 BGM"仍会启动 worker,节点重读磁盘后再次 ``interrupt()``,
形成 ``202 → node.resumed → node.waiting_input → run.interrupted`` 循环。

本模块是**只读纯校验层**,供 API、服务层、Agent Gate drive 启动点和 CLI 入口
共用,保证预检口径与节点最终复检不漂移:

- 复用 ``nodes.node_12_human_add_bgm._read_zh_draft_for_gate`` 的三态读盘;
- 复用 ``draft_ops.draft_integrity._bgm_segment_count``(非配音 audio 段数);
- 路径只来自 checkpoint state values,绝不接收客户端草稿路径;
- 预检通过**不代表**关卡放行,节点内的最终磁盘复检必须保留(TOCTOU)。

不 import FastAPI/config,避免模块级副作用;重依赖一律延迟 import。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: 与 ``nodes.node_12_human_add_bgm._build_interrupt_payload`` 的 checkpoint 一致
CHECKPOINT = "②"
#: 旧 checkpoint id(历史任务/CLI --checkpoint 可能按 legacy_id 匹配)
LEGACY_CHECKPOINT = "checkpoint2_add_bgm"
DRAFT_ROLE = "zh_main"
DRAFT_NAME_HINT = "AutoVideo_<thread_id>"

HTTP_CONFLICT = 409
HTTP_UNAVAILABLE = 503

_BGM_CHECKPOINTS = frozenset({CHECKPOINT, LEGACY_CHECKPOINT})

#: 草稿读取失败的三态 → 结构化错误码(绝不当作"无 BGM"静默放行)
_READ_ERROR_CODES = {
    "missing_file": ("BGM_DRAFT_MISSING", HTTP_CONFLICT),
    "invalid_json": ("BGM_DRAFT_INVALID_JSON", HTTP_CONFLICT),
    "io_error": ("BGM_DRAFT_IO_ERROR", HTTP_UNAVAILABLE),
}


def is_bgm_checkpoint(checkpoint: Any) -> bool:
    """是否为本预检负责的关卡②(以服务端解析出的 checkpoint 为准)。"""
    return str(checkpoint or "").strip() in _BGM_CHECKPOINTS


def _iso_mtime(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(
            timespec="seconds"
        )
    except OSError:
        return None


def inspect_bgm_draft(
    values: dict[str, Any] | None,
    *,
    thread_id: str | None = None,
    include_hashes: bool = True,
) -> dict[str, Any]:
    """按节点同口径检查中文主草稿,返回 §5.2 约定的结构化结果。

    ``values`` 必须是当前 Thread 的 checkpoint state values(``draft_path``
    由服务端取数层给出)。返回字典始终含 ``ok/code/status/message`` 以及
    ``thread_id/checkpoint/draft_role/draft_path/draft_name/draft_dir``
    ``/bgm_segment_count/draft_sha256/draft_info_sha256/draft_mtime``。
    """
    from draft_ops.draft_integrity import _bgm_segment_count
    from draft_ops.draft_lock import hash_draft_files
    from nodes.node_12_human_add_bgm import (
        _read_error_detail,
        _read_zh_draft_for_gate,
    )

    state = {"draft_path": (values or {}).get("draft_path")}
    raw_path = str(state["draft_path"] or "").strip()
    path = Path(raw_path) if raw_path else None
    result: dict[str, Any] = {
        "ok": False,
        "code": "OK",
        "status": None,
        "thread_id": thread_id,
        "checkpoint": CHECKPOINT,
        "draft_role": DRAFT_ROLE,
        "draft_path": raw_path,
        "draft_name": path.parent.name if path else "",
        "draft_dir": str(path.parent) if path else "",
        "bgm_segment_count": 0,
        "draft_sha256": None,
        "draft_info_sha256": None,
        "draft_mtime": None,
        "message": "",
    }

    if path and path.is_file():
        result["draft_mtime"] = _iso_mtime(path)
        if include_hashes:
            try:
                hashes = hash_draft_files(path)
            except OSError as exc:
                result.update(
                    code="BGM_DRAFT_IO_ERROR",
                    status=HTTP_UNAVAILABLE,
                    message=f"关卡② 中文主草稿哈希审计失败,未执行 BGM 预检: {exc!r}",
                )
                return result
            result["draft_sha256"] = hashes.get("draft_content.json")
            result["draft_info_sha256"] = hashes.get("draft_info.json")

    read = _read_zh_draft_for_gate(state)
    if read.get("status") != "ok":
        code, status = _READ_ERROR_CODES.get(
            str(read.get("status")), ("BGM_DRAFT_IO_ERROR", HTTP_UNAVAILABLE)
        )
        result.update(
            code=code,
            status=status,
            message=(
                f"关卡② 中文主草稿读取失败,未执行 BGM 预检(不可当作无 BGM 放行): "
                f"{_read_error_detail(read)}"
            ),
        )
        return result

    try:
        count = _bgm_segment_count(read.get("draft"))
    except (AttributeError, TypeError) as exc:
        result.update(
            code="BGM_DRAFT_INVALID_JSON",
            status=HTTP_CONFLICT,
            message=f"关卡② 中文主草稿结构异常,无法统计 BGM 音轨段: {exc!r}",
        )
        return result
    result["bgm_segment_count"] = count
    if count == 0:
        result.update(
            ok=False,
            code="BGM_MISSING",
            status=HTTP_CONFLICT,
            message=(
                "当前中文主草稿未检测到 BGM(非配音 audio 段数=0)。请编辑指定草稿并保存后再恢复: "
                f"{raw_path or '(state.draft_path 为空)'}。"
                f"英文分支 en_branch_* 与其他 Thread 的草稿不是本关卡的检测对象。"
            ),
        )
        return result

    result.update(ok=True, code="OK", status=None, message="中文主草稿已检测到 BGM 音轨段")
    return result


def _fetch_values(thread_id: str) -> dict[str, Any]:
    """取当前 Thread 的 state values(独立取数层;单测可替换本函数)。"""
    from web.gate_state import fetch_state_values

    return fetch_state_values(thread_id)


def validate_bgm_gate_resume(
    *, thread_id: str, checkpoint: Any, values: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """恢复派发前预检;通过或非关卡②返回 None,否则返回结构化错误(含 HTTP status)。

    ``values`` 由调用方传入已有 checkpoint 取数结果以避免重复读库;省略时
    自行取数,取数失败按 503 fail-closed(不静默跳过预检)。
    """
    if not is_bgm_checkpoint(checkpoint):
        return None
    if values is None:
        try:
            values = _fetch_values(thread_id)
        except Exception as exc:  # noqa: BLE001 — checkpoint 不可读必须 fail-closed
            return {
                "ok": False,
                "code": "BGM_CHECKPOINT_UNREADABLE",
                "status": HTTP_UNAVAILABLE,
                "thread_id": thread_id,
                "checkpoint": CHECKPOINT,
                "draft_role": DRAFT_ROLE,
                "draft_path": "",
                "draft_name": "",
                "draft_dir": "",
                "bgm_segment_count": 0,
                "draft_sha256": None,
                "draft_info_sha256": None,
                "draft_mtime": None,
                "message": f"读取关卡② checkpoint state 失败,无法执行 BGM 预检: {exc}",
            }
    result = inspect_bgm_draft(values, thread_id=thread_id)
    return None if result["ok"] else result


def bgm_gate_view(values: dict[str, Any] | None, *, thread_id: str | None = None) -> dict[str, Any]:
    """gates 展示载荷用的轻量视图(不计算哈希,避免轮询时重复读双文件字节)。"""
    result = inspect_bgm_draft(values, thread_id=thread_id, include_hashes=False)
    return {
        k: result[k]
        for k in (
            "ok", "code", "thread_id", "checkpoint", "draft_role", "draft_path",
            "draft_dir", "draft_name", "bgm_segment_count", "draft_mtime", "message",
        )
    }


__all__ = [
    "CHECKPOINT", "DRAFT_NAME_HINT", "DRAFT_ROLE", "HTTP_CONFLICT", "HTTP_UNAVAILABLE",
    "bgm_gate_view", "inspect_bgm_draft", "is_bgm_checkpoint",
    "validate_bgm_gate_resume",
]
