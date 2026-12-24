"""Phase 4 A 类本地化节点:storyline_search_web_topic(plan_v4 §5 阶段 1)。

DuckDuckGo html 端点(无 key),结果写到 storyline_web_topic_artifact。

2026-11-10 前置化阶段3:节点移到 ``group_clips`` → ``generate_script`` 之间的
QA 重试回路内(设计方案 §4.3/§4.6)—— 同一 query_hash 的产物直接 ``cache_hit``
复用,不重复请求互联网;检索词与条件路由共用 ``build_web_topic_query``(§4.1)。

2026-11-14 依赖约简阶段5(第5期计划 §9):节点改为**每轮必跑**(与模板推荐
并行 fan-out,汇入 ``[STR, WT]→GS`` 双源屏障)—— 开关关闭或检索词为空时写
``storyline_search_web_topic_skipped`` 标签直接返回,**不发网络请求、不写产物**
(与既有硬异常降级同款纪律:GS 读不到 artifact 按无检索参考软降级,零改动)。
节点每轮必跑才不踩 D10:进入必需屏障的节点不允许"有时跑有时不跑"。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
from pathlib import Path

import config
from state import WorkflowState
from nodes.storyline._common import (
    _read_json_artifact,
    _resolve_outputs_root,
    append_error,
    append_status_tag,
    build_refined_web_topic_query,
    emit_node_monitor_event,
    emit_web_topic_business_result,
)
from storyline_capabilities.mediacrawler_client import (
    detect_revision,
    normalize_query,
)
from storyline_capabilities.web_topic_query import (
    validate_query,
)
# 2026-11-20 第九期:合并此前的重复 import(审查文档阶段 D 第 10 项清理项)
from storyline_capabilities.search_web_topic import (
    build_request_hash,
    mediacrawler_request_provider,
    open_mc_run_context,
    search_web_topic as cap_topic,
)

# 能力层 error_code → 固定状态标签(前置化设计方案 §4.5:标签静态,动态数值
# 只进产物 JSON 与 error_log;能力层新字段缺失时走 .get 默认 → done,兼容旧桩)。
# 2026-11-19 审查修订版 P2-04:新错误码 HTTP_ERROR / PROXY_ERROR /
# PROVIDER_BLOCKED 均映射到既有 failed 标签(软失败语义不变);2026-11-19
# 真机事故新增 IRRELEVANT_RESULTS(相关性守卫)同样映射 failed。
_ERROR_STATUS_TAGS: dict[str, str] = {
    "NO_RESULTS": "storyline_search_web_topic_no_results",
    "NETWORK_ERROR": "storyline_search_web_topic_failed",
    "HTTP_ERROR": "storyline_search_web_topic_failed",
    "PROXY_ERROR": "storyline_search_web_topic_failed",
    "PROVIDER_BLOCKED": "storyline_search_web_topic_failed",
    "PARSE_ERROR": "storyline_search_web_topic_failed",
    "IRRELEVANT_RESULTS": "storyline_search_web_topic_failed",
    "UNKNOWN_PROVIDER": "storyline_search_web_topic_failed",
    # 第10期审查修订版 §4.4:登录预检闸门失败(fail-closed,不跑链不 Bing)
    "LOGIN_GATE_FAILED": "storyline_search_web_topic_login_gate_failed",
}

# 登录闸门失败/检查错误产物不得被缓存复用(第10期审查修订版 §3.5):操作者
# 扫码修复登录态后再次进入节点必须重新执行闸门,不得命中上一次的失败产物。
_NON_REUSABLE_ERROR_CODES = frozenset({"LOGIN_GATE_FAILED", "LOGIN_CHECK_ERROR"})

# 产物四态(能力层 _result 的取值域);cache_hit 复用时结构校验以此为有效域。
_KNOWN_STATUSES = ("ok", "no_results", "failed", "cache_hit")

# 第14期 Rev.2:gate 细分错误码 → 是否可回 gate 重试(§4.7 路由表)。
# GATE_CHAIN_MISMATCH / GATE_CONFIGURATION_ERROR 不可恢复,不得无限循环;
# GATE_MODE_UNAVAILABLE 属配置异常,同样不得回 gate。
# 第15期:GATE_SCOPE_MISMATCH(旧 pass 未覆盖完整实际链)可恢复 —— 重新进入人工关卡。
_GATE_ERROR_RECOVERABLE = frozenset({
    "GATE_EXPIRED",
    "GATE_NOT_PASSED",
    "GATE_UNAVAILABLE",
    "GATE_RECHECK_FAILED",
    "GATE_SCOPE_MISMATCH",
})


def _gate_error_code(reason: str) -> str:
    """把 verify_human_gate 返回的细分码归一为产物 error_code。"""
    code = str(reason or "GATE_NOT_PASSED").strip().upper()
    return code if code.startswith("GATE_") else "GATE_NOT_PASSED"


def _reentry_marker(reason: str, count: int, max_count: int) -> dict:
    """search→gate 再入标记;超限后 required=False,停在等待态不进文案。"""
    recoverable = _gate_error_code(reason) in _GATE_ERROR_RECOVERABLE
    return {
        "required": bool(recoverable and count < max_count),
        "reason_code": _gate_error_code(reason),
        "reentry_count": int(count),
        "reentry_max": int(max_count),
        "exceeded": bool(recoverable and count >= max_count),
    }


def _gate_blocked_doc(*, reason: str, engine: str, request_hash: str) -> dict:
    """统一 gate 阻断产物(§7.3):明确 waiting_login/blocked_by_login_gate,不伪装搜索结果。"""
    code = _gate_error_code(reason)
    return {
        "schema_version": 1,
        "artifact_type": "search_web_topic",
        "status": "blocked_by_login_gate",
        "blocked_by": "login_gate",
        "error_code": code,
        "gate_error": reason,
        "provider": engine,
        "requested_provider": engine,
        "search_web_topic": [],
        "preview_urls": [],
        "request_hash": request_hash,
        "message": f"登录关卡阻止检索:{reason};未发起检索,等待人工处理。",
    }

# 开关关闭 / 检索词为空时的固定标签(2026-11-14 依赖约简阶段5)。
SKIPPED_STATUS_TAG = "storyline_search_web_topic_skipped"

# MC 回退 Bing 成功时的状态标签(2026-11-20 审查阶段4:回退成功=检索成功
# 不标 failed,但必须留痕,防止使用者误读来源)。
FALLBACK_STATUS_TAG = "storyline_search_web_topic_fallback_bing"

# MC 平台回退成功时的状态标签(2026-11-21 审查修订版 §4.4:xhs 失败 → dy
# 成功属**同 Provider 内平台切换**,不复用 fallback_bing 标签伪装跨 Provider 回退)。
PLATFORM_FALLBACK_STATUS_TAG = "storyline_search_web_topic_fallback_platform"


def _emit_monitor_event(event: str, *, detail: dict | None = None) -> None:
    """经 LangGraph custom stream 上报节点级进度(runner 归一为 node.progress)。"""
    emit_node_monitor_event(
        "storyline_search_web_topic",
        monitor_event="progress",
        detail={"event": event, **(detail or {})},
    )


def _notify_login_gate(event: dict) -> None:
    """MC 适配器 NDJSON 进度事件 → 节点观测事件(第10期审查修订版 §4.4)。

    实时转发(流式子进程逐行回调,非结束后补发):login_waiting = 二维码
    已弹出等待扫码;login_finished = 扫码流程结束。只含平台与阶段,不含
    Cookie/Token/二维码内容。
    """
    event_name = str(event.get("event") or "")
    platform = str(event.get("platform") or "")
    labels = {
        "login_waiting": "登录预检等待扫码",
        "login_finished": "扫码登录流程结束",
    }
    if event_name in labels:
        _emit_monitor_event(labels[event_name], detail={"platform": platform})


def _load_reusable_cache(
    state: WorkflowState, query_hash: str, request_hash: str
) -> dict | None:
    """读本线程自己的检索产物,结构有效且 hash 一致则返回(否则 None)。

    设计方案 §4.6:QA 重试期间分组/概述未变 → 检索词与 hash 不变 → 复用,
    不重复请求互联网。``failed`` 产物同样复用(标签如实落在 failed,error_log
    可对账);要重试网络请启动新任务 —— 重试回路里反复打已超时的外部搜索
    只会把 QA 回路拖慢,不会改变结果。

    2026-11-19 审查修订版 §4.5/P2-02/§P2-06:缓存必须比较 ``request_hash``
    (provider+query+参数+语言+解析器+schema 版本)—— 同 query 换引擎必得
    不同 request_hash → 缓存未命中重新检索;老产物没有 ``request_hash`` 字段
    一律视为未命中,不得跨引擎复用(防止"切了 Google 仍命中旧 DDG 失败缓存")。
    """
    doc = _read_json_artifact(state, "storyline_web_topic_artifact")
    if not isinstance(doc, dict):
        return None
    # 登录闸门失败不可复用(第10期审查修订版 §3.5):扫码后重进必须重跑闸门
    if str(doc.get("error_code") or "") in _NON_REUSABLE_ERROR_CODES:
        return None
    if doc.get("query_hash") != query_hash:
        return None
    if doc.get("request_hash") != request_hash:
        return None
    if doc.get("status") not in _KNOWN_STATUSES:
        return None
    if not isinstance(doc.get("search_web_topic"), list):
        return None
    return doc


def _status_tag_for(result: dict) -> str:
    error_code = result.get("error_code")
    return _ERROR_STATUS_TAGS.get(
        str(error_code) if error_code else "", "storyline_search_web_topic_done"
    )


def _status_tags_for(result: dict) -> list[str]:
    """产物 → 状态标签列表(2026-11-21 审查修订版 §4.4):done 时按回退类型
    追加 —— Bing 回退成功 → fallback_bing;平台回退成功(xhs→dy)→
    fallback_platform;两类互斥且只取其一。缓存命中与实时路径共用本函数,
    保证 cache_hit 的标签与首次执行一致(含回退留痕)。"""
    tags = [_status_tag_for(result)]
    if tags[0] == "storyline_search_web_topic_done" and isinstance(result, dict):
        if result.get("fallback"):
            tags.append(FALLBACK_STATUS_TAG)
        elif result.get("platform_fallback"):
            tags.append(PLATFORM_FALLBACK_STATUS_TAG)
    return tags


def _open_mc_preflight(provider_options: dict, platform_chain: tuple, notify) -> dict:
    """节点入口全链登录预检(第13期 §4.3)。

    模块级 seam:单测可 patch 它注入 fake 预检结果,不触碰真实浏览器。
    返回 ``open_mc_run_context`` 的句柄(session/preflight/verdict/...)。
    """
    return open_mc_run_context(
        platform_chain=platform_chain,
        opts=provider_options,
        notify=notify,
    )


def _gate_failed_doc(
    *, preflight: dict, engine: str, request_hash: str
) -> dict:
    """由本轮 preflight 构造 LOGIN_GATE_FAILED 产物(节点层,第13期 §5.1.4)。"""
    failed = preflight.get("failed_platforms") or []
    failed_names = ", ".join(failed) if failed else "unknown"
    categories = preflight.get("failure_categories") or []
    if preflight.get("failure_scope") == "session":
        message = (
            "MediaCrawler 登录预检未通过(共享会话故障,非账号掉线): "
            f"{failed_names}; 本次已阻断节点,未读取缓存、未发起检索。"
        )
    elif "authentication" in categories:
        message = (
            "MediaCrawler 登录预检未通过: "
            f"{failed_names}; 请在弹出的窗口完成扫码后重试。"
        )
    else:
        message = (
            "MediaCrawler 登录预检未通过: "
            f"{failed_names}; 检查运行环境后重试(本次未读取缓存、未发起检索)。"
        )
    return {
        "status": "failed",
        # 第15期:区分「节点正常返回」与「检索业务失败」—— 执行完成、业务失败。
        "execution_status": "completed",
        "business_status": "failed",
        "schema_version": 2,
        "engine": engine,
        "provider": "mediacrawler",
        "requested_provider": "mediacrawler",
        "search_web_topic": [],
        "preview_urls": [],
        "error_code": "LOGIN_GATE_FAILED",
        "message": message,
        "query": "",
        "query_hash": "",
        "request_hash": request_hash,
        "searched_at": preflight.get("checked_at") or "",
        # 本轮 fresh 预检,绝不复用缓存里的旧 preflight
        "diagnostics": {"login_preflight": preflight},
    }


def storyline_search_web_topic_node(state: WorkflowState) -> dict:
    outputs_root = _resolve_outputs_root(state)
    out_dir = outputs_root / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "search_web_topic.json"

    def _skip(audit: dict | None = None) -> dict:
        """软跳过:不发网络请求,但按第19期审计契约落一份 skipped 产物。

        历史实现只落标签、不写产物,导致运维无法从产物判断本轮用了哪种提炼模式。
        skipped 不在缓存可复用状态域内(``_KNOWN_STATUSES``),不会被误当缓存命中。
        """
        doc: dict = {
            "schema_version": 1,
            "status": "skipped",
            "search_web_topic": [],
            # 第19期:skipped 产物同样记录本轮最终 query 与 Hash,便于全状态对账。
            "query": query,
            "query_hash": query_hash,
            "request_hash": request_hash,
        }
        if audit:
            doc["query_refine"] = dict(audit)
        out_path.write_text(
            json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8"
        )
        emit_web_topic_business_result("storyline_search_web_topic", doc)
        return {
            "storyline_web_topic_artifact": str(out_path),
            "status_log": append_status_tag(state, SKIPPED_STATUS_TAG),
        }

    # 2026-11-19 审查修订版 P2-01/P2-03:引擎/代理/诊断开关由 config 决定
    # (进程启动时读取,改后须重启进程;§5.1-5)。google_html 强制 socks5h://
    # 代理的校验在能力层(PROXY_ERROR),节点只透传。
    engine = str(config.STORYLINE_WEB_TOPIC_ENGINE)
    proxy_url = (config.STORYLINE_WEB_TOPIC_SOCKS5_PROXY or "").strip() or None
    debug_dir = out_dir if config.STORYLINE_WEB_TOPIC_DEBUG else None
    provider_options: dict | None = None
    max_results = 10
    hash_provider = engine
    platform_chain: tuple[str, ...] = ()
    mc_force_refresh = bool(state.get("web_topic_force_refresh"))

    # 2026-12-09 第13期:MC 引擎先定形 query/hash 与平台链,为**节点入口预检**
    # 做准备。预检必须在软跳过(cache_hit 之前)之外的一切逻辑之前发生。
    if engine == "mediacrawler":
        mc_platform = str(config.STORYLINE_WEB_TOPIC_MC_PLATFORM)
        mc_fallback_platforms = tuple(config.STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS)
        platform_chain = (mc_platform, *mc_fallback_platforms)
        max_results = int(config.STORYLINE_WEB_TOPIC_MC_MAX_NOTES)
        mc_revision = detect_revision(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)
        provider_options = {
            "platform": mc_platform,
            "fallback_platforms": mc_fallback_platforms,
            "chain_timeout_seconds": int(config.STORYLINE_WEB_TOPIC_MC_CHAIN_TIMEOUT),
            "project_root": config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT,
            "save_root": str(out_dir / "web_topic_mc"),
            "timeout_seconds": int(config.STORYLINE_WEB_TOPIC_MC_TIMEOUT),
            "headless": bool(config.STORYLINE_WEB_TOPIC_MC_HEADLESS),
            "browser_session_mode": "single",
            "mc_revision": mc_revision,
            "login_gate_enabled": bool(config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE),
            "login_gate_timeout_seconds": int(
                config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TIMEOUT
            ),
            "login_gate_total_timeout_seconds": int(
                config.STORYLINE_WEB_TOPIC_MC_LOGIN_GATE_TOTAL_TIMEOUT
            ),
            "notify": _notify_login_gate,
        }
        hash_provider = mediacrawler_request_provider(platform_chain, mc_revision)

    # 第19期修复:01 中文检索词统一走公共「构造 + 提炼 + 校验」入口,与 01b 同源
    # 同序;节点不再自行编排 build_web_topic_query + refine_query_zh。
    # 功能开关关闭时强制 use_llm=False:软跳过前不发起 LLM 网络请求(仍先做
    # MC 预检,预检在软跳过之前)。
    feature_enabled = bool(config.STORYLINE_ENABLE_WEB_TOPIC)
    if feature_enabled:
        refined = build_refined_web_topic_query(state)
    else:
        refined = build_refined_web_topic_query(state, use_llm=False)
    base_query = refined.query_base
    raw_query = refined.text
    if engine == "mediacrawler":
        # 规整连接符后定形实际检索词(审查 P2-05 + 第19期空格分隔规范)
        query = normalize_query(raw_query) if raw_query else ""
    else:
        query = raw_query
    query_ok, query_err = validate_query(query, lang="zh") if query else (True, "")
    if not query_ok:
        query = ""

    # 功能关闭导致的软跳过在审计中标记 feature_disabled;其余分支沿用提炼结果。
    _audit_reason_override = None if feature_enabled else "feature_disabled"

    def _query_refine_audit(reason: str | None = None) -> dict:
        """本轮**不可变**提炼审计上下文:所有状态分支统一注入。

        - ``query_base``:确定性基线(规整前),不是原始未处理输入;
        - ``query_final``:本轮实际提交给搜索能力层的最终中文检索词。
        """
        effective_reason = reason
        if effective_reason is None:
            effective_reason = (
                _audit_reason_override
                if _audit_reason_override is not None
                else refined.reason
            )
        return {
            "lang": "zh",
            "mode": refined.mode,
            "reason": effective_reason,
            "query_base": base_query,
            "query_final": query,
        }

    def _with_audit(doc: dict) -> dict:
        """统一注入本轮审计;一律覆盖旧值,缓存带回的旧 mode/reason 不得存活。"""
        if isinstance(doc, dict):
            doc["query_refine"] = _query_refine_audit()
        return doc

    # query_hash 在检索词最终定形之后计算(与能力层同文本)。MC 规整后为空时
    # 仍用空串算 hash —— 预检发生在软跳过之前,空 query 不能成为跳过预检的借口。
    query_hash = hashlib.sha256(query.encode("utf-8")).hexdigest()
    request_hash = build_request_hash(
        query=query, provider=hash_provider, max_results=max_results
    )

    # 第14期 A-06:检索前先校验人工关卡门禁(required/auto_on_fail 模式必须
    # state.login_gate 是新鲜、同链、verdict=pass 的权威记录,否则 fail-closed
    # 绝不检索)。off 模式此函数返回 None,走第13期旧技术预检兼容路径。
    # 第19期修复:门禁阻断产物同样注入本轮 query_refine 审计与 query/hash,
    # 因此门禁校验放在统一提炼、最终 query 与 Hash 定形之后。
    if engine == "mediacrawler":
        from nodes.storyline.node_login_gate import verify_human_gate

        _gate_err = verify_human_gate(state, platform_chain=platform_chain)
        if _gate_err is not None:
            _code = _gate_error_code(_gate_err)
            _gate_doc = _gate_blocked_doc(
                reason=_gate_err, engine=engine, request_hash=request_hash
            )
            _gate_doc["query"] = query
            _gate_doc["query_hash"] = query_hash
            _gate_doc = _with_audit(_gate_doc)
            # Rev.2 P0-10:必须实际写文件(此前只返回路径字符串,缺产物)
            out_path.write_text(
                json.dumps(_gate_doc, ensure_ascii=False, default=str), encoding="utf-8"
            )
            emit_web_topic_business_result(
                "storyline_search_web_topic", _gate_doc, message=_gate_err
            )
            # Rev.2 P0-08:可恢复 gate 错误有界回 gate;超限停在等待态不进文案
            _prev = state.get("login_gate_reentry") or {}
            _count = int(_prev.get("reentry_count") or 0) + 1 if str(
                _prev.get("reason_code") or ""
            ) == _code else 1
            _reentry = _reentry_marker(
                _gate_err, _count, int(getattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2))
            )
            _emit_monitor_event("登录关卡阻断检索", detail={"reason_code": _code})
            return {
                "storyline_web_topic_artifact": str(out_path),
                "login_gate_reentry": _reentry,
                "error_log": append_error(
                    state,
                    node_kind="search_web_topic",
                    error_code="LOGIN_GATE_FAILED",
                    message=_gate_doc["message"],
                ),
                "status_log": append_status_tag(
                    state, "storyline_search_web_topic_login_gate_failed"
                ),
            }

    # ===================================================================
    # 第13期 §4.3:全链登录预检前移到**缓存读取与软跳过之前**(G-01/G-03)。
    # 仅 mediacrawler 引擎需要;非 MC 引擎保持原有非 MC 行为(不启动浏览器)。
    # run context 持有 session/lock,预检与 cache miss 检索复用同一会话(G-09)。
    # ===================================================================
    mc_run_context: dict | None = None
    mc_preflight: dict | None = None
    if engine == "mediacrawler":
        try:
            mc_run_context = _open_mc_preflight(
                provider_options, platform_chain, _notify_login_gate
            )
        except Exception as e:  # noqa: BLE001
            # 预检基础设施异常(会话无法打开等):fail-closed,不进 cache/检索
            # Rev.2 P0-10:必须实际写产物;P0-05:会话异常归一为可恢复 gate 错误
            _open_doc = _gate_blocked_doc(
                reason="GATE_SESSION_UNAVAILABLE", engine=engine,
                request_hash=request_hash,
            )
            _open_doc["query"] = query
            _open_doc["query_hash"] = query_hash
            _open_doc = _with_audit(_open_doc)
            out_path.write_text(
                json.dumps(_open_doc, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
            emit_web_topic_business_result(
                "storyline_search_web_topic", _open_doc, message=type(e).__name__
            )
            _prev = state.get("login_gate_reentry") or {}
            _count = int(_prev.get("reentry_count") or 0) + 1
            return {
                "storyline_web_topic_artifact": str(out_path),
                "login_gate_reentry": _reentry_marker(
                    "GATE_SESSION_UNAVAILABLE", _count,
                    int(getattr(config, "STORYLINE_LOGIN_GATE_REENTRY_MAX", 2)),
                ),
                "error_log": [
                    *list(state.get("error_log", []) or []),
                    f"[storyline:search_web_topic] LOGIN_GATE_FAILED(preflight open): {e!r}",
                ],
                "status_log": append_status_tag(
                    state, "storyline_search_web_topic_login_gate_failed"
                ),
            }
        mc_preflight = mc_run_context.get("preflight") or {}
        preflight_verdict = str(mc_run_context.get("verdict") or "failed")
        # 本轮 fresh 预检观测事件(第13期 §5.6)
        _emit_monitor_event(
            "登录预检已开始",
            detail={"run_id": mc_preflight.get("run_id"), "platform_chain": list(platform_chain)},
        )
        if preflight_verdict != "pass":
            gate_doc = _gate_failed_doc(
                preflight=mc_preflight,
                engine="MediaCrawler",
                request_hash=request_hash,
            )
            gate_doc["query"] = query
            gate_doc["query_hash"] = query_hash
            gate_doc = _with_audit(gate_doc)
            _emit_monitor_event(
                "登录预检闸门结果",
                detail={
                    "verdict": "failed",
                    "failed_platforms": mc_preflight.get("failed_platforms") or [],
                    "failure_scope": mc_preflight.get("failure_scope"),
                },
            )
            if mc_run_context.get("session") is not None:
                with contextlib.suppress(Exception):
                    mc_run_context["session"].close()
            out_path.write_text(
                json.dumps(gate_doc, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
            emit_web_topic_business_result("storyline_search_web_topic", gate_doc)
            return {
                "storyline_web_topic_artifact": str(out_path),
                "error_log": append_error(
                    state,
                    node_kind="search_web_topic",
                    error_code="LOGIN_GATE_FAILED",
                    message=str(gate_doc.get("message") or ""),
                ),
                "status_log": append_status_tag(
                    state, "storyline_search_web_topic_login_gate_failed"
                ),
            }
        _emit_monitor_event("登录预检通过", detail={"verdict": "pass"})

    # 2026-11-14 依赖约简阶段5:节点每轮必跑(不踩 D10),开关关闭或检索词为空
    # 在节点内部软跳过 —— 不发网络请求;第19期起仍落一份 skipped 产物以承载本轮
    # 提炼审计(§6.5 全状态审计契约)。
    # 第13期 §4.3:MC 引擎的软跳过移到预检之后(预检通过才允许软跳过)。
    if not config.STORYLINE_ENABLE_WEB_TOPIC:
        if mc_run_context and mc_run_context.get("session"):
            mc_run_context["session"].close()
        return _skip(_query_refine_audit("feature_disabled"))
    if not query:
        if mc_run_context and mc_run_context.get("session"):
            mc_run_context["session"].close()
        return _skip(_query_refine_audit("empty_query"))

    # 2026-11-10 前置化阶段3:hash 一致且结构有效 → cache_hit 直接复用,不重复
    # 请求互联网(设计方案 §4.6);2026-11-19 升级为 request_hash 匹配(§4.5)。
    # 第13期:cache 只复用**检索数据**,login_preflight 一律覆盖为本轮 fresh 结果。
    if not mc_force_refresh:
        cached = _load_reusable_cache(state, query_hash, request_hash)
        if cached is not None:
            cached = dict(cached)
            cached["status"] = "cache_hit"
            # 第19期修复:缓存只复用**检索数据**;本轮 query/hash 与提炼审计一律
            # 覆盖写入,不能保留缓存文件里的旧 mode/reason/query_base。
            cached["query"] = query
            cached["query_hash"] = query_hash
            cached["request_hash"] = request_hash
            cached = _with_audit(cached)
            if engine == "mediacrawler" and mc_preflight is not None:
                cached.setdefault("diagnostics", {})
                cached["diagnostics"]["login_preflight"] = mc_preflight
            if mc_run_context and mc_run_context.get("session"):
                mc_run_context["session"].close()
            out_path.write_text(
                json.dumps(cached, ensure_ascii=False, default=str), encoding="utf-8"
            )
            emit_web_topic_business_result(
                "storyline_search_web_topic", cached, cache_hit=True
            )
            return {
                "storyline_web_topic_artifact": str(out_path),
                "status_log": append_status_tag(state, *_status_tags_for(cached)),
            }

    # cache miss:把本轮 run context 交给能力层复用同一 session(不重复开浏览器/
    # 不重复预检)。session 的关闭由能力层在 owns_session=False 时交给本节点 ——
    # 见下方 finally。
    if engine == "mediacrawler" and mc_run_context is not None:
        provider_options["mc_run_context"] = mc_run_context

    try:
        result = cap_topic(
            query=query,
            max_results=max_results,
            provider=engine,
            proxy_url=proxy_url,
            debug_dir=debug_dir,
            provider_options=provider_options,
        )
    except Exception as e:  # noqa: BLE001
        # 注入的 run context 由节点持有,能力层不会关闭 → 节点负责清理(G-09)
        if mc_run_context and mc_run_context.get("session"):
            with contextlib.suppress(Exception):
                mc_run_context["session"].close()
        _failed_doc = {
            "schema_version": 1,
            "status": "failed",
            "error_code": "TOOL_EXECUTION_FAILED",
            "provider": engine,
            "requested_provider": engine,
            "query": query,
            "query_hash": query_hash,
            "search_web_topic": [],
            "request_hash": request_hash,
            "message": type(e).__name__,
        }
        _failed_doc = _with_audit(_failed_doc)
        out_path.write_text(
            json.dumps(_failed_doc, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        emit_web_topic_business_result(
            "storyline_search_web_topic", _failed_doc, message=type(e).__name__
        )
        return {
            "storyline_web_topic_artifact": str(out_path),
            "error_log": [
                *list(state.get("error_log", []) or []),
                f"[storyline:search_web_topic] TOOL_EXECUTION_FAILED: {e!r}",
            ],
            "status_log": append_status_tag(
                state, "storyline_search_web_topic_failed"
            ),
        }

    # 节点是 request_hash 的权威写入位:能力层/旧桩没带就补上本节点计算的值,
    # 保证 QA 回路缓存命中判断成立(§4.5;旧桩返回体兼容)。
    if isinstance(result, dict):
        result.setdefault("request_hash", request_hash)
        # 第19期修复:统一审计 builder 覆盖写入,不再 setdefault(旧值不得存活);
        # query/query_hash 缺失时由节点补齐(与实际提交给能力层的文本一致)。
        result.setdefault("query", query)
        result.setdefault("query_hash", query_hash)
        result = _with_audit(result)
        # 登录闸门结果观测事件(第10期审查修订版 §4.4):等待扫码事件由
        # notify 实时转发;此处补发闸门终局,便于监控页对账
        gate_preflight = (result.get("diagnostics") or {}).get("login_preflight")
        if isinstance(gate_preflight, dict):
            _emit_monitor_event(
                "登录预检闸门结果",
                detail={
                    "verdict": gate_preflight.get("verdict"),
                    "failed_platforms": gate_preflight.get("failed_platforms") or [],
                },
            )

    out_path.write_text(
        json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8"
    )
    emit_web_topic_business_result("storyline_search_web_topic", result)

    # cache miss 检索完成(或失败)后关闭本轮 run context:能力层 owns_session=False
    # 时不关闭,由节点统一清理,保证预检与检索全程同一 session/同一把锁(G-09)。
    if mc_run_context and mc_run_context.get("session"):
        with contextlib.suppress(Exception):
            mc_run_context["session"].close()

    # 2026-11-10 阶段2:成功 / 无结果 / 失败三类分别落固定标签,error_log 只记失败。
    # 2026-11-20 审查阶段4:MC 回退 Bing 成功=检索成功(不标 failed),但追加
    # fallback 标签留痕;2026-11-21 审查修订版 §4.4:平台回退(xhs→dy)成功
    # 追加 fallback_platform 标签;两类与缓存命中路径共用 _status_tags_for。
    tags = _status_tags_for(result)
    update: dict = {
        "storyline_web_topic_artifact": str(out_path),
        "status_log": append_status_tag(state, *tags),
    }
    if tags[0] in (
        "storyline_search_web_topic_failed",
        # 第10期审查修订版 §4.4:闸门失败同样要 error_log 留痕
        "storyline_search_web_topic_login_gate_failed",
    ):
        update["error_log"] = append_error(
            state,
            node_kind="search_web_topic",
            error_code=str(result.get("error_code")),
            message=str(result.get("message") or ""),
        )
    return update
