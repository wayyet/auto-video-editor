"""剪映内容只读同步服务(第17期,2026-12-21)。

职责:
- 复用既有任务上下文能力(:mod:`web.console_service` / :mod:`web.history_service`)
  一次性解析任务目录、checkpoint state values 与中/英文草稿目录;
- 只读解析真实 ``draft_content.json``、``.autovideo_draft_build_spec.json`` 与
  资源池 JSON,返回经 DTO 白名单归一化的快照;
- 严格只读:不写任何输入文件、不触发 workflow、不修改 checkpoint/事件流;
- 响应不包含本机绝对路径、缓存文件清单、堆栈或完整异常对象。

模块不依赖 FastAPI ``Request/Response``;文件 IO 由路由侧经
``run_in_threadpool()`` 调用。节点模块(``nodes.node_10_inject_text_fx`` 等)
一律延迟导入,避免挂到 Web 应用启动路径。
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import config

#: 草稿 JSON 文件名
DRAFT_CONTENT_NAME = "draft_content.json"
#: DraftBuildSpec sidecar 文件名(与 nodes/_draft_build_spec.py 同源)
SPEC_FILE_NAME = ".autovideo_draft_build_spec.json"

#: 响应大小限制(阶段 5 执行要求 7)
MAX_TEXT_ITEMS_PER_BRANCH = 500
MAX_TEXT_CHARS = 2000
MAX_WARNINGS = 100

#: 时间范围匹配容差(微秒;SDK Timerange 与 spec 均为微秒,见阶段 8.2 往返测试)
TIME_TOLERANCE_US = 1000

#: 配置在服务进程启动时加载(与 config.py 导入期固化语义一致;仅用于响应说明)
_CONFIG_LOADED_AT = datetime.now().astimezone().isoformat(timespec="seconds")

#: 进程内并发上限(仅当前 Python 进程有效;生产为单 uvicorn 进程,多 worker 不共享)。
#: 只限制昂贵的资源 manifest hash 并发,不是跨进程分布式锁。
_SYNC_SEMAPHORE = threading.BoundedSemaphore(2)

#: 触发草稿区 partial 的草稿结构完整性问题
_STRUCTURAL_WARNINGS = frozenset({
    "materials_missing",
    "tracks_missing",
    "track_segments_invalid",
    "segment_invalid",
    "missing_material_id",
    "missing_text_material",
    "duplicate_text_material_id",
    "duplicate_material_ids",
    "invalid_text_content",
    "invalid_timerange",
    "duplicate_ref_in_segment",
    "dangling_ref",
    "ambiguous_ref",
    "invalid_extra_material_refs",
    "multiple_flowers_in_segment",
    "multiple_bubbles_in_segment",
    "text_segment_references_video_animation",
    "animation_material_empty",
    "animation_entry_invalid",
})


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _row_identity_key(row: Any, key_fields: tuple[str, ...]) -> tuple[str, ...] | None:
    if not isinstance(row, dict):
        return None
    key = tuple(str(row.get(field) or "").strip() for field in key_fields)
    return key if any(key) else None


def _dedupe_rows(rows: list[Any], key_fields: tuple[str, ...]) -> tuple[list[Any], int]:
    """按身份字段去重(保留首次出现);返回 ``(去重后行, 跳过重复数)``。"""
    out: list[Any] = []
    seen: set[tuple[str, ...]] = set()
    skipped = 0
    for row in rows:
        key = _row_identity_key(row, key_fields)
        if key is not None:
            if key in seen:
                skipped += 1
                continue
            seen.add(key)
        out.append(row)
    return out, skipped


def _dedupe_fact_rows(
    rows: list[dict[str, Any]], key_fields: tuple[str, ...]
) -> list[dict[str, Any]]:
    return _dedupe_rows(list(rows), key_fields)[0]


def _clamp_text(value: Any, limit: int = MAX_TEXT_CHARS) -> tuple[str, bool]:
    text = str(value or "")
    if len(text) <= limit:
        return text, False
    return text[:limit] + "…", True


def _normalize_text(value: Any) -> str:
    """规范化文本(折叠空白;用于草稿与 spec 的文本对账)。"""
    return " ".join(str(value or "").split())


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# ---------------------------------------------------------------------------
# 阶段 1:共享任务读取上下文
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TaskReadContext:
    """一次同步请求的任务只读上下文(任务目录/状态/state/草稿目录)。"""

    thread_id: str
    task_dir: Path
    task_status: str
    state_values: dict[str, Any]
    zh_draft_dir: Path | None
    en_draft_dir: Path | None
    checkpoint_error: str | None = None
    manifest_fallback_used: bool = False
    zh_draft_reason: str | None = None
    en_draft_reason: str | None = None


def _allowed_draft_roots() -> list[Path]:
    """允许读取草稿的根集合(outputs 任务根 + 剪映草稿库根),运行时读 config。

    与 ``web/api_console._allowed_open_roots()`` 同一 containment 规则。
    """
    roots: list[Path] = []
    for attr in ("CONSOLE_OUTPUTS_ROOT", "JIANYING_DRAFT_ROOT"):
        raw = getattr(config, attr, None)
        if raw:
            try:
                roots.append(Path(raw).resolve())
            except OSError:  # pragma: no cover - 非法配置直接忽略
                pass
    return roots


def _read_manifest(task_dir: Path) -> dict[str, Any]:
    """读取任务目录内 manifest.json(仅作服务端 fallback 证据)。"""
    path = task_dir / "manifest.json"
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_draft_dir(
    raw: Any, roots: list[Path], *, label: str
) -> tuple[Path | None, str | None]:
    """把 state/manifest 中的草稿路径解析为白名单根内的目录。

    - 输入可以是 ``draft_content.json`` 文件或草稿目录;
    - 越界/根配置缺失 → 抛 ConsoleLaunchError(400),错误文案不含绝对路径;
    - 目录不存在 → ``(None, "dir_missing")``(由调用方按 not_present 处理)。
    """
    from web.console_service import ConsoleLaunchError

    if raw is None:
        return None, "missing_path"
    if not isinstance(raw, (str, Path)):
        return None, "invalid_path_type"
    text = str(raw).strip()
    if not text:
        return None, "missing_path"
    try:
        path = Path(text)
    except (TypeError, ValueError, OSError):
        return None, "invalid_path"
    try:
        target = path.parent if path.is_file() else path
        resolved = target.resolve()
    except OSError:
        return None, "invalid_path"
    if not any(
        resolved == root or resolved.is_relative_to(root) for root in roots
    ):
        # 越界/越界 symlink/根配置缺失统一 400;不返回本机路径
        raise ConsoleLaunchError("草稿路径越界，拒绝读取", status_code=400)
    if not resolved.exists():
        return None, "dir_missing"
    if not resolved.is_dir():
        return None, "not_a_directory"
    return resolved, None


def read_task_context(
    thread_id: str, *, outputs_root: Path | None = None
) -> TaskReadContext:
    """解析任务只读上下文:任务目录/状态/一次 checkpoint/中英文草稿目录。"""
    from web import console_service, history_service
    from web.console_uploads import validate_thread_id

    tid = validate_thread_id(thread_id)

    if outputs_root is None and history_service.catalog_enabled():
        try:
            detail = history_service.get_run_detail(tid)
        except history_service.HistoryStoreUnavailable as exc:
            raise console_service.ConsoleLaunchError(
                "历史数据库暂时不可用", status_code=503
            ) from exc
        if detail is None:
            raise console_service.ConsoleLaunchError(
                f"任务不存在: {tid}", status_code=404
            )
        task_dir = Path(detail["task_dir"])
        task_status = str(detail.get("state") or "unknown")
    else:
        try:
            record, task_dir = console_service._load_record_and_dir(
                tid, outputs_root=outputs_root
            )
        except console_service.ConsoleLaunchError as exc:
            if exc.status_code == 503:
                raise console_service.ConsoleLaunchError(
                    "历史数据库暂时不可用", status_code=503
                ) from exc
            raise
        try:
            task_status = str(console_service.reconcile_run_state(record, tid))
        except Exception:  # noqa: BLE001 - 调和失败不阻断只读采集
            task_status = str(record.get("status") or "unknown")

    # checkpoint state values 每次请求最多读取一次
    checkpoint_error: str | None = None
    state_values: dict[str, Any] = {}
    try:
        state_values = dict(console_service._fetch_checkpoint_values(tid) or {})
    except Exception:  # noqa: BLE001 - 局部降级,不暴露异常文本
        checkpoint_error = "checkpoint_unreadable"

    manifest = _read_manifest(task_dir)
    roots = _allowed_draft_roots()

    zh_raw = state_values.get("draft_path")
    manifest_fallback_used = False
    if not _nonempty_str(zh_raw):
        fallback = manifest.get("draft_path")
        if _nonempty_str(fallback):
            zh_raw = fallback
            manifest_fallback_used = True
    zh_dir, zh_reason = _resolve_draft_dir(zh_raw, roots, label="zh")

    en_raw = state_values.get("draft_dir_en_branch")
    en_dir, en_reason = _resolve_draft_dir(en_raw, roots, label="en")
    if checkpoint_error and not _nonempty_str(en_raw):
        en_reason = "checkpoint_unreadable"

    # checkpoint 完全不可用且没有任何可用草稿上下文 → 503(有 manifest 回退则
    # 允许草稿区部分成功,见阶段 2.3 局部失败策略)
    if checkpoint_error and zh_dir is None and en_dir is None:
        raise console_service.ConsoleLaunchError(
            "checkpoint 不可读，且无可用任务草稿上下文", status_code=503
        )

    return TaskReadContext(
        thread_id=tid,
        task_dir=task_dir,
        task_status=task_status,
        state_values=state_values,
        zh_draft_dir=zh_dir,
        en_draft_dir=en_dir,
        checkpoint_error=checkpoint_error,
        manifest_fallback_used=manifest_fallback_used,
        zh_draft_reason=zh_reason,
        en_draft_reason=en_reason,
    )


# ---------------------------------------------------------------------------
# 阶段 2:草稿 JSON / spec 只读解析
# ---------------------------------------------------------------------------
def _read_text(path: Path) -> str:
    """单文件文本读取(单测可 monkeypatch 注入读期间变更)。"""
    return path.read_text(encoding="utf-8")


def _read_json_stable(path: Path) -> tuple[Any | None, str, bool]:
    """稳定读取单个 JSON:返回 ``(doc, status, changed)``。

    status ∈ ``ok / not_present / invalid_json / unavailable``;
    changed 表示读取前后 stat(mtime_ns/size) 发生变化。
    """
    try:
        before = path.stat()
    except FileNotFoundError:
        return None, "not_present", False
    except OSError:
        return None, "unavailable", False
    if not path.is_file():
        return None, "not_present", False
    try:
        raw = _read_text(path)
    except OSError:
        return None, "unavailable", False
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        doc = None
    try:
        after = path.stat()
    except OSError:
        changed = True
    else:
        changed = (
            after.st_mtime_ns != before.st_mtime_ns
            or after.st_size != before.st_size
        )
    if doc is None:
        return None, "invalid_json", changed
    return doc, "ok", changed


def _load_spec_stable(draft_dir: Path) -> tuple[Any | None, str, bool]:
    """读取 DraftBuildSpec sidecar;返回 ``(spec, status, changed)``。"""
    from jianying_sdk.spec import DraftBuildSpec

    path = draft_dir / SPEC_FILE_NAME
    doc, status, changed = _read_json_stable(path)
    if status != "ok":
        return None, status, changed
    try:
        spec = DraftBuildSpec.model_validate(doc)
    except Exception:  # noqa: BLE001 - Pydantic 校验失败统一 schema_invalid
        return None, "schema_invalid", changed
    return spec, "ok", changed


def _parse_text_content(raw: Any) -> tuple[dict[str, Any] | None, str, str]:
    """解析 text material 的 content;返回 ``(doc, parse_status, text)``。

    parse_status ∈ ``json_ok / plain / invalid_json / missing_content``。
    """
    if isinstance(raw, str):
        if raw.lstrip().startswith("{"):
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                return None, "invalid_json", ""
            if not isinstance(data, dict):
                return None, "invalid_json", ""
            text = data.get("text")
            if not isinstance(text, str):
                return None, "invalid_json", ""
            return data, "json_ok", text
        return None, "plain", raw
    if raw is None:
        return None, "missing_content", ""
    return None, "invalid_json", ""


def _timerange_us(seg: dict[str, Any]) -> tuple[int | None, int | None]:
    """读取 segment.target_timerange(微秒);无效返回 (None, None)。"""
    tr = seg.get("target_timerange")
    if not isinstance(tr, dict):
        return None, None
    start = _int_or_none(tr.get("start"))
    duration = _int_or_none(tr.get("duration"))
    if start is None or duration is None or start < 0 or duration <= 0:
        return None, None
    return start, start + duration


def _is_hook_track(track: dict[str, Any]) -> bool:
    from jy_common.hook_title import HOOK_TITLE_TRACK_NAME, HOOK_TRACK_ID

    return (
        str(track.get("id") or "") == HOOK_TRACK_ID
        or str(track.get("name") or "") == HOOK_TITLE_TRACK_NAME
    )


def _track_language(track_name: str, default_language: str) -> str:
    """按已确认轨道名映射推断语言;无法确定时返回 ``unknown``。"""
    lowered = str(track_name or "").strip().lower()
    if lowered in ("subtitles", "subtitle", "字幕"):
        return default_language
    if "english" in lowered or lowered.endswith("_en") or lowered.startswith("en_") or "_en_" in lowered:
        return "en"
    if "chinese" in lowered or lowered.endswith("_zh") or lowered.startswith("zh_") or "_zh_" in lowered or "中文" in str(track_name or ""):
        return "zh"
    return "unknown"


def _index_materials(
    materials: dict[str, Any],
) -> tuple[dict[str, list[tuple[str, dict[str, Any]]]], set[str]]:
    """建立 materials 全桶唯一索引;返回 ``(index, duplicate_ids)``。"""
    index: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for bucket, items in materials.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            mid = item.get("id")
            if not isinstance(mid, str) or not mid.strip():
                continue
            index.setdefault(mid.strip(), []).append((str(bucket), item))
    duplicates = {mid for mid, hits in index.items() if len(hits) > 1}
    return index, duplicates


def _spec_text_variants(sub: Any) -> set[str]:
    out: set[str] = set()
    for value in (getattr(sub, "text", None), getattr(sub, "wrap_content", None)):
        norm = _normalize_text(value)
        if norm:
            out.add(norm)
    return out


def _match_draft_items(
    items: list[dict[str, Any]], spec_subs: list[Any]
) -> tuple[list[dict[str, Any]], int]:
    """把草稿文本条目与 spec 字幕按时间/规范化文本匹配(可复算、不按数组顺序猜)。

    Returns:
        ``(unmatched, ambiguous_count)``;每个 item 的 match_status 被就地更新。
    """
    norm_subs = [(sub, _spec_text_variants(sub)) for sub in spec_subs]
    ambiguous_count = 0
    for item in items:
        if (
            item["content_status"] != "ok"
            or item["start_us"] is None
            or item["end_us"] is None
        ):
            item["match_status"] = "unmatched_draft_text"
            continue
        text_norm = _normalize_text(item["text"])
        start = int(item["start_us"])
        end = int(item["end_us"])
        time_cands = [
            sub
            for sub in spec_subs
            if abs(start - int(sub.start_us)) <= TIME_TOLERANCE_US
            and abs(end - int(sub.end_us)) <= TIME_TOLERANCE_US
        ]
        chosen = None
        if len(time_cands) == 1:
            chosen = time_cands[0]
        elif len(time_cands) > 1:
            cand_ids = {id(s) for s in time_cands}
            text_cands = [
                sub for sub, variants in norm_subs
                if id(sub) in cand_ids and text_norm and text_norm in variants
            ]
            if len(text_cands) == 1:
                chosen = text_cands[0]
            else:
                item["match_status"] = "ambiguous"
                item["candidate_subtitle_ids"] = [str(s.subtitle_id) for s in time_cands]
                ambiguous_count += 1
                continue
        else:
            text_cands = [
                sub for sub, variants in norm_subs
                if text_norm and text_norm in variants
            ]
            if len(text_cands) == 1:
                chosen = text_cands[0]
            elif len(text_cands) > 1:
                item["match_status"] = "ambiguous"
                item["candidate_subtitle_ids"] = [str(s.subtitle_id) for s in text_cands]
                ambiguous_count += 1
                continue
            else:
                item["match_status"] = "unmatched_draft_text"
                continue

        variants = next(v for s, v in norm_subs if id(s) == id(chosen))
        item["subtitle_id"] = str(chosen.subtitle_id)
        item["spec_text"] = _clamp_text(chosen.text)[0]
        item["wrap_content"] = (
            _clamp_text(chosen.wrap_content)[0] if chosen.wrap_content is not None else None
        )
        item["spec_start_us"] = int(chosen.start_us)
        item["spec_end_us"] = int(chosen.end_us)
        item["spec_text_differs"] = text_norm not in variants
        item["time_differs"] = (
            start != int(chosen.start_us) or end != int(chosen.end_us)
        )
        item["match_status"] = "matched"

    # 多对一(spec 同一条字幕被多个草稿段命中)→ 全部标 ambiguous,不自动合并
    by_sid: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item["match_status"] == "matched" and item["subtitle_id"]:
            by_sid.setdefault(str(item["subtitle_id"]), []).append(item)
    for sid, group in by_sid.items():
        if len(group) > 1:
            for item in group:
                item["match_status"] = "ambiguous"
                item["candidate_subtitle_ids"] = [sid]
                item["subtitle_id"] = None
                ambiguous_count += 1

    unmatched: list[dict[str, Any]] = []
    for item in items:
        if item["match_status"] == "unmatched_draft_text":
            unmatched.append({
                "kind": "draft_text",
                "material_id": item["material_id"],
                "text": item["text"],
                "start_us": item["start_us"],
                "end_us": item["end_us"],
                "track_name": item["track_name"],
            })
        elif item["match_status"] == "ambiguous":
            unmatched.append({
                "kind": "ambiguous",
                "material_id": item["material_id"],
                "text": item["text"],
                "candidate_subtitle_ids": list(item["candidate_subtitle_ids"]),
            })
    matched_sids = {
        str(item["subtitle_id"])
        for item in items
        if item["match_status"] == "matched" and item["subtitle_id"]
    }
    for sub in spec_subs:
        sid = str(sub.subtitle_id)
        if sid not in matched_sids:
            unmatched.append({
                "kind": "spec_subtitle",
                "subtitle_id": sid,
                "text": str(sub.text),
                "start_us": int(sub.start_us),
                "end_us": int(sub.end_us),
            })
    return unmatched, ambiguous_count


def _spec_fallback_items(spec: Any, language: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for sub in spec.subtitles:
        if sub.language != language:
            continue
        text, truncated = _clamp_text(sub.text or sub.wrap_content or "")
        items.append({
            "track_name": "",
            "material_id": "",
            "text": text,
            "start_us": int(sub.start_us),
            "end_us": int(sub.end_us),
            "duration_us": int(sub.end_us) - int(sub.start_us),
            "language": str(sub.language),
            "is_opening_title": False,
            "content_status": "spec_only",
            "text_truncated": truncated,
            "source": "spec_fallback",
            "match_status": "unmatched_spec_subtitle",
            "subtitle_id": str(sub.subtitle_id),
            "candidate_subtitle_ids": [],
            "spec_text": _clamp_text(sub.text)[0],
            "spec_text_differs": False,
            "wrap_content": (
                _clamp_text(sub.wrap_content)[0] if sub.wrap_content is not None else None
            ),
            "spec_start_us": int(sub.start_us),
            "spec_end_us": int(sub.end_us),
            "time_differs": False,
        })
    return items


def _empty_segment_item(
    *,
    track_name: str,
    material_id: str,
    text: str,
    text_truncated: bool,
    start_us: int | None,
    end_us: int | None,
    language: str,
    is_hook: bool,
    content_status: str,
) -> dict[str, Any]:
    duration_us = (
        end_us - start_us
        if start_us is not None and end_us is not None
        else None
    )
    return {
        "track_name": track_name,
        "material_id": material_id,
        "text": text,
        "start_us": start_us,
        "end_us": end_us,
        "duration_us": duration_us,
        "language": language,
        "is_opening_title": bool(is_hook),
        "content_status": content_status,
        "text_truncated": text_truncated,
        "source": "draft",
        "match_status": "unmatched_draft_text",
        "subtitle_id": None,
        "candidate_subtitle_ids": [],
        "spec_text": None,
        "spec_text_differs": False,
        "wrap_content": None,
        "spec_start_us": None,
        "spec_end_us": None,
        "time_differs": False,
    }


def _build_segment_record(
    seg: dict[str, Any],
    *,
    track_name: str,
    language: str,
    texts_by_id: dict[str, list[dict[str, Any]]],
    is_hook: bool,
) -> dict[str, Any]:
    warnings: list[str] = []
    material_id = str(seg.get("material_id") or "").strip()
    candidates = texts_by_id.get(material_id) or []
    text_material: dict[str, Any] | None = None
    content_doc: dict[str, Any] | None = None
    content_parse = "missing_material"
    content_status = "ok"
    text = ""
    if not material_id:
        content_status = "missing_material_id"
        content_parse = "missing_material_id"
        warnings.append("missing_material_id")
    elif not candidates:
        content_status = "missing_text_material"
        content_parse = "missing_material"
        warnings.append("missing_text_material")
    elif len(candidates) > 1:
        content_status = "duplicate_text_material_id"
        content_parse = "duplicate_material_id"
        warnings.append("duplicate_text_material_id")
    else:
        text_material = candidates[0]
        content_doc, parse_status, raw_text = _parse_text_content(text_material.get("content"))
        if parse_status == "json_ok":
            content_parse = "json_ok"
            text = raw_text
        elif parse_status == "plain":
            content_parse = "plain"
            text = raw_text
        elif parse_status == "missing_content":
            content_status = "missing_content"
            content_parse = "missing_content"
            warnings.append("invalid_text_content")
        else:
            content_status = "invalid_json"
            content_parse = "invalid_json"
            warnings.append("invalid_text_content")

    start_us, end_us = _timerange_us(seg)
    if start_us is None:
        warnings.append("invalid_timerange")
    display_text, truncated = _clamp_text(text)
    if truncated:
        warnings.append("text_truncated")
    item = _empty_segment_item(
        track_name=track_name,
        material_id=material_id,
        text=display_text,
        text_truncated=truncated,
        start_us=start_us,
        end_us=end_us,
        language=_track_language(track_name, language) if not is_hook else language,
        is_hook=is_hook,
        content_status=content_status,
    )
    return {
        "segment": seg,
        "track_name": track_name,
        "is_hook": is_hook,
        "item": item,
        "text_material": text_material,
        "content_doc": content_doc,
        "content_parse": content_parse,
        "content_ok": content_status == "ok",
        "warnings": warnings,
    }


def _extract_opening_title(hook_records: list[dict[str, Any]]) -> dict[str, Any]:
    if not hook_records:
        return {
            "status": "not_present",
            "text": "",
            "track_name": "",
            "material_id": "",
            "warnings": [],
        }
    for rec in hook_records:
        item = rec["item"]
        if rec["content_ok"] and item["text"]:
            return {
                "status": "ok",
                "text": item["text"],
                "track_name": rec["track_name"],
                "material_id": item["material_id"],
                "warnings": [],
            }
    if any(rec["content_ok"] for rec in hook_records):
        rec = hook_records[0]
        return {
            "status": "ok",
            "text": "",
            "track_name": rec["track_name"],
            "material_id": rec["item"]["material_id"],
            "warnings": [],
        }
    rec = hook_records[0]
    return {
        "status": "unavailable",
        "text": "",
        "track_name": rec["track_name"],
        "material_id": rec["item"]["material_id"],
        "warnings": ["opening_title_material_unreadable"],
    }


def _collect_decorations(
    records: list[dict[str, Any]],
    materials: dict[str, Any],
    index: dict[str, list[tuple[str, dict[str, Any]]]],
    duplicate_ids: set[str],
    spec: Any | None,
    language: str,
) -> dict[str, Any]:
    """解析文本段 refs → 花字/气泡/动画素材事实(实际应用/归属/孤立)。"""
    from draft_ops.draft_integrity import is_pipeline_owned_flower

    warnings: list[str] = []
    planned_flowers: set[str] = set()
    planned_bubbles: set[str] = set()
    planned_animations: set[str] = set()
    if spec is not None:
        for deco in spec.text_decorations:
            if deco.text_effect is not None and str(deco.text_effect.effect_id or ""):
                planned_flowers.add(str(deco.text_effect.effect_id))
            if deco.text_bubble is not None and str(deco.text_bubble.effect_id or ""):
                planned_bubbles.add(str(deco.text_bubble.effect_id))
            for anim in deco.animations:
                if str(anim.effect_id or ""):
                    planned_animations.add(str(anim.effect_id))

    referenced_ids: set[str] = set()
    applied_flowers: list[dict[str, Any]] = []
    applied_bubbles: list[dict[str, Any]] = []
    applied_animations: list[dict[str, Any]] = []
    hook_animations: list[dict[str, Any]] = []
    inconsistency_count = 0

    def _subtitle_refs(rec: dict[str, Any]) -> tuple[str, Any]:
        text_material = rec["text_material"]
        subtitle_material_id = (
            str(text_material.get("id") or "")
            if isinstance(text_material, dict)
            else str(rec["segment"].get("material_id") or "")
        )
        return subtitle_material_id, rec["item"].get("subtitle_id")

    for rec in records:
        seg = rec["segment"]
        item = rec["item"]
        text_material = rec["text_material"]
        content_doc = rec["content_doc"]
        content_parse = rec["content_parse"]
        subtitle_material_id, subtitle_id = _subtitle_refs(rec)
        text_preview = str(item.get("text") or "")[:80]

        refs_raw = seg.get("extra_material_refs")
        refs: list[str] = []
        if refs_raw is None:
            refs = []
        elif not isinstance(refs_raw, list):
            warnings.append("invalid_extra_material_refs")
        else:
            refs = [str(r) for r in refs_raw if r is not None]
        duplicate_refs = len(refs) != len(set(refs))
        if duplicate_refs:
            warnings.append("duplicate_ref_in_segment")
        resolved_refs: list[tuple[str, str, dict[str, Any]]] = []
        refs_incomplete = duplicate_refs
        for ref in refs:
            referenced_ids.add(ref)
            hits = index.get(ref) or []
            if len(hits) == 0:
                warnings.append("dangling_ref")
                refs_incomplete = True
            elif len(hits) > 1:
                warnings.append("ambiguous_ref")
                refs_incomplete = True
            else:
                resolved_refs.append((ref, hits[0][0], hits[0][1]))
        if duplicate_ids:
            refs_incomplete = True

        flower_refs = [
            (ref, mat)
            for ref, bucket, mat in resolved_refs
            if bucket == "effects" and str(mat.get("type") or "") == "text_effect"
        ]
        bubble_refs = [
            (ref, mat)
            for ref, bucket, mat in resolved_refs
            if bucket == "effects" and str(mat.get("type") or "") == "text_shape"
        ]
        anim_refs = [
            (ref, mat)
            for ref, bucket, mat in resolved_refs
            if bucket == "material_animations"
        ]

        effect_style: dict[str, Any] | None = None
        effect_style_invalid = False
        if content_parse == "json_ok" and isinstance(content_doc, dict):
            styles = content_doc.get("styles")
            if isinstance(styles, list) and styles and isinstance(styles[0], dict):
                es = styles[0].get("effectStyle")
                if isinstance(es, dict):
                    effect_style = es
                elif es is not None:
                    effect_style_invalid = True
        elif content_parse not in ("plain", "json_ok"):
            effect_style_invalid = True

        # ---- 花字 ----
        if len(flower_refs) > 1:
            warnings.append("multiple_flowers_in_segment")
        for ref, mat in flower_refs:
            mid = str(mat.get("id") or ref)
            effect_id = str(mat.get("effect_id") or "")
            resource_id = str(mat.get("resource_id") or "")
            md5 = str(mat.get("md5") or "")
            name = str(mat.get("name") or "")
            role = str(mat.get("autovideo_role") or "")
            identity_complete = bool(effect_id and resource_id)
            if text_material is None or not identity_complete or refs_incomplete:
                ownership = "unknown"
            elif is_pipeline_owned_flower(role, effect_id, planned_flowers):
                ownership = "pipeline_owned"
            else:
                ownership = "manual_or_unattributed"
            if text_material is None:
                consistency = "unknown"
                applied: Any = "unknown"
            elif refs_incomplete or len(flower_refs) > 1:
                consistency = "inconsistent"
                applied = False
            elif not rec["content_ok"] or effect_style_invalid or effect_style is None:
                consistency = "inconsistent"
                applied = False
            else:
                es_id = str(effect_style.get("id") or "")
                es_path = str(effect_style.get("path") or "")
                if es_id != effect_id or es_path != str(mat.get("path") or ""):
                    consistency = "inconsistent"
                    applied = False
                else:
                    consistency = "ok"
                    applied = True
            if consistency != "ok":
                inconsistency_count += 1
            applied_flowers.append({
                "language": language,
                "material_id": mid,
                "effect_id": effect_id,
                "resource_id": resource_id,
                "md5": md5,
                "name": name,
                "draft_applied": applied,
                "consistency": consistency,
                "ownership": ownership,
                "gui_verified": "unknown",
                "subtitle_material_id": subtitle_material_id,
                "subtitle_id": subtitle_id,
                "text_preview": text_preview,
                "track_name": rec["track_name"],
            })

        # ---- 气泡(与花字互斥;单独记录)----
        if len(bubble_refs) > 1:
            warnings.append("multiple_bubbles_in_segment")
        for ref, mat in bubble_refs:
            mid = str(mat.get("id") or ref)
            effect_id = str(mat.get("effect_id") or "")
            resource_id = str(mat.get("resource_id") or "")
            name = str(mat.get("name") or "")
            identity_complete = bool(effect_id and resource_id)
            if text_material is None or not identity_complete or refs_incomplete:
                ownership = "unknown"
            elif effect_id in planned_bubbles:
                ownership = "pipeline_owned"
            else:
                ownership = "manual_or_unattributed"
            if text_material is None:
                consistency = "unknown"
                applied = "unknown"
            elif refs_incomplete or len(bubble_refs) > 1:
                consistency = "inconsistent"
                applied = False
            else:
                consistency = "ok"
                applied = True
            if consistency != "ok":
                inconsistency_count += 1
            applied_bubbles.append({
                "language": language,
                "material_id": mid,
                "effect_id": effect_id,
                "resource_id": resource_id,
                "name": name,
                "draft_applied": applied,
                "consistency": consistency,
                "ownership": ownership,
                "gui_verified": "unknown",
                "subtitle_material_id": subtitle_material_id,
                "subtitle_id": subtitle_id,
                "text_preview": text_preview,
                "track_name": rec["track_name"],
            })

        # ---- 动画 ----
        for ref, mat in anim_refs:
            mid = str(mat.get("id") or ref)
            entries = mat.get("animations")
            if not isinstance(entries, list) or not entries:
                warnings.append("animation_material_empty")
                inconsistency_count += 1
                fact = {
                    "language": language,
                    "material_id": mid,
                    "entry_id": "",
                    "name": "",
                    "type": "",
                    "effect_id": "",
                    "resource_id": "",
                    "md5": "",
                    "start": None,
                    "duration": None,
                    "identity_complete": False,
                    "draft_applied": False if text_material is not None else "unknown",
                    "consistency": "inconsistent" if text_material is not None else "unknown",
                    "ownership": "unknown",
                    "gui_verified": "unknown",
                    "subtitle_material_id": subtitle_material_id,
                    "subtitle_id": subtitle_id,
                    "text_preview": text_preview,
                    "track_name": rec["track_name"],
                }
                (hook_animations if rec["is_hook"] else applied_animations).append(fact)
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    warnings.append("animation_entry_invalid")
                    inconsistency_count += 1
                    continue
                effect_id = str(entry.get("effect_id") or "")
                resource_id = str(entry.get("resource_id") or "")
                md5 = str(entry.get("md5") or "")
                name = str(entry.get("name") or "")
                etype = str(entry.get("type") or "")
                material_type = str(entry.get("material_type") or "")
                is_video = material_type == "video"
                identity_complete = bool(effect_id and resource_id)
                if is_video:
                    warnings.append("text_segment_references_video_animation")
                if not identity_complete or text_material is None or refs_incomplete:
                    ownership = "unknown"
                elif rec["is_hook"] and mid.startswith("anim-hook-title-"):
                    ownership = "pipeline_owned"
                elif effect_id in planned_animations:
                    ownership = "pipeline_owned"
                else:
                    ownership = "manual_or_unattributed"
                if text_material is None:
                    consistency = "unknown"
                    applied = "unknown"
                elif is_video or refs_incomplete:
                    consistency = "inconsistent"
                    applied = False
                else:
                    consistency = "ok"
                    applied = True
                if consistency != "ok":
                    inconsistency_count += 1
                fact = {
                    "language": language,
                    "material_id": mid,
                    "entry_id": str(entry.get("id") or ""),
                    "name": name,
                    "type": etype,
                    "effect_id": effect_id,
                    "resource_id": resource_id,
                    "md5": md5,
                    "start": _int_or_none(entry.get("start")),
                    "duration": _int_or_none(entry.get("duration")),
                    "identity_complete": identity_complete,
                    "draft_applied": applied,
                    "consistency": consistency,
                    "ownership": ownership,
                    "gui_verified": "unknown",
                    "subtitle_material_id": subtitle_material_id,
                    "subtitle_id": subtitle_id,
                    "text_preview": text_preview,
                    "track_name": rec["track_name"],
                }
                (hook_animations if rec["is_hook"] else applied_animations).append(fact)

    # ---- 孤立素材(存在于 materials 但没有任何文本段引用)----
    orphan_flowers: list[dict[str, Any]] = []
    orphan_bubbles: list[dict[str, Any]] = []
    orphan_animations: list[dict[str, Any]] = []
    effects = materials.get("effects")
    if isinstance(effects, list):
        for mat in effects:
            if not isinstance(mat, dict):
                continue
            mid = str(mat.get("id") or "").strip()
            if not mid or mid in referenced_ids:
                continue
            mtype = str(mat.get("type") or "")
            effect_id = str(mat.get("effect_id") or "")
            resource_id = str(mat.get("resource_id") or "")
            role = str(mat.get("autovideo_role") or "")
            if mtype == "text_effect":
                if is_pipeline_owned_flower(role, effect_id, planned_flowers):
                    ownership = "pipeline_owned"
                elif effect_id and resource_id:
                    ownership = "manual_or_unattributed"
                else:
                    ownership = "unknown"
                orphan_flowers.append({
                    "language": language,
                    "kind": "text_effect",
                    "material_id": mid,
                    "effect_id": effect_id,
                    "resource_id": resource_id,
                    "md5": str(mat.get("md5") or ""),
                    "name": str(mat.get("name") or ""),
                    "ownership": ownership,
                })
            elif mtype == "text_shape":
                if effect_id in planned_bubbles:
                    ownership = "pipeline_owned"
                elif effect_id and resource_id:
                    ownership = "manual_or_unattributed"
                else:
                    ownership = "unknown"
                orphan_bubbles.append({
                    "language": language,
                    "kind": "text_shape",
                    "material_id": mid,
                    "effect_id": effect_id,
                    "resource_id": resource_id,
                    "name": str(mat.get("name") or ""),
                    "ownership": ownership,
                })
    anims = materials.get("material_animations")
    if isinstance(anims, list):
        for mat in anims:
            if not isinstance(mat, dict):
                continue
            mid = str(mat.get("id") or "").strip()
            if not mid or mid in referenced_ids:
                continue
            entries = mat.get("animations")
            if not isinstance(entries, list) or not entries:
                orphan_animations.append({
                    "language": language,
                    "material_id": mid,
                    "entry_id": "",
                    "name": "",
                    "type": "",
                    "effect_id": "",
                    "resource_id": "",
                    "md5": "",
                    "start": None,
                    "duration": None,
                    "identity_complete": False,
                    "ownership": "unknown",
                })
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                effect_id = str(entry.get("effect_id") or "")
                resource_id = str(entry.get("resource_id") or "")
                identity_complete = bool(effect_id and resource_id)
                if not identity_complete:
                    ownership = "unknown"
                elif effect_id in planned_animations:
                    ownership = "pipeline_owned"
                else:
                    ownership = "manual_or_unattributed"
                orphan_animations.append({
                    "language": language,
                    "material_id": mid,
                    "entry_id": str(entry.get("id") or ""),
                    "name": str(entry.get("name") or ""),
                    "type": str(entry.get("type") or ""),
                    "effect_id": effect_id,
                    "resource_id": resource_id,
                    "md5": str(entry.get("md5") or ""),
                    "start": _int_or_none(entry.get("start")),
                    "duration": _int_or_none(entry.get("duration")),
                    "identity_complete": identity_complete,
                    "ownership": ownership,
                })

    return {
        "warnings": _dedupe(warnings),
        "applied_flowers": applied_flowers,
        "applied_bubbles": applied_bubbles,
        "applied_animations": applied_animations,
        "hook_animations": hook_animations,
        "orphan_flowers": orphan_flowers,
        "orphan_bubbles": orphan_bubbles,
        "orphan_animations": orphan_animations,
        "planned_flower_ids": sorted(planned_flowers),
        "planned_bubble_ids": sorted(planned_bubbles),
        "planned_animation_ids": sorted(planned_animations),
        "inconsistency_count": inconsistency_count,
    }


def _empty_resource_associations() -> dict[str, int]:
    """第18期阶段4:草稿关联统计的零值结构(仅计数,不含本机路径)。"""
    return {
        "material_row_count": 0,
        "material_unique_id_count": 0,
        "material_duplicate_id_count": 0,
        "material_same_identity_duplicate_count": 0,
        "material_identity_conflict_count": 0,
        "raw_ref_count": 0,
        "unique_ref_count": 0,
        "distinct_ref_count": 0,
        "duplicate_ref_count": 0,
        "dangling_ref_count": 0,
        "unique_resource_identities": 0,
        "association_resolved_count": 0,
        "ambiguous_association_count": 0,
    }


def _resource_associations_from_payload(
    payload: dict[str, Any], *, language: str, draft_dir_name: str = ""
) -> dict[str, int]:
    """复用候选解析器纯函数统计草稿关联计数(不修改草稿/不复制资源)。"""
    try:
        from jy_common.jianying_resource_candidates import (
            parse_draft_resource_candidates,
        )

        draft_rel = (
            f"{draft_dir_name}/{DRAFT_CONTENT_NAME}"
            if draft_dir_name
            else DRAFT_CONTENT_NAME
        )
        parsed = parse_draft_resource_candidates(
            payload, language=language, draft_rel_path=draft_rel
        )
    except Exception:  # noqa: BLE001 - 统计失败不阻断快照
        return _empty_resource_associations()
    summary = parsed.get("summary") if isinstance(parsed, dict) else {}
    out = _empty_resource_associations()
    if isinstance(summary, dict):
        for key in out:
            try:
                out[key] = int(summary.get(key) or 0)
            except (TypeError, ValueError):
                out[key] = 0
    return out


def _merge_resource_associations(
    *stats: dict[str, Any] | None,
) -> dict[str, int]:
    out = _empty_resource_associations()
    for stat in stats:
        if not isinstance(stat, dict):
            continue
        for key in out:
            try:
                out[key] += int(stat.get(key) or 0)
            except (TypeError, ValueError):
                continue
    return out


def _parse_draft_payload(
    payload: dict[str, Any], language: str, spec: Any | None
) -> dict[str, Any]:
    """解析单份草稿 payload:普通字幕文本 + Hook 标题 + 装饰事实。"""
    warnings: list[str] = []
    truncated = False
    materials = payload.get("materials")
    if not isinstance(materials, dict):
        materials = {}
        warnings.append("materials_missing")
    tracks_raw = payload.get("tracks")
    if not isinstance(tracks_raw, list):
        tracks_raw = []
        warnings.append("tracks_missing")

    texts_by_id: dict[str, list[dict[str, Any]]] = {}
    texts_raw = materials.get("texts")
    if isinstance(texts_raw, list):
        for mat in texts_raw:
            if not isinstance(mat, dict):
                continue
            mid = mat.get("id")
            if isinstance(mid, str) and mid.strip():
                texts_by_id.setdefault(mid.strip(), []).append(mat)
    material_index, duplicate_ids = _index_materials(materials)
    if duplicate_ids:
        warnings.append("duplicate_material_ids")

    regular_records: list[dict[str, Any]] = []
    hook_records: list[dict[str, Any]] = []
    for track in tracks_raw:
        if not isinstance(track, dict) or str(track.get("type") or "") != "text":
            continue
        is_hook = _is_hook_track(track)
        track_name = str(track.get("name") or "")
        segs = track.get("segments")
        if not isinstance(segs, list):
            warnings.append("track_segments_invalid")
            continue
        for seg in segs:
            if not isinstance(seg, dict):
                warnings.append("segment_invalid")
                continue
            record = _build_segment_record(
                seg,
                track_name=track_name,
                language=language,
                texts_by_id=texts_by_id,
                is_hook=is_hook,
            )
            warnings.extend(record["warnings"])
            if is_hook:
                hook_records.append(record)
            else:
                regular_records.append(record)

    items = [rec["item"] for rec in regular_records]
    if len(items) > MAX_TEXT_ITEMS_PER_BRANCH:
        items = items[:MAX_TEXT_ITEMS_PER_BRANCH]
        truncated = True
        warnings.append("text_items_truncated")
        kept_ids = {id(item) for item in items}
        regular_records = [rec for rec in regular_records if id(rec["item"]) in kept_ids]
    if any(item.get("text_truncated") for item in items):
        truncated = True

    spec_subs: list[Any] = []
    if spec is not None:
        spec_subs = [sub for sub in spec.subtitles if sub.language == language]
    unmatched, ambiguous_count = _match_draft_items(items, spec_subs)
    if len(unmatched) > MAX_TEXT_ITEMS_PER_BRANCH:
        unmatched = unmatched[:MAX_TEXT_ITEMS_PER_BRANCH]
        truncated = True
        warnings.append("unmatched_truncated")

    opening_title = _extract_opening_title(hook_records)
    if opening_title.get("warnings"):
        warnings.extend(opening_title["warnings"])

    decorations = _collect_decorations(
        regular_records + hook_records,
        materials,
        material_index,
        duplicate_ids,
        spec,
        language,
    )
    warnings.extend(decorations["warnings"])

    return {
        "items": items,
        "unmatched": unmatched,
        "warnings": _dedupe(warnings),
        "truncated": truncated,
        "ambiguous_count": ambiguous_count,
        "opening_title": opening_title,
        "decorations": decorations,
    }


def _empty_branch(language: str, status: str, reason: str | None = None) -> dict[str, Any]:
    warnings = [reason] if reason else []
    return {
        "language": language,
        "status": status,
        "source": "none",
        "draft_status": "not_present" if status == "not_present" else "unavailable",
        "spec_status": "not_present",
        "items": [],
        "unmatched": [],
        "warnings": warnings,
        "truncated": False,
        "opening_title": None,
        "applied_flowers": [],
        "applied_bubbles": [],
        "applied_animations": [],
        "hook_animations": [],
        "orphan_flowers": [],
        "orphan_bubbles": [],
        "orphan_animations": [],
        "planned_flower_ids": [],
        "planned_bubble_ids": [],
        "planned_animation_ids": [],
        "spec_job_id": "",
        "resource_associations": _empty_resource_associations(),
    }


def _collect_branch(
    language: str, draft_dir: Path | None, draft_reason: str | None
) -> dict[str, Any]:
    if draft_dir is None:
        if draft_reason == "checkpoint_unreadable":
            return _empty_branch(language, "unavailable", "checkpoint_unreadable")
        if draft_reason in (None, "missing_path", "dir_missing"):
            return _empty_branch(language, "not_present")
        return _empty_branch(language, "unavailable", str(draft_reason))

    payload, draft_status, draft_changed = _read_json_stable(draft_dir / DRAFT_CONTENT_NAME)
    spec, spec_status, spec_changed = _load_spec_stable(draft_dir)

    warnings: list[str] = []
    if draft_changed:
        warnings.append("draft_changed_during_sync")
    if spec_changed:
        warnings.append("spec_changed_during_sync")

    spec_usable = False
    out_spec_status = spec_status
    if spec_status == "ok" and spec is not None:
        if spec.language != language:
            out_spec_status = "language_mismatch"
            warnings.append("spec_language_mismatch")
        else:
            spec_usable = True
    elif spec_status == "ok":
        out_spec_status = "schema_invalid"

    spec_job_id = ""
    planned_flower_ids: list[str] = []
    planned_bubble_ids: list[str] = []
    planned_animation_ids: list[str] = []
    if spec_usable and spec is not None:
        spec_job_id = str(spec.job_id or "").strip()
        for deco in spec.text_decorations:
            if deco.text_effect is not None and str(deco.text_effect.effect_id or ""):
                planned_flower_ids.append(str(deco.text_effect.effect_id))
            if deco.text_bubble is not None and str(deco.text_bubble.effect_id or ""):
                planned_bubble_ids.append(str(deco.text_bubble.effect_id))
            for anim in deco.animations:
                if str(anim.effect_id or ""):
                    planned_animation_ids.append(str(anim.effect_id))

    if draft_status == "ok" and not isinstance(payload, dict):
        draft_status = "invalid_schema"
        warnings.append("draft_schema_invalid")

    if draft_status == "ok" and isinstance(payload, dict):
        parsed = _parse_draft_payload(payload, language, spec if spec_usable else None)
        warnings.extend(parsed["warnings"])
        deco = parsed["decorations"]
        structural = any(w in _STRUCTURAL_WARNINGS for w in parsed["warnings"])
        spec_bad = out_spec_status in (
            "invalid_json",
            "schema_invalid",
            "unavailable",
            "language_mismatch",
        )
        partial = (
            draft_changed
            or spec_changed
            or spec_bad
            or structural
            or parsed["ambiguous_count"] > 0
            or deco["inconsistency_count"] > 0
        )
        return {
            "language": language,
            "status": "partial" if partial else "ok",
            "source": "draft+spec" if spec_usable else "draft_only",
            "draft_status": "ok",
            "spec_status": out_spec_status,
            "items": parsed["items"],
            "unmatched": parsed["unmatched"],
            "warnings": _dedupe(warnings),
            "truncated": bool(parsed["truncated"]),
            "opening_title": parsed["opening_title"],
            "applied_flowers": deco["applied_flowers"],
            "applied_bubbles": deco["applied_bubbles"],
            "applied_animations": deco["applied_animations"],
            "hook_animations": deco["hook_animations"],
            "orphan_flowers": deco["orphan_flowers"],
            "orphan_bubbles": deco["orphan_bubbles"],
            "orphan_animations": deco["orphan_animations"],
            "planned_flower_ids": sorted(set(planned_flower_ids)),
            "planned_bubble_ids": sorted(set(planned_bubble_ids)),
            "planned_animation_ids": sorted(set(planned_animation_ids)),
            "spec_job_id": spec_job_id,
            "resource_associations": _resource_associations_from_payload(
                payload, language=language, draft_dir_name=draft_dir.name
            ),
        }

    # 草稿不可读(not_present / invalid_json / invalid_schema / unavailable)
    if spec_usable and spec is not None:
        items = _spec_fallback_items(spec, language)
        truncated = False
        if len(items) > MAX_TEXT_ITEMS_PER_BRANCH:
            items = items[:MAX_TEXT_ITEMS_PER_BRANCH]
            truncated = True
            warnings.append("text_items_truncated")
        if any(item.get("text_truncated") for item in items):
            truncated = True
        unmatched = [
            {
                "kind": "spec_subtitle",
                "subtitle_id": item["subtitle_id"],
                "text": item["spec_text"],
                "start_us": item["spec_start_us"],
                "end_us": item["spec_end_us"],
            }
            for item in items
        ]
        warnings.append("spec_fallback_used")
        if draft_status == "not_present":
            opening_title = {
                "status": "not_present",
                "text": "",
                "track_name": "",
                "material_id": "",
                "warnings": [],
            }
        else:
            opening_title = {
                "status": "unavailable",
                "text": "",
                "track_name": "",
                "material_id": "",
                "warnings": [],
            }
        return {
            "language": language,
            "status": "partial",
            "source": "spec_fallback",
            "draft_status": draft_status,
            "spec_status": out_spec_status,
            "items": items,
            "unmatched": unmatched,
            "warnings": _dedupe(warnings),
            "truncated": truncated,
            "opening_title": opening_title,
            "applied_flowers": [],
            "applied_bubbles": [],
            "applied_animations": [],
            "hook_animations": [],
            "orphan_flowers": [],
            "orphan_bubbles": [],
            "orphan_animations": [],
            "planned_flower_ids": sorted(set(planned_flower_ids)),
            "planned_bubble_ids": sorted(set(planned_bubble_ids)),
            "planned_animation_ids": sorted(set(planned_animation_ids)),
            "spec_job_id": spec_job_id,
            "resource_associations": _empty_resource_associations(),
        }

    status = "not_present" if draft_status == "not_present" else "unavailable"
    opening_title = {
        "status": "not_present" if draft_status == "not_present" else "unavailable",
        "text": "",
        "track_name": "",
        "material_id": "",
        "warnings": [],
    }
    return {
        "language": language,
        "status": status,
        "source": "none",
        "draft_status": draft_status,
        "spec_status": out_spec_status,
        "items": [],
        "unmatched": [],
        "warnings": _dedupe(warnings),
        "truncated": False,
        "opening_title": opening_title,
        "applied_flowers": [],
        "applied_bubbles": [],
        "applied_animations": [],
        "hook_animations": [],
        "orphan_flowers": [],
        "orphan_bubbles": [],
        "orphan_animations": [],
        "planned_flower_ids": sorted(set(planned_flower_ids)),
        "planned_bubble_ids": sorted(set(planned_bubble_ids)),
        "planned_animation_ids": sorted(set(planned_animation_ids)),
        "spec_job_id": spec_job_id,
        "resource_associations": _empty_resource_associations(),
    }


def _empty_draft_facts() -> dict[str, Any]:
    return {
        "zh": _empty_branch("zh", "no_thread"),
        "en": _empty_branch("en", "no_thread"),
        "job_id": None,
        "context_warnings": [],
    }


def _safe_branch(
    language: str, draft_dir: Path | None, draft_reason: str | None
) -> dict[str, Any]:
    """单分支独立异常捕获:一个分支解析异常不阻断另一语言/资源池。"""
    try:
        return _collect_branch(language, draft_dir, draft_reason)
    except Exception:  # noqa: BLE001 - 降级为 unavailable,不暴露内部异常
        return _empty_branch(language, "unavailable", "collector_error")


def _collect_draft_facts(context: TaskReadContext) -> dict[str, Any]:
    zh = _safe_branch("zh", context.zh_draft_dir, context.zh_draft_reason)
    # 文件筛选与去重:同一个草稿目录同时被 zh/en 指向时只解析一次(以中文为准),
    # 避免同一批文件被重复读取并在文字/装饰计数中重复累计。
    if (
        context.zh_draft_dir is not None
        and context.en_draft_dir is not None
        and context.zh_draft_dir.resolve() == context.en_draft_dir.resolve()
    ):
        en = _empty_branch("en", "not_present")
        en["warnings"] = ["draft_dir_duplicate_of_zh"]
    else:
        en = _safe_branch("en", context.en_draft_dir, context.en_draft_reason)
    context_warnings: list[str] = []
    if context.checkpoint_error:
        context_warnings.append(context.checkpoint_error)
    if context.manifest_fallback_used:
        context_warnings.append("manifest_fallback_used")
    spec_job_id = str(zh.get("spec_job_id") or "").strip() or str(en.get("spec_job_id") or "").strip()
    job_id = spec_job_id or context.thread_id
    return {
        "zh": zh,
        "en": en,
        "job_id": job_id,
        "context_warnings": _dedupe(context_warnings),
    }


def _branch_public(branch: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": branch["status"],
        "source": branch["source"],
        "draft_status": branch["draft_status"],
        "spec_status": branch["spec_status"],
        "items": branch["items"],
        "unmatched": branch["unmatched"],
        "warnings": branch["warnings"],
        "truncated": bool(branch["truncated"]),
        "resource_associations": (
            dict(branch.get("resource_associations"))
            if isinstance(branch.get("resource_associations"), dict)
            else _empty_resource_associations()
        ),
    }


def _no_thread_text_content() -> dict[str, Any]:
    return {
        "status": "no_thread",
        "source": "none",
        "zh": {
            "status": "no_thread",
            "source": "none",
            "draft_status": "no_thread",
            "spec_status": "no_thread",
            "items": [],
            "unmatched": [],
            "warnings": [],
            "truncated": False,
            "resource_associations": _empty_resource_associations(),
        },
        "en": {
            "status": "no_thread",
            "source": "none",
            "draft_status": "no_thread",
            "spec_status": "no_thread",
            "items": [],
            "unmatched": [],
            "warnings": [],
            "truncated": False,
            "resource_associations": _empty_resource_associations(),
        },
        "opening_title": {"status": "no_thread", "text": "", "warnings": []},
        "warnings": [],
        "resource_associations": _empty_resource_associations(),
    }


def _build_text_content(draft_facts: dict[str, Any]) -> dict[str, Any]:
    zh = draft_facts["zh"]
    en = draft_facts["en"]

    # 开场标题:优先中文草稿,其次英文(英文通常无标题)
    zh_title = zh.get("opening_title") or {}
    en_title = en.get("opening_title") or {}
    if zh_title.get("status") not in (None, "not_present"):
        opening_title = zh_title
    elif en_title.get("status") not in (None, "not_present"):
        opening_title = en_title
    else:
        opening_title = {
            "status": zh_title.get("status") or "not_present",
            "text": "",
            "warnings": [],
        }

    warnings: list[str] = []
    for lang, branch in (("zh", zh), ("en", en)):
        for code in branch.get("warnings") or []:
            warnings.append(f"{lang}:{code}")
        status = branch.get("status")
        if status == "not_present" and lang == "zh":
            warnings.append("zh:draft_not_present")
        elif status in ("partial", "unavailable"):
            warnings.append(f"{lang}:draft_{status}")
    if opening_title.get("status") == "unavailable":
        warnings.append("opening_title:unavailable")
    for code in opening_title.get("warnings") or []:
        warnings.append(f"opening_title:{code}")

    zh_status = str(zh.get("status") or "unavailable")
    en_status = str(en.get("status") or "unavailable")
    if zh_status == "ok" and en_status in ("ok", "not_present") and opening_title.get("status") != "unavailable":
        overall = "ok"
    elif zh_status == "not_present" and en_status == "not_present":
        overall = "not_present"
    elif zh_status in ("ok", "partial") or en_status in ("ok", "partial"):
        overall = "partial"
    elif zh_status == "unavailable" or en_status == "unavailable":
        overall = "unavailable"
    else:
        overall = "not_present"

    source = "none"
    for branch in (zh, en):
        if branch.get("source") in ("draft+spec", "draft_only"):
            source = str(branch["source"])
            break
    if source == "none":
        for branch in (zh, en):
            if branch.get("source") == "spec_fallback":
                source = "spec_fallback"
                break

    return {
        "status": overall,
        "source": source,
        "zh": _branch_public(zh),
        "en": _branch_public(en),
        "opening_title": {
            "status": opening_title.get("status", "not_present"),
            "text": opening_title.get("text", ""),
            "track_name": opening_title.get("track_name", ""),
            "material_id": opening_title.get("material_id", ""),
            "warnings": opening_title.get("warnings", []),
        },
        "warnings": _dedupe(warnings),
        "resource_associations": _merge_resource_associations(
            zh.get("resource_associations"),
            en.get("resource_associations"),
        ),
    }


# ---------------------------------------------------------------------------
# 阶段 3/4:资源池采集
# ---------------------------------------------------------------------------
def _templates_root() -> Path:
    return Path(config.REPO_ROOT) / "templates"


def _read_pool_json(path: Path) -> tuple[Any | None, str]:
    try:
        if not path.is_file():
            return None, "missing"
        return json.loads(path.read_text(encoding="utf-8")), "ok"
    except (OSError, ValueError, RecursionError):
        return None, "invalid"


def _load_compat_index() -> tuple[dict[str, dict[str, str]], str | None]:
    """读取 SDK 兼容表(文件每次重读;SDK enum 索引仍为进程级 lru_cache)。"""
    from jianying_sdk import resource_registry

    try:
        table = resource_registry.load_compat_table()
    except Exception:  # noqa: BLE001 - 文件缺失/损坏 fail-closed 到 unknown
        return {}, "compat_table_unavailable"
    if not isinstance(table, dict):
        return {}, "compat_table_invalid"
    cats = table.get("categories")
    if not isinstance(cats, dict):
        return {}, "compat_table_invalid"
    out: dict[str, dict[str, str]] = {}
    for cat, block in cats.items():
        if not isinstance(block, dict):
            continue
        items = block.get("items")
        if not isinstance(items, list):
            continue
        bucket: dict[str, str] = {}
        for item in items:
            if isinstance(item, dict) and item.get("effect_id") is not None:
                # 与 resource_registry.compat_status() 同语义:同 effect_id 首条生效
                bucket.setdefault(str(item["effect_id"]), str(item.get("status") or ""))
        out[str(cat)] = bucket
    return out, None


def _normalize_compat(status: str | None) -> str:
    if status == "supported":
        return "supported"
    if not status:
        return "unknown"
    return "unsupported"


def _sanitize_audit(audit: Any) -> dict[str, Any]:
    """剔除本机缓存路径的审计副本(白名单字段)。"""
    if not isinstance(audit, dict):
        return {}
    out: dict[str, Any] = {}
    for key in (
        "mode",
        "pool_size",
        "usable_count",
        "status_counts",
        "seed_start_index",
        "selected_index",
        "fallback_offset",
        "degraded_reason",
    ):
        value = audit.get(key)
        if value is not None:
            out[key] = value
    if isinstance(out.get("status_counts"), dict):
        out["status_counts"] = {
            str(k): int(v) for k, v in out["status_counts"].items()
        }
    return out


def _draft_match_for_identity(
    effect_id: str,
    resource_id: str,
    md5: str,
    facts: list[dict[str, Any]],
    *,
    has_thread: bool,
) -> tuple[str, Any]:
    """按资源身份字段(effect_id/resource_id/md5)匹配草稿实际应用项,不用 name 猜。"""
    if not has_thread:
        return "not_evaluated", "unknown"
    if not facts:
        return "unmatched", "unknown"
    key = (str(effect_id or ""), str(resource_id or ""), str(md5 or ""))
    matched = [
        f for f in facts
        if (
            str(f.get("effect_id") or ""),
            str(f.get("resource_id") or ""),
            str(f.get("md5") or ""),
        ) == key
    ]
    if not matched:
        return "unmatched", "unknown"
    values = {f.get("draft_applied") for f in matched}
    if len(values) == 1:
        return "matched", next(iter(values))
    return "ambiguous", "unknown"


def _empty_flower_block(compat_error: str | None) -> dict[str, Any]:
    """花字 collector 异常时的独立降级块(不影响文字/动画区)。"""
    config_flower_mode = str(getattr(config, "TEXT_FLOWER_POOL_MODE", "auto") or "auto")
    return {
        "status": "unavailable",
        "enabled": bool(getattr(config, "TEXT_FLOWER_ENABLED", True)),
        "pool_mode": config_flower_mode,
        "pool_size": 0,
        "status_counts": {},
        "items": [],
        "selection_preview": {
            "status": "degraded",
            "selected": None,
            "selection_blocked_by": None,
            "selection_audit": {},
            "pool_mode": config_flower_mode,
            "degraded_reason": "collector_error",
        },
        "bubble_preview": {
            "enabled": bool(getattr(config, "TEXT_BUBBLE_ENABLED", False)),
            "status": "degraded",
            "selected": None,
            "selection_audit": {},
            "pool_size": 0,
        },
        "draft_applied": [],
        "orphan_materials": [],
        "warnings": _dedupe(["flower_collector_error"] + ([compat_error] if compat_error else [])),
    }


def _empty_animation_block(compat_error: str | None) -> dict[str, Any]:
    """文字动画 collector 异常时的独立降级块(不影响文字/花字区)。"""
    pool_mode = str(getattr(config, "TEXT_FX_INTRO_POOL_MODE", "auto") or "auto")
    outro_pool_mode = str(getattr(config, "TEXT_FX_OUTRO_POOL_MODE", "auto") or "auto")
    zero_group = {
        "pool_total": 0,
        "verified": 0,
        "cache_ready": 0,
        "cache_missing": 0,
        "cache_unverified": 0,
        "verification_stale": 0,
        "unsafe": 0,
        "sdk_compatible": 0,
        "cache_source_archive": 0,
        "cache_source_legacy": 0,
        "cache_source_none": 0,
    }
    return {
        "status": "unavailable",
        "pool_mode": pool_mode,
        "configured_name": str(getattr(config, "TEXT_FX_INTRO_ANIMATION", "") or ""),
        "intro_pool_size": 0,
        "verified_count": 0,
        "cache_available_count": 0,
        "sdk_compatible_count": 0,
        "loop_pool_size": 0,
        "loop_verified_count": 0,
        "outro_pool_size": 0,
        "outro_verified_count": 0,
        "outro_cache_available_count": 0,
        "outro_sdk_compatible_count": 0,
        "items": [],
        "intro_items": [],
        "outro_items": [],
        "selection_preview": {
            "status": "degraded",
            "selected": None,
            "selection_audit": {},
            "pool_mode": pool_mode,
            "configured_name": str(getattr(config, "TEXT_FX_INTRO_ANIMATION", "") or ""),
            "degraded_reason": "collector_error",
        },
        "outro_selection_preview": {
            "status": "degraded",
            "selected": None,
            "selection_audit": {},
            "pool_mode": outro_pool_mode,
            "configured_name": str(getattr(config, "TEXT_FX_OUTRO_ANIMATION", "") or ""),
            "degraded_reason": "collector_error",
        },
        "metrics": {
            "intro": dict(zero_group),
            "outro": dict(zero_group),
            "loop": {"pool_total": 0, "verified": 0, "cache_ready": None, "cache_missing": None},
        },
        "draft_applied": [],
        "orphan_materials": [],
        "opening_title_animation": {"status": "unavailable", "candidates": [], "draft_applied": []},
        "warnings": _dedupe(["text_animation_collector_error"] + ([compat_error] if compat_error else [])),
    }


def _collect_flower_config(
    context: TaskReadContext | None,
    draft_facts: dict[str, Any],
    *,
    job_id: str | None,
    compat_index: dict[str, dict[str, str]],
    compat_error: str | None,
    warnings: list[str],
) -> dict[str, Any]:
    from jy_common.template_library import TemplateLibrary
    from nodes._text_bubble import select_text_bubble
    from nodes._text_flower import flower_entry_inspection, select_text_flower

    cache_root = str(getattr(config, "JIANYING_ARTIST_EFFECT_CACHE_ROOT", "") or "")
    flower_data, flower_load = _read_pool_json(
        _templates_root() / "text_flower_resource_library.json"
    )
    bubble_data, bubble_load = _read_pool_json(
        _templates_root() / "text_bubble_resource_library.json"
    )
    flower_ok = (
        flower_load == "ok"
        and isinstance(flower_data, dict)
        and isinstance(flower_data.get("flowers"), list)
    )
    bubble_ok = (
        bubble_load == "ok"
        and isinstance(bubble_data, dict)
        and isinstance(bubble_data.get("bubbles"), list)
    )
    if not flower_ok:
        warnings.append("flower_library_unavailable")
    if not bubble_ok:
        warnings.append("bubble_library_unavailable")

    # 文件筛选与去重:资源库同一身份(effect_id+md5 / effect_id+resource_id)只计一次
    flower_duplicates = 0
    if flower_ok and isinstance(flower_data, dict):
        deduped_flowers, flower_duplicates = _dedupe_rows(
            list(flower_data.get("flowers") or []), ("effect_id", "md5")
        )
        flower_data = dict(flower_data)
        flower_data["flowers"] = deduped_flowers
    bubble_duplicates = 0
    if bubble_ok and isinstance(bubble_data, dict):
        deduped_bubbles, bubble_duplicates = _dedupe_rows(
            list(bubble_data.get("bubbles") or []), ("effect_id", "resource_id")
        )
        bubble_data = dict(bubble_data)
        bubble_data["bubbles"] = deduped_bubbles
    if flower_duplicates:
        warnings.append("flower_library_duplicate_row")
    if bubble_duplicates:
        warnings.append("bubble_library_duplicate_row")

    applied_facts = _dedupe_fact_rows(
        list(draft_facts["zh"].get("applied_flowers") or [])
        + list(draft_facts["en"].get("applied_flowers") or []),
        ("language", "material_id", "effect_id", "resource_id", "md5", "draft_applied"),
    )
    has_thread = context is not None
    items: list[dict[str, Any]] = []
    status_counts: dict[str, int] = {}
    invalid_rows = False
    if flower_ok and isinstance(flower_data, dict):
        for row in flower_data.get("flowers") or []:
            if not isinstance(row, dict):
                invalid_rows = True
                continue
            inspection = flower_entry_inspection(row, cache_root)
            status = str(inspection.get("status") or "cache_missing")
            status_counts[status] = status_counts.get(status, 0) + 1
            effect_id = str(row.get("effect_id") or "")
            resource_id = str(row.get("resource_id") or "")
            md5 = str(row.get("md5") or "")
            compat = _normalize_compat(
                (compat_index.get("flower") or {}).get(effect_id)
            )
            cache_ready = status == "ready"
            compiler_eligible = (
                cache_ready
                and compat == "supported"
                and bool(effect_id)
                and effect_id == resource_id
            )
            draft_match, draft_applied = _draft_match_for_identity(
                effect_id, resource_id, md5, applied_facts, has_thread=has_thread
            )
            items.append({
                "name": str(row.get("name") or ""),
                "effect_id": effect_id,
                "resource_id": resource_id,
                "md5": md5,
                "enabled": bool(row.get("enabled", True)),
                "verified": bool(row.get("verified")),
                "verification_status": str(
                    inspection.get("verification_status") or "unverified"
                ),
                "cache_status": status,
                "cache_source": str(inspection.get("cache_source") or "none"),
                "archive_state": str(
                    inspection.get("archive_state") or "cache_missing"
                ),
                "client_cache_state": str(
                    inspection.get("client_cache_state") or "cache_missing"
                ),
                "archive_ready": bool(inspection.get("archive_ready")),
                "client_cache_ready": bool(inspection.get("client_cache_ready")),
                "manifest_status": str(inspection.get("manifest_status") or "unknown"),
                "recovery_hint": inspection.get("recovery_hint"),
                "sdk_compatibility": compat,
                "cache_ready": cache_ready,
                "compiler_eligible": compiler_eligible,
                "draft_match": draft_match,
                "draft_applied": draft_applied,
            })
    if invalid_rows:
        warnings.append("flower_library_invalid_row")

    lib = TemplateLibrary(
        {},
        flower_lib=flower_data if flower_ok else {},
        bubble_lib=bubble_data if bubble_ok else {},
    )
    flower_enabled = bool(getattr(config, "TEXT_FLOWER_ENABLED", True))
    bubble_enabled = bool(getattr(config, "TEXT_BUBBLE_ENABLED", False))
    config_flower_mode = str(getattr(config, "TEXT_FLOWER_POOL_MODE", "auto") or "auto")

    bubble_pool_size = len(lib.list_text_bubbles()) if bubble_ok else 0
    if job_id:
        _bubble_warnings, bubble_summary = select_text_bubble(
            lib,
            job_id=str(job_id),
            enabled=bubble_enabled,
            tag="jianying_content_sync",
        )
        bubble_preview = {
            "enabled": bubble_enabled,
            "status": str(bubble_summary.get("status") or "disabled"),
            "selected": bubble_summary.get("selected"),
            "selection_audit": _sanitize_audit(bubble_summary.get("selection_audit")),
            "pool_size": bubble_pool_size,
        }
    else:
        bubble_preview = {
            "enabled": bubble_enabled,
            "status": "not_evaluated_no_job",
            "selected": None,
            "selection_audit": {},
            "pool_size": bubble_pool_size,
        }
    bubble_selected = bubble_preview["status"] == "selected"

    if not job_id:
        selection_preview = {
            "status": "not_evaluated_no_job",
            "selected": None,
            "selection_blocked_by": None,
            "selection_audit": {},
            "pool_mode": config_flower_mode,
            "degraded_reason": None,
        }
    else:
        effective_enabled = flower_enabled and not bubble_selected
        _flower_warnings, flower_summary = select_text_flower(
            lib,
            job_id=str(job_id),
            enabled=effective_enabled,
            tag="jianying_content_sync",
            cache_root=cache_root,
        )
        raw_status = str(flower_summary.get("status") or "disabled")
        if raw_status == "selected":
            sel_status = "selected"
        elif raw_status == "disabled":
            sel_status = "disabled"
        else:
            sel_status = "degraded"
        audit = _sanitize_audit(flower_summary.get("selection_audit"))
        selection_preview = {
            "status": sel_status,
            "selected": flower_summary.get("selected"),
            "selection_blocked_by": (
                "text_bubble_selected"
                if bubble_selected and sel_status == "disabled"
                else None
            ),
            "selection_audit": audit,
            "pool_mode": str(audit.get("mode") or config_flower_mode),
            "degraded_reason": audit.get("degraded_reason"),
        }

    if not flower_ok:
        status = "unavailable"
    else:
        status = "ok"
        if (
            compat_error
            or invalid_rows
            or (bubble_enabled and not bubble_ok)
        ):
            status = "partial"

    zh = draft_facts["zh"]
    en = draft_facts["en"]
    return {
        "status": status,
        "enabled": flower_enabled,
        "pool_mode": selection_preview.get("pool_mode") or config_flower_mode,
        "pool_size": len(items),
        "status_counts": status_counts,
        "items": items,
        "selection_preview": selection_preview,
        "bubble_preview": bubble_preview,
        "draft_applied": applied_facts,
        "orphan_materials": _dedupe_fact_rows(
            list(zh.get("orphan_flowers") or [])
            + list(zh.get("orphan_bubbles") or [])
            + list(en.get("orphan_flowers") or [])
            + list(en.get("orphan_bubbles") or []),
            ("language", "material_id", "effect_id", "resource_id"),
        ),
        "warnings": _dedupe(warnings),
    }


def _collect_animation_group(
    rows: list[dict[str, Any]],
    *,
    kind: str,
    compat_key: str,
    compat_index: dict[str, dict[str, str]],
    applied_facts: list[dict[str, Any]],
    has_thread: bool,
    cache_root: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """第18期阶段2/5:intro/outro 共用的逐条采集实现。

    始终使用双根 resolver(归档根优先、原剪映缓存根回退)与 verified 门禁,
    逐条记录 cache_status/cache_source/manifest_status/verification_status;
    intro 与 outro 仅在 ``kind``/兼容表分类键/草稿事实匹配上不同。
    """
    from jy_common.resource_cache import inspect_effect_cache

    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {
        "pool_total": 0,
        "verified": 0,
        "cache_available": 0,
        "sdk_compatible": 0,
        "cache_missing": 0,
        "cache_unverified": 0,
        "verification_stale": 0,
        "unsafe": 0,
        "cache_source_archive": 0,
        "cache_source_legacy": 0,
        "cache_source_none": 0,
    }
    compat_bucket = compat_index.get(compat_key) or {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        counts["pool_total"] += 1
        verified = bool(row.get("verified"))
        effect_id = str(row.get("effect_id") or "")
        resource_id = str(row.get("resource_id") or "")
        md5 = str(row.get("md5") or "")
        verification = row.get("verification") if isinstance(row.get("verification"), dict) else {}
        expected_sha = str(verification.get("cache_manifest_sha256") or "")
        audit = inspect_effect_cache(
            "animation",
            effect_id,
            md5,
            expected_sha or None,
            legacy_root=cache_root,
        )
        cache_state = str(audit.get("status") or "cache_missing")
        source = str(audit.get("source") or "none")
        if source not in ("archive", "cache"):
            source = "none"
        if cache_state == "unsafe":
            cache_status = "unsafe"
        elif cache_state == "verification_stale":
            cache_status = "verification_stale"
        elif cache_state == "ready":
            cache_status = "ready" if verified else "cache_unverified"
        else:
            cache_status = "cache_missing"
        cache_available = bool(verified and cache_state == "ready")
        if verified and cache_status == "verification_stale":
            verification_status = "stale"
        else:
            verification_status = "verified" if verified else "unverified"
        manifest_status = str(audit.get("manifest_status") or "missing")
        if cache_status == "ready" and not expected_sha:
            manifest_status = "unknown"
        compat = _normalize_compat(compat_bucket.get(effect_id))
        draft_match, draft_applied = _draft_match_for_identity(
            effect_id, resource_id, md5, applied_facts, has_thread=has_thread
        )
        if verified:
            counts["verified"] += 1
        if cache_available:
            counts["cache_available"] += 1
        if compat == "supported":
            counts["sdk_compatible"] += 1
        if cache_status in ("cache_missing", "verification_stale", "cache_unverified", "unsafe"):
            counts[cache_status] += 1
        if source == "archive":
            counts["cache_source_archive"] += 1
        elif source == "cache":
            counts["cache_source_legacy"] += 1
        else:
            counts["cache_source_none"] += 1
        items.append({
            "kind": kind,
            "name": str(row.get("name") or ""),
            "effect_id": effect_id,
            "resource_id": resource_id,
            "md5": md5,
            "duration_s": float(row.get("duration_s") or 0.0),
            "is_vip": bool(row.get("is_vip")),
            "verified": verified,
            "verification_status": verification_status,
            "cache_available": cache_available,
            "cache_status": cache_status,
            "cache_source": source,
            "manifest_status": manifest_status,
            "recovery_hint": audit.get("recovery_hint"),
            "sdk_compatibility": compat,
            "draft_match": draft_match,
            "draft_applied": draft_applied,
        })
    return items, counts


def _animation_group_metrics(counts: dict[str, int]) -> dict[str, Any]:
    return {
        "pool_total": int(counts.get("pool_total") or 0),
        "verified": int(counts.get("verified") or 0),
        "cache_ready": int(counts.get("cache_available") or 0),
        "cache_missing": int(counts.get("cache_missing") or 0),
        "cache_unverified": int(counts.get("cache_unverified") or 0),
        "verification_stale": int(counts.get("verification_stale") or 0),
        "unsafe": int(counts.get("unsafe") or 0),
        "sdk_compatible": int(counts.get("sdk_compatible") or 0),
        "cache_source_archive": int(counts.get("cache_source_archive") or 0),
        "cache_source_legacy": int(counts.get("cache_source_legacy") or 0),
        "cache_source_none": int(counts.get("cache_source_none") or 0),
    }


def _animation_selection_preview(
    anim_meta: dict[str, Any] | None,
    audit: Any,
    *,
    pool_mode: str,
    configured_name: str,
) -> dict[str, Any]:
    selected = None
    if anim_meta is not None:
        selected = {
            "name": str(anim_meta.get("name") or ""),
            "effect_id": str(anim_meta.get("effect_id") or ""),
            "resource_id": str(
                anim_meta.get("resource_id") or anim_meta.get("effect_id") or ""
            ),
            "duration_s": float(anim_meta.get("duration_s") or 0.0),
            "md5": str(anim_meta.get("md5") or ""),
        }
    sanitized = _sanitize_audit(audit)
    return {
        "status": "selected" if anim_meta is not None else "degraded",
        "selected": selected,
        "selection_audit": sanitized,
        "pool_mode": str(sanitized.get("mode") or pool_mode),
        "configured_name": configured_name,
        "degraded_reason": sanitized.get("degraded_reason"),
    }


def _collect_animation_config(
    context: TaskReadContext | None,
    draft_facts: dict[str, Any],
    *,
    job_id: str | None,
    compat_index: dict[str, dict[str, str]],
    compat_error: str | None,
    warnings: list[str],
) -> dict[str, Any]:
    from jy_common.hook_title import HOOK_ANIMATION_CANDIDATES
    from jy_common.native_fx import text_animation_cache_available
    from jy_common.template_library import TemplateLibrary

    cache_root = str(getattr(config, "JIANYING_CACHE_ROOT", "") or "")
    text_data, text_load = _read_pool_json(
        _templates_root() / "text_resource_library.json"
    )
    text_ok = text_load == "ok" and isinstance(text_data, dict)
    invalid_structure = False
    if not text_ok:
        warnings.append("text_animation_library_unavailable")
        text_data = {}
    else:
        for section in ("intro", "loop", "outro"):
            if section in text_data and not isinstance(text_data.get(section), list):
                invalid_structure = True
                warnings.append("text_animation_library_invalid_structure")
                text_data = dict(text_data)
                text_data[section] = []

    # 文件筛选与去重:资源库同一身份(effect_id+md5)只计一次
    animation_duplicates = 0
    if text_ok:
        cleaned = dict(text_data)
        for section in ("intro", "loop", "outro"):
            rows = cleaned.get(section)
            if isinstance(rows, list):
                deduped, skipped = _dedupe_rows(rows, ("effect_id", "md5"))
                cleaned[section] = deduped
                animation_duplicates += skipped
        if animation_duplicates:
            warnings.append("text_animation_library_duplicate_row")
        text_data = cleaned

    lib = TemplateLibrary({}, text_lib=text_data)
    intro_rows = lib.list_text_animation_rows("intro", vip_only=True)
    loop_rows = lib.list_text_animation_rows("loop", vip_only=True)
    outro_rows = lib.list_text_animation_rows("outro", vip_only=True)

    # 延迟导入节点模块(仅此处需要 _pick_intro_animation/_pick_outro_animation 同源选取)
    from nodes import node_10_inject_text_fx as node10

    applied_anim_facts = _dedupe_fact_rows(
        list(draft_facts["zh"].get("applied_animations") or [])
        + list(draft_facts["en"].get("applied_animations") or []),
        ("language", "material_id", "entry_id", "effect_id", "resource_id", "md5", "type", "draft_applied"),
    )
    has_thread = context is not None
    intro_items, intro_counts = _collect_animation_group(
        intro_rows,
        kind="intro",
        compat_key="text_intro",
        compat_index=compat_index,
        applied_facts=applied_anim_facts,
        has_thread=has_thread,
        cache_root=cache_root,
    )
    outro_items, outro_counts = _collect_animation_group(
        outro_rows,
        kind="outro",
        compat_key="text_outro",
        compat_index=compat_index,
        applied_facts=applied_anim_facts,
        has_thread=has_thread,
        cache_root=cache_root,
    )
    verified_count = intro_counts["verified"]
    cache_available_count = intro_counts["cache_available"]
    sdk_compatible_count = intro_counts["sdk_compatible"]
    loop_verified_count = sum(1 for r in loop_rows if isinstance(r, dict) and r.get("verified"))
    outro_verified_count = outro_counts["verified"]

    pool_mode = str(getattr(config, "TEXT_FX_INTRO_POOL_MODE", "auto") or "auto")
    configured_name = str(getattr(config, "TEXT_FX_INTRO_ANIMATION", "") or "")
    outro_pool_mode = str(getattr(config, "TEXT_FX_OUTRO_POOL_MODE", "auto") or "auto")
    outro_configured_name = str(getattr(config, "TEXT_FX_OUTRO_ANIMATION", "") or "")
    if not job_id:
        selection_preview = {
            "status": "not_evaluated_no_job",
            "selected": None,
            "selection_audit": {},
            "pool_mode": pool_mode,
            "configured_name": configured_name,
            "degraded_reason": None,
        }
        outro_selection_preview = {
            "status": "not_evaluated_no_job",
            "selected": None,
            "selection_audit": {},
            "pool_mode": outro_pool_mode,
            "configured_name": outro_configured_name,
            "degraded_reason": None,
        }
    else:
        intro_meta, intro_audit = node10._pick_intro_animation(lib, str(job_id))
        selection_preview = _animation_selection_preview(
            intro_meta,
            intro_audit,
            pool_mode=pool_mode,
            configured_name=configured_name,
        )
        outro_meta, outro_audit = node10._pick_outro_animation(lib, str(job_id))
        outro_selection_preview = _animation_selection_preview(
            outro_meta,
            outro_audit,
            pool_mode=outro_pool_mode,
            configured_name=outro_configured_name,
        )

    hook_candidates: list[dict[str, Any]] = []
    seen_hook_ids: set[str] = set()
    for cand in HOOK_ANIMATION_CANDIDATES:
        effect_id = str(cand.get("effect_id") or "")
        if effect_id and effect_id in seen_hook_ids:
            continue
        if effect_id:
            seen_hook_ids.add(effect_id)
        verified = bool(cand.get("verified"))
        cache_available = bool(text_animation_cache_available(cand, cache_root))
        compat = _normalize_compat(
            (compat_index.get("text_intro") or {}).get(effect_id)
        )
        hook_candidates.append({
            "name": str(cand.get("name") or ""),
            "effect_id": effect_id,
            "resource_id": str(cand.get("resource_id") or ""),
            "md5": str(cand.get("md5") or ""),
            "duration_s": float(cand.get("duration_s") or 0.0),
            "is_vip": bool(cand.get("is_vip")),
            "verified": verified,
            "cache_available": cache_available,
            "usable": verified and cache_available,
            "sdk_compatibility": compat,
        })

    zh = draft_facts["zh"]
    en = draft_facts["en"]
    opening_title_animation = {
        "status": "ok",
        "candidates": hook_candidates,
        "draft_applied": _dedupe_fact_rows(
            list(zh.get("hook_animations") or []) + list(en.get("hook_animations") or []),
            ("language", "material_id", "entry_id", "effect_id", "resource_id", "md5"),
        ),
    }

    if not text_ok:
        status = "unavailable"
    else:
        status = "partial" if (compat_error or invalid_structure) else "ok"

    return {
        "status": status,
        "pool_mode": selection_preview.get("pool_mode") or pool_mode,
        "configured_name": configured_name,
        "intro_pool_size": len(intro_rows),
        "verified_count": verified_count,
        "cache_available_count": cache_available_count,
        "sdk_compatible_count": sdk_compatible_count,
        "loop_pool_size": len(loop_rows),
        "loop_verified_count": loop_verified_count,
        "outro_pool_size": len(outro_rows),
        "outro_verified_count": outro_verified_count,
        "outro_cache_available_count": outro_counts["cache_available"],
        "outro_sdk_compatible_count": outro_counts["sdk_compatible"],
        "items": intro_items,
        "intro_items": intro_items,
        "outro_items": outro_items,
        "selection_preview": selection_preview,
        "outro_selection_preview": outro_selection_preview,
        "metrics": {
            "intro": _animation_group_metrics(intro_counts),
            "outro": _animation_group_metrics(outro_counts),
            "loop": {
                "pool_total": len(loop_rows),
                "verified": loop_verified_count,
                "cache_ready": None,
                "cache_missing": None,
            },
        },
        "draft_applied": _dedupe_fact_rows(
            list(zh.get("applied_animations") or []) + list(en.get("applied_animations") or []),
            ("language", "material_id", "entry_id", "effect_id", "resource_id", "md5", "type", "draft_applied"),
        ),
        "orphan_materials": _dedupe_fact_rows(
            list(zh.get("orphan_animations") or []) + list(en.get("orphan_animations") or []),
            ("language", "material_id", "entry_id", "effect_id", "resource_id"),
        ),
        "opening_title_animation": opening_title_animation,
        "warnings": _dedupe(warnings),
    }


# ---------------------------------------------------------------------------
# 计算进度分类汇总(供左下方进度面板与 /refresh 作业使用;不改变快照 DTO 白名单)
# ---------------------------------------------------------------------------
_CATEGORY_LABELS: dict[str, str] = {"text": "文字", "flowers": "花字", "animations": "动画"}


def _make_issue(level: str, category: str, code: str, message: str) -> dict[str, str]:
    return {"level": level, "category": category, "code": str(code), "message": str(message)}


def _text_issue_message(code: str) -> tuple[str, str]:
    """把文字区 warning 码映射为 (level, 中文提示);未知码回退为可读标签。"""
    code_l = code.lower()
    if "draft_dir_duplicate_of_zh" in code_l:
        return "warning", "英文分支与中文草稿目录相同，已去重跳过"
    if "draft_not_present" in code_l:
        return "warning", "中文草稿未生成" if code_l.startswith("zh:") else "英文草稿未生成"
    if "draft_partial" in code_l:
        return "warning", "中文草稿部分可用" if code_l.startswith("zh:") else "英文草稿部分可用"
    if "draft_unavailable" in code_l:
        return "error", "中文草稿不可读" if code_l.startswith("zh:") else "英文草稿不可读"
    if "spec_fallback_used" in code_l:
        return "warning", "草稿不可读，文字已回退到 spec 计划文本"
    if "spec_language_mismatch" in code_l:
        return "warning", "spec 语言与草稿分支不一致，未合并对账"
    if "draft_changed_during_sync" in code_l:
        return "warning", "读取期间草稿发生变化，快照可能不是同一时刻"
    if "spec_changed_during_sync" in code_l:
        return "warning", "读取期间 spec 发生变化，快照可能不是同一时刻"
    if "opening_title" in code_l and "unavailable" in code_l:
        return "warning", "开场标题不可读"
    if "checkpoint_unreadable" in code_l:
        return "warning", "checkpoint 不可读，已尝试 manifest 回退"
    if "manifest_fallback_used" in code_l:
        return "warning", "已使用 manifest 回退定位草稿"
    if "ambiguous" in code_l:
        return "warning", "存在歧义条目，未按顺序猜测匹配"
    if "invalid_text_content" in code_l:
        return "warning", "存在无法解析的字幕文本内容"
    if "spec_fallback" in code_l:
        return "warning", "文字来自 spec 回退，不是草稿当前内容"
    return "warning", f"文字区提示：{code}"


def _text_category_block(
    text_content: dict[str, Any], *, context_warnings: list[str] | None = None
) -> dict[str, Any]:
    raw_status = str(text_content.get("status") or "unavailable")
    if raw_status == "no_thread":
        status = "skipped"
    elif raw_status in ("not_present", "unavailable"):
        status = "failed"
    else:
        status = raw_status
    zh = text_content.get("zh") or {}
    en = text_content.get("en") or {}
    items = list(zh.get("items") or []) + list(en.get("items") or [])
    success_count = 0
    failure_count = 0
    readable_count = 0
    unreadable_count = 0
    ambiguous_item_count = 0
    for branch in (zh, en):
        for it in branch.get("items") or []:
            if not isinstance(it, dict):
                continue
            content_ok = it.get("content_status") == "ok" or it.get("source") == "spec_fallback"
            if it.get("match_status") == "ambiguous":
                ambiguous_item_count += 1
            elif content_ok:
                readable_count += 1
            else:
                unreadable_count += 1
            if content_ok and it.get("match_status") != "ambiguous":
                success_count += 1
            else:
                failure_count += 1
        if branch.get("status") == "unavailable" and not (branch.get("items") or []):
            failure_count += 1
    unmatched_count = len(zh.get("unmatched") or []) + len(en.get("unmatched") or [])
    opening = text_content.get("opening_title") or {}
    issues: list[dict[str, str]] = []
    seen_codes: set[str] = set()

    def _add(level: str, code: str, message: str) -> None:
        key = str(code)
        if key in seen_codes:
            return
        seen_codes.add(key)
        issues.append(_make_issue(level, "text", code, message))

    for code in list(text_content.get("warnings") or []):
        level, message = _text_issue_message(str(code))
        _add(level, str(code), message)
    for code in context_warnings or []:
        level, message = _text_issue_message(str(code))
        _add(level, str(code), message)
    for lang, branch in (("zh", zh), ("en", en)):
        label = "中文" if lang == "zh" else "英文"
        draft_status = str(branch.get("draft_status") or "")
        if draft_status == "invalid_json":
            _add("error", f"{lang}:draft_invalid_json", f"{label}草稿 JSON 损坏，无法解析")
        elif draft_status == "invalid_schema":
            _add("error", f"{lang}:draft_invalid_schema", f"{label}草稿结构异常")
        elif draft_status == "unavailable":
            _add("error", f"{lang}:draft_unavailable", f"{label}草稿不可读")
        spec_status = str(branch.get("spec_status") or "")
        if spec_status in ("invalid_json", "schema_invalid", "language_mismatch", "unavailable"):
            spec_label = {
                "invalid_json": "JSON 损坏",
                "schema_invalid": "schema 校验失败",
                "language_mismatch": "语言与分支不一致",
                "unavailable": "不可读",
            }[spec_status]
            _add("warning", f"{lang}:spec_{spec_status}", f"{label} spec {spec_label}，仅使用草稿文本")
        amb = sum(
            1
            for it in (branch.get("items") or [])
            if isinstance(it, dict) and it.get("match_status") == "ambiguous"
        )
        if amb:
            _add("warning", f"{lang}:ambiguous_items", f"{label}存在 {amb} 条歧义字幕（未按顺序猜测）")
        branch_unmatched = len(branch.get("unmatched") or [])
        if spec_status == "ok" and branch_unmatched:
            _add("warning", f"{lang}:unmatched_items", f"{label}有 {branch_unmatched} 条文字未与 spec 字幕匹配")
    if opening.get("status") == "unavailable":
        _add("warning", "opening_title:unavailable", "开场标题不可读")
    if raw_status == "no_thread":
        summary = "未选择任务（仅全局资源池）"
        collection_status = "skipped"
    else:
        parts = [
            f"中文 {len(zh.get('items') or [])} 条",
            f"英文 {len(en.get('items') or [])} 条",
            f"未匹配 {unmatched_count} 条",
        ]
        if text_content.get("source"):
            parts.append(f"来源 {text_content.get('source')}")
        summary = f"共 {len(items)} 条 · " + " · ".join(parts)
        collection_status = (
            "unavailable" if raw_status in ("not_present", "unavailable") else raw_status
        )
    total_items = len(items)
    if collection_status in ("unavailable", "skipped"):
        availability_status = "unavailable"
    elif unreadable_count > 0 or ambiguous_item_count > 0:
        availability_status = (
            "partial" if (readable_count > 0 or ambiguous_item_count > 0) else "unavailable"
        )
        if readable_count == 0 and ambiguous_item_count > 0:
            availability_status = "partial"
    else:
        availability_status = "ready" if total_items > 0 else "unavailable"
    structural_base_codes = set(_STRUCTURAL_WARNINGS) | {"draft_partial"}
    structural_issue_count = 0
    for issue in issues:
        code = str(issue.get("code") or "")
        base = code.split(":", 1)[1] if ":" in code else code
        if base in structural_base_codes:
            structural_issue_count += 1
    if status == "skipped":
        badge_label = "已跳过"
    elif status == "failed":
        badge_label = "读取失败"
    elif availability_status == "ready":
        badge_label = "可解析" + (" / 存在结构提示" if structural_issue_count else "")
    elif availability_status == "partial":
        badge_label = "部分可解析"
    else:
        badge_label = "不可解析"
    text_metrics = {
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": "unknown",
        "cache_status": "unknown",
        "total": total_items,
        "readable": readable_count,
        "unreadable": unreadable_count,
        "ambiguous": ambiguous_item_count,
        "unmatched": unmatched_count,
        "structural_issue_count": structural_issue_count,
        "success_count": success_count,
        "failure_count": failure_count,
    }
    return {
        "key": "text",
        "label": _CATEGORY_LABELS["text"],
        "status": status,
        "raw_status": raw_status,
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": "unknown",
        "cache_status": "unknown",
        "badge_label": badge_label,
        "metrics": text_metrics,
        "success_count": success_count,
        "failure_count": failure_count,
        "issue_count": len(issues),
        "issues": issues,
        "summary": summary,
    }


def _category_badge_label(
    collection_status: str,
    availability_status: str,
    *,
    unavailable_label: str = "资源库不可读",
) -> str:
    if collection_status == "unavailable":
        return unavailable_label
    if collection_status == "skipped":
        return "已跳过"
    prefix = "资源库已读取" if collection_status == "ok" else "资源库部分异常"
    if availability_status == "ready":
        suffix = "缓存可用"
    elif availability_status == "partial":
        suffix = "缓存部分可用"
    else:
        suffix = "缓存不可用"
    return f"{prefix} / {suffix}"


def _cache_recovery_hint_for_counts(
    *, missing: int, stale: int, unsafe: int, unverified: int, archive_only: int = 0
) -> str:
    from jy_common.resource_cache import CACHE_RECOVERY_HINTS

    hints: list[str] = []
    if archive_only:
        hints.append(CACHE_RECOVERY_HINTS["archive_only"])
    if missing:
        hints.append(CACHE_RECOVERY_HINTS["cache_missing"])
    if stale:
        hints.append(CACHE_RECOVERY_HINTS["verification_stale"])
    if unverified:
        hints.append(CACHE_RECOVERY_HINTS["cache_unverified"])
    if unsafe:
        hints.append(CACHE_RECOVERY_HINTS["unsafe"])
    return " ".join(dict.fromkeys(hints))


def _flower_category_block(flowers: dict[str, Any]) -> dict[str, Any]:
    raw_status = str(flowers.get("status") or "unavailable")
    status = raw_status if raw_status in ("ok", "partial") else "failed"
    items = [it for it in (flowers.get("items") or []) if isinstance(it, dict)]
    ready_count = sum(1 for it in items if it.get("cache_ready"))
    disabled_count = sum(1 for it in items if it.get("cache_status") == "disabled")
    enabled_count = sum(
        1 for it in items if it.get("cache_status") != "disabled" and it.get("enabled", True)
    )
    verified_count = sum(1 for it in items if it.get("verified"))
    cache_missing_count = sum(
        1 for it in items if it.get("cache_status") == "cache_missing"
    )
    verification_stale_count = sum(
        1 for it in items if it.get("cache_status") == "verification_stale"
    )
    unsafe_count = sum(1 for it in items if it.get("cache_status") == "unsafe")
    archive_only_count = sum(
        1 for it in items if it.get("cache_status") == "archive_only"
    )
    cache_unverified_count = sum(
        1
        for it in items
        if it.get("cache_status") in ("cache_unverified", "unverified")
    )
    source_archive = sum(1 for it in items if it.get("cache_source") == "archive")
    source_legacy = sum(1 for it in items if it.get("cache_source") == "cache")
    source_none = max(0, len(items) - source_archive - source_legacy)
    compiler_eligible_count = sum(1 for it in items if it.get("compiler_eligible"))
    applied_true = sum(
        1
        for f in (flowers.get("draft_applied") or [])
        if isinstance(f, dict) and f.get("draft_applied") is True
    )
    issues: list[dict[str, str]] = []
    warning_messages = {
        "flower_library_unavailable": ("error", "花字资源库不可读，花字计算已降级"),
        "bubble_library_unavailable": ("warning", "气泡资源库不可读"),
        "flower_library_invalid_row": ("warning", "花字资源库存在无效条目，已跳过"),
        "flower_library_duplicate_row": ("warning", "花字资源库存在重复条目，已去重"),
        "bubble_library_duplicate_row": ("warning", "气泡资源库存在重复条目，已去重"),
        "compat_table_unavailable": ("warning", "SDK 兼容表不可用，兼容状态按 unknown 处理"),
        "compat_table_invalid": ("warning", "SDK 兼容表格式异常，兼容状态按 unknown 处理"),
        "flower_collector_error": ("error", "花字采集异常，已独立降级（不影响文字/动画）"),
    }
    for code in (flowers.get("warnings") or []):
        code_s = str(code)
        level, message = warning_messages.get(code_s, ("warning", f"花字区提示：{code_s}"))
        issues.append(_make_issue(level, "flowers", code_s, message))
    non_ready = max(0, len(items) - ready_count - disabled_count)
    if non_ready:
        issues.append(_make_issue(
            "warning",
            "flowers",
            "flowers_cache_unavailable",
            f"{non_ready} 条启用花字本机缓存未就绪（就绪 {ready_count}/{len(items)}；"
            f"缺失 {cache_missing_count}、仅归档存在 {archive_only_count}、"
            f"摘要过期 {verification_stale_count}、"
            f"未验证 {cache_unverified_count}、不安全 {unsafe_count}）",
        ))
    if verification_stale_count:
        issues.append(_make_issue(
            "warning",
            "flowers",
            "flowers_verification_stale",
            f"{verification_stale_count} 条花字缓存摘要过期（历史 GUI 实证保留，请重新下载并人工复核）",
        ))
    if unsafe_count:
        issues.append(_make_issue(
            "error",
            "flowers",
            "flowers_cache_unsafe",
            f"{unsafe_count} 条花字缓存路径不安全（含链接/重解析点/特殊文件），已拒绝使用",
        ))
    if cache_unverified_count:
        issues.append(_make_issue(
            "warning",
            "flowers",
            "flowers_cache_unverified",
            f"{cache_unverified_count} 条花字缓存未固化可校验摘要或缺少 GUI 验证",
        ))
    inconsistent = sum(
        1
        for f in (flowers.get("draft_applied") or [])
        if isinstance(f, dict) and f.get("consistency") not in (None, "ok")
    )
    if inconsistent:
        issues.append(_make_issue(
            "warning", "flowers", "flower_draft_inconsistent",
            f"草稿中有 {inconsistent} 条花字引用与样式不一致",
        ))
    orphan_count = len(flowers.get("orphan_materials") or [])
    if orphan_count:
        issues.append(_make_issue(
            "warning", "flowers", "flower_orphan_materials",
            f"草稿中存在 {orphan_count} 条孤立花字/气泡素材（未被文本段引用）",
        ))
    degraded = str((flowers.get("selection_preview") or {}).get("degraded_reason") or "")
    if degraded:
        issues.append(_make_issue(
            "warning", "flowers", "flower_selection_degraded", f"花字选择预览降级：{degraded}"
        ))
    collection_status = (
        "unavailable" if raw_status not in ("ok", "partial") else raw_status
    )
    if collection_status == "unavailable" or enabled_count == 0:
        availability_status = "unavailable"
    elif ready_count >= enabled_count:
        availability_status = "ready"
    elif ready_count > 0:
        availability_status = "partial"
    else:
        availability_status = "unavailable"
    if collection_status == "unavailable":
        verification_status = "unknown"
    elif verification_stale_count > 0:
        verification_status = "stale"
    elif verified_count > 0:
        verification_status = "verified"
    else:
        verification_status = "unverified"
    if collection_status == "unavailable":
        cache_status = "unknown"
    elif enabled_count > 0 and ready_count >= enabled_count:
        cache_status = "ready"
    elif ready_count > 0:
        cache_status = "partial"
    elif verification_stale_count > 0:
        cache_status = "stale"
    elif unsafe_count > 0:
        cache_status = "unsafe"
    elif cache_unverified_count > 0 and cache_missing_count == 0 and archive_only_count == 0:
        cache_status = "unverified"
    elif archive_only_count > 0 and cache_missing_count == 0:
        cache_status = "archive_only"
    else:
        cache_status = "missing"
    badge_label = _category_badge_label(collection_status, availability_status)
    recovery_hint = _cache_recovery_hint_for_counts(
        missing=cache_missing_count,
        stale=verification_stale_count,
        unsafe=unsafe_count,
        unverified=cache_unverified_count,
        archive_only=archive_only_count,
    )
    if raw_status == "unavailable":
        success_count = 0
        failure_count = max(1, len(items))
    else:
        success_count = ready_count
        failure_count = non_ready
    summary = (
        f"资源池 {len(items)} 条 · 就绪 {ready_count} · 可编译 {compiler_eligible_count} · "
        f"草稿已应用 {applied_true}"
        + (f" · 仅归档存在 {archive_only_count}" if archive_only_count else "")
        + (f" · 停用 {disabled_count}" if disabled_count else "")
    )
    metrics = {
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": verification_status,
        "cache_status": cache_status,
        "pool_total": len(items),
        "enabled": enabled_count,
        "verified": verified_count,
        "cache_ready": ready_count,
        "cache_missing": cache_missing_count,
        "archive_only": archive_only_count,
        "cache_unverified": cache_unverified_count,
        "verification_stale": verification_stale_count,
        "unsafe": unsafe_count,
        "disabled": disabled_count,
        "cache_source_archive": source_archive,
        "cache_source_legacy": source_legacy,
        "cache_source_none": source_none,
        "draft_applied": applied_true,
        "success_count": success_count,
        "failure_count": failure_count,
    }
    return {
        "key": "flowers",
        "label": _CATEGORY_LABELS["flowers"],
        "status": status,
        "raw_status": raw_status,
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": verification_status,
        "cache_status": cache_status,
        "badge_label": badge_label,
        "recovery_hint": recovery_hint,
        "metrics": metrics,
        "success_count": success_count,
        "failure_count": failure_count,
        "issue_count": len(issues),
        "issues": issues,
        "summary": summary,
    }


def _animation_group_metrics_from_block(
    embedded: Any,
    items: list[Any],
    *,
    pool_size: int,
    cache_available: int | None,
    verified_count: int,
    sdk_compatible: int | None,
    has_cache_data: bool,
) -> dict[str, Any]:
    """优先复用快照 collector 输出的组指标;旧快照按现有字段回退计算。"""
    if isinstance(embedded, dict):
        out: dict[str, Any] = {
            "pool_total": int(embedded.get("pool_total") or pool_size),
            "verified": int(embedded.get("verified") or verified_count),
            "cache_ready": embedded.get("cache_ready"),
            "cache_missing": embedded.get("cache_missing"),
            "cache_unverified": int(embedded.get("cache_unverified") or 0),
            "verification_stale": int(embedded.get("verification_stale") or 0),
            "unsafe": int(embedded.get("unsafe") or 0),
            "sdk_compatible": int(
                embedded.get("sdk_compatible")
                if embedded.get("sdk_compatible") is not None
                else (sdk_compatible or 0)
            ),
            "cache_source_archive": int(embedded.get("cache_source_archive") or 0),
            "cache_source_legacy": int(embedded.get("cache_source_legacy") or 0),
            "cache_source_none": int(embedded.get("cache_source_none") or 0),
        }
        if out["cache_ready"] is not None:
            out["cache_ready"] = int(out["cache_ready"])
        if out["cache_missing"] is not None:
            out["cache_missing"] = int(out["cache_missing"])
        return out
    out = {
        "pool_total": pool_size,
        "verified": verified_count,
        "cache_ready": None,
        "cache_missing": None,
        "cache_unverified": 0,
        "verification_stale": 0,
        "unsafe": 0,
        "sdk_compatible": int(sdk_compatible or 0),
        "cache_source_archive": 0,
        "cache_source_legacy": 0,
        "cache_source_none": 0,
    }
    if not has_cache_data:
        return out
    statuses: dict[str, int] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        state = str(it.get("cache_status") or "")
        if state:
            statuses[state] = statuses.get(state, 0) + 1
        source = str(it.get("cache_source") or "")
        if source == "archive":
            out["cache_source_archive"] += 1
        elif source == "cache":
            out["cache_source_legacy"] += 1
        else:
            out["cache_source_none"] += 1
    if statuses:
        ready = statuses.get("ready", 0)
        missing = statuses.get("cache_missing", 0)
        stale = statuses.get("verification_stale", 0)
        unverified = statuses.get("cache_unverified", 0) + statuses.get("unverified", 0)
        unsafe = statuses.get("unsafe", 0)
        if cache_available is None:
            cache_available = ready
        out["cache_ready"] = int(cache_available)
        out["cache_missing"] = missing
        out["cache_unverified"] = unverified
        out["verification_stale"] = stale
        out["unsafe"] = unsafe
    else:
        out["cache_ready"] = int(cache_available or 0)
        out["cache_missing"] = max(0, pool_size - int(cache_available or 0))
    return out


def _animation_category_block(animations: dict[str, Any]) -> dict[str, Any]:
    raw_status = str(animations.get("status") or "unavailable")
    status = raw_status if raw_status in ("ok", "partial") else "failed"
    intro_pool = int(animations.get("intro_pool_size") or 0)
    cache_available = int(animations.get("cache_available_count") or 0)
    verified_count = int(animations.get("verified_count") or 0)
    sdk_compatible = int(animations.get("sdk_compatible_count") or 0)
    outro_pool = int(animations.get("outro_pool_size") or 0)
    outro_verified = int(animations.get("outro_verified_count") or 0)
    outro_sdk_compatible = int(animations.get("outro_sdk_compatible_count") or 0)
    loop_pool = int(animations.get("loop_pool_size") or 0)
    loop_verified = int(animations.get("loop_verified_count") or 0)
    intro_items = [
        it for it in (animations.get("items") or []) if isinstance(it, dict)
    ]
    outro_items = [
        it for it in (animations.get("outro_items") or []) if isinstance(it, dict)
    ]
    has_outro_cache = (
        "outro_cache_available_count" in animations
        or "outro_items" in animations
        or bool(outro_items)
    )
    outro_cache_available = (
        int(animations.get("outro_cache_available_count") or 0)
        if has_outro_cache
        else None
    )
    embedded = animations.get("metrics") if isinstance(animations.get("metrics"), dict) else {}
    intro_metrics = _animation_group_metrics_from_block(
        embedded.get("intro"),
        intro_items,
        pool_size=intro_pool,
        cache_available=cache_available,
        verified_count=verified_count,
        sdk_compatible=sdk_compatible,
        has_cache_data=True,
    )
    outro_metrics = _animation_group_metrics_from_block(
        embedded.get("outro"),
        outro_items,
        pool_size=outro_pool,
        cache_available=outro_cache_available,
        verified_count=outro_verified,
        sdk_compatible=outro_sdk_compatible,
        has_cache_data=has_outro_cache,
    )
    loop_embedded = embedded.get("loop") if isinstance(embedded.get("loop"), dict) else {}
    loop_metrics = {
        "pool_total": int(loop_embedded.get("pool_total") or loop_pool),
        "verified": int(loop_embedded.get("verified") or loop_verified),
        "cache_ready": None,
        "cache_missing": None,
    }
    applied_true = sum(
        1
        for f in (animations.get("draft_applied") or [])
        if isinstance(f, dict) and f.get("draft_applied") is True
    )
    hook = animations.get("opening_title_animation") or {}
    hook_cands = [c for c in (hook.get("candidates") or []) if isinstance(c, dict)]
    hook_usable = sum(1 for c in hook_cands if c.get("usable"))
    issues: list[dict[str, str]] = []
    warning_messages = {
        "text_animation_library_unavailable": ("error", "文字动画资源库不可读，动画计算已降级"),
        "text_animation_library_invalid_structure": ("error", "文字动画资源库结构异常，异常分区按空处理"),
        "text_animation_library_duplicate_row": ("warning", "文字动画资源库存在重复条目，已去重"),
        "text_animation_collector_error": ("error", "文字动画采集异常，已独立降级（不影响文字/花字）"),
        "compat_table_unavailable": ("warning", "SDK 兼容表不可用，兼容状态按 unknown 处理"),
        "compat_table_invalid": ("warning", "SDK 兼容表格式异常，兼容状态按 unknown 处理"),
    }
    for code in (animations.get("warnings") or []):
        code_s = str(code)
        level, message = warning_messages.get(code_s, ("warning", f"动画区提示：{code_s}"))
        issues.append(_make_issue(level, "animations", code_s, message))
    intro_ready = int(intro_metrics.get("cache_ready") or 0)
    non_available = max(0, intro_pool - cache_available)
    if non_available:
        issues.append(_make_issue(
            "warning",
            "animations",
            "animation_cache_unavailable",
            f"{non_available} 条 intro 动画本机缓存不可用（可用 {cache_available}/{intro_pool}；"
            f"缺失 {int(intro_metrics.get('cache_missing') or 0)}、"
            f"摘要过期 {int(intro_metrics.get('verification_stale') or 0)}、"
            f"未验证 {int(intro_metrics.get('cache_unverified') or 0)}、"
            f"不安全 {int(intro_metrics.get('unsafe') or 0)}）",
        ))
    outro_ready = outro_metrics.get("cache_ready")
    if outro_ready is not None:
        outro_non_available = max(0, outro_pool - int(outro_ready))
        if outro_non_available:
            issues.append(_make_issue(
                "warning",
                "animations",
                "animation_outro_cache_unavailable",
                f"{outro_non_available} 条 outro 动画本机缓存不可用（可用 {int(outro_ready)}/{outro_pool}；"
                f"缺失 {int(outro_metrics.get('cache_missing') or 0)}、"
                f"摘要过期 {int(outro_metrics.get('verification_stale') or 0)}、"
                f"未验证 {int(outro_metrics.get('cache_unverified') or 0)}、"
                f"不安全 {int(outro_metrics.get('unsafe') or 0)}）",
            ))
    total_stale = int(intro_metrics.get("verification_stale") or 0) + int(
        outro_metrics.get("verification_stale") or 0
    )
    total_unsafe = int(intro_metrics.get("unsafe") or 0) + int(
        outro_metrics.get("unsafe") or 0
    )
    total_unverified = int(intro_metrics.get("cache_unverified") or 0) + int(
        outro_metrics.get("cache_unverified") or 0
    )
    total_missing = int(intro_metrics.get("cache_missing") or 0) + int(
        outro_metrics.get("cache_missing") or 0
    )
    if total_stale:
        issues.append(_make_issue(
            "warning",
            "animations",
            "animation_verification_stale",
            f"{total_stale} 条动画缓存摘要过期（历史 GUI 实证保留，请重新下载并人工复核）",
        ))
    if total_unsafe:
        issues.append(_make_issue(
            "error",
            "animations",
            "animation_cache_unsafe",
            f"{total_unsafe} 条动画缓存路径不安全（含链接/重解析点/特殊文件），已拒绝使用",
        ))
    if total_unverified:
        issues.append(_make_issue(
            "warning",
            "animations",
            "animation_cache_unverified",
            f"{total_unverified} 条动画缓存未固化可校验摘要或缺少 GUI 验证",
        ))
    inconsistent = sum(
        1
        for f in (animations.get("draft_applied") or [])
        if isinstance(f, dict) and (f.get("draft_applied") is False or f.get("consistency") not in (None, "ok"))
    )
    if inconsistent:
        issues.append(_make_issue(
            "warning", "animations", "animation_draft_inconsistent",
            f"草稿中有 {inconsistent} 条动画引用异常或不一致",
        ))
    orphan_count = len(animations.get("orphan_materials") or [])
    if orphan_count:
        issues.append(_make_issue(
            "warning", "animations", "animation_orphan_materials",
            f"草稿中存在 {orphan_count} 条孤立动画素材（未被文本段引用）",
        ))
    degraded = str((animations.get("selection_preview") or {}).get("degraded_reason") or "")
    if degraded:
        issues.append(_make_issue(
            "warning", "animations", "animation_selection_degraded", f"动画选择预览降级：{degraded}"
        ))
    collection_status = (
        "unavailable" if raw_status not in ("ok", "partial") else raw_status
    )
    total_pool = intro_pool + outro_pool
    total_ready = (
        int(intro_metrics.get("cache_ready") or 0)
        + int(outro_metrics.get("cache_ready") or 0)
    )
    if collection_status == "unavailable" or total_pool == 0 or total_ready == 0:
        availability_status = "unavailable"
    elif total_ready >= total_pool:
        availability_status = "ready"
    else:
        availability_status = "partial"
    if collection_status == "unavailable":
        verification_status = "unknown"
    elif total_stale > 0:
        verification_status = "stale"
    elif int(intro_metrics.get("verified") or 0) + int(
        outro_metrics.get("verified") or 0
    ) > 0:
        verification_status = "verified"
    else:
        verification_status = "unverified"
    if collection_status == "unavailable":
        cache_status = "unknown"
    elif total_pool > 0 and total_ready >= total_pool:
        cache_status = "ready"
    elif total_ready > 0:
        cache_status = "partial"
    elif total_stale > 0:
        cache_status = "stale"
    elif total_unsafe > 0:
        cache_status = "unsafe"
    elif total_unverified > 0 and total_missing == 0:
        cache_status = "unverified"
    else:
        cache_status = "missing"
    badge_label = _category_badge_label(collection_status, availability_status)
    recovery_hint = _cache_recovery_hint_for_counts(
        missing=total_missing,
        stale=total_stale,
        unsafe=total_unsafe,
        unverified=total_unverified,
    )
    if raw_status == "unavailable":
        success_count = 0
        failure_count = max(1, intro_pool)
    else:
        success_count = cache_available
        failure_count = non_available
    outro_ready_text = (
        f"{int(outro_metrics.get('cache_ready'))}/{outro_pool}"
        if outro_metrics.get("cache_ready") is not None
        else f"未计算/{outro_pool}"
    )
    summary = (
        f"intro 池 {intro_pool} 条 · 缓存可用 {cache_available} · verified {verified_count} · "
        f"SDK 兼容 {sdk_compatible} · 草稿已应用 {applied_true} · "
        f"Hook 候选可用 {hook_usable}/{len(hook_cands)} · "
        f"outro 池 {outro_pool} 条 · 缓存可用 {outro_ready_text}"
    )
    animation_metrics = {
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": verification_status,
        "cache_status": cache_status,
        "intro": intro_metrics,
        "outro": outro_metrics,
        "loop": loop_metrics,
        "success_count": success_count,
        "failure_count": failure_count,
    }
    return {
        "key": "animations",
        "label": _CATEGORY_LABELS["animations"],
        "status": status,
        "raw_status": raw_status,
        "collection_status": collection_status,
        "availability_status": availability_status,
        "verification_status": verification_status,
        "cache_status": cache_status,
        "badge_label": badge_label,
        "recovery_hint": recovery_hint,
        "metrics": animation_metrics,
        "success_count": success_count,
        "failure_count": failure_count,
        "issue_count": len(issues),
        "issues": issues,
        "summary": summary,
    }


def _draft_associations_metrics(snapshot: dict[str, Any]) -> dict[str, Any]:
    """汇总中英文草稿的资源关联统计并计算模板库匹配数(只读)。"""
    text_content = snapshot.get("text_content") or {}
    assoc = text_content.get("resource_associations")
    if not isinstance(assoc, dict):
        merged = _merge_resource_associations(
            ((text_content.get("zh") or {}).get("resource_associations")),
            ((text_content.get("en") or {}).get("resource_associations")),
        )
    else:
        merged = _empty_resource_associations()
        for key in merged:
            try:
                merged[key] = int(assoc.get(key) or 0)
            except (TypeError, ValueError):
                merged[key] = 0
    # 草稿实际应用事实与当前模板库精确身份匹配数(不以 name 模糊匹配)
    library_identities: set[tuple[str, str, str, str]] = set()
    for it in (snapshot.get("flowers") or {}).get("items") or []:
        if isinstance(it, dict):
            library_identities.add((
                "flower",
                str(it.get("effect_id") or ""),
                str(it.get("resource_id") or ""),
                str(it.get("md5") or ""),
            ))
    anims = snapshot.get("text_animations") or {}
    for it in list(anims.get("items") or []) + list(anims.get("outro_items") or []):
        if isinstance(it, dict):
            library_identities.add((
                "animation",
                str(it.get("effect_id") or ""),
                str(it.get("resource_id") or ""),
                str(it.get("md5") or ""),
            ))
    matched_facts: set[tuple[str, str, str, str]] = set()
    fact_sources = [
        ("flower", (snapshot.get("flowers") or {}).get("draft_applied") or []),
        ("animation", anims.get("draft_applied") or []),
    ]
    for kind, facts in fact_sources:
        for fact in facts:
            if not isinstance(fact, dict):
                continue
            identity = (
                kind,
                str(fact.get("effect_id") or ""),
                str(fact.get("resource_id") or ""),
                str(fact.get("md5") or ""),
            )
            if identity in library_identities:
                matched_facts.add(identity)
    return {
        "materials_present": merged["material_row_count"],
        "material_rows": merged["material_row_count"],
        "unique_material_ids": merged["material_unique_id_count"],
        "duplicate_material_ids": merged["material_duplicate_id_count"],
        "same_identity_duplicate_materials": merged[
            "material_same_identity_duplicate_count"
        ],
        "identity_conflicts": merged["material_identity_conflict_count"],
        "segment_references": merged["raw_ref_count"],
        "unique_refs": merged["unique_ref_count"],
        "distinct_refs": merged["distinct_ref_count"],
        "duplicate_refs": merged["duplicate_ref_count"],
        "dangling_refs": merged["dangling_ref_count"],
        "unique_resource_identities": merged["unique_resource_identities"],
        "association_resolved": merged["association_resolved_count"],
        "ambiguous_associations": merged["ambiguous_association_count"],
        "template_library_matched": len(matched_facts),
        "material_present": merged["material_row_count"],
        "segment_referenced": merged["raw_ref_count"],
        "gui_verified": "unknown",
    }


def build_compute_view(snapshot: dict[str, Any]) -> dict[str, Any]:
    """从标准快照派生三分类计算结果(进度面板/作业终态;纯函数,不含本机路径)。

    第18期阶段1:新增 ``metrics`` 领域指标(text/flowers/animations/draft_associations),
    旧 ``success_count``/``failure_count`` 仅保留为兼容字段(已弃用,不作为门槛/成功率)。
    """
    text_content = snapshot.get("text_content") or {}
    context_warnings = [
        str(code)
        for code in (snapshot.get("warnings") or [])
        if str(code) in ("checkpoint_unreadable", "manifest_fallback_used")
    ]
    categories = [
        _text_category_block(text_content, context_warnings=context_warnings),
        _flower_category_block(snapshot.get("flowers") or {}),
        _animation_category_block(snapshot.get("text_animations") or {}),
    ]
    issues: list[dict[str, str]] = []
    seen_issues: set[tuple[str, str, str]] = set()
    for cat in categories:
        for issue in cat.get("issues") or []:
            key = (issue["category"], issue["code"], issue["message"])
            if key in seen_issues:
                continue
            seen_issues.add(key)
            issues.append(issue)
    success_count = sum(int(c["success_count"]) for c in categories)
    failure_count = sum(int(c["failure_count"]) for c in categories)
    raw_status = str(snapshot.get("status") or "partial")
    status = "ok" if raw_status == "ok" else "partial"
    text_cat, flower_cat, anim_cat = categories[0], categories[1], categories[2]
    text_metrics = text_cat["metrics"]
    flower_metrics = flower_cat["metrics"]
    animation_metrics = anim_cat["metrics"]
    draft_metrics = _draft_associations_metrics(snapshot)
    metrics = {
        "text": text_metrics,
        "flowers": flower_metrics,
        "animations": animation_metrics,
        "draft_associations": draft_metrics,
    }
    intro_pool = int(animation_metrics["intro"]["pool_total"] or 0)
    intro_ready = int(animation_metrics["intro"]["cache_ready"] or 0)
    outro_pool = int(animation_metrics["outro"]["pool_total"] or 0)
    outro_ready_raw = animation_metrics["outro"].get("cache_ready")
    outro_ready_text = (
        str(int(outro_ready_raw)) if outro_ready_raw is not None else "未计算"
    )
    flower_pool = int(flower_metrics["pool_total"] or 0)
    flower_ready = int(flower_metrics["cache_ready"] or 0)
    if snapshot.get("thread_id") is None:
        # 兼容旧测试/旧前端:保留“仅更新全局资源池”前缀与“花字/动画”定位
        result_summary = (
            f"仅更新全局资源池 · 花字 缓存就绪 {flower_ready}/{flower_pool} · "
            f"动画 缓存可用 {intro_ready}/{intro_pool} · "
            f"出场动画 缓存可用 {outro_ready_text}/{outro_pool}"
        )
    else:
        zh = text_content.get("zh") or {}
        en = text_content.get("en") or {}
        text_total = len(zh.get("items") or []) + len(en.get("items") or [])
        readable = int(text_metrics.get("readable") or 0)
        head = "已完成" if status == "ok" else "部分成功"
        parts = [
            head,
            f"文字 {text_total} 条（文本可解析 {readable}/{int(text_metrics.get('total') or 0)}）",
            f"花字缓存就绪 {flower_ready}/{flower_pool}",
            f"入场动画 缓存可用 {intro_ready}/{intro_pool}",
            f"出场动画 缓存可用 {outro_ready_text}/{outro_pool}",
        ]
        if not status == "ok" and issues:
            parts.append(f"异常/警告 {len(issues)} 条")
        result_summary = " · ".join(parts)
    return {
        "status": status,
        "categories": categories,
        "metrics": metrics,
        # 兼容字段(已弃用):仅保留旧客户端读取,不参与成功率/完成门槛计算
        "success_count": success_count,
        "failure_count": failure_count,
        "issues": issues,
        "issue_count": len(issues),
        "result_summary": result_summary,
    }


# ---------------------------------------------------------------------------
# 阶段 5:聚合快照
# ---------------------------------------------------------------------------
def _emit_progress(progress_cb: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    """进度回调失败不得影响只读快照计算。"""
    if progress_cb is None:
        return
    try:
        progress_cb(event)
    except Exception:  # noqa: BLE001
        pass


def build_snapshot(
    thread_id: str | None = None,
    *,
    outputs_root: Path | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """构建只读剪映内容快照(同步函数,由路由经 run_in_threadpool / 作业线程调用)。

    ``progress_cb`` 可选:按阶段上报 ``stage_started`` / ``category_done`` / ``done`` 事件,
    用于左下方计算进度面板;不影响返回值与只读语义。
    """
    _emit_progress(progress_cb, {"type": "stage_started", "stage": "prepare", "percent": 5})
    tid = str(thread_id).strip() if thread_id is not None else ""
    context: TaskReadContext | None = None
    if tid:
        context = read_task_context(tid, outputs_root=outputs_root)

    with _SYNC_SEMAPHORE:
        synced_at = _now_iso()
        snapshot_id = uuid.uuid4().hex
        _emit_progress(progress_cb, {"type": "stage_started", "stage": "text", "percent": 10})
        if context is None:
            draft_facts = _empty_draft_facts()
            text_content = _no_thread_text_content()
            job_id: str | None = None
        else:
            draft_facts = _collect_draft_facts(context)
            text_content = _build_text_content(draft_facts)
            job_id = draft_facts.get("job_id")
        text_block = _text_category_block(
            text_content, context_warnings=list(draft_facts.get("context_warnings") or [])
        )
        _emit_progress(
            progress_cb,
            {
                "type": "category_done",
                "category": "text",
                "percent": 40,
                "block": _copy_jsonable(text_block),
            },
        )

        _emit_progress(progress_cb, {"type": "stage_started", "stage": "flowers", "percent": 45})
        compat_index, compat_error = _load_compat_index()
        flower_warnings: list[str] = []
        try:
            flowers = _collect_flower_config(
                context,
                draft_facts,
                job_id=job_id,
                compat_index=compat_index,
                compat_error=compat_error,
                warnings=flower_warnings,
            )
        except Exception:  # noqa: BLE001 - 独立 collector 降级,不阻断文字/动画区
            flowers = _empty_flower_block(compat_error)
        _emit_progress(
            progress_cb,
            {
                "type": "category_done",
                "category": "flowers",
                "percent": 70,
                "block": _copy_jsonable(_flower_category_block(flowers)),
            },
        )

        _emit_progress(progress_cb, {"type": "stage_started", "stage": "animations", "percent": 75})
        animation_warnings: list[str] = []
        try:
            text_animations = _collect_animation_config(
                context,
                draft_facts,
                job_id=job_id,
                compat_index=compat_index,
                compat_error=compat_error,
                warnings=animation_warnings,
            )
        except Exception:  # noqa: BLE001 - 独立 collector 降级,不阻断文字/花字区
            text_animations = _empty_animation_block(compat_error)
        _emit_progress(
            progress_cb,
            {
                "type": "category_done",
                "category": "animations",
                "percent": 95,
                "block": _copy_jsonable(_animation_category_block(text_animations)),
            },
        )

        top_warnings: list[str] = []
        if context is not None:
            top_warnings.extend(draft_facts.get("context_warnings") or [])
            top_warnings.extend(text_content.get("warnings") or [])
        if compat_error:
            top_warnings.append(compat_error)
        top_warnings.extend(flowers.get("warnings") or [])
        top_warnings.extend(text_animations.get("warnings") or [])
        top_warnings = _dedupe(top_warnings)
        if len(top_warnings) > MAX_WARNINGS:
            top_warnings = top_warnings[: MAX_WARNINGS - 1] + ["warnings_truncated"]

        blocks = (text_content, flowers, text_animations)
        status = "ok" if all(b.get("status") == "ok" for b in blocks) else "partial"
        meta = {
            "config_loaded_at": _CONFIG_LOADED_AT,
            "config_note": "配置按服务进程启动时加载，修改环境变量后需重启服务",
            "resource_file_read_at": synced_at,
            "sdk_registry_cache": "process_lru_cache",
            "compat_table_status": "ok" if compat_error is None else "unavailable",
        }
        snapshot = {
            "ok": True,
            "status": status,
            "snapshot_id": snapshot_id,
            "synced_at": synced_at,
            "thread_id": context.thread_id if context else None,
            "task_status": context.task_status if context else None,
            "text_content": text_content,
            "flowers": flowers,
            "text_animations": text_animations,
            "warnings": top_warnings,
            "meta": meta,
        }
        _emit_progress(progress_cb, {"type": "done", "percent": 100})
        return snapshot


def _copy_jsonable(value: Any) -> Any:
    """确保进度事件里的分类块是独立副本,避免作业状态与快照共享可变对象。"""
    return json.loads(json.dumps(value, ensure_ascii=False))


__all__ = [
    "MAX_TEXT_CHARS",
    "MAX_TEXT_ITEMS_PER_BRANCH",
    "MAX_WARNINGS",
    "TIME_TOLERANCE_US",
    "TaskReadContext",
    "build_compute_view",
    "build_snapshot",
    "read_task_context",
]
