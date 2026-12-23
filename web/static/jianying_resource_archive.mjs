// 第18期:当前草稿资源归档(纯逻辑模块,无浏览器全局对象与网络依赖)
// 语义:显式把当前草稿引用的花字/动画资源包归档到项目 resource/ 目录;
// 只读草稿、不修改草稿 JSON、不自动授予 verified、不调用剪映客户端。

export const JIANYING_ARCHIVE_POLL_MS = 1200;

export const ARCHIVE_PHASE = Object.freeze({
  IDLE: "idle",
  STARTING: "starting",
  SYNCING: "syncing",
  SUCCESS: "success",
  PARTIAL: "partial",
  ERROR: "error",
});

export const ARCHIVE_STATUS_LABELS = Object.freeze({
  completed: "已完成",
  completed_with_warnings: "部分成功",
  failed: "失败",
  queued: "排队中",
  running: "归档中",
});

export const ARCHIVE_HINT_TEXT =
  "点击顶部「归档当前草稿资源」把当前草稿引用的花字/动画资源包归档到项目 resource/ 目录。"
  + "归档只写项目 resource/，不修改剪映草稿，不调用剪映客户端、不主动下载资源，"
  + "也不会自动授予资源 verified；归档成功不等于剪映能够渲染该资源。"
  + "仅项目归档存在、剪映客户端缓存缺失的资源不会进入草稿编译；"
  + "归档作业记录只保存在当前服务进程内，服务重启后旧任务不可查询。";

const ERROR_LEVEL_CODES = new Set([
  "copy_failed", "identity_conflict", "invalid_identity", "style_mismatch",
  "manifest_mismatch", "unsafe_source", "path_outside_root", "symlink_rejected",
  "reparse_point_rejected", "special_file_rejected", "target_locked",
  "registry_corrupt", "registry_write_failed", "transaction_recovery_required",
  "lock_busy", "source_empty", "source_changed_during_scan",
  "archive_target_corrupt", "archive_target_missing",
  "archive_target_unregistered", "archive_target_unregistered_conflict",
]);

export function createArchiveState() {
  return {
    phase: ARCHIVE_PHASE.IDLE,
    inFlight: false,
    jobId: null,
    job: null,
    threadId: null,
    statusText: "",
    pollNotice: "",
    staleNotice: "",
    error: null,
  };
}

export function buildArchivePayload(threadId) {
  return { thread_id: String(threadId || "").trim() };
}

export function isArchiveJobTerminal(job) {
  return !!job && ["completed", "completed_with_warnings", "failed"].includes(String(job.status || ""));
}

export function normalizeArchiveError(error) {
  const status = Number(error && error.status) || 0;
  let message = "";
  if (error && typeof error === "object") {
    message = String(error.detail || error.message || "").trim();
  } else if (typeof error === "string") {
    message = error.trim();
  }
  if (!message) {
    if (status === 400) message = "请求参数不合法";
    else if (status === 403) message = "来源或 CSRF 校验失败，请刷新页面后重试";
    else if (status === 404) message = "任务不存在";
    else if (status === 409) message = "已有归档写入任务正在进行，请稍后重试";
    else if (status === 503) message = "服务暂不可用（数据库/存储不可读）";
    else message = "归档请求失败，请稍后重试";
  }
  return { status, detail: message };
}

export function beginArchive(state, threadId) {
  const tid = String(threadId || "").trim();
  if (state.inFlight) return { shouldFetch: false, state };
  if (!tid) {
    return {
      shouldFetch: false,
      state: {
        ...state,
        phase: ARCHIVE_PHASE.ERROR,
        inFlight: false,
        error: { status: 400, detail: "请先选择或输入当前任务的 thread_id" },
        statusText: "请先选择当前任务",
        pollNotice: "",
      },
    };
  }
  return {
    shouldFetch: true,
    state: {
      ...createArchiveState(),
      phase: ARCHIVE_PHASE.STARTING,
      inFlight: true,
      threadId: tid,
      statusText: "正在提交归档请求…",
    },
  };
}

function _completionFromJob(job, result) {
  const raw = String((result && result.completion) || (job && job.completion) || "").trim();
  if (raw === "complete" || raw === "partial" || raw === "failed") return raw;
  // 旧客户端/旧 job 兼容回退:仅当新字段缺失时才用 status 推导
  const status = String((job && job.status) || "");
  if (status === "failed") return "failed";
  if (status === "completed") return "complete";
  if (status === "completed_with_warnings") return "partial";
  return "";
}

function _hasWarningsFromJob(job, result) {
  if (result && typeof result.has_warnings === "boolean") return result.has_warnings;
  if (job && typeof job.has_warnings === "boolean") return job.has_warnings;
  const issues = (result && result.issues) || (job && job.issues) || [];
  return Array.isArray(issues) && issues.length > 0;
}

function _phaseFromJob(job) {
  if (!job) return ARCHIVE_PHASE.SYNCING;
  const completion = _completionFromJob(job, _archiveResult(job));
  if (completion === "failed") return ARCHIVE_PHASE.ERROR;
  if (completion === "partial") return ARCHIVE_PHASE.PARTIAL;
  if (completion === "complete") return ARCHIVE_PHASE.SUCCESS;
  return ARCHIVE_PHASE.SYNCING;
}

