"""本地化 select_bgm(plan_v4 §5 阶段 4 / C 类)。

按 user_request + narration_text + groups 选 BGM。算法去 ``NodeState`` 依赖,
把 vendored ``StorylineRecall``/``ElementFilter``/``analyze_music_metrics`` 三
段逻辑拆成 3 个纯函数(``bgm_selector.rank_candidates`` / ``rank_candidates_with_llm``
/ ``compute_beats_ms``)。

设计纪律(plan §5 阶段 4 + §6.1):
1. **资源描述驱动** — ``bgm_meta_ref.yaml`` 是真源;无音频文件时仍能选 ID
   并写 stub 路径,允许 auto-mode 端到端跑通。
2. **三段决策**:
   - 启发式 ``rank_candidates`` → top N
   - LLM ``rank_candidates_with_llm`` → 从 top N 选 1
   - fallback 启发式第一条 或 default_match
3. **永不抛**(plan §4.4):LLM / 资源解析失败时返回 ``None``,由调用方
   fallback,error_log 记录但不阻断。

输出(state 字段 ``storyline_bgm_selection``,plan §3.2)::
    {
        "bgm_ref": "<bgm_id>",
        "bgm_path": "<真实文件路径或空>",
        "beats": [int, ...],            # 毫秒等距节拍
        "duration_ms": int,
        "tempo": "slow"|"medium"|"fast"|"unknown",   # 不伪造 medium
        "default_volume": float,        # 0~1
        "reason": "<LLM 给出或启发式>",
        "method": "llm" | "heuristic" | "default_match",
        "stub": bool,                   # 素材不可用(20261114 阶段2:仅由缓存有效性决定)
        "voiceover_total_ms": int,      # 输入的配音可用总时长(2026-11-13 任务B;0=无配音)
        "asset_available": bool,        # 等价于 not stub
        "selection_source": "<同 method>",
        # 云音乐素材模式(本机曲库命中)时透传:
        "music_id"/"music_name"/"category_id"/"category_name"/
        "request_id"/"cache_path"/"asset_kind": ...
    }
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from storyline_capabilities.bgm_selector import (
    compute_beats_ms,
    load_bgm_library,
    rank_candidates,
    rank_candidates_with_llm,
)
from storyline_capabilities.vlm_client import LLMClient, StubLLMClient, get_default_client

logger = logging.getLogger(__name__)


def select_bgm(
    *,
    user_request: str = "",
    groups: Optional[list[dict[str, Any]]] = None,
    narration_text: str = "",
    voiceover_total_ms: int = 0,
    lang: str = "zh",
    library: Optional[list[dict[str, Any]]] = None,
    default_match: Optional[dict[str, Any]] = None,
    client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """选 BGM,产出可直接写进 ``storyline_bgm_selection`` 的 dict。

    Args:
        user_request: 用户对配乐的要求(可空)。
        groups: ``group_clips`` 输出,用于聚合 narration 做关键词抽取。
        narration_text: 已聚合的 narration 文本(可选;缺省时聚合 groups)。
        voiceover_total_ms: 配音可用总时长(毫秒;2026-11-13 边审计阶段1 任务B,
            由 ``node_select_bgm._read_voiceover_total_ms`` 聚合传入)。>0 时,
            时长能覆盖配音的候选稳定排前(配乐不比解说先结束);0/缺省 = 行为
            与任务B 之前完全一致。
        lang: ``"zh"`` / ``"en"``,LLM prompt 语言。
        library: 注入 BGM 库(单测 / 自定义资源时用);None 时读 yaml。
        default_match: 注入默认 fallback;None 时读 yaml。
        client: LLM client 注入位;None 时走 ``StubLLMClient``(端到端跑通)。

    Returns:
        与 plan §3.2 ``storyline_bgm_selection`` 字段约定一致的 dict;
        任何情况都返回 dict(永不返回 ``None``,让节点壳子无脑 merge)。
    """
    # 1. 加载资源描述(若未注入)
    meta = load_bgm_library() if library is None else {
        "library": library or [],
        "default_match": default_match or {},
    }
    lib: list[dict[str, Any]] = list(meta.get("library") or [])
    dflt: dict[str, Any] = dict(meta.get("default_match") or default_match or {})
    # 2026-12-21 新增:透传曲库诊断信息(来自 load_jianying_music_library /
    # load_bgm_library),用于下面构造更具体的降级原因,并随结果一起带给调用方
    # (node_select_bgm 会把它写进 status_log/error_log 和落盘的 bgm_selection
    # 产物,不用再靠人工翻代码猜"曲库为空"到底是哪种情况)。
    library_diag: dict[str, Any] = dict(meta.get("diagnostics") or {})

    # 2026-12-21 修复(console-196a6f10979c 事故复盘):排除没有真实音频文件的
    # 占位条目 —— bgm_meta_ref.yaml 里 path="" 的空壳记录(本机曲库为空时的
    # 兜底占位库,见该文件头部注释"不放二进制音频文件")不应该被选中当作可用
    # BGM。这类条目一旦被 rank_candidates/_lookup_default 选中,下游
    # node_05_generate_draft 会因 selection 无 music_id 静默跳过自动铺轨,
    # 组装阶段也只会把它记成 dropped_audio_segments/unresolved_audio_refs,
    # 草稿永远落不了地,还查不出原因。这里提前把它们从候选池里摘掉,缺真实
    # 文件时直接老实走空选择(method="empty"),让 node_12 的人工兜底正常接管。
    usable_lib = [
        e for e in lib if str(e.get("cache_path") or e.get("path") or "").strip()
    ]
    if len(usable_lib) != len(lib):
        logger.warning(
            "select_bgm: %d/%d 条候选因缺少真实音频文件(占位条目)被排除,"
            "剩余可选 %d 条",
            len(lib) - len(usable_lib), len(lib), len(usable_lib),
        )
    lib = usable_lib

    # 2. 聚合 narration 文本(启发式 + LLM prompt 都要用)
    if not narration_text:
        narrations: list[str] = []
        for g in groups or []:
            t = (g or {}).get("narration") or g.get("theme") or ""
            if t:
                narrations.append(str(t))
        narration_text = "\n".join(narrations)

    # 3. 启发式召回 top N
    candidates = rank_candidates(
        library=lib,
        user_request=user_request,
        narration_text=narration_text,
        top_n=int((meta.get("matching") or {}).get("max_candidates_for_llm", 5) or 5),
    )

    # 3.5 配音时长覆盖偏好(2026-11-13 边审计阶段1 任务B):有真实配音总时长时,
    # 时长能覆盖配音的候选**稳定**排前(同组内保持启发式名次 —— Python sorted
    # 是稳定排序);既决定启发式 fallback 的 candidates[0],也作为 LLM 候选列表
    # 的顺序信号。vo_total <= 0 时完全不干预(与任务B 之前行为逐字节一致)。
    vo_total = int(voiceover_total_ms or 0)
    if vo_total > 0 and candidates:
        candidates = sorted(
            candidates,
            key=lambda e: 0 if int(e.get("duration_ms") or 0) >= vo_total else 1,
        )

    # 4. LLM 决策
    chosen: Optional[dict[str, Any]] = None
    method = "default_match"
    if candidates:
        llm_client = client
        if llm_client is None:
            # 全局默认 client 不是 Stub(例如 Agent 闸门)就用它;
            # 否则保持旧行为:无 key → Stub 返回空 bgm_id
            llm_client = get_default_client()
            if isinstance(llm_client, StubLLMClient):
                llm_client = StubLLMClient(default_caption='{"bgm_id": ""}')
        try:
            chosen = rank_candidates_with_llm(
                candidates=candidates,
                user_request=user_request,
                lang=lang,
                client=llm_client,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"select_bgm LLM call failed: {e!r}")
            chosen = None

    # 5. fallback 启发式第一条 / default_match
    if chosen is None:
        chosen = candidates[0] if candidates else None
        method = "heuristic"
    else:
        method = "llm"

    if chosen is None:
        chosen = _lookup_default(lib, dflt)
        method = "default_match"

    if chosen is None:
        # 兜底再兜底:库空 / yaml 没解析到,返回最小可用 stub
        if library_diag.get("index_status") == "all_stale":
            empty_reason = (
                f"本机曲库索引({library_diag.get('index_path', '-')})有 "
                f"{library_diag.get('total_indexed', 0)} 条记录,但全部 "
                f"{library_diag.get('stale', 0)} 条因缓存文件失效被剔除"
                "(很可能是剪映清理了 Cache/music;需重新执行 "
                "scripts/harvest_jianying_music.py 收割新素材)"
            )
        elif library_diag.get("index_status") == "missing":
            empty_reason = "本机曲库索引文件不存在(从未执行过 harvest_jianying_music.py)"
        else:
            empty_reason = "no library"
        result = _empty_bg_selection(reason=empty_reason)
        if library_diag:
            result["library_diagnostics"] = library_diag
        return result

    # 6. 节拍 + 时长
    duration_ms = int(
        chosen.get("duration_ms")
        or (int(chosen.get("duration_us") or 0) // 1000)
        or 35000
    )
    beat_period = int(chosen.get("beat_period_ms") or 1000)
    beats = compute_beats_ms(duration_ms=duration_ms, beat_period_ms=beat_period)

    bgm_path = str(chosen.get("path") or "")
    cache_path = str(chosen.get("cache_path") or bgm_path or "")
    # 20261114 阶段2(修订 §2.5):stub 只表达"素材不可用",选择策略另由
    # method/selection_source 表达 —— default_match 选中有效缓存时不是 stub。
    cache_valid = bool(cache_path) and Path(cache_path).is_file()
    music_name = str(chosen.get("music_name") or chosen.get("name") or "")

    result: dict[str, Any] = {
        "bgm_ref": str(chosen.get("bgm_id") or "bgm_unknown"),
        "bgm_path": bgm_path,
        "beats": beats,
        "duration_ms": duration_ms,
        "tempo": str(chosen.get("tempo") or "unknown"),
        "default_volume": float(chosen.get("default_volume") or 0.35),
        "reason": str(chosen.get("reason") or ""),
        "method": method,
        "stub": not cache_valid,
        "voiceover_total_ms": vo_total,
        "asset_available": cache_valid,
        "selection_source": method,
    }
    # 云音乐素材元数据透传(存在才写;cache_path 不进 LLM prompt,只走状态)
    if music_name:
        result["music_name"] = music_name
    for key in ("music_id", "category_id", "category_name", "request_id", "cache_path", "asset_kind"):
        val = chosen.get(key)
        if val not in (None, ""):
            result[key] = val
    if library_diag:
        result["library_diagnostics"] = library_diag
    return result


def _lookup_default(
    library: list[dict[str, Any]],
    default_match: dict[str, Any],
) -> Optional[dict[str, Any]]:
    bid = default_match.get("bgm_id")
    if bid:
        for e in library:
            if e.get("bgm_id") == bid:
                return e
    return library[0] if library else None


def _empty_bg_selection(reason: str) -> dict[str, Any]:
    return {
        "bgm_ref": "bgm_none",
        "bgm_path": "",
        "beats": [],
        "duration_ms": 0,
        "tempo": "unknown",
        "default_volume": 0.0,
        "reason": reason,
        "method": "empty",
        "stub": True,
        "voiceover_total_ms": 0,
        "asset_available": False,
        "selection_source": "empty",
    }


__all__ = ["select_bgm"]