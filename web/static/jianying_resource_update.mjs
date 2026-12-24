// 第19期:剪映资源更新页新增资源分组的纯逻辑模块(无 DOM / fetch / 浏览器全局)
// 语义:按钮仅触发“检测现有剪映客户端缓存并安全同步/归档到项目资源库”，
// 不代表云端下载;分组启用状态完全由服务端 groups 快照决定,前端不得自行推断;
// 未通过实机证据验证的分组保持 disabled 并展示服务端阻塞原因。

export const RESOURCE_UPDATE_POLL_MS = 1200;

export const RESOURCE_UPDATE_PHASE = Object.freeze({
  IDLE: "idle",
  STARTING: "starting",
  QUEUED: "queued",
  RUNNING: "running",
  COMPLETED: "completed",
  PARTIAL: "partial",
  FAILED: "failed",
  STALE: "stale",
});

export const DEFAULT_RESOURCE_UPDATE_HINT =
  "新增资源分组仅执行“检查现有剪映客户端缓存并安全同步/归档到项目资源库”；"
  + "不主动云端下载、不修改剪映草稿、不自动授予 GUI verified。"
  + "资源类型未完成实机证据验证前保持禁用并显示原因；"
  + "归档成功不等于剪映能够渲染该资源；"
  + "作业记录只保存在当前服务进程内，服务重启后旧任务不可查询。";

const LEVEL_ERROR_CODES = new Set([
  "copy_failed", "identity_conflict", "invalid_identity", "style_mismatch",
  "manifest_mismatch", "unsafe_source", "path_outside_root", "symlink_rejected",
  "reparse_point_rejected", "special_file_rejected", "target_locked",
  "registry_corrupt", "registry_write_failed", "transaction_recovery_required",
  "lock_busy", "source_changed_during_scan", "archive_target_corrupt",
  "archive_target_missing", "archive_target_unregistered",
  "archive_target_unregistered_conflict", "resource_kind_not_enabled",
  "resource_kind_unknown", "resource_group_not_enabled",
]);

function _text(value) {
  return String(value === undefined || value === null ? "" : value).trim();
}

export function createResourceUpdateState() {
  return {
    phase: RESOURCE_UPDATE_PHASE.IDLE,
    inFlight: false,
    jobId: null,
    job: null,
    threadId: null,
    groupKey: null,
    groupLabel: "",
    statusText: "",
    pollNotice: "",
    staleNotice: "",
    error: null,
    groups: [],
    kindsByGroup: {},
    catalogLoaded: false,
    catalogError: "",
    actionText: "",
    scope: "",
    scopeText: "",
    jobPersistenceText: "",
  };
}

export function normalizeGroupCatalog(data) {
  const source = data && typeof data === "object" ? data : {};
  const rawGroups = Array.isArray(source.groups) ? source.groups : [];
  const groups = [];
  const kindsByGroup = {};
  const seen = new Set();
  for (const raw of rawGroups) {
    if (!raw || typeof raw !== "object") continue;
    const key = _text(raw.key);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const kinds = Array.isArray(raw.kinds)
      ? raw.kinds.map((k) => _text(k)).filter(Boolean)
      : [];
    const kindSpecs = Array.isArray(raw.kind_specs)
      ? raw.kind_specs.filter((s) => s && typeof s === "object")
      : [];
    const blockingReasons = Array.isArray(raw.blocking_reasons)
      ? raw.blocking_reasons.map((r) => _text(r)).filter(Boolean)
      : [];
    groups.push({
      key,
      label: _text(raw.label) || key,
      category: _text(raw.category) || "其他",
      description: _text(raw.description),
      kinds,
      enabled: raw.enabled === true,
      blockingReasons,
      kindSpecs,
    });
    kindsByGroup[key] = kinds.slice();
  }
  return {
    groups,
    kindsByGroup,
    actionText: _text(source.action_text),
    scope: _text(source.scope),
    scopeText: _text(source.scope_text),
    jobPersistenceText: _text(source.job_persistence_text),
  };
}

export function applyGroupCatalog(state, data) {
  const normalized = normalizeGroupCatalog(data);
  return {
    ...state,
    groups: normalized.groups,
    kindsByGroup: normalized.kindsByGroup,
    catalogLoaded: normalized.groups.length > 0,
    catalogError: normalized.groups.length > 0 ? "" : "资源分组状态为空或格式异常",
    actionText: normalized.actionText || state.actionText,
    scope: normalized.scope || state.scope,
    scopeText: normalized.scopeText || state.scopeText,
    jobPersistenceText: normalized.jobPersistenceText || state.jobPersistenceText,
  };
}