function _statusTextFromJob(job) {
  if (!job) return "正在归档资源…";
  const result = _archiveResult(job);
  const completion = _completionFromJob(job, result);
  const hasWarnings = _hasWarningsFromJob(job, result);
  if (completion === "failed" || job.status === "failed") {
    const msg = normalizeArchiveError(job.error || {}).detail;
    return `归档失败：${msg}`;
  }
  if (completion === "partial") return "归档完成（部分成功）";
  if (completion === "complete") {
    return hasWarnings ? "归档完成（有提示）" : "归档完成";
  }
  const label = String(job.stage_label || "归档中");
  const percent = Number.isFinite(Number(job.percent)) ? Number(job.percent) : 0;
  return `${label} ${Math.max(0, Math.min(100, Math.round(percent)))}%`;
}

export function applyArchiveStarted(state, { job } = {}) {
  if (!job || !job.job_id) {
    return {
      ...state,
      phase: ARCHIVE_PHASE.ERROR,
      inFlight: false,
      error: { status: 0, detail: "响应格式异常" },
      statusText: "响应格式异常",
    };
  }
  const terminal = isArchiveJobTerminal(job);
  const phase = _phaseFromJob(job);
  return {
    ...state,
    phase,
    inFlight: !terminal,
    jobId: String(job.job_id),
    job,
    threadId: job.thread_id || state.threadId,
    error: phase === ARCHIVE_PHASE.ERROR ? normalizeArchiveError(job.error || {}) : null,
    statusText: _statusTextFromJob(job),
    pollNotice: "",
  };
}

export function applyArchiveJobSnapshot(state, { job } = {}) {
  if (!job || !job.job_id) {
    return {
      ...state,
      phase: ARCHIVE_PHASE.ERROR,
      inFlight: false,
      error: { status: 0, detail: "响应格式异常" },
      statusText: "响应格式异常",
    };
  }
  const terminal = isArchiveJobTerminal(job);
  const phase = _phaseFromJob(job);
  return {
    ...state,
    phase,
    inFlight: !terminal,
    jobId: String(job.job_id),
    job,
    threadId: job.thread_id || state.threadId,
    error: phase === ARCHIVE_PHASE.ERROR ? normalizeArchiveError(job.error || {}) : null,
    statusText: _statusTextFromJob(job),
    pollNotice: "",
  };
}

export function applyArchiveFailure(state, error) {
  const normalized = normalizeArchiveError(error);
  return {
    ...state,
    phase: ARCHIVE_PHASE.ERROR,
    inFlight: false,
    error: normalized,
    statusText: `归档失败：${normalized.detail}`,
    pollNotice: "",
  };
}

export function restoreArchiveJob(state, { job, currentThreadId } = {}) {
  if (!job || !job.job_id) return state;
  const jobTid = String(job.thread_id || "");
  const currentTid = String(currentThreadId || "");
  let staleNotice = "";
  if (jobTid && currentTid && jobTid !== currentTid) {
    staleNotice = `最近一次归档属于任务 ${jobTid}，未覆盖当前显示任务 ${currentTid}`;
  }
  const base = applyArchiveJobSnapshot(state, { job });
  return {
    ...base,
    staleNotice,
    inFlight: !isArchiveJobTerminal(job) && staleNotice === "",
  };
}

export function getArchiveButtonView(state) {
  const busy = Boolean(state.inFlight) && state.phase !== ARCHIVE_PHASE.ERROR;
  return {
    disabled: busy,
    label: busy ? "归档中…" : "归档当前草稿资源",
    busy,
  };
}

export function getArchiveStatusView(state) {
  const cls = {
    [ARCHIVE_PHASE.STARTING]: "jy-syncing",
    [ARCHIVE_PHASE.SYNCING]: "jy-syncing",
    [ARCHIVE_PHASE.SUCCESS]: "jy-success",
    [ARCHIVE_PHASE.PARTIAL]: "jy-partial",
    [ARCHIVE_PHASE.ERROR]: "jy-error",
  }[state.phase] || "";
  return { text: state.statusText || "", className: cls, busy: Boolean(state.inFlight) };
}

function _archiveResult(job) {
  if (!job) return null;
  if (job.result && typeof job.result === "object") return job.result;
  if (job.resource_sync && typeof job.resource_sync === "object") return job.resource_sync;
  return null;
}

function _countsFromResult(result) {
  const nested = result && result.counts && typeof result.counts === "object"
    ? result.counts
    : {};
  const pick = (key, nestedKey) => {
    if (result && result[key] !== undefined && result[key] !== null) {
      return Number(result[key]) || 0;
    }
    return Number(nested[nestedKey || key]) || 0;
  };
  return {
    candidate_count: pick("candidate_count", "candidate"),
    added: pick("added"),
    updated: pick("updated"),
    unchanged: pick("unchanged"),
    skipped: pick("skipped"),
    failed: pick("failed"),
    archive_only: pick("archive_only"),
    repaired: pick("repaired"),
  };
}

