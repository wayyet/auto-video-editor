"""本地化 generate_script(plan_v4 §5 阶段 3 / B 类第二批)。

按 groups 数组逐组生成文案,产出 group_scripts / captions。

2026-11-10(交付 QA 阻断分析):chat 异常 / 解析失败此前都被静默折成空
narration(配音/字幕源头断裂且零痕迹)。现改走 :func:`chat_json_with_trace`
留痕,坏返回(异常或拿不到 ``scripts``)自动重试一次,并在输出携带
``llm_trace``;空 narration 是否算失败由**节点层**按 required_features 裁决
(本能力保持纯函数,不做策略)。
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from storyline_capabilities.prompts import render_prompt
from storyline_capabilities.timeline_planner import TimeLine
from storyline_capabilities.vlm_client import (
    LLMClient,
    StubLLMClient,
    chat_json_with_trace,
    parse_json_loose,
)

#: 每组文案字数预算的语速基准(字符/秒;字符数含标点,与提示词 ``raw_text`` 长度同口径)。
#: 中文沿用 ``tts_runner`` Stub 时长估算的 4 字/秒(2026-12-20 实测剪映配音 29 段:
#: 中位 4.96、最慢 3.91 —— 取偏慢值,给成片时长留余量);英文沿用同一处注释的
#: 12 字符/秒(本机无英文任务实测,待校准)。
SCRIPT_CHARS_PER_SECOND: dict[str, float] = {"zh": 4.0, "en": 12.0}
#: 第18期:脚本时长校验用实测语速(2026-12-20 实测剪映配音 29 段中位 4.96 字/秒;
#: 仅用于"目标时长 vs 预计朗读时长"校验,预算仍用偏慢的 SCRIPT_CHARS_PER_SECOND 留余量)。
SCRIPT_ESTIMATED_TTS_CHARS_PER_SECOND: dict[str, float] = {"zh": 4.96, "en": 12.0}
#: 预计朗读时长与目标时长偏差告警阈值(毫秒;与 node_07 的 3s 阈值同口径)
SCRIPT_DURATION_GAP_WARN_MS: int = 3000
#: 字数区间下限 = 上限 × 该比例(与提示词内置示例 ``15~25`` 同比例)。
SCRIPT_CHARS_BUDGET_MIN_RATIO: float = 0.6
#: 单条画面描述注入提示词的上限(字符)。
SCRIPT_CAPTION_MAX_CHARS: int = 200


def _single_line(raw: object, max_chars: int) -> str:
    """注入值净化:压成单行、花括号中和(与 web_research / 模板正文同款纪律)、截断。"""
    s = " ".join(str(raw or "").split())
    s = s.replace("{", "(").replace("}", ")")
    return s[:max_chars].strip()


def build_chars_budget(
    target_duration_ms: int, n_groups: int, lang: str
) -> tuple[int, int]:
    """按成片目标总时长**均摊**推算每组文案的字数区间,返回 ``(下限, 上限)``。

    时间线由配音时长驱动(文案多长,该组画面就多长),生成文案这一步没有固定的
    「组时长」,所以预算 = 目标总时长 ÷ 组数;上限 = 预算秒数 × 语速,下限 = 上限 ×
    ``SCRIPT_CHARS_BUDGET_MIN_RATIO``,均向下取整。目标时长缺省时回退时间线规划器
    的兜底值(``TimeLine.DEFAULT_MAX_DURATION_MS``)。
    """
    total_ms = int(target_duration_ms or 0)
    if total_ms <= 0:
        total_ms = TimeLine.DEFAULT_MAX_DURATION_MS
    rate = SCRIPT_CHARS_PER_SECOND[
        "zh" if str(lang).lower().startswith("zh") else "en"
    ]
    per_group_ms = total_ms / max(1, int(n_groups))
    upper = max(1, int(per_group_ms / 1000.0 * rate))
    lower = max(1, int(upper * SCRIPT_CHARS_BUDGET_MIN_RATIO))
    return lower, upper


def validate_script_duration(
    result: dict[str, Any], target_duration_ms: int, lang: str
) -> dict[str, Any]:
    """第18期 §5.3:校验"目标时长 ↔ 文案总字数预计朗读时长"是否接近。

    console-5be26404f525 复盘:目标 35s,实际文案 130 字(3 组),按实测中位
    语速 4.96 字/秒预计约 26.2s,最终配音 24.664s,成片明显短于目标。本函数
    在生成脚本阶段给出结构化校验结果(写进 script.json 的
    ``duration_budget_check``),偏差超过 3s 时返回 warning 由节点写入
    status_log;不改变 LLM 产出(只做显式校验/告警,不静默重写文案)。
    """
    total_ms = int(target_duration_ms or 0)
    if total_ms <= 0:
        total_ms = TimeLine.DEFAULT_MAX_DURATION_MS
    group_scripts = result.get("group_scripts") if isinstance(result, dict) else None
    narrations = [
        str(g.get("narration") or "").strip()
        for g in (group_scripts or [])
        if isinstance(g, dict)
    ]
    total_chars = sum(len(n) for n in narrations if n)
    key = "zh" if str(lang).lower().startswith("zh") else "en"
    rate = SCRIPT_ESTIMATED_TTS_CHARS_PER_SECOND[key]
    estimated_ms = int(total_chars / rate * 1000) if total_chars > 0 else 0
    diff_ms = estimated_ms - total_ms
    budget_lower, budget_upper = build_chars_budget(total_ms, max(1, len(narrations)), lang)
    ok = total_chars > 0 and abs(diff_ms) <= SCRIPT_DURATION_GAP_WARN_MS
    warning = None
    if total_chars <= 0:
        warning = "文案总字数为 0,无法估算朗读时长"
    elif not ok:
        direction = "短于" if diff_ms < 0 else "长于"
        warning = (
            f"文案 {total_chars} 字预计朗读 {estimated_ms}ms,"
            f"{direction}目标 {total_ms}ms 达 {abs(diff_ms)}ms"
            f"(按 {rate} 字/秒估算;每组字数预算 {budget_lower}~{budget_upper})"
        )
    return {
        "target_duration_ms": total_ms,
        "total_chars": total_chars,
        "estimated_rate_chars_per_second": rate,
        "estimated_duration_ms": estimated_ms,
        "diff_ms": diff_ms,
        "budget_lower": budget_lower,
        "budget_upper": budget_upper,
        "ok": ok,
        "warning": warning,
    }


def _render_groups_block(
    groups: list[dict[str, Any]],
    *,
    target_duration_ms: int,
    lang: str,
) -> str:
    """把分组渲染成提示词 ``[group_infos]`` 约定的字段(文档 9.3 序号 1,2026-12-20)。

    每组一块,字段与 ``prompts/tasks/generate_script`` 的说明/示例同名同序:

    - ``group_id``:分组 ID;
    - ``summary``:该段落的叙事目的 —— 取分组主题词 ``theme``(分组产物里唯一的
      同义数据,由 group_clips 的 LLM 生成);
    - ``script_chars_budget``:``build_chars_budget`` 推算的字数区间(形如 ``42~70``);
    - ``clips``:该组各片段的画面描述(分组产物 ``captions``),逐条一行。
    """
    zh = str(lang).lower().startswith("zh")
    none_text = "（无）" if zh else "(none)"
    no_clips_text = "（无画面描述）" if zh else "(no visual descriptions)"
    lower, upper = build_chars_budget(target_duration_ms, len(groups), lang)
    blocks: list[str] = []
    for g in groups:
        gid = str((g or {}).get("group_id") or "?")
        summary = _single_line((g or {}).get("theme"), 200) or none_text
        captions = [
            _single_line(c, SCRIPT_CAPTION_MAX_CHARS)
            for c in ((g or {}).get("captions") or [])
        ]
        clip_lines = [f"- {c}" for c in captions if c] or [f"- {no_clips_text}"]
        blocks.append(
            f"[group_id={gid}]\n"
            f"summary: {summary}\n"
            f"script_chars_budget: {lower}~{upper}\n"
            "clips:\n" + "\n".join(clip_lines)
        )
    return "\n\n".join(blocks)


def _extract_scripts(obj: dict[str, Any]) -> list[Any]:
    """从 LLM 返回的 dict 提取脚本数组,双键兼容。

    prompts 模板(prompt/tasks/generate_script)要求 ``group_scripts``;
    代码历史键名是 ``scripts``。两键语义等价,取先命中者。
    """
    for key in ("group_scripts", "scripts"):
        value = obj.get(key)
        if isinstance(value, list):
            return value
    return []


def generate_script(
    *,
    groups: list[dict[str, Any]],
    voiceover_style: str = "storyteller",
    lang: str = "zh",
    user_request: str = "",
    overall: str = "",
    web_research: str = "",
    script_template: str = "",
    target_duration_ms: int = 0,
    client: Optional[LLMClient] = None,
) -> dict[str, Any]:
    """为每个 group 生成一段文案 + 配音脚本。

    Args:
        groups: ``group_clips`` 的输出(``captions`` / ``theme`` 进入 ``{{groups}}``)。
        voiceover_style: 配音风格。
        lang: prompt 语言。
        user_request: 用户对文案的额外要求;空时用中性默认文案。
        overall: 素材整体概述(来自 ``understand_clips`` 的 ``overall``,
            纯视频画面语义;2026-11-10 前置化阶段4 起不再混入网页资料)。
        web_research: 外部网页检索摘要与来源 URL(来自 ``search_web_topic``
            产物,经节点层清洗;前置化设计方案 §4.4)。检索缺失/失败时为空串,
            文案照常生成。外部资料是不可信参考,模板已写明使用纪律。
        script_template: 文案模板正文(来自 ``script_template_recommendation``
            产物,经节点层清洗;2026-11-12 noop 治理阶段1)。空串 = 未注入模板,
            文案照常生成。模板是风格/结构参考、不是事实来源,使用纪律写在
            prompt(system ``[script_template]`` 段 + user 模板块)。
        target_duration_ms: 成片目标总时长(``storyline_targets.target_duration_ms``,
            节点层解析);每组 ``script_chars_budget`` 按它均摊推算。0/缺省时回退
            时间线规划器的兜底值(35 秒)。

    输出 ``{"group_scripts": [{group_id, narration, summary, ...}, ...],
    "title": <LLM 标题原值或空串>, "lang": ..., "llm_trace": {...}}``;
    ``llm_trace`` 记录 LLM 调用与解析
    留痕(节点层落盘 + 依此裁决空 narration 是否 fail-fast),
    并带 ``script_template_injected`` 证明模板正文是否真实进入 LLM 请求。
    """
    if not groups:
        return {"group_scripts": [], "lang": lang, "llm_trace": {"note": "no groups"}}

    injected = bool(str(script_template or "").strip())
    template_body = str(script_template or "").strip()
    if not template_body:
        # 空模板也必须渲染出明确的占位语,避免 user 模板的模板块悬空
        template_body = (
            "（本次运行没有注入模板，忽略本段）"
            if lang == "zh"
            else "(no template injected this run; ignore this section)"
        )
    # 模板需要 user_request / overall / groups / web_research / script_template
    # 变量(D6:此前 user_request 与 overall 没传,占位符原样残留;阶段4 新增
    # web_research;阶段1 新增 script_template)。
    sys_p = render_prompt("generate_script", "system", lang=lang)
    user_p = render_prompt(
        "generate_script",
        "user",
        lang=lang,
        user_request=str(user_request or "").strip() or "No requirements",
        overall=str(overall or ""),
        web_research=str(web_research or "").strip() or "（无外部检索资料）",
        script_template=template_body,
        groups=_render_groups_block(
            groups, target_duration_ms=target_duration_ms, lang=lang
        ),
    )

    schema = {
        "type": "object",
        "properties": {
            "group_scripts": {
                "type": "array",
            },
            # 第八期阶段4(P1-04):prompt 早已要求输出 title,但 Schema 未声明、
            # 能力层未提取、返回值未携带 —— 三处必须同时接通,标题才可达。
            "title": {
                "type": "string",
            },
        },
    }

    # 坏返回(调用异常 / 解析不出 / 拿不到脚本数组)重试一次;每次尝试都留痕。
    obj: dict[str, Any] = {}
    trace: dict[str, Any] = {}
    for _attempt in range(2):
        obj, trace = chat_json_with_trace(
            system_prompt=sys_p,
            user_prompt=user_p,
            schema=schema,
            client=client,
        )
        trace["obj_keys"] = sorted(obj.keys())
        # 请求侧留痕(2026-11-10 前置化阶段4):raw_head 只留响应,请求 prompt
        # 也留头部证据 —— script_llm_trace.json 可核对 web_research 是否真的
        # 进入 LLM 请求(前置化设计方案 §5.7 DoD)。
        trace["user_prompt_head"] = user_p[:4000]
        # 2026-11-12 阶段1:模板注入证据(验收标准:trace 能证明模板正文进入 LLM 请求)
        trace["script_template_injected"] = injected
        if trace.get("ok") and _extract_scripts(obj):
            break

    raw_scripts = _extract_scripts(obj)
    # 第八期阶段4(P1-04):接住 LLM 标题。strip 后交节点层做规范化/截断留痕;
    # 模型未返回时为空串,不影响 narration 主链路,也不抛异常。
    llm_title_raw = str(obj.get("title") or "").strip()

    out: list[dict[str, Any]] = []
    for g_idx, g in enumerate(groups):
        raw = raw_scripts[g_idx] if g_idx < len(raw_scripts) else {}
        narration = ""
        summary = ""
        if isinstance(raw, dict):
            # prompts/tasks/generate_script 模板要求模型输出 ``raw_text``;
            # ``narration`` 是历史键名,双键兼容防未来模板/模型漂移。
            narration = str(raw.get("narration") or raw.get("raw_text") or "")
            summary = str(raw.get("summary", "") or "")
        elif isinstance(raw, str):
            narration = raw

        out.append(
            {
                "group_id": g.get("group_id"),
                "narration": narration,
                "summary": summary,
                "lang": lang,
                "voiceover_style": voiceover_style,
                "captions": g.get("captions", []),
            }
        )

    return {
        "group_scripts": out,
        "title": llm_title_raw,
        "lang": lang,
        "voiceover_style": voiceover_style,
        "llm_trace": trace,
    }


__all__ = [
    "generate_script",
    "build_chars_budget",
    "validate_script_duration",
    "SCRIPT_CHARS_PER_SECOND",
    "SCRIPT_ESTIMATED_TTS_CHARS_PER_SECOND",
    "SCRIPT_DURATION_GAP_WARN_MS",
    "SCRIPT_CHARS_BUDGET_MIN_RATIO",
    "SCRIPT_CAPTION_MAX_CHARS",
]
