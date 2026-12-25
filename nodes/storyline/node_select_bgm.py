"""Phase 4 C 类本地化节点:storyline_select_bgm(plan_v4 §5 阶段 4)。

阶段 0 时是 ``_mcp_passthrough`` 壳子;阶段 4 起改为调本地化的
``storyline_capabilities.select_bgm.select_bgm`` —— 无 MCP、无 vendored venv。

2026-12-21 二次改造(目录扫描防重复):选曲实现由情绪关键词 + LLM 智能匹配
(``storyline_capabilities.select_bgm.select_bgm``,依赖本机剪映云音乐曲库
索引 ``runtime/jianying_music_library.local.jsonl``)切换为
``storyline_capabilities.bgm_directory_rotation.select_bgm_by_directory_rotation``
—— 每次节点执行都动态扫描 ``resource/bgms/`` 目录下真实存在的音频文件,从中
随机选一首,且用 ``runtime/bgm_last_selection.local.json`` 记录上一次选择,
保证跨多次运行也不会选中与上次相同的曲目;目录为空、或只剩 1 首且恰好是上次
选中的那首(无法满足不重复要求)时,按既有 stub/error_log 纪律报告明确错误。
本文件仍沿用 ``select_bgm`` 这个本地别名 —— 调用方式、下游消费的
``storyline_bgm_selection`` 字段契约都不变。第19期 BGM 重构起,下方聚合的
``user_request`` 与 ``narration_text`` 参与分层主题评分(显式要求 > 旁白软信号,
christmas/winter_solstice/new_year 独立子主题不再折叠为 festival);``groups``
与 ``lang`` 仍按兼容形态传入并忽略。

输入:
- ``storyline_groups_artifact`` (JSON 路径,含 ``groups`` 数组)
- ``storyline_script_artifact`` (JSON 路径,含 ``group_scripts`` 数组)
- ``storyline_targets.user_request`` (用户要求;LLM 据此选曲,可空)
- ``storyline_targets.lang`` (prompt 语言,zh / en;2026-12-20 起跟随运行语言)
- ``storyline_voiceover_artifact`` (2026-11-13 边审计阶段1 任务B:聚合各段
  ``duration`` 为总时长传给 ``select_bgm``,作为配乐时长覆盖偏好的真实依据;
  artifact 缺失/解析失败按 0 容缺省,BGM 不因配音失败陪葬)

输出:
- ``storyline_bgm_selection`` (内联 dict,plan §3.2 字段约定)
- ``storyline_bgm_selection_artifact`` (JSON 路径,2026-12-21 新增:落盘便于事后
  排查 —— 之前本节点是 storyline 分组里唯一不落盘产物的 LLM 节点,"曲库为空/
  占位条目被选中"这类降级只活在内存 state 里,出问题时只能翻代码猜)
- ``status_log`` append ``storyline_select_bgm_done``
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from state import WorkflowState
from storyline_capabilities.bgm_directory_rotation import (
    select_bgm_by_directory_rotation as select_bgm,
)
from nodes.storyline._common import (
    _read_groups,
    append_status_tag,
    _resolve_outputs_root,
    extract_user_request,
    resolve_lang,
)

logger = logging.getLogger(__name__)


# ``_read_groups`` 已收敛到 ``nodes/storyline/_common.py``(与其他 storyline 节点共用一份);
# 本文件只保留 ``_read_script`` —— 它读的是另一个 key / 另一个数组名
# (``storyline_script_artifact`` → ``group_scripts``),_common 里的两个 helper 不覆盖它。
def _read_script(state: WorkflowState) -> list[dict]:
    p = state.get("storyline_script_artifact")
    if not p:
        return []
    try:
        doc = json.loads(Path(str(p)).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(doc, dict):
        return list(doc.get("group_scripts") or [])
    return []


def _read_voiceover_total_ms(state: WorkflowState) -> int:
    """聚合配音 artifact 的可用总时长(毫秒),作为 BGM 时长覆盖偏好的输入。

    2026-11-13 边审计阶段1 任务B:``[GS, GV]→SB`` 双源屏障的 GV 源此前只是
    "docstring 提及、代码未消费"的预留等待;本函数把它变成真实数据依赖 ——
    各段 ``duration`` 求和(跳过带 ``error`` 的失败段)传给 ``select_bgm``。
    容缺省纪律(与 2026-11-10 配音/字幕解耦同款):TTS 整体失败时
    ``storyline_generate_voiceover`` 不写 artifact、单段失败时该段
    ``duration=0``,本函数在任何缺失/异常路径都返回 0,BGM 行为退化为
    与任务B 之前完全一致。
    """
    p = state.get("storyline_voiceover_artifact")
    if not p:
        return 0
    try:
        doc = json.loads(Path(str(p)).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(doc, dict):
        return 0
    total_ms = 0
    for item in doc.get("voiceover") or []:
        if not isinstance(item, dict) or item.get("error"):
            continue
        try:
            total_ms += max(0, int(item.get("duration") or 0))
        except (TypeError, ValueError):
            continue
    return total_ms


def storyline_select_bgm_node(state: WorkflowState) -> dict:
    groups = _read_groups(state)
    scripts = _read_script(state)
    user_request = extract_user_request(state)

    narration_text = "\n".join(
        (g.get("narration") or "").strip() for g in scripts if g.get("narration")
    )
    voiceover_total_ms = _read_voiceover_total_ms(state)

    try:
        result = select_bgm(
            user_request=user_request,
            groups=groups,
            narration_text=narration_text,
            voiceover_total_ms=voiceover_total_ms,
            lang=resolve_lang(state),
            thread_id=str(state.get("thread_id") or ""),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"select_bgm capability exception: {e!r}")
        result = {
            "bgm_ref": "bgm_fallback",
            "bgm_path": "",
            "beats": [],
            "duration_ms": 35000,
            "tempo": "medium",
            "default_volume": 0.0,
            "reason": f"select_bgm exception: {e!r}",
            "method": "fallback",
            "stub": True,
        }

    # 2026-12-21 新增(console-196a6f10979c 事故复盘):落盘产物,与同组其他 LLM
    # 节点(script_template_plan.json/script.json/voiceover.json)对齐,方便事后
    # 直接打开文件排查,而不是只能通过 state 内存字段或日志反推。
    outputs_root = _resolve_outputs_root(state)
    out_dir = outputs_root / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "bgm_selection.json"
    out_path.write_text(
        json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8"
    )

    # 20261114 阶段2:日志可读性 —— 云音乐命中时带曲名/music_id/选择来源;
    # stub(=素材不可用)才记 BGM_FALLBACK,默认策略选中有效素材走普通 status_log。
    music_desc = ""
    if result.get("music_id"):
        music_desc = (
            f":music={result.get('music_name') or result.get('music_id')}"
            f"({result.get('music_id')}):source={result.get('selection_source') or result.get('method', '?')}"
        )
    delta: dict = {
        "storyline_bgm_selection": result,
        "storyline_bgm_selection_artifact": str(out_path),
        "status_log": append_status_tag(
            state,
            f"storyline_select_bgm_done:bgm_ref={result.get('bgm_ref', '?')}{music_desc}",
        ),
    }

    # stub(素材不可用/空库)兜底时告知调试;不阻断下游
    if result.get("stub"):
        delta["error_log"] = [
            *list(state.get("error_log", []) or []),
            f"[storyline:select_bgm] BGM_FALLBACK: bgm_ref={result.get('bgm_ref', '?')} reason={result.get('reason', '')}",
        ]
    return delta