export function applyGroupCatalogFailure(state, error) {
  const normalized = normalizeResourceUpdateError(error);
  return {
    ...state,
    groups: [],
    kindsByGroup: {},
    catalogLoaded: false,
    catalogError: normalized.detail || "读取资源分组状态失败",
  };
}

function _groupByKey(state, key) {
  return (state.groups || []).find((g) => g.key === key) || null;
}

export function getGroupButtonViews(state, { threadId } = {}) {
  const tid = _text(threadId);
  const busyJob = Boolean(state.inFlight);
  return (state.groups || []).map((group) => {
    let disabled = true;
    let reason = "";
    if (!state.catalogLoaded) {
      reason = state.catalogError || "正在读取资源分组状态…";
    } else if (!group.enabled) {
      reason = group.blockingReasons.length
        ? group.blockingReasons.join("；")
        : "该资源分组尚未启用（未完成实机证据验证）";
    } else if (!tid) {
      reason = "请先选择当前任务（需要 thread_id）";
    } else if (busyJob && state.groupKey === group.key) {
      reason = "";
    } else if (busyJob) {
      reason = "已有其它资源更新任务进行中";
    }
    const isCurrent = busyJob && state.groupKey === group.key;
    disabled = !group.enabled || !tid || !state.catalogLoaded || busyJob;
    const label = isCurrent ? "更新中…" : group.label;
    return {
      key: group.key,
      label,
      category: group.category,
      description: group.description,
      kinds: group.kinds,
      enabled: group.enabled,
      disabled,
      busy: isCurrent,
      disabledReason: disabled
        ? (isCurrent ? "该资源分组正在更新" : reason)
        : "",
      title: group.description + (reason && !isCurrent ? `；${reason}` : ""),
    };
  });
}

export function isResourceUpdateJobTerminal(job) {
  return Boolean(job)
    && ["completed", "completed_with_warnings", "failed"].includes(_text(job.status));
}

export function normalizeResourceUpdateError(error) {
  const status = Number(error && error.status) || 0;
  let message = "";
  if (error && typeof error === "object") {
    message = _text(error.detail || error.message || "");
  } else if (typeof error === "string") {
    message = _text(error);
  }
  if (!message) {
    if (status === 400) message = "请求参数不合法";
    else if (status === 403) message = "来源或 CSRF 校验失败，请刷新页面后重试";
    else if (status === 404) message = "任务不存在";
    else if (status === 409) message = "资源分组尚未启用或已有其它资源更新任务进行中";
    else if (status === 503) message = "服务暂不可用（数据库/存储不可读）";
    else message = "资源更新请求失败，请稍后重试";
  }
  return { status, detail: message };
}

export function buildResourceUpdatePayload(threadId, groupKey) {
  return { thread_id: _text(threadId), group_key: _text(groupKey) };
}

export function beginResourceUpdate(state, { threadId, groupKey } = {}) {
  const tid = _text(threadId);
  const key = _text(groupKey);
  if (state.inFlight) return { shouldFetch: false, state };
  if (!tid) {
    return {
      shouldFetch: false,
      state: {
        ...state,
        phase: RESOURCE_UPDATE_PHASE.FAILED,
        inFlight: false,
        error: { status: 400, detail: "请先选择或输入当前任务的 thread_id" },
        statusText: "请先选择当前任务（需要 thread_id）",
        pollNotice: "",
      },
    };
  }
  const group = _groupByKey(state, key);
  if (!group) {
    return {
      shouldFetch: false,
      state: {
        ...state,
        phase: RESOURCE_UPDATE_PHASE.FAILED,
        inFlight: false,
        error: { status: 400, detail: "未知资源分组" },
        statusText: "未知资源分组",
        pollNotice: "",
      },
    };
  }
  if (!group.enabled) {
    const reason = group.blockingReasons.length
      ? group.blockingReasons.join("；")
      : "该资源分组尚未启用（未完成实机证据验证）";
    return {
      shouldFetch: false,
      state: {
        ...state,
        phase: RESOURCE_UPDATE_PHASE.FAILED,
        inFlight: false,
        groupKey: key,
        groupLabel: group.label,
        error: { status: 409, detail: reason },
        statusText: `资源分组尚未启用：${reason}`,
        pollNotice: "",
      },
    };
  }
  return {
    shouldFetch: true,
    state: {
      ...createResourceUpdateState(),
      ...state,
      phase: RESOURCE_UPDATE_PHASE.STARTING,
      inFlight: true,
      jobId: null,
      job: null,
      threadId: tid,
      groupKey: key,
      groupLabel: group.label,
      statusText: "正在提交资源更新请求…",
      pollNotice: "",
      staleNotice: "",
      error: null,
    },
  };
}