export function getArchivePanelView(state) {
  const job = state.job;
  const result = _archiveResult(job);
  const active = Boolean(state.phase !== ARCHIVE_PHASE.IDLE || job || state.staleNotice);
  const busy = state.phase === ARCHIVE_PHASE.STARTING || state.phase === ARCHIVE_PHASE.SYNCING;
  const failed = state.phase === ARCHIVE_PHASE.ERROR;
  const completion = _completionFromJob(job, result);
  const hasWarnings = _hasWarningsFromJob(job, result);
  const badgeMap = {
    [ARCHIVE_PHASE.IDLE]: { label: "尚未归档", cls: "" },
    [ARCHIVE_PHASE.STARTING]: { label: "归档中", cls: "jy-run" },
    [ARCHIVE_PHASE.SYNCING]: { label: "归档中", cls: "jy-run" },
    [ARCHIVE_PHASE.SUCCESS]: {
      label: completion === "complete" && hasWarnings ? "已完成（有提示）" : "已完成",
      cls: "jy-ok",
    },
    [ARCHIVE_PHASE.PARTIAL]: { label: "部分成功", cls: "jy-warn" },
    [ARCHIVE_PHASE.ERROR]: { label: "失败", cls: "jy-err" },
  };
  const badge = badgeMap[state.phase] || badgeMap[ARCHIVE_PHASE.IDLE];
  const percent = Math.max(0, Math.min(100, Math.round(Number(job && job.percent) || (state.phase === ARCHIVE_PHASE.SUCCESS || state.phase === ARCHIVE_PHASE.PARTIAL ? 100 : 0))));
  const stageLabel = String((job && job.stage_label) || badge.label || "");
  const currentText = String(
    (state.pollNotice)
    || (busy && job && job.current_text)
    || (failed && state.error && state.error.detail ? `归档失败：${state.error.detail}` : "")
    || ""
  );
  const counts = _countsFromResult(result);
  const rawIssues = Array.isArray(result && result.issues)
    ? result.issues
    : (Array.isArray(job && job.issues) ? job.issues : []);
  const issues = rawIssues
    .filter((it) => it && typeof it === "object")
    .map((it) => {
      const code = String(it.code || "");
      const severity = String(it.severity || "").toLowerCase();
      let level;
      let levelLabel;
      if (severity === "error") {
        level = "error";
        levelLabel = "错误";
      } else if (severity === "warning") {
        level = "warning";
        levelLabel = "警告";
      } else if (severity === "info") {
        level = "warning";
        levelLabel = "提示";
      } else {
        level = ERROR_LEVEL_CODES.has(code) || failed ? "error" : "warning";
        levelLabel = level === "error" ? "错误" : "提示";
      }
      return {
        code,
        level,
        levelLabel,
        severity: severity || (level === "error" ? "error" : "warning"),
        blocksCompletion: Boolean(it.blocks_completion),
        sourceScope: String(it.source_scope || ""),
        message: String(it.message || code || "归档提示"),
      };
    });
  const blockingIssueCount = Number(
    (result && result.blocking_issue_count)
    ?? (job && job.blocking_issue_count)
    ?? issues.filter((it) => it.blocksCompletion).length
  ) || 0;
  const countsText = result
    ? `候选 ${counts.candidate_count} · 新增 ${counts.added} · 更新 ${counts.updated} · 未变化 ${counts.unchanged} · 仅归档存在 ${counts.archive_only} · 源缺失跳过 ${counts.skipped} · 失败 ${counts.failed} · 阻断问题 ${blockingIssueCount}`
    : "";
  const archiveOnlyNotice = result && counts.archive_only > 0
    ? `其中 ${counts.archive_only} 个资源仅项目归档存在、剪映客户端缓存缺失；如需在草稿中使用，请先在剪映 GUI 打开草稿触发缓存下载。`
    : "";
  let resultSummary = "";
  if (result && (state.phase === ARCHIVE_PHASE.SUCCESS || state.phase === ARCHIVE_PHASE.PARTIAL)) {
    const baseSummary = completion === "complete" && hasWarnings
      ? `资源包已归档（有提示）：${countsText}`
      : `资源包已归档：${countsText}`;
    resultSummary = archiveOnlyNotice ? `${baseSummary}。${archiveOnlyNotice}` : baseSummary;
  } else if (failed) {
    resultSummary = `归档失败：${normalizeArchiveError(state.error || {}).detail}`;
  }
  const taskLabel = job && job.thread_id ? `任务 ${job.thread_id}` : "";
  return {
    active,
    busy,
    completion: completion || null,
    hasWarnings,
    blockingIssueCount,
    badgeLabel: badge.label,
    badgeClass: badge.cls,
    stageLabel,
    percent,
    progressText: `${badge.label} ${percent}%`,
    currentText,
    counts,
    countsText,
    archiveOnlyNotice,
    issues,
    resultSummary,
    taskLabel,
    staleNotice: String(state.staleNotice || ""),
    hintText: ARCHIVE_HINT_TEXT,
    showResult: Boolean(resultSummary),
    showIssues: issues.length > 0,
  };
}
