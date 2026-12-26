"""Phase 4 B 类本地化节点:storyline_generate_script(plan_v4 §5 阶段 3)。

2026-11-10(交付 QA 阻断分析):本节点此前把能力层异常吞成 error_log 后照常
返回(节点绿灯),空 narration 一路静默流到交付 QA 才暴露,且零证据。现改为:

1. LLM 调用/解析留痕**先落盘** ``<storyline>/script_llm_trace.json``(证据优先);
2. required_features 里 ``subtitles_zh`` / ``voiceover_zh`` 任一必选而 narration
   全空时,**写完产物后 raise**(源头早失败,替代 30 分钟后交付 QA 阻断);
3. 能力层异常不再吞 —— 记 error_log 后 re-raise,节点红可见。
"""
from __future__ import annotations

import json

from draft_ops.draft_integrity import resolve_required_features
from jy_common.user_directives import normalize_hook_title, parse_user_directives
from state import WorkflowState
from storyline_capabilities.generate_script import (
    generate_script,
    validate_script_duration,
)
from storyline_capabilities.vlm_client import StubLLMClient, get_default_client
from nodes.storyline._common import (
    _read_groups,
    _read_json_artifact,
    append_status_tag,
    extract_user_request,
    extract_web_topic_references,
    format_web_topic_reference,
    resolve_lang,
    target_duration_ms,
    _resolve_outputs_root,
)


# 本文件原来的 ``_read_groups_dict`` 与 ``_common._read_groups`` 是同一份逻辑
# (同一个 key ``storyline_groups_artifact``、同一个 ``groups`` 数组、同一套失败降级),
# 只是函数名多带一个 ``_dict`` 后缀,已直接改用 _common 版本,不再单独定义。


def collect_script_inputs(state: WorkflowState) -> dict:
    """汇集 ``generate_script`` 的全部输入(文案节点与配音时长纠偏共用同一份)。

    第20期:配音节点在真实 TTS 之后按实测语速重写文案时,必须用与文案节点**完全
    相同**的分组 / 概述 / 检索资料 / 模板 / 用户要求 / 目标时长重新生成,否则
    两次文案的口径不一致。只读 state 与产物,不写文件。
    """
    groups = _read_groups(state)
    # ``{{overall}}`` = 素材整体概述,来自 understand_clips 的产物(D6:此前没传,
    # 占位符原样残留,模型拿不到素材全貌)。
    understanding = _read_json_artifact(state, "storyline_understanding_artifact")
    overall = str(understanding.get("overall") or "") if isinstance(understanding, dict) else ""
    # 2026-11-10 前置化阶段4(设计方案 §4.4):检索资料以**独立** ``web_research``
    # 上下文进入 prompt,不再并入 overall —— overall 恢复纯视频概述语义,
    # 网页资料(标题+URL+摘要)单独成块。软降级语义保留:产物缺失 / 格式不对 /
    # 任何异常都按空处理,文案照常生成(检索是增强能力,不是硬依赖)。
    try:
        web_doc = _read_json_artifact(state, "storyline_web_topic_artifact")
        web_research = format_web_topic_reference(web_doc)
        references = extract_web_topic_references(web_doc)
    except Exception:  # noqa: BLE001
        web_research = ""
        references = []
    # 2026-11-12 noop 治理阶段1:模板推荐是 generate_script 的前置节点,读取其
    # artifact 把模板正文注入 prompt(风格/结构参考,非事实来源;纪律写在 prompt)。
    # 软降级语义:artifact 缺失 / 状态非 ok / 任何异常 → 不注入,文案照常生成。
    # (历史:曾有 ``custom_script`` 读取分支 —— 全仓库无写入方,2026-12-20 删除。)
    template_ref: dict = {
        "template_id": None,
        "version": None,
        "content_sha256": None,
        "applied": False,
        "reason": "no_artifact",
    }
    script_template_content = ""
    try:
        tpl_doc = _read_json_artifact(state, "storyline_script_template_artifact")
        if isinstance(tpl_doc, dict) and str(tpl_doc.get("status") or "") == "ok":
            content = str(tpl_doc.get("selected_template_content") or "").strip()
            if content:
                script_template_content = content.replace("{", "(").replace("}", ")")
                template_ref = {
                    "template_id": tpl_doc.get("template_id"),
                    "version": tpl_doc.get("template_version"),
                    "content_sha256": tpl_doc.get("content_sha256"),
                    "applied": True,
                    "reason": None,
                }
            else:
                template_ref["reason"] = "empty_template_content"
        elif isinstance(tpl_doc, dict):
            template_ref["reason"] = f"status={tpl_doc.get('status')}"
    except Exception:  # noqa: BLE001 — 模板是增强能力,缺失不阻断
        template_ref["reason"] = "artifact_read_error"
    return {
        "groups": groups,
        "lang": resolve_lang(state),
        "user_request": extract_user_request(state, "script_request", "user_request"),
        "overall": overall,
        "web_research": web_research,
        "script_template": script_template_content,
        # 每组 script_chars_budget 按成片目标总时长均摊推算(能力层纯函数)。
        "target_duration_ms": target_duration_ms(state),
        "references": references,
        "template_ref": template_ref,
    }