function _resultOf(job) {
  if (!job) return null;
  if (job.result && typeof job.result === "object") return job.result;
  return null;
}

function _completionFromJob(job) {
  const result = _resultOf(job);
  const raw = _text((result && result.completion) || (job && job.completion));
  if (raw === "complete" || raw === "partial" || raw === "failed") return raw;
  const status = _text(job && job.status);
  if (status === "failed") return "failed";
  if (status === "completed") return "complete";
  if (status === "completed_with_warnings") return "partial";
  return "";
}

function _phaseFromJob(job) {
  if (!job) return RESOURCE_UPDATE_PHASE.RUNNING;
  const completion = _completionFromJob(job);
  if (completion === "failed") return RESOURCE_UPDATE_PHASE.FAILED;
  if (completion === "partial") return RESOURCE_UPDATE_PHASE.PARTIAL;
  if (completion === "complete") return RESOURCE_UPDATE_PHASE.COMPLETED;
  const status = _text(job.status);
  if (status === "queued") return RESOURCE_UPDATE_PHASE.QUEUED;
  if (status === "running") return RESOURCE_UPDATE_PHASE.RUNNING;
  return RESOURCE_UPDATE_PHASE.RUNNING;
}

function _statusTextFromJob(job) {
  if (!job) return "正在更新资源…";
  const completion = _completionFromJob(job);
  if (completion === "failed" || job.status === "failed") {
    const msg = normalizeResourceUpdateError(job.error || {}).detail;
    return `资源更新失败：${msg}`;
  }
  if (completion === "partial") return "资源更新完成（部分成功）";
  if (completion === "complete") {
    return job.has_warnings ? "资源更新完成（有提示）" : "资源更新完成";
  }
  const label = _text(job.stage_label) || "更新中";
  const percent = Number.isFinite(Number(job.percent)) ? Number(job.percent) : 0;
  return `${label} ${Math.max(0, Math.min(100, Math.round(percent)))}%`;
}

function _applySnapshot(state, job) {
  const phase = _phaseFromJob(job);
  return {
    ...state,
    phase,
    inFlight: !isResourceUpdateJobTerminal(job),
    jobId: _text(job.job_id),
    job,
    threadId: _text(job.thread_id) || state.threadId,
    groupKey: _text(job.group_key) || state.groupKey,
    groupLabel: _text(job.group_label) || state.groupLabel,
    error: phase === RESOURCE_UPDATE_PHASE.FAILED
      ? normalizeResourceUpdateError(job.error || {})
      : null,
    statusText: _statusTextFromJob(job),
    pollNotice: "",
  };
}

export function applyResourceUpdateStarted(state, { job } = {}) {
  if (!job || !job.job_id) {
    return {
      ...state,
      phase: RESOURCE_UPDATE_PHASE.FAILED,
      inFlight: false,
      error: { status: 0, detail: "响应格式异常" },
      statusText: "响应格式异常",
    };
  }
  return _applySnapshot(state, job);
}

export function applyResourceUpdateJobSnapshot(state, { job } = {}) {
  if (!job || !job.job_id) {
    return {
      ...state,
      phase: RESOURCE_UPDATE_PHASE.FAILED,
      inFlight: false,
      error: { status: 0, detail: "响应格式异常" },
      statusText: "响应格式异常",
    };
  }
  return _applySnapshot(state, job);
}

export function applyResourceUpdateFailure(state, error) {
  const normalized = normalizeResourceUpdateError(error);
  return {
    ...state,
    phase: RESOURCE_UPDATE_PHASE.FAILED,
    inFlight: false,
    error: normalized,
    statusText: `资源更新失败：${normalized.detail}`,
    pollNotice: "",
  };
}

export function applyResourceUpdateStale(state, notice) {
  return {
    ...state,
    phase: RESOURCE_UPDATE_PHASE.STALE,
    inFlight: false,
    staleNotice: _text(notice),
  };
}

