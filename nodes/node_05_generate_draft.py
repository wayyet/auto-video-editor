"""节点 5:generate_initial_jianying_draft — Phase 2 mapper 接入版。

行为升级(对照 plan §O5 / §5 Phase 2):
- 用 :func:`storyline.mapper.canonical_to_draft` 替换旧
  ``_build_draft_content(shot_plan, video_path)``。
- 输入优先级:
    1. ``state["storyline_plan"]``(来自 ``storyline_join`` 反序列化时间线产物)→ mapper
    2. ``state["shot_plan"]``(旧 checkpoint / 测试兜底)→ 旧 ``_build_draft_content`` 兜底
- 原子写入 ``draft_content.json`` + ``draft_info.json`` 双写(Week 5 起走
  :func:`draft_ops.atomic_writer.safe_write_draft`,剪映 5.9+ 需要二者一致)。
- 写完回填 ``manifest.draft_path``(幂等键下一次直接命中)。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import config
from config import (
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    JIANYING_VERSION,
    WORKFLOW_ENV,
    storyline_outputs_root,
)
from assembly_capabilities.influence_trace import (
    add_contribution,
    canonical_json_sha256,
    load_or_create_trace,
    save_trace,
)
from assembly_capabilities.run_context import RunContext
from draft_ops.atomic_writer import safe_write_draft
from draft_ops.encryption_detector import DraftStatus, detect_draft_encryption
from draft_ops.jianying_registry import compute_draft_duration_us
from draft_ops.version_strategy import resolve_strategy
from state import WorkflowState
from storyline.contract import CanonicalTimeline, ContractInvalid
from storyline.mapper import canonical_to_draft
from storyline.native_draft import storyline_to_native, write_sidecar
from storyline.output_isolation import (
    OutputJobPaths,
    build_manifest,
    compute_idempotency_key,
    compute_input_sha256,
    is_idempotent_hit,
    load_manifest,
    write_manifest,
)
from video_edit_capabilities.media_operation import video_basic_operation
from video_edit_capabilities.render import probe_display_size, probe_video_dimensions
from nodes.storyline._common import (
    PLAN_SOURCE_FINAL,
    PLAN_SOURCE_FINAL_INVALID,
    effective_canonical_plan,
    resolve_video_input_paths,
)


def generate_initial_jianying_draft(
    state: WorkflowState,
    draft_dir: Path,
    *,
    encrypt_detector=detect_draft_encryption,
    writer=safe_write_draft,
) -> dict:
    """生成剪映初始草稿文件(Phase 2 接入 Canonical Timeline mapper)。

    Args:
        state: 当前工作流状态(优先 ``storyline_plan``;fallback 到 ``shot_plan``)。
        draft_dir: 剪映草稿目录(含或待生成 draft_content.json / draft_info.json)。
        encrypt_detector: 可注入的加密检测函数,默认 detect_draft_encryption。
        writer: 可注入的写入函数(Week 5 起签名 ``(draft_dir, content)``),
            默认 :func:`draft_ops.atomic_writer.safe_write_draft`(剪映 5.9+ 双写)。
    """
    errors = list(state.get("error_log", []) or [])

    # 1. 加密检测
    status = encrypt_detector(draft_dir)
    if status == DraftStatus.ENCRYPTED:
        errors.append(
            "[node_05] 检测到已加密草稿,中止写入,需人工核查剪映版本"
        )
        return {
            **state,
            "draft_path": None,
            "draft_encryption_status": status.value,
            "error_log": errors,
        }

    # 2. 策略选择
    strategy = resolve_strategy(jianying_version=JIANYING_VERSION)

    # 3. P1-7 计划选择:assembly_final_plan(经 QC 的最终批准计划)优先,
    #    回落 storyline_plan(join 产出)→ shot_plan(旧 Mock 兜底)。
    #    文件是权威(路径 + sha 双重校验),state 内联 dict 仅为监控镜像。
    storyline_plan_raw = state.get("storyline_plan")
    plan, plan_source, plan_notes = effective_canonical_plan(state)
    if plan_source == PLAN_SOURCE_FINAL_INVALID:
        # fail-closed(计划文档用例 E):最终计划已提交却文件损坏/sha 漂移/被删,
        # 绝不能静默回退旧计划生成一份"审计链断裂"的草稿 —— 终止运行,
        # 经 node.failed 把原因透出到监控(与空 clips fail-closed 纪律一致)。
        raise ContractInvalid(
            "[node_05] assembly_final_plan 不可用(已提交但损坏/sha 漂移/缺失): "
            + "; ".join(plan_notes)
        )
    if plan_source == PLAN_SOURCE_FINAL:
        # 基线漂移守卫:final plan 建立在 discover 记录的 base sha 上;
        # patch 若被套到另一个 storyline_plan 上属于旧补丁新计划,拒绝应用。
        base_sha = state.get("assembly_base_plan_sha256")
        if base_sha and isinstance(storyline_plan_raw, dict):
            actual_base = canonical_json_sha256(storyline_plan_raw)
            if actual_base != str(base_sha):
                raise ContractInvalid(
                    "[node_05] storyline_plan 基线漂移:final plan 绑定的 "
                    f"base sha={base_sha},当前 storyline_plan sha={actual_base};"
                    "拒绝套用旧候选生成草稿"
                )
        storyline_plan = plan
        plan_from_final = True
    else:
        storyline_plan = storyline_plan_raw
        plan_from_final = False
    for _note in plan_notes:
        errors.append(f"[node_05] {_note}")
    shot_plan = state.get("shot_plan")
    video_path = state.get("video_input_path") or ""
    job_id = state.get("session_id")
    # 全部源视频(多视频导入)。单视频时 == [video_input_path]。
    source_paths = resolve_video_input_paths(state)

    # 3a. 阶段五(§6.5)素材宽高比归一化:比例不一致先裁切,再进草稿。
    # ``video_path`` 保持原样(manifest / 幂等键记的是**输入**素材),
    # 草稿 materials 用归一化后的 ``draft_video_path``。
    #
    # 多视频(2026-11-11 阶段2 R3 修复):
    # - **legacy 路径**(shot_plan 兜底):逐视频归一化,shots 轮转分配到各源。
    # - **canonical 路径**(storyline_plan):素材引用在 timeline 的
    #   ``source_media`` 里 —— 按 media 逐一归一化后把产物 file_uri **回写**
    #   进 canonical 计划再构建草稿(此前只归一化 video_input_path,产物从不
    #   进入 timeline 引用,草稿 materials 仍指向原始素材)。clip 的
    #   ``source_media_id`` 不变;同一素材多处引用复用同一产物;9:16 源在
    #   _normalize_source_video 内零转码放行。
    draft_video_paths: list[str] = []
    normalize_notes: list[str] = []
    if storyline_plan:
        canonical_uri_map = _normalized_media_map_for_plan(
            storyline_plan, job_id=job_id, errors=errors
        )
        if canonical_uri_map:
            storyline_plan, replaced = _apply_normalized_media_map(
                storyline_plan, canonical_uri_map
            )
            normalize_notes.append(
                f"node_05.normalize_canonical:{replaced} 个 source_media 已指向归一化产物"
            )
    else:
        for src in source_paths:
            dp, _np, errs = _normalize_source_video(src, job_id=job_id)
            draft_video_paths.append(dp)
            errors.extend(errs)
    draft_video_path = draft_video_paths[0] if draft_video_paths else video_path

    try:
        if storyline_plan:
            draft_content = _build_from_canonical(storyline_plan)
        elif shot_plan:
            draft_content = _build_draft_content_legacy(
                shot_plan=shot_plan, video_path=draft_video_paths or draft_video_path
            )
        else:
            # 两个都空:写空草稿(materials.audios 留空,tracks 给占位空)
            draft_content = {
                "canvas_config": {"width": CANVAS_WIDTH, "height": CANVAS_HEIGHT},
                "materials": {"videos": [], "audios": [], "texts": []},
                "tracks": [],
            }
    except (ContractInvalid, ValueError) as e:
        errors.append(f"[node_05] canonical plan invalid: {e!r}")
        # mapper 失败:走早退,不污染 draft_content.json
        return {
            **state,
            "draft_path": None,
            "draft_encryption_status": status.value,
            "draft_version_strategy": strategy.value,
            "error_log": errors,
        }

    # 3a-2. 空 storyline fail-closed(2026-11-07 实机回归):切镜 0 镜头时
    # canonical plan 本身合法(Pydantic 可过)但 clips=0,旧行为会发布空草稿
    # (历史:曾挂关卡①,人工面对一张 00:00 空时间轴的"调整镜头顺序"死局;
    # 2026-11-20 关卡①改条件挂起后空草稿会**自动通过**①,这道闸成为唯一
    # 拦截点,更不可撤)。直接终止运行,经 node.failed 把原因透出到监控
    # (与 7860 fail-closed 纪律一致;qa_gate 对空 plan 的放行是 plan §4.2
    # 既有设计,不在此翻转)。
    if storyline_plan and not storyline_plan.get("clips"):
        raise ContractInvalid(
            "[node_05] storyline 时间轴为空(clips=0,典型原因:切镜无产出,"
            "见 storyline/split_shots.json),拒绝发布空草稿",
        )

    # 3b. 原生转换(2026-11-07 剪映导入修复):三路产物统一转剪映原生 schema
    # (mapper 4 键格式首页可列但双击必失败);转换失败降级保留 storyline 格式,
    # 发布链(draft_publisher)会对旧格式再做一次转换兜底。
    native_sidecar: dict | None = None
    try:
        draft_content, native_sidecar = storyline_to_native(draft_content)
    except Exception as exc:  # noqa: BLE001 — 转换是增强路径,失败不阻断草稿生成
        native_sidecar = None
        errors.append(f"[node_05] 原生草稿转换失败,保留 storyline 格式: {exc!r}")

    # 3c. 云音乐自动铺轨(20261114 修订执行计划 阶段5):原生转换成功后、写盘前
    # 注入 storyline_bgm_selection 选定的剪映云音乐 BGM —— BGM 随本次原子双写
    # 落盘,发布副本(publish_draft copytree)自动携带,不走旁路草稿。守卫链:
    #   - ``config.JY_AUTO_BGM`` 开关(默认开;设 0 紧急回退关卡②人工补轨);
    #   - 原生转换成功(native_sidecar 非空):转换失败时 draft 仍是 mapper 旧
    #     格式,注入会把原生 materials.audios/track 结构混进旧 schema —— 明确
    #     跳过(修订 §1.5 禁混写;失败原因已由 3b 记录);
    #   - selection 带 ``music_id``(云音乐模式):旧 selection / 未选曲任务
    #     行为不变,照旧走 node_12 关卡②人工添加。
    # helper(阶段4 ``nodes/_auto_bgm``)事务式:任何失败原 draft 零污染,
    # 错误写 error_log 继续运行,node_12 检测到 BGM 缺失会挂起人工补充。
    auto_bgm_notes: list[str] = []
    if config.JY_AUTO_BGM and native_sidecar is not None:
        bgm_selection = state.get("storyline_bgm_selection") or {}
        if str((bgm_selection or {}).get("music_id") or "").strip():
            try:
                from jy_common.jianying_music_library import load_jianying_music_library
                from nodes._auto_bgm import apply_auto_bgm_track

                music_id = str(bgm_selection["music_id"]).strip()
                # 曲库条目按 music_id 现查(loader 按 (路径,mtime_ns) 缓存,重复调用廉价);
                # 条目缺失(未 harvest/缓存被清)时 entry=None,helper 内 fail-closed 报错。
                library_entry = next(
                    (
                        e
                        for e in (load_jianying_music_library().get("library") or [])
                        if e.get("music_id") == music_id
                    ),
                    None,
                )
                bgm_result = apply_auto_bgm_track(
                    draft=draft_content,
                    selection=bgm_selection,
                    library_entry=library_entry,
                    job_id=str(job_id or ""),
                )
            except Exception as exc:  # noqa: BLE001 — 铺轨失败不阻断草稿生成
                bgm_result = {
                    "applied": False,
                    "status_notes": [],
                    "errors": [f"自动铺轨异常(不阻断): {exc!r}"],
                }
            if bgm_result.get("applied") and isinstance(bgm_result.get("draft"), dict):
                draft_content = bgm_result["draft"]
            auto_bgm_notes = list(bgm_result.get("status_notes") or [])
            for note in bgm_result.get("errors") or []:
                errors.append(f"[node_05] {note}")

    # 4. 原子双写(content + info,Week 5 新增 — 剪映 5.9+ 期望二者一致)
    draft_dir = Path(draft_dir)
    draft_dir.mkdir(parents=True, exist_ok=True)
    write_result = writer(draft_dir, draft_content)
    # writer 返回值可能是 dict(safe_write_draft)或 None(legacy atomic_write_draft),
    # 兼容两种形态。
    # 阶段 6b:初建草稿也进 draft_mutations 审计(记录 created 形态,
    # sha_before=None;测试注入 writer 时同样生效,审计失败降级不阻断)。
    try:
        from draft_ops.draft_lock import hash_draft_files
        from nodes._draft_io import append_draft_mutation, build_draft_mutation_record

        append_draft_mutation(
            draft_dir,
            build_draft_mutation_record(
                "node_05",
                draft_dir / "draft_content.json",
                None,
                draft_content,
                sha_before=None,
                sha_after=hash_draft_files(draft_dir / "draft_content.json"),
                status="created",
            ),
        )
    except Exception:  # noqa: BLE001 — 审计绝不阻断草稿生成
        pass
    log_tags = list(state.get("status_log", []) or [])
    log_tags.extend(normalize_notes)
    log_tags.extend(auto_bgm_notes)
    # P1-7:草稿计划来源可观测(final plan 被明确消费 / 回退原始计划)
    log_tags.append(
        "draft_from_assembly_final_plan" if plan_from_final else "draft_from_storyline_plan"
    )
    if isinstance(write_result, dict) and write_result.get("jianying_running"):
        log_tags.append("[node_05] 剪映进程在跑,写入仍继续(告警不阻断)")
    draft_file = draft_dir / "draft_content.json"
    if native_sidecar is not None:
        # 私有元数据(storyline_meta/shot 映射/未落盘 BGM 占位)随目录存活,
        # 发布 copytree 自动携带(剪映忽略未知文件)
        try:
            write_sidecar(draft_dir, native_sidecar)
            # 阶段 1(2026-11-09 效果缺失修复):丢弃必须有痕 —— 原生转换把无法
            # 落地的数据(text 轨/unresolved 音频引用)写进 sidecar,这里同步把
            # 计数透出到 status_log,避免"产物看着成功、数据其实被丢"。
            dropped = native_sidecar.get("dropped") or {}
            if dropped:
                dropped_count = sum(
                    len(v) if isinstance(v, (list, dict)) else 1 for v in dropped.values()
                )
                names = ", ".join(sorted(str(k) for k in dropped))
                log_tags.append(
                    f"[node_05] 原生转换丢弃 {dropped_count} 项({names}),"
                    "详见 drafts/autovideo_storyline_source.json"
                )
        except Exception as exc:  # noqa: BLE001 — sidecar 失败不阻断草稿
            errors.append(f"[node_05] sidecar 写入失败(不阻断): {exc!r}")
    _emit_monitor_event(
        "draft.generated", detail={"draft_dir": str(draft_dir)}
    )

    # 4a. 阶段 1(人工关卡与剪映草稿导入):staging → 剪映草稿库发布注册。
    # 计划 §8 阶段 1:发布成功后正式草稿路径回填 state.draft_path,并把
    # _draft_dir_override 指到正式目录 —— 后续节点、snapshot②、英文分支 fork
    # 全部跟随同一份权威草稿。发布失败**降级不阻断**(error_log 记录,继续用
    # staging 草稿,与仓库"环境级失败降级纪律"一致)。
    published_dir: str | None = None
    publish_error: str | None = None
    if config.JY_DRAFT_PUBLISH_ENABLED and job_id:
        try:
            from draft_ops.draft_publisher import publish_draft

            publish_result = publish_draft(
                draft_dir,
                thread_id=str(job_id),
                duration_us=compute_draft_duration_us(draft_content),
            )
            published_dir = str(publish_result["published_dir"])
            draft_file = Path(publish_result["draft_content_path"])
            log_tags.append(f"draft.published:{published_dir}")
            _emit_monitor_event(
                "draft.published",
                detail={
                    "source": str(draft_dir),
                    "target": published_dir,
                    "duration_us": publish_result.get("duration_us"),
                    "reused": bool(publish_result.get("reused")),
                },
            )
        except Exception as exc:  # noqa: BLE001 — 发布是增强路径,任何失败都降级
            publish_error = repr(exc)
            errors.append(f"[node_05] 草稿发布失败,继续使用 staging 草稿: {exc}")
            log_tags.append(f"draft.publish_failed:{publish_error[:200]}")
            _emit_monitor_event(
                "draft.publish_failed", detail={"reason": publish_error[:200]}
            )

    # 4a-2. 第19期 P0-3:草稿最终时长不变量(发布前 staging + 发布后只读回读)。
    # 独立 QA 产物 drafts/draft_duration_invariant.json;偏差不在此阻断(由
    # QA gate / 交付 QA 依统一策略裁决),但必须留痕、可供人工核对具体差值。
    try:
        from draft_ops.duration_invariant import (
            evaluate_state_duration_invariant,
            write_duration_invariant_artifact,
        )

        job_key = str(job_id or "").strip()
        inv_root = storyline_outputs_root() / job_key / "drafts" if job_key else None
        inv_path = inv_root / "draft_duration_invariant.json" if inv_root else None
        staging_draft_file = draft_dir / "draft_content.json"
        staging_inv = evaluate_state_duration_invariant(
            state,
            {"zh": draft_content},
            draft_paths={"zh": str(staging_draft_file)},
        )
        staging_inv["phase"] = "staging"
        published_inv: dict | None = None
        if published_dir is not None:
            try:
                published_content = json.loads(draft_file.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                published_content = None
                errors.append(f"[node_05] 发布后草稿回读失败(不阻断): {exc!r}")
            if isinstance(published_content, dict):
                published_inv = evaluate_state_duration_invariant(
                    state,
                    {"zh": published_content},
                    draft_paths={"zh": str(draft_file)},
                )
                published_inv["phase"] = "published_readback"
                if published_inv.get("duration_status") != staging_inv.get(
                    "duration_status"
                ) or published_inv.get("actual_duration_ms") != staging_inv.get(
                    "actual_duration_ms"
                ):
                    log_tags.append(
                        "draft.duration_readback_mismatch:"
                        f"staging={staging_inv.get('actual_duration_ms')}ms:"
                        f"published={published_inv.get('actual_duration_ms')}ms"
                    )
        final_inv = published_inv or staging_inv
        if inv_path is not None:
            write_duration_invariant_artifact(
                inv_path,
                {
                    "schema_version": 1,
                    "phase": final_inv.get("phase"),
                    "target_duration_ms": final_inv.get("target_duration_ms"),
                    "target_explicit": final_inv.get("target_explicit"),
                    "tolerance_ms": final_inv.get("tolerance_ms"),
                    "final": final_inv,
                    "staging": staging_inv,
                    "published": published_inv,
                },
            )
            # 第19期 P1-4 / §7.2:运行构建指纹落盘(run artifact 与启动日志/
            # PID 记录回显同一 expectedFp;未经过 start_production 时为空)。
            write_duration_invariant_artifact(
                inv_root / "runtime_build_fingerprint.json",
                {
                    "schema_version": 1,
                    "runtime_build_fingerprint": os.environ.get(
                        "AVE_RUNTIME_BUILD_FINGERPRINT"
                    ),
                    "config_fingerprint": os.environ.get(
                        "AVE_RUNTIME_BUILD_FINGERPRINT"
                    ),
                    "git_sha": os.environ.get("AVE_GIT_SHA"),
                    "git_dirty": os.environ.get("AVE_GIT_DIRTY"),
                    "code_fingerprint": os.environ.get("AVE_CODE_FINGERPRINT"),
                    "platform_chain": {
                        "engine": os.environ.get("STORYLINE_WEB_TOPIC_ENGINE"),
                        "primary": os.environ.get("STORYLINE_WEB_TOPIC_MC_PLATFORM")
                        or "xhs",
                        "fallback": os.environ.get(
                            "STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS"
                        ),
                        "fallback_source": os.environ.get(
                            "AVE_WEB_TOPIC_FALLBACK_SOURCE"
                        ),
                    },
                    "login_gate_platforms": os.environ.get(
                        "STORYLINE_LOGIN_GATE_PLATFORMS"
                    ),
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "captured_by": "node_05_generate_draft",
                },
            )
        log_tags.append(
            "draft.duration_invariant:"
            f"{final_inv.get('duration_status')}:"
            f"actual_ms={final_inv.get('actual_duration_ms')}:"
            f"target_ms={final_inv.get('target_duration_ms')}:"
            f"tolerance_ms={final_inv.get('tolerance_ms')}"
        )
        if bool(final_inv.get("target_explicit")) and final_inv.get(
            "duration_status"
        ) not in ("within_tolerance", "unknown"):
            log_tags.append(
                "draft.duration_unreachable:"
                f"{final_inv.get('duration_status')}:"
                f"actual_ms={final_inv.get('actual_duration_ms')}:"
                f"target_ms={final_inv.get('target_duration_ms')}"
            )
    except Exception as exc:  # noqa: BLE001 — 审计绝不阻断草稿生成
        errors.append(f"[node_05] 草稿时长不变量计算失败(不阻断): {exc!r}")

    # 4b. P1-7:消费最终计划后回写影响链(mapped_draft_sha256 + consumer
    # contribution;审计性,任何失败不阻断)
    _record_final_plan_consumption(
        state, plan_source=plan_source, draft_file=draft_file, errors=errors
    )

    # 5. 回填 manifest.draft_path(Phase 2 幂等键)
    if job_id:
        paths = OutputJobPaths.for_job(job_id=str(job_id), root=storyline_outputs_root())
        paths.ensure()
        manifest = load_manifest(paths) or build_manifest(
            job_id=str(job_id),
            video_path=str(video_path),
            config_snapshot={
                "WORKFLOW_ENV": WORKFLOW_ENV,
                "CANVAS_WIDTH": CANVAS_WIDTH,
                "CANVAS_HEIGHT": CANVAS_HEIGHT,
                "JIANYING_VERSION": JIANYING_VERSION,
                # P1-7:消费最终计划时把 final sha 记进幂等键快照,使
                # "原 plan 草稿"与"final plan 草稿"可审计区分(QC 关时缺省,
                # 键语义不变)
                **(
                    {
                        "ASSEMBLY_FINAL_PLAN_SHA256": str(
                            state.get("assembly_final_plan_sha256") or ""
                        )
                    }
                    if plan_from_final
                    else {}
                ),
            },
            storyline_session_id=state.get("storyline_session_id"),
            storyline_artifact_ids=[
                a.get("artifact_id", "") for a in (state.get("storyline_artifacts") or [])
            ],
            draft_path=str(draft_file),
        )
        manifest.draft_path = str(draft_file)
        # 重新算幂等键(因为 draft_path 进入 candidates)
        manifest.idempotency_key = compute_idempotency_key(
            job_id=str(job_id),
            input_sha256=manifest.input_sha256,
            config_sha256=manifest.config_sha256,
        )
        write_manifest(paths, manifest)

    out: dict = {
        **state,
        "draft_path": str(draft_file),
        "draft_encryption_status": status.value,
        "draft_version_strategy": strategy.value,
        "error_log": errors,
        # delta 语义:state.status_log 是 _append_unique reducer,这里带的既有
        # 条目会被去重(修复了改动前"剪映在跑"告警拼了 log 却从不返回的丢失问题)
        "status_log": log_tags,
    }
    if published_dir is not None:
        # 后续节点经 resolve_draft_dir 读 override → 全链路改写正式草稿
        # (2026-11-12 阶段5批3:draft_published_dir/draft_publish_error 审计
        # 重复字段移除 —— 真实延续机制是 _draft_dir_override,发布失败原因在
        # error_log + draft.publish_failed 事件里)
        out["_draft_dir_override"] = published_dir
    return out


def _emit_monitor_event(event: str, *, detail: dict | None = None) -> None:
    """经 LangGraph custom stream 上报节点级观测事件(runner 归一为 node.progress)。

    图运行时外调用 ``get_stream_writer()`` 会 RuntimeError —— 观测事件绝不影响
    主流程,任何异常吞掉即可。
    """
    try:
        from langgraph.config import get_stream_writer

        writer = get_stream_writer()
        if callable(writer):
            writer(
                {
                    "monitor_event": "progress",
                    "node_id": "generate_draft",
                    "detail": {"event": event, **(detail or {})},
                }
            )
    except Exception:  # noqa: BLE001 — 观测通道失败不阻断工作流
        pass


def _record_final_plan_consumption(
    state: WorkflowState,
    *,
    plan_source: str,
    draft_file: Path,
    errors: list[str],
) -> None:
    """P1-7:消费最终计划生成正式草稿后,回写影响链(审计性,绝不阻断)。

    - ``mapped_draft_sha256`` = 最终 draft_content.json 的字节 sha256
      (发布成功后为发布副本路径,与 state.draft_path 同源);
    - generate_draft 以 consumer 身份追加 contribution(幂等,resume 重跑不重复);
    - trace 缺失/base sha 缺失只记 error_log,不影响草稿。
    """
    if plan_source != PLAN_SOURCE_FINAL:
        return
    trace_path = state.get("assembly_influence_trace_path")
    base_sha = state.get("assembly_base_plan_sha256")
    if not trace_path or not base_sha:
        errors.append("[node_05] assembly 影响链缺失,influence trace 未回写")
        return
    try:
        trace = load_or_create_trace(str(trace_path), str(base_sha))
        digest = hashlib.sha256(Path(draft_file).read_bytes()).hexdigest()
        trace["mapped_draft_sha256"] = digest
        existing = {
            (c.get("node_id"), c.get("artifact"))
            for c in trace.get("node_contributions") or []
            if isinstance(c, dict)
        }
        if ("generate_draft", "draft_content.json") not in existing:
            add_contribution(
                trace,
                node_id="generate_draft",
                artifact="draft_content.json",
                consumed_by=["node_06_human_reorder"],
                extra={"plan_source": plan_source},
            )
        save_trace(trace_path, trace)
    except Exception as exc:  # noqa: BLE001 — 审计回写绝不阻断草稿生成
        errors.append(f"[node_05] influence trace 回写失败(不阻断): {exc!r}")


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------
def _normalize_source_video(
    video_path: str, *, job_id: str | None = None
) -> tuple[str, str | None, list[str]]:
    """把源素材居中裁切到草稿画布比例。

    阶段五(9 工具迁移计划 §6.5):混剪素材宽高比不一致时(横屏素材直接进竖屏
    草稿),剪映会按画布拉伸,画面明显变形。这里先用 ``video_basic_operation``
    的 ``crop`` 子操作**居中裁切**到 CANVAS 比例 —— 宁可切掉两侧画面,
    也不让主体被拉长(混剪素材宁可裁不宁拉)。

    返回 ``(草稿用素材路径, 归一化产物路径或 None, 错误日志列表)``:

    - 开关关闭 / 文件不存在(合成路径、远程 URL、测试占位)→ 原样返回,零开销
    - 比例已在容差内 → 原样返回,``None``
    - 任何失败(ffmpeg 缺失、ffprobe 失败、裁切报错)→ 退回原路径 + 写错误日志,
      **不阻断草稿生成**(计划 §5.4 环境级失败降级纪律)

    2026-11-11 模糊修复阶段2(设计文档 §4.3):探测与 crop 坐标统一使用
    **显示口径**(``probe_display_size``,方案 A —— ffmpeg 自动旋转,所有
    几何量按解码后显示方向计算,产物方向烘焙进像素、rotation 元数据清零),
    禁止"尺寸按未旋转帧计算、滤镜按已旋转帧执行"的混合口径。裁切成功后对
    产物复检(方向/尺寸),复检不符降级回原素材并标记
    ``MEDIA_NORMALIZATION_FAILED``。
    """
    if not video_path or not config.DRAFT_SOURCE_NORMALIZE_ENABLED:
        return video_path, None, []

    source = Path(video_path)
    if not source.is_file():
        return video_path, None, []

    try:
        width, height = probe_display_size(source)
    except Exception as exc:
        return video_path, None, [f"[node_05] 素材归一化跳过:探测分辨率失败({exc})"]

    if width <= 0 or height <= 0:
        return video_path, None, [f"[node_05] 素材归一化跳过:非法分辨率 {width}x{height}"]

    canvas_ratio = CANVAS_WIDTH / CANVAS_HEIGHT
    src_ratio = width / height
    if abs(src_ratio / canvas_ratio - 1.0) <= config.DRAFT_SOURCE_ASPECT_TOLERANCE:
        # 比例已对齐(容差内):零开销放行(9:16 竖屏源不重复转码)
        return video_path, None, []

    # 居中取最大画布比例区域:太宽切左右,太高切上下(显示尺寸空间)
    if src_ratio > canvas_ratio:
        crop_h = height
        crop_w = int(round(height * canvas_ratio))
    else:
        crop_w = width
        crop_h = int(round(width / canvas_ratio))
    # libx264 + yuv420p 要求偶数边
    crop_w -= crop_w % 2
    crop_h -= crop_h % 2
    crop_x = max(0, (width - crop_w) // 2)
    crop_y = max(0, (height - crop_h) // 2)

    out_root = storyline_outputs_root() / (str(job_id) if job_id else "unknown")
    output_path = out_root / "normalized_sources" / f"{source.stem}_{crop_w}x{crop_h}.mp4"

    ctx = RunContext(session_kind="pipeline")
    result = video_basic_operation(
        {
            "operation": "crop",
            "input_path": str(source),
            "width": crop_w,
            "height": crop_h,
            "x": crop_x,
            "y": crop_y,
            "output_path": str(output_path),
        },
        ctx,
    )
    if result.text.startswith("[ERROR]"):
        return video_path, None, [f"[node_05] 素材归一化失败,沿用原素材: {result.text}"]

    status, detail = _reprobe_normalized_product(output_path, crop_w, crop_h)
    if status == "ok":
        return str(output_path), str(output_path), []
    if status == "skip":
        # 复检通道不可用(缺 ffprobe / 合成占位):裁切工具本身已报成功,
        # 保留产物但把"未复检"留痕,让 QA 与操作员知道该素材未过复检。
        return str(output_path), str(output_path), [f"[node_05] {detail}"]
    return video_path, None, [f"[node_05] {detail}(MEDIA_NORMALIZATION_FAILED),沿用原素材"]


def _reprobe_normalized_product(
    output_path: Path, expected_w: int, expected_h: int
) -> tuple[str, str]:
    """归一化产物复检(方案 A)。返回 ``(status, detail)``:

    - ``"ok"``:显示尺寸与裁切框一致且无旋转元数据(方向已烘焙);
    - ``"skip"``:探测本身不可用(缺 ffprobe / 合成占位文件),detail 为留痕文案;
    - ``"mismatch"``:实际尺寸/方向与预期不符,detail 为问题说明 —— 引用该产物
      进草稿只会复现方向/比例问题,调用方应降级回原素材。
    """
    try:
        dims = probe_video_dimensions(output_path)
    except Exception as exc:  # noqa: BLE001 — 复检是增强校验,通道缺失不判死产物
        return "skip", f"归一化产物复检未执行(探测失败:{exc}),保留裁切产物"
    if dims.rotation_degrees != 0:
        return (
            "mismatch",
            f"归一化产物复检不符:rotation={dims.rotation_degrees}(方案 A 要求已烘焙/清零)",
        )
    if (dims.display_width, dims.display_height) != (expected_w, expected_h):
        return (
            "mismatch",
            f"归一化产物复检不符:期望 {expected_w}x{expected_h},"
            f"实际 {dims.display_width}x{dims.display_height}",
        )
    return "ok", ""


def _normalized_media_map_for_plan(
    storyline_plan: dict, *, job_id: str | None, errors: list[str]
) -> dict[str, str]:
    """canonical 计划全部 ``source_media`` → ``{原 file_uri: 归一化 file_uri}``。

    2026-11-11 阶段2(R3 修复):此前 canonical 分支只归一化 ``video_input_path``,
    产物从不进入 timeline 引用。现在逐 media 归一化;同一路径多处引用只归一化
    一次(产物复用);9:16 等已符合画布比例的源零转码、URI 保持原样。
    """
    from storyline.mapper import _path_to_file_uri, file_uri_to_path

    uri_map: dict[str, str] = {}
    seen_paths: set[str] = set()
    for media in storyline_plan.get("source_media") or []:
        if not isinstance(media, dict):
            continue
        uri = str(media.get("file_uri") or "")
        if not uri.startswith("file:///") or uri in uri_map:
            continue
        try:
            path = file_uri_to_path(uri)
        except ValueError:
            continue
        if path in seen_paths:
            continue
        seen_paths.add(path)
        draft_path, normalized, errs = _normalize_source_video(path, job_id=job_id)
        errors.extend(errs)
        if normalized:
            uri_map[uri] = _path_to_file_uri(draft_path)
    return uri_map


def _apply_normalized_media_map(
    storyline_plan: dict, uri_map: dict[str, str]
) -> tuple[dict, int]:
    """把归一化产物 file_uri 回写进 canonical 计划(**深拷贝**,不改原 state)。

    只替换 ``source_media[*].file_uri``;clip 的 ``source_media_id`` 与源/目标
    时间区间原样保留 —— mapper 据此产出指向归一化产物的 materials。返回
    ``(新 plan, 替换条数)``。
    """
    import copy

    plan = copy.deepcopy(storyline_plan)
    replaced = 0
    for media in plan.get("source_media") or []:
        if not isinstance(media, dict):
            continue
        uri = str(media.get("file_uri") or "")
        if uri in uri_map:
            media["file_uri"] = uri_map[uri]
            replaced += 1
    return plan, replaced


def _build_from_canonical(storyline_plan: dict) -> dict:
    """``state['storyline_plan']`` → draft_content.json dict(走 mapper)。

    Phase 2 必跑 Pydantic 校验;失败抛 :class:`ContractInvalid` 让 node 早退。
    """
    # CanonicalTimeline.model_validate 会跑不变量校验(单调用,慢路径)
    canonical = CanonicalTimeline.model_validate(storyline_plan)
    return canonical_to_draft(canonical)


def _build_draft_content_legacy(
    shot_plan: dict, video_path: str | list[str]
) -> dict:
    """旧 ``_build_draft_content`` 行为保留(shot_plan Mock fallback 用)。

    ``video_path`` 可传单个路径(旧行为)或多个路径(多视频:shots 轮转分配)。
    """
    return {
        "canvas_config": {"width": CANVAS_WIDTH, "height": CANVAS_HEIGHT},
        "materials": {"videos": _shot_plan_to_materials(shot_plan, video_path)},
        "tracks": _init_empty_tracks(),
    }


# 向后兼容别名:既有测试 ``test_node_05_generate_draft.py`` 仍以
# ``_build_draft_content`` 名字引用该函数,沿用即可。
_build_draft_content = _build_draft_content_legacy


def _shot_plan_to_materials(
    shot_plan: dict, video_path: str | list[str]
) -> list[dict]:
    """最小可用版:把每个 shot 的 video_ref 转为一个 material 条目。

    单路径:所有 shot 都用该路径(与改动前一致)。
    多路径:shot 按顺序轮转分配到各源视频(每个源都至少进成片)。
    """
    shots = shot_plan.get("shots", []) if isinstance(shot_plan, dict) else []
    if isinstance(video_path, str):
        paths = [video_path]
    else:
        paths = [str(p) for p in (video_path or []) if str(p or "").strip()]
    if not paths:
        paths = [""]
    materials: list[dict] = []
    for idx, shot in enumerate(shots):
        materials.append(
            {
                "id": f"video-{idx + 1}",
                "type": "video",
                "path": paths[idx % len(paths)],
                "shot_id": shot.get("id") if isinstance(shot, dict) else None,
                "start_s": shot.get("start_s") if isinstance(shot, dict) else None,
                "end_s": shot.get("end_s") if isinstance(shot, dict) else None,
            }
        )
    return materials


def _init_empty_tracks() -> list[dict]:
    """最小可用版:返回空轨道结构,片段填充留给后续周次(步骤 7 变速节点等)。"""
    return []


__all__ = ["generate_initial_jianying_draft"]