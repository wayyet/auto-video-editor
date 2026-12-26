"""本地化 generate_script(plan_v4 §5 阶段 3 / B 类第二批)。

按 groups 数组逐组生成文案,产出 group_scripts / captions。

2026-11-10(交付 QA 阻断分析):chat 异常 / 解析失败此前都被静默折成空
narration(配音/字幕源头断裂且零痕迹)。现改走 :func:`chat_json_with_trace`
留痕,坏返回(异常或拿不到 ``scripts``)自动重试一次,并在输出携带
``llm_trace``;空 narration 是否算失败由**节点层**按 required_features 裁决
(本能力保持纯函数,不做策略)。
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, replace
from typing import Any, Iterable, Optional

from storyline_capabilities.duration_policy import (
    DURATION_STATUS_TOO_LONG,
    DURATION_STATUS_TOO_SHORT,
    DURATION_STATUS_UNKNOWN,
    resolve_duration_policy,
)
from storyline_capabilities.prompts import render_prompt
from storyline_capabilities.timeline_planner import TimeLine
from storyline_capabilities.vlm_client import (
    LLMClient,
    StubLLMClient,
    chat_json_with_trace,
    parse_json_loose,
)


@dataclass(frozen=True)
class SpeechRateProfile:
    """TTS 语速预算档案(第19期 P0-1)。

    预算从"语言常量"升级为"语言 + TTS provider + voice + speed"的可校准档案;
    中文来自 2026-12-20 实测 29 段剪映配音(中位 4.96、最慢 3.91 字/秒),
    英文 12 字符/秒没有本机实测,必须带着 ``calibrated=False`` 标记,不得当成
    已验证常量。
    """

    lang: str
    chars_per_second: float
    calibrated: bool
    source: str
    sample_count: int
    provider: str
    voice: str
    speed_multiplier: float = 1.0
    median_chars_per_second: Optional[float] = None
    slowest_chars_per_second: Optional[float] = None
    measured_at: Optional[str] = None
    #: 预算速率的来源(第20期审计字段):
    #:   lang_profile                = 语言级档案中位数(未指定音色时的默认);
    #:   voice_profile               = 按「语言 + provider + 音色 + 语速」选档的已校准
    #:                                档案,预算取保守分位(最慢样本);
    #:   lang_profile_voice_unknown  = 指定了音色/语速但没有该组合的实测样本,回落语言档案;
    #:   uncalibrated_default / no_samples = 没有任何实测;
    #:   tts_measured                = 本轮真实 TTS 实测语速。
    rate_source: str = "lang_profile"
    #: 指定的「音色 + 语速」组合是否有自己的实测样本;None = 未指定音色(无从判断)。
    voice_calibrated: Optional[bool] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lang": self.lang,
            "chars_per_second": self.chars_per_second,
            "calibrated": self.calibrated,
            "source": self.source,
            "sample_count": self.sample_count,
            "provider": self.provider,
            "voice": self.voice,
            "speed_multiplier": self.speed_multiplier,
            "median_chars_per_second": self.median_chars_per_second,
            "slowest_chars_per_second": self.slowest_chars_per_second,
            "measured_at": self.measured_at,
            "rate_source": self.rate_source,
            "voice_calibrated": self.voice_calibrated,
        }


#: 语言级兜底档案:中文已校准,英文待校准。
SPEECH_RATE_PROFILES: dict[str, SpeechRateProfile] = {
    "zh": SpeechRateProfile(
        lang="zh",
        chars_per_second=4.96,
        calibrated=True,
        source="measured_samples",
        sample_count=29,
        provider="jianying",
        voice="default",
        speed_multiplier=1.0,
        median_chars_per_second=4.96,
        slowest_chars_per_second=3.91,
        measured_at="2026-12-20",
        rate_source="lang_profile",
    ),
    "en": SpeechRateProfile(
        lang="en",
        chars_per_second=12.0,
        calibrated=False,
        source="uncalibrated_default",
        sample_count=0,
        provider="unknown",
        voice="unknown",
        speed_multiplier=1.0,
        rate_source="uncalibrated_default",
    ),
}

#: 按「语言 + provider + 音色 + 语速」选档的已校准档案(第20期 7.5.1)。
#:
#: key = (lang, provider 小写, voice 小写, speed_multiplier);value 由
#: :func:`calibrate_speech_rate_profile` 用**同一组合的多个真实 TTS 样本**产出。
#: 命中时预算取保守分位(``slowest_chars_per_second``),中位数只用于报告。
#:
#: 目前**没有**任何已校准条目:仓库里唯一的真实观测是事故任务
#: console-31c744750d4a 的一段剪映配音(萌萌小龙 zh_male_nailong、语速 1.0、
#: 177 字 / 47.314 秒 ≈ 3.74 字/秒),单次样本不足以认定为该音色的稳态语速,
#: 因此不入表。真实合成会在配音产物里写 ``speech_rate_measurement``,积累到
#: 多样本后再按上面的 key 登记。
SPEECH_RATE_PROFILES_BY_VOICE: dict[tuple[str, str, str, float], SpeechRateProfile] = {}


def _lang_key(lang: str) -> str:
    return "zh" if str(lang).lower().startswith("zh") else "en"


def speech_rate_profile(
    lang: str,
    *,
    provider: str | None = None,
    voice: str | None = None,
    speed_multiplier: float = 1.0,
) -> SpeechRateProfile:
    """返回语速档案:先按「语言 + provider + 音色 + 语速」选档,无专属档案再回落语言档案。

    第20期:选档结果与回落原因写进 ``rate_source`` / ``voice_calibrated`` —— 指定了
    音色却没有该音色的实测样本时,不得把语言级档案冒充成该音色的已校准语速
    (此前 voice 只被写进元数据,速率不变却看起来像「按音色选过档」)。
    """
    key = _lang_key(lang)
    base = SPEECH_RATE_PROFILES[key]
    try:
        speed = max(0.25, float(speed_multiplier or 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    provider_text = str(provider or "").strip()
    voice_text = str(voice or "").strip()
    voice_profile = SPEECH_RATE_PROFILES_BY_VOICE.get(
        (key, provider_text.lower(), voice_text.lower(), round(speed, 4))
    )
    if voice_profile is not None:
        # 已校准音色:预算取保守分位(最慢样本),中位数仅用于报告
        budget_rate = voice_profile.slowest_chars_per_second or voice_profile.chars_per_second
        return replace(
            voice_profile,
            chars_per_second=round(budget_rate, 4),
            speed_multiplier=speed,
            rate_source="voice_profile",
            voice_calibrated=True,
        )
    if provider is None and voice is None and abs(speed - 1.0) < 1e-9:
        return base
    voice_known = bool(provider_text or voice_text)
    return SpeechRateProfile(
        lang=base.lang,
        chars_per_second=round(base.chars_per_second * speed, 4),
        calibrated=base.calibrated,
        source=base.source,
        sample_count=base.sample_count,
        provider=str(provider or base.provider),
        voice=str(voice or base.voice),
        speed_multiplier=speed,
        median_chars_per_second=base.median_chars_per_second,
        slowest_chars_per_second=base.slowest_chars_per_second,
        measured_at=base.measured_at,
        rate_source="lang_profile_voice_unknown" if voice_known else "lang_profile",
        voice_calibrated=False if voice_known else None,
    )


def measured_speech_rate_profile(
    *,
    lang: str,
    provider: str | None,
    voice: str | None,
    speed_multiplier: float = 1.0,
    chars_per_second: float,
    sample_count: int = 1,
) -> SpeechRateProfile:
    """用**本轮真实 TTS** 的实测语速构造档案(第20期时长闭环)。

    这是同一音色、同一批文案上直接量出来的速率,是下一次重写字数预算最可靠的
    依据;``sample_count`` 如实记录样本段数,不假装是多样本校准结果。
    """
    rate = round(max(0.01, float(chars_per_second)), 4)
    try:
        speed = max(0.25, float(speed_multiplier or 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    return SpeechRateProfile(
        lang=_lang_key(lang),
        chars_per_second=rate,
        calibrated=True,
        source="tts_measured",
        sample_count=max(1, int(sample_count)),
        provider=str(provider or ""),
        voice=str(voice or ""),
        speed_multiplier=speed,
        median_chars_per_second=rate,
        slowest_chars_per_second=rate,
        measured_at=_dt.datetime.now(_dt.timezone.utc).date().isoformat(),
        rate_source="tts_measured",
        voice_calibrated=True,
    )


def _rate_of(lang: str, rate_profile: Optional[SpeechRateProfile]) -> SpeechRateProfile:
    """显式传入的档案优先;没有则按语言取默认档案。"""
    if isinstance(rate_profile, SpeechRateProfile):
        return rate_profile
    return speech_rate_profile(lang)


def calibrate_speech_rate_profile(
    samples_chars_per_second: Iterable[float],
    *,
    lang: str = "zh",
    provider: str = "jianying",
    voice: str = "default",
    speed_multiplier: float = 1.0,
) -> SpeechRateProfile:
    """用近期真实 TTS 样本(字符/秒)校准档案:取中位数,并保留保守分位/最慢值。"""
    values = sorted(
        float(v)
        for v in samples_chars_per_second
        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) > 0
    )
    if not values:
        base = speech_rate_profile(lang)
        return SpeechRateProfile(
            lang=base.lang,
            chars_per_second=base.chars_per_second,
            calibrated=False,
            source="no_samples",
            sample_count=0,
            provider=provider,
            voice=voice,
            speed_multiplier=speed_multiplier,
            rate_source="no_samples",
            voice_calibrated=False,
        )
    mid = len(values) // 2
    median = (
        values[mid]
        if len(values) % 2 == 1
        else (values[mid - 1] + values[mid]) / 2.0
    )
    # 保守分位:取 10% 分位(至少取到最慢样本)
    q_index = min(len(values) - 1, max(0, int(len(values) * 0.1)))
    conservative = values[q_index]
    return SpeechRateProfile(
        lang=_lang_key(lang),
        chars_per_second=round(median, 4),
        calibrated=True,
        source="measured_samples",
        sample_count=len(values),
        provider=provider,
        voice=voice,
        speed_multiplier=float(speed_multiplier or 1.0),
        median_chars_per_second=round(median, 4),
        slowest_chars_per_second=round(conservative, 4),
        rate_source="measured_samples",
        voice_calibrated=True,
    )


#: 兼容旧引用:预算与校验共用同一语速档案(中文 4.96 实测中位,英文待校准)。
SCRIPT_CHARS_PER_SECOND: dict[str, float] = {
    key: profile.chars_per_second for key, profile in SPEECH_RATE_PROFILES.items()
}
SCRIPT_ESTIMATED_TTS_CHARS_PER_SECOND: dict[str, float] = dict(SCRIPT_CHARS_PER_SECOND)
#: 预计朗读时长与目标时长偏差告警阈值(毫秒;默认容差,可被 duration_policy 环境覆盖)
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


def build_chars_budget_for_group(
    group_duration_ms: int, lang: str, *, rate_profile: Optional[SpeechRateProfile] = None
) -> tuple[int, int]:
    """按单组真实时长(GroupPlan 的 ``duration_ms``)推算该组字数区间。

    ``rate_profile`` 显式给定(例如本轮真实 TTS 实测语速)时按它计算;缺省按语言档案。
    """
    ms = max(1, int(group_duration_ms or 0))
    rate = _rate_of(lang, rate_profile).chars_per_second
    upper = max(1, int(ms / 1000.0 * rate))
    lower = max(1, int(upper * SCRIPT_CHARS_BUDGET_MIN_RATIO))
    return lower, upper


def build_chars_budget(
    target_duration_ms: int, n_groups: int, lang: str,
    *, rate_profile: Optional[SpeechRateProfile] = None,
) -> tuple[int, int]:
    """按成片目标总时长**均摊**推算每组文案的字数区间,返回 ``(下限, 上限)``。

    时间线由配音时长驱动(文案多长,该组画面就多长),生成文案这一步没有固定的
    「组时长」(无 GroupPlan duration_ms 时)才均摊;上限 = 预算秒数 × 实测语速,
    下限 = 上限 × ``SCRIPT_CHARS_BUDGET_MIN_RATIO``,均向下取整。目标时长缺省时
    回退时间线规划器的兜底值(``TimeLine.DEFAULT_MAX_DURATION_MS``)。
    """
    total_ms = int(target_duration_ms or 0)
    if total_ms <= 0:
        total_ms = TimeLine.DEFAULT_MAX_DURATION_MS
    per_group_ms = total_ms / max(1, int(n_groups))
    return build_chars_budget_for_group(int(per_group_ms), lang, rate_profile=rate_profile)


def validate_script_duration(
    result: dict[str, Any],
    target_duration_ms: int,
    lang: str,
    *,
    groups: list[dict[str, Any]] | None = None,
    tolerance_ms: int | None = None,
    rate_profile: Optional[SpeechRateProfile] = None,
) -> dict[str, Any]:
    """校验"目标时长 ↔ 文案总字数预计朗读时长"是否落在统一容差内。

    第19期 P0-1:语速使用可校准档案(中文 4.96 实测中位、英文 12 待校准),
    目标/容差使用 ``duration_policy`` 统一策略(默认 ±3000ms),并产出机器可读
    的 ``duration_status``(``within_tolerance`` / ``too_short`` / ``too_long``)。
    第20期:``rate_profile`` 可显式传入(如本轮真实 TTS 实测语速),并随
    ``rate_profile`` 字段落盘供对账。
    """
    raw_target = int(target_duration_ms or 0)
    total_ms = raw_target if raw_target > 0 else TimeLine.DEFAULT_MAX_DURATION_MS
    policy = resolve_duration_policy(
        total_ms, tolerance_ms=tolerance_ms, target_explicit=raw_target > 0
    )
    group_scripts = result.get("group_scripts") if isinstance(result, dict) else None
    narrations = [
        str(g.get("narration") or "").strip()
        for g in (group_scripts or [])
        if isinstance(g, dict)
    ]
    total_chars = sum(len(n) for n in narrations if n)
    profile = _rate_of(lang, rate_profile)
    rate = profile.chars_per_second
    estimated_ms = int(total_chars / rate * 1000) if total_chars > 0 else 0
    diff_ms = estimated_ms - total_ms
    budget_lower, budget_upper = build_chars_budget(
        total_ms, max(1, len(narrations)), lang, rate_profile=profile
    )
    group_budgets: list[dict[str, Any]] = []
    if groups:
        for idx, g in enumerate(groups):
            raw_ms = int((g or {}).get("duration_ms") or 0) if isinstance(g, dict) else 0
            if raw_ms <= 0:
                gid = str((g or {}).get("group_id") or f"group_{idx}") if isinstance(g, dict) else f"group_{idx}"
                group_budgets.append(
                    {
                        "group_id": gid,
                        "duration_ms": 0,
                        "lower": budget_lower,
                        "upper": budget_upper,
                        "source": "equal_split_fallback",
                    }
                )
                continue
            lo, hi = build_chars_budget_for_group(raw_ms, lang, rate_profile=profile)
            gid = str((g or {}).get("group_id") or f"group_{idx}") if isinstance(g, dict) else f"group_{idx}"
            group_budgets.append(
                {
                    "group_id": gid,
                    "duration_ms": raw_ms,
                    "lower": lo,
                    "upper": hi,
                    "source": "group_duration_ms",
                }
            )
        if group_budgets and all(int(b["duration_ms"]) > 0 for b in group_budgets):
            budget_lower = sum(int(b["lower"]) for b in group_budgets)
            budget_upper = sum(int(b["upper"]) for b in group_budgets)

    ok = (
        total_chars > 0
        and abs(diff_ms) <= policy.script_estimation_tolerance_ms
    )
    if total_chars <= 0:
        duration_status = DURATION_STATUS_UNKNOWN
    else:
        duration_status = policy.classify(estimated_ms)
    warning = None
    if total_chars <= 0:
        warning = "文案总字数为 0,无法估算朗读时长"
    elif not ok:
        direction = "短于" if diff_ms < 0 else "长于"
        warning = (
            f"文案 {total_chars} 字预计朗读 {estimated_ms}ms,"
            f"{direction}目标 {total_ms}ms 达 {abs(diff_ms)}ms"
            f"(按 {rate} 字/秒估算;时长状态 {duration_status};"
            f"容差 ±{policy.script_estimation_tolerance_ms}ms;"
            f"每组字数预算 {budget_lower}~{budget_upper})"
        )
    return {
        "target_duration_ms": total_ms,
        "target_explicit": policy.target_explicit,
        "tolerance_ms": policy.script_estimation_tolerance_ms,
        "min_acceptable_duration_ms": policy.min_acceptable_duration_ms,
        "max_acceptable_duration_ms": policy.max_acceptable_duration_ms,
        "total_chars": total_chars,
        "estimated_rate_chars_per_second": rate,
        "rate_profile": profile.to_dict(),
        "estimated_duration_ms": estimated_ms,
        "diff_ms": diff_ms,
        "duration_status": duration_status,
        "budget_lower": budget_lower,
        "budget_upper": budget_upper,
        "group_budgets": group_budgets,
        "ok": ok,
        "warning": warning,
    }


def _render_groups_block(
    groups: list[dict[str, Any]],
    *,
    target_duration_ms: int,
    lang: str,
    rate_profile: Optional[SpeechRateProfile] = None,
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
    default_lower, default_upper = build_chars_budget(
        target_duration_ms, len(groups), lang, rate_profile=rate_profile
    )
    blocks: list[str] = []
    for g in groups:
        gid = str((g or {}).get("group_id") or "?")
        summary = (
            _single_line((g or {}).get("summary") or (g or {}).get("theme"), 200)
            or none_text
        )
        captions = [
            _single_line(c, SCRIPT_CAPTION_MAX_CHARS)
            for c in ((g or {}).get("captions") or [])
        ]
        clip_lines = [f"- {c}" for c in captions if c] or [f"- {no_clips_text}"]
        try:
            group_ms = int((g or {}).get("duration_ms") or 0)
        except (TypeError, ValueError):
            group_ms = 0
        if group_ms > 0:
            lower, upper = build_chars_budget_for_group(
                group_ms, lang, rate_profile=rate_profile
            )
        else:
            lower, upper = default_lower, default_upper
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


def _scripts_to_out(
    groups: list[dict[str, Any]],
    raw_scripts: list[Any],
    *,
    lang: str,
    voiceover_style: str,
) -> list[dict[str, Any]]:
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
    return out


def _build_duration_rewrite_suffix(
    check: dict[str, Any],
    *,
    lang: str,
) -> str:
    """脚本预计时长偏差超容差时的定向扩写/压缩指令(P0-1 闭环)。

    字数目标一律按 ``check`` 里**实际用于估算的速率**换算(第20期):该速率可能
    是语言档案,也可能是本轮真实 TTS 实测语速,指令与估算必须同一口径。
    """
    rate = float(check.get("estimated_rate_chars_per_second") or 0) or speech_rate_profile(
        lang
    ).chars_per_second
    target_ms = int(check.get("target_duration_ms") or 0)
    min_ms = int(check.get("min_acceptable_duration_ms") or target_ms)
    max_ms = int(check.get("max_acceptable_duration_ms") or target_ms)
    target_chars = max(1, int(round(target_ms / 1000.0 * rate)))
    min_chars = max(1, int(round(min_ms / 1000.0 * rate)))
    max_chars = max(min_chars, int(round(max_ms / 1000.0 * rate)))
    status = str(check.get("duration_status") or "")
    if _lang_key(lang) == "zh":
        action = (
            "扩写" if status == DURATION_STATUS_TOO_SHORT else "压缩"
        )
        return (
            "[时长纠偏]\n"
            f"当前文案 {check.get('total_chars', 0)} 字，按 {rate} 字/秒预计朗读 "
            f"{check.get('estimated_duration_ms', 0)}ms，偏离目标 {target_ms}ms 达 "
            f"{abs(int(check.get('diff_ms') or 0))}ms（状态：{status}）。\n"
            f"请{action}全部 group 的 narration，使总字数进入 {min_chars}~{max_chars} 字"
            f"（目标约 {target_chars} 字；容差 ±{check.get('tolerance_ms', 0)}ms）。\n"
            "必须保持每组与画面/主题一致，不得虚构素材或改变分组；"
            "同时保留 summary 与 title，按相同的 group_scripts/title JSON 结构输出。"
        )
    action = "expand" if status == DURATION_STATUS_TOO_SHORT else "trim"
    return (
        "[Duration correction]\n"
        f"Current scripts have {check.get('total_chars', 0)} chars, estimated "
        f"{check.get('estimated_duration_ms', 0)}ms at {rate} chars/s, deviating from "
        f"target {target_ms}ms by {abs(int(check.get('diff_ms') or 0))}ms "
        f"(status: {status}).\n"
        f"Please {action} every group's narration so total chars fall within "
        f"{min_chars}-{max_chars} (aim for about {target_chars}; tolerance "
        f"±{check.get('tolerance_ms', 0)}ms).\n"
        "Keep each group aligned with its visual captions and summary; do not invent "
        "material or change grouping. Keep summary and title, and return the same "
        "group_scripts/title JSON structure."
    )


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
    script_duration_retry_limit: int = 1,
    rate_profile: Optional[SpeechRateProfile] = None,
) -> dict[str, Any]:
    """为每个 group 生成一段文案 + 配音脚本。

    第19期 P0-1 闭环:
    - 字数预算 = 组时长 / 目标时长 × 可校准语速档案(中文 4.96、英文待校准);
    - 预计时长与目标偏差超统一容差时,做最多 ``script_duration_retry_limit`` 次
      定向扩写/压缩重写,只接受更接近目标的版本,全程记录在 ``duration_rewrite``;
    - 结果带 ``duration_budget_check`` / ``duration_status``,仍不达标由节点层
      标成 unreachable 交 QA gate 裁决。

    第20期:``rate_profile`` 可显式指定语速档案(缺省按语言档案)。真实 TTS 之后
    用实测语速重新生成本函数的输出,字数预算与纠偏目标即按真实语速换算。
    """
    if not groups:
        return {
            "group_scripts": [],
            "lang": lang,
            "duration_status": DURATION_STATUS_UNKNOWN,
            "duration_budget_check": None,
            "llm_trace": {"note": "no groups"},
        }

    injected = bool(str(script_template or "").strip())
    template_body = str(script_template or "").strip()
    if not template_body:
        # 空模板也必须渲染出明确的占位语,避免 user 模板的模板块悬空
        template_body = (
            "（本次运行没有注入模板，忽略本段）"
            if lang == "zh"
            else "(no template injected this run; ignore this section)"
        )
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
            groups, target_duration_ms=target_duration_ms, lang=lang,
            rate_profile=rate_profile,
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

    def _run_llm(prompt_user: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """坏返回(异常 / 解析不出 / 拿不到脚本数组)重试一次;每次尝试都留痕。"""
        obj_local: dict[str, Any] = {}
        trace_local: dict[str, Any] = {}
        for _attempt in range(2):
            obj_local, trace_local = chat_json_with_trace(
                system_prompt=sys_p,
                user_prompt=prompt_user,
                schema=schema,
                client=client,
            )
            trace_local["obj_keys"] = sorted(obj_local.keys())
            trace_local["user_prompt_head"] = prompt_user[:4000]
            trace_local["script_template_injected"] = injected
            if trace_local.get("ok") and _extract_scripts(obj_local):
                break
        return obj_local, trace_local

    obj, trace = _run_llm(user_p)
    out = _scripts_to_out(
        groups, _extract_scripts(obj), lang=lang, voiceover_style=voiceover_style
    )
    duration_check = validate_script_duration(
        {"group_scripts": out}, target_duration_ms, lang, groups=groups,
        rate_profile=rate_profile,
    )

    rewrite_audit: dict[str, Any] = {
        "attempted": False,
        "limit": max(0, int(script_duration_retry_limit or 0)),
        "accepted": False,
        "initial": {
            "total_chars": duration_check["total_chars"],
            "estimated_duration_ms": duration_check["estimated_duration_ms"],
            "diff_ms": duration_check["diff_ms"],
            "duration_status": duration_check["duration_status"],
        },
    }
    if (
        int(target_duration_ms or 0) > 0
        and script_duration_retry_limit > 0
        and out
        and duration_check["total_chars"] > 0
        and not duration_check["ok"]
    ):
        rewrite_audit["attempted"] = True
        rewrite_prompt = (
            user_p + "\n\n" + _build_duration_rewrite_suffix(duration_check, lang=lang)
        )
        obj2, trace2 = _run_llm(rewrite_prompt)
        out2 = _scripts_to_out(
            groups,
            _extract_scripts(obj2),
            lang=lang,
            voiceover_style=voiceover_style,
        )
        check2 = validate_script_duration(
            {"group_scripts": out2}, target_duration_ms, lang, groups=groups,
            rate_profile=rate_profile,
        )
        rewrite_audit["rewritten"] = {
            "total_chars": check2["total_chars"],
            "estimated_duration_ms": check2["estimated_duration_ms"],
            "diff_ms": check2["diff_ms"],
            "duration_status": check2["duration_status"],
            "ok": check2["ok"],
            "llm_ok": bool(trace2.get("ok")),
        }
        if (
            out2
            and check2["total_chars"] > 0
            and abs(int(check2["diff_ms"])) < abs(int(duration_check["diff_ms"]))
        ):
            out = out2
            obj = obj2
            duration_check = check2
            rewrite_audit["accepted"] = True
        trace["duration_rewrite_llm_trace"] = {
            "ok": bool(trace2.get("ok")),
            "obj_keys": trace2.get("obj_keys"),
        }
    trace["duration_rewrite"] = rewrite_audit

    llm_title_raw = str(obj.get("title") or "").strip()
    return {
        "group_scripts": out,
        "title": llm_title_raw,
        "lang": lang,
        "voiceover_style": voiceover_style,
        "duration_status": duration_check["duration_status"],
        "duration_budget_check": duration_check,
        "llm_trace": trace,
    }


__all__ = [
    "generate_script",
    "build_chars_budget",
    "build_chars_budget_for_group",
    "validate_script_duration",
    "speech_rate_profile",
    "measured_speech_rate_profile",
    "calibrate_speech_rate_profile",
    "SpeechRateProfile",
    "SPEECH_RATE_PROFILES",
    "SPEECH_RATE_PROFILES_BY_VOICE",
    "SCRIPT_CHARS_PER_SECOND",
    "SCRIPT_ESTIMATED_TTS_CHARS_PER_SECOND",
    "SCRIPT_DURATION_GAP_WARN_MS",
    "SCRIPT_CHARS_BUDGET_MIN_RATIO",
    "SCRIPT_CAPTION_MAX_CHARS",
]