export function restoreResourceUpdateJob(state, { job, currentThreadId } = {}) {
  if (!job || !job.job_id) return state;
  const jobThread = _text(job.thread_id);
  const currentThread = _text(currentThreadId);
  if (jobThread && currentThread && jobThread !== currentThread) {
    return {
      ...state,
      phase: RESOURCE_UPDATE_PHASE.STALE,
      inFlight: false,
      staleNotice: `最近一次资源更新属于任务 ${jobThread}，未覆盖当前显示任务 ${currentThread}`,
    };
  }
  return _applySnapshot(state, job);
}

function _countsFromResult(result) {
  const nested = result && result.counts && typeof result.counts === "object"
    ? result.counts
    : {};
  const pick = (key) => {
    if (result && result[key] !== undefined && result[key] !== null) {
      return Number(result[key]) || 0;
    }
    return Number(nested[key]) || 0;
  };
  return {
    candidate: pick("candidate_count") || pick("candidate"),
    added: pick("added"),
    updated: pick("updated"),
    unchanged: pick("unchanged"),
    skipped: pick("skipped"),
    failed: pick("failed"),
    archive_only: pick("archive_only"),
    repaired: pick("repaired"),
  };
}

function _kindRowsFromResult(result, fallbackKinds) {
  const rows = [];
  const kindResults = result && Array.isArray(result.kind_results)
    ? result.kind_results
    : null;
  if (kindResults) {
    for (const item of kindResults) {
      if (!item || typeof item !== "object") continue;
      const counts = item.counts && typeof item.counts === "object" ? item.counts : {};
      const candidate = Number(counts.candidate) || 0;
      const invalidIdentity = Number(counts.invalid_identity) || 0;
      rows.push({
        kind: _text(item.kind),
        label: _text(item.label) || _text(item.kind),
        enabled: item.enabled === true,
        blocked: item.blocked === true,
        blockingReason: _text(item.blocking_reason),
        candidate,
        identityValid: Math.max(0, candidate - invalidIdentity),
        cacheReady: Number(counts.source_ready) || 0,
        added: Number(counts.added) || 0,
        updated: Number(counts.updated) || 0,
        unchanged: Number(counts.unchanged) || 0,
        skipped: Number(counts.skipped) || 0,
        failed: Number(counts.failed) || 0,
        blockingIssues: Number(counts.failed) || 0,
      });
    }
    return rows;
  }
  const byKind = result && result.by_kind && typeof result.by_kind === "object"
    ? result.by_kind
    : {};
  const kinds = Array.isArray(fallbackKinds) && fallbackKinds.length
    ? fallbackKinds
    : Object.keys(byKind);
  for (const kind of kinds) {
    const counts = byKind[kind] && typeof byKind[kind] === "object" ? byKind[kind] : {};
    const candidate = Number(counts.candidate) || 0;
    const invalidIdentity = Number(counts.invalid_identity) || 0;
    rows.push({
      kind: _text(kind),
      label: _text(kind),
      enabled: true,
      blocked: false,
      blockingReason: "",
      candidate,
      identityValid: Math.max(0, candidate - invalidIdentity),
      cacheReady: Number(counts.source_ready) || 0,
      added: Number(counts.added) || 0,
      updated: Number(counts.updated) || 0,
      unchanged: Number(counts.unchanged) || 0,
      skipped: Number(counts.skipped) || 0,
      failed: Number(counts.failed) || 0,
      blockingIssues: Number(counts.failed) || 0,
    });
  }
  return rows;
}

function _issuesFromResult(result, job, failed) {
  const raw = Array.isArray(result && result.issues)
    ? result.issues
    : (Array.isArray(job && job.issues) ? job.issues : []);
  return raw
    .filter((it) => it && typeof it === "object")
    .map((it) => {
      const code = _text(it.code);
      const severity = _text(it.severity).toLowerCase();
      let level;
      let levelLabel;
      if (severity === "error") {
        level = "error";
        levelLabel = "错误";
      } else if (severity === "info") {
        level = "warning";
        levelLabel = "提示";
      } else if (severity === "warning") {
        level = "warning";
        levelLabel = "警告";
      } else {
        level = LEVEL_ERROR_CODES.has(code) || failed ? "error" : "warning";
        levelLabel = level === "error" ? "错误" : "提示";
      }
      return {
        code,
        kind: _text(it.kind),
        level,
        levelLabel,
        message: _text(it.message) || code || "资源更新提示",
      };
    });
}