def script_generation_kwargs(inputs: dict, *, rate_profile=None) -> dict:
    """``collect_script_inputs`` 的结果 → ``generate_script`` 关键字参数。"""
    return {
        "groups": inputs["groups"],
        "lang": inputs["lang"],
        "user_request": inputs["user_request"],
        "overall": inputs["overall"],
        "web_research": inputs["web_research"],
        "script_template": inputs["script_template"],
        "target_duration_ms": inputs["target_duration_ms"],
        "rate_profile": rate_profile,
    }


def mark_duration_unreachable(duration_check: dict, target_duration_ms: int) -> dict:
    """重写后预计时长仍超容差 → 标 unreachable(保留原分类到 estimated_duration_status)。

    由 QA gate(``_script_duration_unreachable``)与交付 QA 裁决;文案节点与配音
    时长纠偏写 script.json 时共用本函数,保证标记口径一致。
    """
    raw_script_status = duration_check.get("duration_status")
    if (
        int(target_duration_ms or 0) > 0
        and duration_check.get("total_chars", 0) > 0
        and not duration_check.get("ok")
    ):
        duration_check["estimated_duration_status"] = raw_script_status
        duration_check["duration_status"] = "unreachable"
        duration_check["unreachable"] = True
        duration_check["unreachable_reason"] = (
            f"script_{raw_script_status}_after_rewrite"
        )
    else:
        duration_check["unreachable"] = False
    return duration_check


