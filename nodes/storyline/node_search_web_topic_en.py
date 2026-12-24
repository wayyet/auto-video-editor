"""英文网页话题检索节点:reach-mcp 海外检索(2026-11-20 第九期,审查修订版 §6)。

与中文检索节点(:mod:`nodes.storyline.node_search_web_topic`)**完全隔离**:
- 独立开关 ``STORYLINE_ENABLE_WEB_TOPIC_EN``(不读中文开关,审查 P1-12);
- 独立产物 ``storyline/search_web_topic_en.json`` 与 State 键
  ``storyline_web_topic_en_artifact``;
- 独立 query_hash / request_hash(英文检索词 = 中文检索词经真实翻译客户端
  译出,``[EN]`` stub 前缀 / 空译文 / 中文回显一律 skipped,审查 §6.2);
- 无 Bing 回退(§4.2 两线互不回退):英文线失败只影响英文参考资料;
- **每次执行都写本轮状态产物**(ok / cache_hit / no_results / failed /
  skipped,§6.3)—— skip 也覆盖旧文件,防 UI/API 把同 thread 早先的英文
  资料误当本轮结果(审查 P0-05);
- 异常整体收敛:任何不可预期异常转 failed 产物 + ``error_log``,**不向主图
  抛出**(§6.2;英文节点不进入 generate_script 屏障,但异常仍会让超步失败)。

图接线:``storyline_group_clips`` 并行 fan-out 启动;出边汇入消费节点
``node_15_localize_covers_en`` / ``node_16a_translate_and_check``(消费者
有界等待,预算 = 英文节点自身 timeout,审查 §6.4)。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import config
from state import WorkflowState
from storyline_capabilities.reach_client import reach_request_provider
from storyline_capabilities.search_web_topic import (
    build_request_hash,
    search_web_topic as cap_topic,
)
from storyline_capabilities.web_topic_query import (
    deterministic_refine_zh,
    normalize_query_text,
    refine_query_en,
    validate_query,
)
from jy_common.translate_client import get_default_client, translate_segments
from nodes.storyline._common import (
    _read_json_artifact,
    _resolve_outputs_root,
    append_error,
    append_status_tag,
    build_refined_web_topic_query,
    emit_web_topic_business_result,
)

# 能力层 error_code → 状态标签(语义与中文节点同款;英文线专属标签后缀 _en)。
_ERROR_STATUS_TAGS: dict[str, str] = {
    "NO_RESULTS": "storyline_search_web_topic_en_no_results",
    "NETWORK_ERROR": "storyline_search_web_topic_en_failed",
    "HTTP_ERROR": "storyline_search_web_topic_en_failed",
    "PROXY_ERROR": "storyline_search_web_topic_en_failed",
    "PROVIDER_BLOCKED": "storyline_search_web_topic_en_failed",
    "PARSE_ERROR": "storyline_search_web_topic_en_failed",
    "TOOL_ERROR": "storyline_search_web_topic_en_failed",
    "IRRELEVANT_RESULTS": "storyline_search_web_topic_en_failed",
    "UNKNOWN_PROVIDER": "storyline_search_web_topic_en_failed",
    # 节点层自有错误码:英文检索词翻译不可用(真实翻译客户端异常)
    "QUERY_TRANSLATION_FAILED": "storyline_search_web_topic_en_failed",
}

SKIPPED_STATUS_TAG = "storyline_search_web_topic_en_skipped"

# 产物四态域(cache 复用校验同中文节点;failed 产物同样可复用)。
_KNOWN_STATUSES = ("ok", "no_results", "failed", "cache_hit")

_ENGINE_LABEL = "ReachMCP(海外检索)"
_PROVIDER = "reach_mcp"


def _status_tag_for(result: dict) -> str:
    error_code = result.get("error_code")
    return _ERROR_STATUS_TAGS.get(
        str(error_code) if error_code else "",
        "storyline_search_web_topic_en_done",
    )


def _base_doc(query_en: str, *, query_zh: str = "") -> dict[str, Any]:
    """每轮产物骨架(schema v2 外层结构 + attempt 审计字段,审查 §4.4)。"""
    return {
        "schema_version": 2,
        "status": "ok",
        "engine": _ENGINE_LABEL,
        "provider": _PROVIDER,
        "query": query_en,
        "query_translation": {
            "query_zh": query_zh,
            "translator": type(get_default_client()).__name__,
        },
        "search_web_topic": [],
        "preview_urls": [],
        "error_code": None,
        "message": "",
        "query_hash": "",
        "request_hash": "",
        "searched_at": "",
        "diagnostics": {},
    }


def _put_artifact(out_path: Path, doc: dict) -> bool:
    """原子语义尽力而为:写本轮产物;失败返回 False(调用方不回指坏路径,
    审查 §6.2 —— 产物写失败单独记 error_log,State 置空字符串 tombstone)。"""
    try:
        out_path.write_text(
            json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8"
        )
        return True
    except OSError:
        return False


#: 「无结果」产物的缓存有效期(秒)。reach-mcp 的源会临时返回空(限流/反爬被服务端
#: 吞成 0 条,客户端分不出),空结果长期复用会让重跑同一线程反复拿到旧的空结果
#: (2026-12-18 console-850f922f297f)。窗口内仍复用,避免短时间内重复打源。
#: ok / failed 产物不受影响。
NO_RESULTS_CACHE_TTL_SECONDS: int = 600


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _is_empty_result_doc(doc: dict) -> bool:
    # cache_hit 回写后 status 会变成 cache_hit,但 error_code 仍是 NO_RESULTS
    return doc.get("status") == "no_results" or doc.get("error_code") == "NO_RESULTS"


def _empty_cache_fresh(doc: dict) -> bool:
    """空结果缓存是否仍在有效期内。searched_at 缺失/无法解析/在未来 → 视为过期。

    cache_hit 回写不刷新 searched_at,所以有效期始终从**真实检索时间**起算,
    不会因为反复命中缓存而被无限续期。
    """
    raw = doc.get("searched_at")
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        searched_at = _dt.datetime.fromisoformat(raw.strip())
    except ValueError:
        return False
    if searched_at.tzinfo is None:
        searched_at = searched_at.replace(tzinfo=_dt.timezone.utc)
    age = (_utc_now() - searched_at).total_seconds()
    return 0 <= age < NO_RESULTS_CACHE_TTL_SECONDS


def _load_reusable_cache(
    state: WorkflowState, query_hash: str, request_hash: str
) -> dict | None:
    """英文线独立缓存(结构与语义同中文节点):hash 一致且结构有效才命中。

    「无结果」产物额外要求仍在 ``NO_RESULTS_CACHE_TTL_SECONDS`` 有效期内。
    """
    doc = _read_json_artifact(state, "storyline_web_topic_en_artifact")
    if not isinstance(doc, dict):
        return None
    if doc.get("query_hash") != query_hash:
        return None
    if doc.get("request_hash") != request_hash:
        return None
    if doc.get("status") not in _KNOWN_STATUSES:
        return None
    if not isinstance(doc.get("search_web_topic"), list):
        return None
    if _is_empty_result_doc(doc) and not _empty_cache_fresh(doc):
        return None
    return doc


def _translate_query_en(query_zh: str) -> tuple[str, str | None]:
    """中文检索词 → 英文检索词。

    Returns:
        ``(query_en, error)``;``error`` 非 None 表示翻译不可用。

    守卫(审查 §6.2):``[EN]`` stub 前缀(Mock 翻译器,不冒充真实检索)、
    空译文、与中文原文相同(翻译回显)→ 返回空 ``query_en`` 并给出原因。
    """
    try:
        translated = translate_segments(
            [{"index": 0, "text_zh": query_zh, "start_ms": 0, "end_ms": 0}]
        )
    except Exception as exc:  # noqa: BLE001 - 翻译链故障收敛为英文线 failed
        return "", f"QUERY_TRANSLATION_FAILED: {type(exc).__name__}: {exc}"[:400]
    query_en = str((translated[0] if translated else {}).get("text_en") or "").strip()
    if not query_en:
        return "", "QUERY_TRANSLATION_EMPTY"
    if query_en.startswith("[EN]"):
        return "", "QUERY_TRANSLATION_STUB"
    if query_en == query_zh:
        return "", "QUERY_TRANSLATION_ECHO"
    # 第19期:英文检索词同样受空格分隔/禁连接符/去重规范约束,并按英文独立预算
    # (STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS)做整词截断,在最终校验与 Hash 前生效。
    # 注意:refine_query_en 只负责**格式与语言**校验;「译文是否忠实于中文」属于
    # 语义验收维度,由节点写入 query_translation 审计并用中英黄金样例测试覆盖,
    # 不在这里伪造一个无法兑现的运行时语义门禁。
    refined = refine_query_en(query_en)
    ok, reason = validate_query(refined.text, lang="en")
    if not ok or not refined.text:
        return "", f"QUERY_TRANSLATION_INVALID:{reason}"
    return refined.text, None


# ---------------------------------------------------------------------------
# 检索词收敛 + NO_RESULTS 短词重试(2026-12-18 第16期,console-850f922f297f 排障)
#
# 背景:中文检索词由「【检索】+ 画面概述首句 + 分组主题」拼成,里面混有写给
# 文案模型的素材描述句(如「这段素材记录了一次阴天里…的探访过程」)。整句翻译后
# 变成 "This clip captures a cloudy-day visit…" 这类对搜索源是噪音的长句,
# youtube 等源对长句命中率明显下降。
#
# 只改英文线:``build_web_topic_query`` 与中文线(MediaCrawler)共用,中文线
# 实测正常,故不动它,只在本节点内对其输出做收敛。
#   1) 收敛:丢弃素材描述段,最多保留前 N 段、总长不超过上限;
#   2) 重试:首次检索为 NO_RESULTS 时,用第一段(地点+主题)的短词再查一次;
#      重试只在 NO_RESULTS(正常无命中)上触发,失败类错误不重试。
# ---------------------------------------------------------------------------
# 第19期:关键词数与总长上限统一由 config.STORYLINE_WEB_TOPIC_QUERY_* 控制,
# 节点层不再维护独立的字符切片上限(避免切断关键词)。

# 段分隔:第19期规范用空格分隔关键词,兼容旧「、」/句号/分号等标点。
_QUERY_SEGMENT_SPLIT = re.compile(r"[、。！？!?；;\s]+")
# 命中任一标记的段视为「素材描述」,不属于检索关键词。
_DESCRIPTION_MARKERS: tuple[str, ...] = (
    "素材", "这段", "这组", "这条", "这批", "本段", "该段", "记录了", "镜头",
)


def _query_segments(query_zh: str) -> list[str]:
    segments = [s.strip(" ,，:：") for s in _QUERY_SEGMENT_SPLIT.split(str(query_zh or ""))]
    return [s for s in segments if s]


def _is_description_segment(segment: str) -> bool:
    return any(marker in segment for marker in _DESCRIPTION_MARKERS)


def converge_query_zh(query_zh: str) -> str:
    """中文检索词 → 第19期规范下的短检索词(纯函数,空格分隔)。

    以 :func:`deterministic_refine_zh` 为唯一收敛实现:剥离素材描述句并提取真实
    主题词、删除结构词/连接词/重复词,关键词数受
    ``config.STORYLINE_WEB_TOPIC_QUERY_MAX_KEYWORDS`` 约束。

    第19期修复:确定性提炼为空时(如输入全是低信息词或全部超长),兜底只取
    首个**完整且不超过总字符预算**的关键词,不再用字符串切片截断关键词;
    全部超长时返回空串,由节点按空检索词软跳过。
    """
    refined = deterministic_refine_zh(query_zh)
    if refined:
        return refined
    max_chars = int(getattr(config, "STORYLINE_WEB_TOPIC_QUERY_MAX_CHARS", 120))
    for token in normalize_query_text(query_zh).split():
        if len(token) <= max_chars:
            return token
    return ""


def core_query_zh(query_zh: str) -> str:
    """重试用的核心短词:第一个非描述关键词;没有则返回空串。

    第19期:不做字符切片截断关键词;长度已由 deterministic_refine_zh 的
    整词预算约束,这里返回完整关键词以保证重试词与主查询同源同义。
    """
    for token in _query_segments(converge_query_zh(query_zh)):
        if not _is_description_segment(token):
            return token
    return ""


def _attach_retry_note(result: Any, note: dict) -> None:
    if not isinstance(result, dict):
        return
    diagnostics = result.get("diagnostics")
    diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
    diagnostics["query_retry"] = note
    result["diagnostics"] = diagnostics


def _retry_with_core_query(
    result: Any,
    *,
    query_en: str,
    query_hash: str,
    request_hash: str,
    converged_zh: str,
    core_zh: str,
    max_results: int,
    provider_options: dict,
) -> Any:
    """首次检索 NO_RESULTS 时用核心短词再查一次;永不抛异常。

    - 重试拿到有效条目 → 返回重试结果(``query`` 为实际检索词),
      ``query_hash``/``request_hash`` 仍写**首次**检索词的值,这样下次同输入能命中
      缓存(缓存按首次检索词比对);
    - 重试无结果/失败/跳过 → 保留首次的 no_results 结果,只在
      ``diagnostics.query_retry`` 留痕(重试故障不能把正常无命中升级成失败)。
    """
    if not isinstance(result, dict) or result.get("error_code") != "NO_RESULTS":
        return result
    note: dict[str, Any] = {
        "trigger": "NO_RESULTS",
        "primary_query": query_en,
        "core_query_zh": core_zh,
        "core_query": "",
        "outcome": "",
    }
    if not core_zh or core_zh == converged_zh:
        note["outcome"] = "skipped:same_as_primary"
        _attach_retry_note(result, note)
        return result
    core_en, translate_error = _translate_query_en(core_zh)
    if translate_error:
        note["outcome"] = f"skipped:{translate_error.split(':', 1)[0]}"
        _attach_retry_note(result, note)
        return result
    note["core_query"] = core_en
    if core_en.strip().lower() == query_en.strip().lower():
        note["outcome"] = "skipped:same_as_primary"
        _attach_retry_note(result, note)
        return result
    try:
        retry = cap_topic(
            query=core_en,
            max_results=max_results,
            provider=_PROVIDER,
            provider_options=provider_options,
        )
    except Exception as exc:  # noqa: BLE001 - 重试故障不得穿透
        note["outcome"] = f"exception:{type(exc).__name__}"
        _attach_retry_note(result, note)
        return result
    if (
        isinstance(retry, dict)
        and not retry.get("error_code")
        and retry.get("search_web_topic")
    ):
        note["outcome"] = "ok"
        _attach_retry_note(retry, note)
        retry["query_hash"] = query_hash
        retry["request_hash"] = request_hash
        return retry
    if isinstance(retry, dict):
        note["outcome"] = f"{retry.get('status')}:{retry.get('error_code')}"
    else:
        note["outcome"] = "invalid_result"
    _attach_retry_note(result, note)
    return result


def storyline_search_web_topic_en_node(state: WorkflowState) -> dict:
    outputs_root = _resolve_outputs_root(state)
    out_dir = outputs_root / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "search_web_topic_en.json"
    artifact_path = str(out_path)
    artifact_tombstone = ""  # 产物写失败时的 State 清除值(审查 P0-04)

    def _finish(
        tag: str,
        doc: dict | None,
        *,
        extra_rows: list[str] | None = None,
        business_message: str | None = None,
    ) -> dict:
        wrote = doc is not None and _put_artifact(out_path, doc)
        rows: list[str] = []
        if not wrote:
            # 产物写失败:节点逻辑本身可能成功,标签如实保留,但 State 不回指
            # 不存在的文件(置 tombstone),并以 error_log 留痕(审查 §6.2)
            rows.append(
                "[storyline:search_web_topic_en] ARTIFACT_WRITE_FAILED: "
                "本轮英文产物写入失败"
            )
        rows.extend(extra_rows or [])
        update: dict[str, Any] = {
            "storyline_web_topic_en_artifact": artifact_path if wrote else artifact_tombstone,
            "status_log": append_status_tag(state, tag),
        }
        if rows:
            base_rows = list(state.get("error_log", []) or [])
            for row in rows:
                if row not in base_rows:
                    base_rows.append(row)
            update["error_log"] = base_rows
        emit_web_topic_business_result(
            "storyline_search_web_topic_en",
            doc,
            cache_hit=bool(doc and doc.get("status") == "cache_hit"),
            artifact_written=wrote,
            message=business_message,
        )
        return update

    def _translation_audit(
        *,
        query_zh: str = "",
        query_zh_refined: str = "",
        query_zh_converged: str = "",
        query_en: str = "",
        refine_mode: str = "deterministic",
        refine_reason: str = "",
    ) -> dict[str, Any]:
        """本轮**不可变**翻译/提炼审计上下文(所有状态分支共用同一 builder)。

        字段与既有 ``query_translation`` 契约向后兼容:保留 ``query_zh`` /
        ``translator`` / ``refine_mode`` / ``refine_reason``,新增
        ``query_zh_refined`` / ``query_zh_converged`` 与 ``en_max_chars`` 供对账。
        """
        return {
            "query_zh": query_zh,
            "query_zh_refined": query_zh_refined,
            "query_zh_converged": query_zh_converged,
            "query_en": query_en,
            "translator": type(get_default_client()).__name__,
            "refine_mode": refine_mode,
            "refine_reason": refine_reason,
            "en_max_chars": int(
                getattr(config, "STORYLINE_WEB_TOPIC_QUERY_EN_MAX_CHARS", 160)
            ),
        }

    # ---- 1) 开关关:每轮写 skipped 产物 + 清旧引用(P0-05) ----
    if not config.STORYLINE_ENABLE_WEB_TOPIC_EN:
        doc = _base_doc("")
        doc.update({
            "status": "skipped",
            "message": "英文线开关关闭(STORYLINE_ENABLE_WEB_TOPIC_EN=false)",
        })
        # 第19期修复:开关关闭也必须带本轮审计字段(不触发 LLM,避免无谓网络调用)。
        doc["query_translation"] = _translation_audit(refine_reason="feature_disabled")
        return _finish(SKIPPED_STATUS_TAG, doc)

    # ---- 2) 中文语义提炼:与 01 共用**同一公共入口**(第19期修复 §4.6) ----
    # 不再各自调用 build_web_topic_query + refine_query_zh,保证两线中文基线、
    # 最终提炼结果、顺序与 LLM 回退模式完全一致。
    refined_zh = build_refined_web_topic_query(state)
    query_zh = refined_zh.query_base
    query_zh_refined = refined_zh.text
    query_zh_converged = converge_query_zh(query_zh_refined)

    def _with_audit(doc: dict | None) -> dict | None:
        """统一注入本轮翻译/提炼审计;覆盖旧值,缓存不得带回旧轮次审计。"""
        if isinstance(doc, dict):
            doc["query_translation"] = _translation_audit(
                query_zh=query_zh,
                query_zh_refined=query_zh_refined,
                query_zh_converged=query_zh_converged,
                query_en=query_en,
                refine_mode=refined_zh.mode,
                refine_reason=refined_zh.reason,
            )
        return doc

    if not query_zh_refined:
        doc = _base_doc("", query_zh=query_zh)
        doc.update({"status": "skipped", "message": "检索词为空(无可检索输入)"})
        doc["query_translation"] = _translation_audit(
            query_zh=query_zh, refine_reason="empty_query"
        )
        return _finish(SKIPPED_STATUS_TAG, doc)

    # ---- 3) 英文检索词(守卫失败 → skipped 产物) ----
    query_en, translate_error = _translate_query_en(query_zh_converged)
    if translate_error:
        if translate_error.startswith("QUERY_TRANSLATION_FAILED"):
            doc = _base_doc("", query_zh=query_zh)
            doc.update({
                "status": "failed",
                "error_code": "QUERY_TRANSLATION_FAILED",
                "message": translate_error,
            })
            doc = _with_audit(doc)
            return _finish(
                _ERROR_STATUS_TAGS["QUERY_TRANSLATION_FAILED"],
                doc,
                extra_rows=[
                    "[storyline:search_web_topic_en] QUERY_TRANSLATION_FAILED: "
                    f"{translate_error.split(': ', 1)[-1]}"
                ],
            )
        doc = _base_doc("", query_zh=query_zh)
        doc.update({
            "status": "skipped",
            "message": f"英文检索词不可用({translate_error})",
        })
        doc = _with_audit(doc)
        return _finish(SKIPPED_STATUS_TAG, doc)

    # ---- 3) 独立 query_hash / request_hash(与中文线完全隔离) ----
    max_results = int(config.STORYLINE_WEB_TOPIC_REACH_MAX_RESULTS)
    hash_provider = reach_request_provider(
        sources=list(config.STORYLINE_WEB_TOPIC_REACH_SOURCES),
        max_per_source=int(config.STORYLINE_WEB_TOPIC_REACH_MAX_PER_SOURCE),
        days=int(config.STORYLINE_WEB_TOPIC_REACH_DAYS),
        max_chars_per_item=int(config.STORYLINE_WEB_TOPIC_REACH_MAX_CHARS_PER_ITEM),
    )
    query_hash = hashlib.sha256(query_en.encode("utf-8")).hexdigest()
    request_hash = build_request_hash(
        query=query_en, provider=hash_provider, max_results=max_results
    )

    # ---- 4) 缓存(审查 §4.4;force_refresh 显式绕过) ----
    if not state.get("web_topic_force_refresh"):
        cached = _load_reusable_cache(state, query_hash, request_hash)
        if cached is not None:
            cached = dict(cached)
            cached["status"] = "cache_hit"
            # 第19期修复:缓存只复用检索数据;翻译/提炼审计由本轮重新写入。
            cached = _with_audit(cached)
            tag = _status_tag_for(cached)
            return _finish(tag, cached)

    # ---- 5) reach-mcp 检索(异常整体收敛,不穿透主图) ----
    provider_options = {
        "endpoint": config.STORYLINE_WEB_TOPIC_REACH_ENDPOINT,
        "sources": list(config.STORYLINE_WEB_TOPIC_REACH_SOURCES),
        "days": int(config.STORYLINE_WEB_TOPIC_REACH_DAYS),
        "max_per_source": int(config.STORYLINE_WEB_TOPIC_REACH_MAX_PER_SOURCE),
        "max_chars_per_item": int(config.STORYLINE_WEB_TOPIC_REACH_MAX_CHARS_PER_ITEM),
        "timeout_seconds": int(config.STORYLINE_WEB_TOPIC_REACH_TIMEOUT),
    }
    try:
        result = cap_topic(
            query=query_en,
            max_results=max_results,
            provider=_PROVIDER,
            provider_options=provider_options,
        )
    except Exception as e:  # noqa: BLE001
        doc = _base_doc(query_en, query_zh=query_zh)
        doc.update({
            "status": "failed",
            "error_code": "TOOL_EXECUTION_FAILED",
            "message": repr(e)[:400],
            "query_hash": query_hash,
            "request_hash": request_hash,
        })
        doc = _with_audit(doc)
        return _finish(
            "storyline_search_web_topic_en_failed",
            doc,
            extra_rows=[
                f"[storyline:search_web_topic_en] TOOL_EXECUTION_FAILED: {e!r}"
            ],
            business_message=type(e).__name__,
        )

    # NO_RESULTS → 核心短词重试一次(永不抛异常;失败保留首次 no_results)
    # 第19期修复:重试用的中文核心词必须来自**与主查询同一版本**的收敛结果,
    # 不再回退到未提炼的 build_web_topic_query 基线(避免重新引入主查询已删掉的主题)。
    result = _retry_with_core_query(
        result,
        query_en=query_en,
        query_hash=query_hash,
        request_hash=request_hash,
        converged_zh=query_zh_converged,
        core_zh=core_query_zh(query_zh_converged),
        max_results=max_results,
        provider_options=provider_options,
    )

    if isinstance(result, dict):
        result.setdefault("request_hash", request_hash)
        # 第19期修复:统一审计 builder 覆盖写入,不再 setdefault(旧值不得存活)。
        result = _with_audit(result)

    # ---- 6) 写本轮产物 + 标签(failed 追加 error_log) ----
    tag = _status_tag_for(result)
    update = _finish(tag, result if isinstance(result, dict) else None)
    if tag == "storyline_search_web_topic_en_failed" and isinstance(result, dict):
        merged = list(update.get("error_log") or [])
        for row in append_error(
            state,
            node_kind="search_web_topic_en",
            error_code=str(result.get("error_code")),
            message=str(result.get("message") or ""),
        ):
            if row not in merged:
                merged.append(row)
        update["error_log"] = merged
    return update