export function getResourceUpdatePanelView(state) {
  const job = state.job;
  const result = _resultOf(job);
  const phase = state.phase;
  const active = Boolean(
    phase !== RESOURCE_UPDATE_PHASE.IDLE
      || job
      || state.staleNotice
      || state.statusText
  );
  const busy = phase === RESOURCE_UPDATE_PHASE.STARTING
    || phase === RESOURCE_UPDATE_PHASE.QUEUED
    || phase === RESOURCE_UPDATE_PHASE.RUNNING;
  const failed = phase === RESOURCE_UPDATE_PHASE.FAILED;
  const completion = _completionFromJob(job) || null;
  const hasWarnings = Boolean(
    (result && result.has_warnings)
      || (job && job.has_warnings)
      || (result && result.issues && result.issues.length)
  );
  const badgeMap = {
    [RESOURCE_UPDATE_PHASE.IDLE]: { label: "尚未更新", cls: "" },
    [RESOURCE_UPDATE_PHASE.STARTING]: { label: "提交中", cls: "jy-run" },
    [RESOURCE_UPDATE_PHASE.QUEUED]: { label: "排队中", cls: "jy-run" },
    [RESOURCE_UPDATE_PHASE.RUNNING]: { label: "更新中", cls: "jy-run" },
    [RESOURCE_UPDATE_PHASE.COMPLETED]: {
      label: completion === "complete" && hasWarnings ? "已完成（有提示）" : "已完成",
      cls: "jy-ok",
    },
    [RESOURCE_UPDATE_PHASE.PARTIAL]: { label: "部分成功", cls: "jy-warn" },
    [RESOURCE_UPDATE_PHASE.FAILED]: { label: "失败", cls: "jy-err" },
    [RESOURCE_UPDATE_PHASE.STALE]: { label: "已过期", cls: "jy-warn" },
  };
  const badge = badgeMap[phase] || badgeMap[RESOURCE_UPDATE_PHASE.IDLE];
  const percent = Math.max(
    0,
    Math.min(
      100,
      Math.round(
        Number(job && job.percent)
          || (phase === RESOURCE_UPDATE_PHASE.COMPLETED || phase === RESOURCE_UPDATE_PHASE.PARTIAL ? 100 : 0)
      )
    )
  );
  const counts = _countsFromResult(result);
  const issues = _issuesFromResult(result, job, failed);
  const blockingIssueCount = Number(
    (result && result.blocking_issue_count)
      ?? (job && job.blocking_issue_count)
      ?? issues.filter((it) => it.level === "error").length
  ) || 0;
  const kindRows = _kindRowsFromResult(result, state.kindsByGroup[state.groupKey]);
  const countsText = result
    ? `候选 ${counts.candidate} · 新增 ${counts.added} · 更新 ${counts.updated} · 未变化 ${counts.unchanged} · 仅归档存在 ${counts.archive_only} · 源缺失跳过 ${counts.skipped} · 失败 ${counts.failed} · 阻断问题 ${blockingIssueCount}`
    : "";
  const blockingReasons = result && Array.isArray(result.blocking_reasons)
    ? result.blocking_reasons
    : [];
  const currentText = _text(state.pollNotice)
    || (busy && job && _text(job.current_text))
    || (failed && state.error && state.error.detail
      ? `资源更新失败：${state.error.detail}`
      : "");
  const stageLabel = _text(job && job.stage_label) || badge.label;
  const groupLabel = _text(state.groupLabel || (job && job.group_label));
  const taskLabel = job && job.thread_id ? `任务 ${job.thread_id}` : "";
  let resultSummary = "";
  if (result && (phase === RESOURCE_UPDATE_PHASE.COMPLETED || phase === RESOURCE_UPDATE_PHASE.PARTIAL)) {
    resultSummary = `${groupLabel || "资源分组"}：${countsText}`;
  } else if (failed) {
    resultSummary = `资源更新失败：${normalizeResourceUpdateError(state.error || {}).detail}`;
  }
  return {
    active,
    busy,
    phase,
    completion,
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
    kindRows,
    issues,
    blockingReasons,
    groupLabel,
    taskLabel,
    resultSummary,
    staleNotice: _text(state.staleNotice),
    showResult: Boolean(resultSummary),
    showIssues: issues.length > 0,
    hintText: DEFAULT_RESOURCE_UPDATE_HINT,
  };
}