def storyline_generate_script_node(state: WorkflowState) -> dict:
    outputs_root = _resolve_outputs_root(state)
    out_dir = outputs_root / "storyline"
    out_dir.mkdir(parents=True, exist_ok=True)

    inputs = collect_script_inputs(state)
    groups = inputs["groups"]

    required = resolve_required_features(state)
    # stub 联调不 fail-fast(阶段 6 口径:stub 是"降级可见"不是"阻断";
    # 交付 QA 对 stub 配音同口径)。只有真实后端才做 narration 源头裁决。
    active_is_stub = isinstance(get_default_client(), StubLLMClient)
    require_narration = (
        (not active_is_stub)
        and bool(required.get("subtitles_zh") or required.get("voiceover_zh"))
    )

    try:
        result = generate_script(**script_generation_kwargs(inputs))
    except Exception as e:  # noqa: BLE001
        # 能力层已不再吞异常;这里兜底留痕后 re-raise(节点红可见,不再假成功)。
        (out_dir / "script_llm_trace.json").write_text(
            json.dumps(
                {"ok": False, "error": repr(e), "stage": "node_exception"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        raise

    # 证据先落盘(无论成败),再做 fail-fast 裁决。
    trace = dict(result.get("llm_trace") or {})
    trace["template_ref"] = inputs["template_ref"]
    trace_path = out_dir / "script_llm_trace.json"
    trace_path.write_text(
        json.dumps(trace, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    out_path = out_dir / "script.json"
    # 2026-11-10 前置化阶段4:references 数组随 script.json 落盘(标题+URL+来源),
    # 供人工审核追溯资料来源;检索缺失/失败时为空数组。
    result["references"] = inputs["references"]
    # 2026-11-12 阶段1:template_ref 随 script.json 落盘(模板 ID/版本/hash/是否
    # 实际应用),script 可追溯模板来源(设计文档 §1.3 任务9)。
    result["template_ref"] = inputs["template_ref"]
    # 第八期阶段4:标题来源链(设计文档 §6.5)——【标题】 > LLM title > 第 1 条
    # 字幕切句(最后一级由 node_09b/pick_hook_title 既有回退承担,两级都空时
    # 本节点不写 hook_title)。LLM 标题仅中文运行写入(英文标题不进中文标题轨);
    # 新链路标题在写入端统一规范化(P1-05:截断留痕 title_truncated,不改
    # pick_hook_title 对既有显式标题仅 strip 不截断的兼容语义)。
    directives = parse_user_directives(extract_user_request(state))
    template_title, template_truncated = normalize_hook_title(directives.get("title"))
    llm_title, llm_truncated = normalize_hook_title(result.get("title"))
    if resolve_lang(state) != "zh":
        llm_title, llm_truncated = "", False
    resolved_title = template_title or llm_title or None
    result["title"] = resolved_title or ""
    result["title_source"] = (
        "template" if template_title else ("llm" if llm_title else "subtitle_fallback")
    )
    result["title_truncated"] = bool(template_truncated or llm_truncated)
    if directives.get("warnings"):
        # 解析诊断只进产物文件,不进 status_log(「提示词不进监控事件」契约)
        result["user_directives_warnings"] = list(directives.get("warnings") or [])
    # 第19期 P0-1:目标时长 ↔ 文案字数预计朗读时长校验;带 groups 传入以按
    # GroupPlan 的 duration_ms 逐组计算预算;重写后仍超容差 → 标 unreachable
    # (保留原分类到 estimated_duration_status)交 QA gate / 交付 QA 裁决。
    duration_check = mark_duration_unreachable(
        validate_script_duration(
            result, inputs["target_duration_ms"], inputs["lang"], groups=groups
        ),
        inputs["target_duration_ms"],
    )
    result["duration_budget_check"] = duration_check
    result["duration_status"] = duration_check.get("duration_status")
    out_path.write_text(
        json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8"
    )

    narrations = [
        str(g.get("narration") or "").strip()
        for g in (result.get("group_scripts") or [])
    ]
    if require_narration and groups and not any(narrations):
        raise RuntimeError(
            "[storyline:generate_script] narration 全空(字幕/配音源头断裂,"
            "LLM 返回无可用旁白)。trace 已落盘: "
            f"{trace_path}; raw_head={str(trace.get('raw_head') or '')[:200]!r}"
        )

    status_log = append_status_tag(state, "storyline_generate_script_done")
    if duration_check.get("warning"):
        status_log.append(f"storyline_script_duration_warning:{duration_check['warning']}")
    if duration_check.get("unreachable"):
        status_log.append(
            "storyline_script_duration_unreachable:"
            f"{duration_check.get('unreachable_reason')}"
        )
    update = {
        "storyline_script_artifact": str(out_path),
        "status_log": status_log,
    }
    if resolved_title:
        # state["hook_title"] 键在 state.py 早已声明(NotRequired);node_09b 的
        # pick_hook_title 优先消费显式键,由此打通「模板/LLM 标题 → 开场大字」。
        update["hook_title"] = resolved_title
    return update
