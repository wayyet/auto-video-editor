"""node_16a_translate_and_check — 步骤 16a:英文字幕生成(字幕来源改版)。

历史:Week 5 曾在本节点内做"翻译 + 布局检测"(subtitle_build → subtitle_render →
subtitle_qc qc 链 + ``validate_layout`` 兜底),产出 ``layout_issues`` /
``layout_issues_detected`` / 预览视频 / 证据帧,供关卡③
(``node_checkpoint3_layout_review``)人工复核;2026-11-15 关卡③整体删除,
布局自动检测随之下线(能力层 ``subtitle_build/render/qc`` 保留,另有消费方;
产品行为变化:英文字幕超宽/重叠等问题不再自动检测,见执行记录)。

2026-12-21 字幕来源改版(移除翻译链路):本节点不再把中文旁白字幕"翻译"成
英文——中文字幕段(``subtitle_segments_zh``)只提供**分段数量与时间轴骨架**
(index/start_ms/end_ms),不再作为生成内容的文本来源。英文字幕内容**直接
引用**"10 海外话题检索"(``storyline_search_web_topic_en`` 节点)产出的检索
参考资料,表达风格与结构参照
``storyline_capabilities/resource/script_templates/templates/travel_guide_en.txt``
(``travel_guide_en_v1``)模板,生成自然、符合英文阅读习惯的字幕文本。
节点名称、输出字段(``subtitle_segments_en`` / ``subtitle_srt_path`` /
``subtitle_translation_status`` / ``subtitle_translator_id`` /
``subtitle_translation_fingerprint`` / ``status_log``)与下游消费方式保持不变,
下游节点(node_08b/node_10b/node_17/node_17a/QA)无需适配。
本节点回归单一职责:**生成 + 写 marker + 写英文字幕到英文分支草稿 + 写 SRT**。

2026-11-17 P1(英文字幕真实翻译,修订计划 §5.2/§5.5,现由生成取代翻译):
- 按默认客户端类型判定 ``subtitle_translation_status``:
  ``LLMSubtitleGenerateClient`` → "real",Mock 桩 → "stub"(显式标注,不冒充成功);
- marker schema v2 起沿用:命中条件 = 源指纹 + 生成器身份 + 提示词版本 + 段数 +
  译文合法**同时满足**;旧 list 形态(legacy mock)一律失效重生成;
- 真实生成失败(LLM 异常/输出不符)→ ``SubtitleGenerationError`` fail-closed
  抛出,marker 未落盘,resume 可重试 —— 绝不把未生成段当成功写入 state。

- 时间轴骨架 = node_08 产出的中文旁白字幕段(``subtitle_segments_zh``,时间
  取自当前草稿);旧线程 checkpoint 残留的 ``asr_segments_zh`` 按兼容语义兜底
  (B1 移除后新流程不再产出)。
- 无源字幕是英文分支的**常态输入**(B1 ASR 移除后),正常 skip 而非错误。

依赖:共享纯函数来自 ``node_16_translate_subtitles``(marker 读写/指纹/SRT
序列化,与字幕来源无关的通用 helper,本次改版未改动);生成客户端来自
``jy_common.subtitle_generate_client``(新增,平行于 ``jy_common.translate_client``
——后者仍被 node_15/node_search_web_topic_en 等其它节点用于真正的翻译场景,
未受本次改版影响)。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jy_common.subtitle_generate_client import (
    SUBTITLE_GENERATION_PROMPT_VERSION,
    LLMSubtitleGenerateClient,
    SubtitleGenerationError,
    generate_subtitles_from_reference,
    get_default_generate_client,
)
from nodes.node_16_translate_subtitles import (
    _compute_source_fingerprint,
    _marker_exists,
    _read_segments_from_marker,
    _save_marker,
    write_srt_from_segments,
)
from nodes.storyline._common import load_web_topic_en_reference
from state import WorkflowState
from storyline_capabilities.script_template_rec import load_template_catalog

#: 生成状态取值(subtitle_translation_status;字段名沿用既有语义,下游门禁不变)
STATUS_REAL = "real"
STATUS_STUB = "stub"
STATUS_SKIPPED = "skipped"

#: "直接引用"的风格模板 —— 用户需求指定的固定模板,不走动态推荐
#: (动态推荐见 storyline_script_template_recommendation,服务于文案生成,
#: 与本节点的字幕风格参照是两回事,互不影响)。
_STYLE_TEMPLATE_ID = "travel_guide_en_v1"


def _load_travel_guide_style_template() -> tuple[str, str]:
    """加载 ``travel_guide_en_v1`` 模板正文(经 content_sha256 校验)。

    返回 ``(模板正文, 模板版本标记)``。模板库缺失/条目缺失/读取异常时返回
    ``("", "missing")`` 并由调用方记入 marker 指纹(空模板与非空模板指纹不同,
    不会误命中旧 marker),不阻断生成 —— 模板是表达风格/结构参考,不是事实
    来源,缺失不应阻断英文字幕生成整条链路(与
    ``storyline_script_template_recommendation`` 节点"资源缺失显式降级,不抛"
    的纪律一致)。
    """
    try:
        catalog = load_template_catalog()
        for entry in catalog.entries:
            if entry.template_id == _STYLE_TEMPLATE_ID:
                return entry.content, f"{entry.template_id}@v{entry.version}"
    except Exception:  # noqa: BLE001 — 模板加载失败不阻断生成,降级为空模板
        pass
    return "", "missing"


def _dump_generation_failure(
    outputs_root: str | None,
    *,
    trace: dict[str, Any],
    generator_id: str,
    prompt_version: str,
    segments_count: int,
    fingerprint: str,
) -> None:
    """生成失败取证:trace(含模型原始输出 raw_head)落盘 diagnostics/ 再上抛。

    Best-effort:outputs_root 缺失或写盘失败都静默跳过 —— 取证绝不掩盖原始
    ``SubtitleGenerationError``(fail-closed 语义不变)。
    """
    if not outputs_root:
        return
    try:
        # 文件名含微秒(同一秒内两次快速失败不互相覆盖)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        diag_dir = Path(outputs_root) / "diagnostics"
        diag_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "node": "node_16a_translate_and_check",
            "generator_id": generator_id,
            "prompt_version": prompt_version,
            "segments_count": segments_count,
            "fingerprint": fingerprint,
            "trace": trace,
        }
        (diag_dir / f"generation-failure-{stamp}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001 — 取证失败不得影响原异常的传递
        return


def node_16a_translate_and_check(state: WorkflowState) -> dict:
    """LangGraph 节点:生成英文字幕 + 写 marker + 写英文分支草稿 + 写 SRT。

    不翻译中文字幕——内容直接引用"10 海外话题检索"的参考资料,风格参照
    ``travel_guide_en_v1`` 模板;中文字幕段仅提供分段数量与时间轴骨架。

    Args:
        state: 需含 ``subtitle_segments_zh``(兼容 ``asr_segments_zh``)/
            ``draft_dir_en_branch``。

    Returns:
        dict,只含变更字段 —— 避免 fan-in 时与其他分支并发写同一字段:
        - ``subtitle_segments_en``: 英文字幕段
        - ``subtitle_srt_path``: 英文 SRT 路径
        - ``subtitle_translation_status`` / ``subtitle_translator_id`` /
          ``subtitle_translation_fingerprint``: 生成状态三元组(门禁消费)
        - ``status_log``: 仅 delta(由 reducer ``_append_unique`` 合并)

    Raises:
        SubtitleGenerationError: 真实生成失败(fail-closed,不写 marker/state);
            上抛前 best-effort 把 trace 取证落盘
            ``<storyline_outputs_root>/diagnostics/``。
    """
    # 时间轴骨架 = node_08 产出的中文旁白字幕段(时间取自当前草稿);仅取
    # index/start_ms/end_ms,不读取其中的 text_zh 文本内容。
    segments_zh = list(
        state.get("subtitle_segments_zh") or state.get("asr_segments_zh") or []
    )
    if not segments_zh:
        # B1 ASR 移除(2026-11-08)后"无源字幕"是英文分支的**常态输入**:
        # 正常跳过而非错误(不写 error_log,不污染排障日志)。
        return {
            "subtitle_translation_status": STATUS_SKIPPED,
            "status_log": ["skipped_no_source_subtitles"],
        }

    draft_dir = state.get("draft_dir_en_branch")
    if not draft_dir:
        return {
            "subtitle_translation_status": STATUS_SKIPPED,
            "error_log": ["[node_16a] draft_dir_en_branch 缺失,跳过生成"],
            "status_log": ["node_16a_translate_skipped"],
        }

    draft_dir_p = Path(draft_dir)

    # ----- 英文检索参考(2026-11-20 第九期产物;本节点唯一内容来源)-----
    # 读取失败/无效一律 (None, []) ——字幕照常生成(仅模板风格,无事实参考)。
    reference, reference_sources = load_web_topic_en_reference(state)
    reference_sha256 = hashlib.sha256((reference or "").encode("utf-8")).hexdigest()

    # ----- 风格模板(表达风格/结构参考,不是事实来源)-----
    style_template, style_template_version = _load_travel_guide_style_template()
    style_template_sha256 = hashlib.sha256(
        style_template.encode("utf-8")
    ).hexdigest()

    # ----- 内容基准哈希:参考资料或风格模板任一变化都应使 marker 失效 -----
    content_basis_sha256 = hashlib.sha256(
        f"{reference_sha256}:{style_template_sha256}".encode("utf-8")
    ).hexdigest()

    # ----- 生成器身份与指纹(marker 复用判定,字段语义沿用既有 marker schema)-----
    client = get_default_generate_client()
    is_real = isinstance(client, LLMSubtitleGenerateClient)
    generator_id = client.translator_id if is_real else "mock"
    prompt_version = (
        client.prompt_version if is_real else SUBTITLE_GENERATION_PROMPT_VERSION
    )
    # 提示词版本串联模板版本标记:换模板文件(即使提示词本身不变)也应使旧
    # marker 失效重生成。
    versioned_prompt = f"{prompt_version}|{style_template_version}"
    fingerprint = _compute_source_fingerprint(
        segments_zh,
        translator_id=generator_id,
        prompt_version=versioned_prompt,
        reference_sha256=content_basis_sha256,
    )
    status = STATUS_REAL if is_real else STATUS_STUB

    # ----- 生成(marker 全维度命中才跳过生成调用;旧 list/指纹不符一律重生成)-----
    if _marker_exists(
        draft_dir_p,
        expected_count=len(segments_zh),
        fingerprint=fingerprint,
        translator_id=generator_id,
        prompt_version=versioned_prompt,
        reference_sha256=content_basis_sha256,
    ):
        # 已有有效 marker,跳过生成调用,直接读 marker 内上次生成结果
        segments_en = _read_segments_from_marker(draft_dir_p)
    else:
        # 真实客户端失败 → SubtitleGenerationError 上抛(fail-closed,marker
        # 未写);上抛前先落盘取证(trace.raw_head = 模型原始输出),取证失败
        # 不影响异常传递。
        try:
            generated = generate_subtitles_from_reference(
                segments_zh, reference=reference, style_template=style_template
            )
        except SubtitleGenerationError as exc:
            _dump_generation_failure(
                state.get("storyline_outputs_root"),
                trace=exc.trace,
                generator_id=generator_id,
                prompt_version=versioned_prompt,
                segments_count=len(segments_zh),
                fingerprint=fingerprint,
            )
            raise
        # 防御性同步 index/start_ms/end_ms(自定义 SubtitleGenerateClient 实现
        # 若遗漏这些字段,这里兜底;内置 Mock/LLM 客户端已在各自实现内填充)
        for i, (src, dst) in enumerate(zip(segments_zh, generated)):
            dst.setdefault("start_ms", src.get("start_ms", 0))
            dst.setdefault("end_ms", src.get("end_ms", 0))
            dst.setdefault("index", src.get("index", i))
        # marker(_save_marker)落盘:指纹 + 生成器/提示词身份 + 参考哈希与
        # 来源留痕(审计)+ 段
        _save_marker(
            draft_dir_p,
            generated,
            fingerprint=fingerprint,
            translator_id=generator_id,
            prompt_version=versioned_prompt,
            reference_sha256=content_basis_sha256,
            reference_sources=reference_sources,
        )
        segments_en = generated

    # ----- 写 SRT -----
    srt_path = write_srt_from_segments(draft_dir_p, segments_en)

    return {
        "subtitle_segments_en": list(segments_en),
        "subtitle_srt_path": srt_path,
        "subtitle_translation_status": status,
        "subtitle_translator_id": generator_id,
        "subtitle_translation_fingerprint": fingerprint,
        "status_log": ["node_16a_translate_done"],
    }
