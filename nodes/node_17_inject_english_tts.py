"""node_17_inject_english_tts — 9 工具迁移 §6.3 阶段三。

Week 5 stub 节点 ``node_17_inject_english_tts_stub`` 升级为真实 TTS 调用,
改名为 ``node_17_inject_english_tts``(对照 9 工具迁移 §6.4 graph.py rename)。

行为:
1. 从 ``state["subtitle_segments_en"]`` 读英文字幕段,拼成一段文本
2. 调 ``speech_synthesize({"text": text, "voice": <动态选取>,
   "preferred_provider": "jianying", "retries": 3}, ctx)``(对照 9 工具迁移
   §6.3 step 5;2026-11-14 起 provider 默认剪映 SAMI;2026-12-21 起 voice
   不再固定,改为从 ``jy_common/jianying_tts_speakers.csv`` 动态选一条与
   上一次不同的记录,与中文配音共用同一份"上一次记录"状态)
3. 成功 → ``en_audio_path`` = 音频路径
4. 失败 → ``en_audio_path = None``、``error_log`` 追加一条,**不阻塞主链**
5. 2026-11-17 P1:``subtitle_translation_status != "real"`` 时跳过 TTS
   (``tts_issue = "translation_not_real:<status>"``)—— Mock 文本不进英文音色。

失败不写静音 WAV 占位(Week 5 stub 的行为)— 主链 ``join_before_delivery``
之后 ``en_audio_path = None`` 是合法状态,阶段六联调由人工决策是否需要补
音频。Week 6+ 真实联调时若需要占位可在调用方统一处理。

(2026-11-12 noop 治理阶段5批4:Week 4 兼容双写字段 ``en_dub_audio_path``
与审计短码 ``tts_run_id`` 因零消费者移除;``en_audio_path`` 为唯一路径字段。)

P3b(2026-11-08):成功路径把英文配音写进**英文分支草稿** —— materials.audios
的 ``en-dub-1`` 素材 + ``en_voiceover`` 标记音轨(时长 clamp 到草稿总时长)。
英文草稿缺失/不可读/时长未知时降级记 error_log,不阻塞主链;fork 早退
(``draft_dir_en_branch`` 缺失)静默跳过。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from assembly_capabilities.run_context import RunContext
from nodes._draft_io import load_draft, upsert_by_id, write_draft
from nodes._dual_draft import (
    EN_VOICEOVER_TRACK_NAME,
    en_draft_file,
    missing_en_note,
)
from nodes.node_16a_translate_and_check import STATUS_REAL
from state import WorkflowState
from video_edit_capabilities.speech_synthesize import speech_synthesize


# TTS 调用固定参数 — 9 工具迁移 §6.3 step 5 规定
# (2026-11-14:provider 默认 firered → jianying —— FireRed :8010 本机从未
# 部署,console-50cd4c6af941 交付阻断;剪映朗读音色 SAMI 为默认后端,
# firered 保留可回滚。)
_TTS_PREFERRED_PROVIDER = "jianying"
_TTS_RETRIES = 3
_TTS_DEFAULT_SPEED: float | None = None
# 2026-12-21:英文配音不再固定用 TTS_VOICE_EN / 默认"英语女王",改为和中文
# 配音共用同一套"本地音色表(jy_common/jianying_tts_speakers.csv)动态选取 +
# 防连续重复"逻辑(jy_common.jianying_tts.pick_non_repeating_speaker)。
# 中英文配音共用同一份"上一次记录"状态,且英文配音可复用中文音色记录
# (用户 2026-12-21 决策)。上面两个常量与 ``_tts_voice()`` 因此被移除。

# P3b:英文配音在英文分支草稿里的固定 id(segment/track/material)
_EN_DUB_MATERIAL_ID = "en-dub-1"
_EN_DUB_SEGMENT_ID = "segment-en-dub-1"
_EN_DUB_TRACK_ID = "track-audio-en-dub"
# 成功写轨的状态标记(status_log);其余说明走 error_log
_EN_VOICEOVER_WRITTEN_TAG = "node_17_en_voiceover_written"


def _join_segments_text(segments_en: list[dict[str, Any]]) -> str:
    """``subtitle_segments_en`` → 单段文本,用空格拼接。

    对照 9 工具迁移 §6.3 step 5:
    ``" ".join(s.get("text_en", "") for s in segments_en)``
    """
    parts: list[str] = []
    for seg in segments_en or []:
        text = str(seg.get("text_en") or "").strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def tts_fingerprint(text: str) -> str:
    """文本(+语速)的指纹,用于判断 node_17a 缓存的 synth 是否还能给 node_17 复用。

    2026-12-21:音色不再是文本的确定性函数(改为每次动态防重复选取),混入
    ``voice`` 已没有意义——指纹只负责回答"缓存的 synth 是不是还对应同一段
    文本",不负责还原"这段文本这次该配哪个音色"。
    """
    raw = f"{_TTS_DEFAULT_SPEED!r}|{text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def synthesize_english_tts(text: str) -> dict[str, Any]:
    # 2026-12-21:音色不再固定,而是和中文配音共用同一套"本地音色表动态
    # 选取 + 防连续重复"逻辑;选不出与上一次不同的记录时直接判失败,不回落
    # 旧音色(用户明确要求)。
    from jy_common.jianying_tts import (
        VoiceSelectionError,
        pick_non_repeating_speaker,
        write_last_used_speaker_id,
    )

    try:
        # 2026-12-24:英文配音显式传 lang="en",只从已验证支持英文的候选池选
        picked_speaker_id, picked_name = pick_non_repeating_speaker(lang="en")
    except VoiceSelectionError as exc:
        return {"status": "failed", "tts_issue": f"voice_selection_failed: {exc}"}

    ctx = RunContext()
    result = speech_synthesize(
        {
            "text": text,
            "voice": picked_name,
            "speed": _TTS_DEFAULT_SPEED,
            "preferred_provider": _TTS_PREFERRED_PROVIDER,
            "retries": _TTS_RETRIES,
            "lang": "en",
        },
        ctx,
    )
    if result.text.startswith("[ERROR]"):
        return {"status": "failed", "tts_issue": result.text}

    # 只有真正发起了合成请求(即使后面 duration/audio 解析失败)才提交为
    # "上一次"——选出来就不该再被下一次任务选中。
    write_last_used_speaker_id(picked_speaker_id)

    audio_path = result.data.get("audio_path")
    from storyline_capabilities.tts_runner import read_wav_duration_ms

    duration_ms = int(result.data.get("duration_ms") or 0)
    if audio_path:
        header_ms = read_wav_duration_ms(str(audio_path))
        if header_ms > 0:
            duration_ms = header_ms
    return {
        "status": "ok",
        "audio_path": audio_path,
        "duration_ms": duration_ms,
        "fingerprint": tts_fingerprint(text),
        "voice": picked_name,
        "voice_speaker_id": picked_speaker_id,
    }


def _synth_reusable(synth: object, text: str) -> bool:
    if not isinstance(synth, dict) or synth.get("status") != "ok":
        return False
    if synth.get("fingerprint") != tts_fingerprint(text):
        return False
    audio = synth.get("audio_path")
    return bool(audio) and Path(str(audio)).is_file()


def _write_en_voiceover_track(
    state: WorkflowState, audio_path: str, duration_ms: int
) -> list[str]:
    """P3b:把英文配音写进英文分支草稿(material + 音轨),返回说明列表。

    - 标记轨 ``name=EN_VOICEOVER_TRACK_NAME``(track 与 segment 同名),
      node_12 镜像按此标记保留;先移除同名旧轨,重放幂等。
    - segment 用原生 ``target_timerange``(微秒),时长 clamp 到草稿总时长。
    - 失败一律降级通过:返回的说明由调用方分流到 status_log / error_log,
      不抛异常、不阻塞主链。
    """
    notes: list[str] = []

    # fork 早退(从未走英文分支)→ 静默跳过,与 node_12 口径一致
    if not state.get("draft_dir_en_branch"):
        return notes

    en_file = en_draft_file(state)
    if en_file is None:
        notes.append(f"[node_17] {missing_en_note(state)}")
        return notes

    duration_ms = int(duration_ms or 0)
    if duration_ms <= 0:
        notes.append(
            f"[node_17] duration_ms 未知({duration_ms!r}),跳过写英文配音轨"
        )
        return notes

    try:
        en_draft = load_draft(en_file)
    except (FileNotFoundError, ValueError) as exc:
        notes.append(f"[node_17] 读取英文草稿失败,配音未写入草稿: {exc}")
        return notes

    draft_dur_us = int(en_draft.get("duration") or 0)
    duration_us = duration_ms * 1000
    if draft_dur_us > 0:
        duration_us = min(duration_us, draft_dur_us)

    # 1) audio material(id 幂等 upsert;失败/重放都不会翻倍)
    en_materials = en_draft.setdefault("materials", {})
    existing_audios = en_materials.setdefault("audios", [])
    upsert_by_id(
        existing_audios,
        {
            "id": _EN_DUB_MATERIAL_ID,
            "type": "audio",
            "name": EN_VOICEOVER_TRACK_NAME,
            "path": str(audio_path),
            "duration_ms": duration_ms,
        },
    )

    # 2) 音轨:先移除旧配音轨再追加(幂等;BGM 镜像轨由 node_12 负责)
    tracks = en_draft.setdefault("tracks", [])
    tracks[:] = [
        t for t in tracks
        if not (t.get("type") == "audio" and t.get("name") == EN_VOICEOVER_TRACK_NAME)
    ]
    tracks.append(
        {
            "type": "audio",
            "id": _EN_DUB_TRACK_ID,
            "name": EN_VOICEOVER_TRACK_NAME,
            "segments": [
                {
                    "id": _EN_DUB_SEGMENT_ID,
                    "material_id": _EN_DUB_MATERIAL_ID,
                    "name": EN_VOICEOVER_TRACK_NAME,
                    "target_timerange": {"start": 0, "duration": duration_us},
                }
            ],
        }
    )

    try:
        write_draft(en_file, en_draft, audit_node="node_17")
    except (OSError, ValueError, RuntimeError) as exc:
        # RuntimeError = 剪映在跑且严格模式拒写(JY_WRITE_FAIL_ON_JIANYING_RUNNING),
        # 与 node_12 同口径降级不崩(阶段 5 加固)。
        notes.append(f"[node_17] 英文配音写入草稿失败: {exc}")
        return notes

    notes.append(_EN_VOICEOVER_WRITTEN_TAG)
    return notes


def node_17_inject_english_tts(state: WorkflowState) -> dict:
    """LangGraph 节点(Week 6+):真实调 TTS → 写 ``en_audio_path``。

    只返回变更字段,避免 fan-in 时与其他分支并发写同一字段。失败时
    ``en_audio_path = None`` + ``error_log`` 追加一条,但不返回
    ``interrupt``,允许主链继续到 ``join_before_delivery``。

    Args:
        state: 需含 ``subtitle_segments_en``(list),其他字段为可选。

    Returns:
        dict,只含变更字段:
        - ``en_audio_path``: 合成音频路径(失败为 ``None``)
        - ``tts_issue``: 失败原因(成功为 ``None``,便于状态审计,不阻塞)
        - ``status_log`` / ``error_log``: delta-only
    """
    segments_en = list(state.get("subtitle_segments_en") or [])
    text = _join_segments_text(segments_en)

    if not text:
        # 没有可合成文本(空字幕段 / 缺字段)→ 不阻塞,直接返回 None
        # (先于翻译状态门禁:无旁白任务保持 empty_text 的 n/a 语义,不刷 error)
        return {
            "en_audio_path": None,
            "tts_issue": "empty_text: no text_en segments to synthesize",
            "status_log": ["node_17_inject_english_tts_done"],
        }

    # 2026-11-17 P1(英文字幕真实翻译,修订计划 §5.4):翻译状态门禁 ——
    # 非真实翻译(stub/failed/缺失)的文本(含 Mock "[EN] 中文")绝不送英文
    # TTS,否则"英语女王"音色会朗读中文。tts_issue 供交付 QA
    # voiceover_en(required)按既有非 empty_text 前缀判 failed 的口径阻断。
    translation_status = str(state.get("subtitle_translation_status") or "")
    if translation_status != STATUS_REAL:
        return {
            "en_audio_path": None,
            "tts_issue": f"translation_not_real:{translation_status or 'missing'}",
            "status_log": ["node_17_inject_english_tts_done"],
        }

    synth = state.get("en_tts_synth")
    if not _synth_reusable(synth, text):
        synth = synthesize_english_tts(text)
    if synth.get("status") != "ok":
        issue = synth.get("tts_issue") or "[ERROR] tts failed"
        return {
            "en_audio_path": None,
            "tts_issue": issue,
            "error_log": [f"[node_17] TTS failed: {issue}"],
            "status_log": ["node_17_inject_english_tts_done"],
        }

    audio_path = synth.get("audio_path")
    duration_ms = int(synth.get("duration_ms") or 0)

    # P3b:把配音写进英文分支草稿(降级不阻塞,说明分流 status_log/error_log)
    status_log = ["node_17_inject_english_tts_done"]
    error_log: list[str] = []
    for note in _write_en_voiceover_track(
        state, str(audio_path or ""), duration_ms
    ):
        if note == _EN_VOICEOVER_WRITTEN_TAG:
            status_log.append(note)
        else:
            error_log.append(note)

    return {
        "en_audio_path": audio_path,
        "tts_issue": None,
        "status_log": status_log,
        **({"error_log": error_log} if error_log else {}),
    }
