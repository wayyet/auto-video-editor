// /web/static/bgm_harvest.mjs
//
// 第17期:WorkflowMonitor「背景音乐收割」按钮与左下方面板纯逻辑层。
// 约束:本模块不依赖任何浏览器全局对象、网络请求或事件源,
// 可在 Node 下直接 import 单测;所有副作用(请求/轮询/渲染)留在 monitor.html。

export const BGM_HARVEST_PHASE = Object.freeze({
  IDLE: "idle",
  STARTING: "starting",
  RUNNING: "running",
  TERMINAL: "terminal",
});

/** 后端 job status 终态集合。 */
export const BGM_JOB_TERMINAL_STATUSES = Object.freeze(["completed", "partial", "failed"]);

export const BGM_BUTTON_LABEL = "背景音乐收割";
export const BGM_RUNNING_LABEL = "收割中…";

/** 轮询间隔(毫秒):正常 800;连续网络错误退避 1.5s / 3s / 5s;不可见时至少 2s。 */
export const BGM_HARVEST_POLL_MS = 800;
export const BGM_HARVEST_BACKOFF_MS = Object.freeze([1500, 3000, 5000]);
export const BGM_HARVEST_HIDDEN_POLL_MS = 2000;

export const BGM_STAGE_LABELS = Object.freeze({
  queued: "准备中",
  scanning_drafts: "扫描草稿",
  validating_tracks: "校验曲目",
  exporting_audio: "导出音频",
  refreshing_manifest: "刷新清单",
  done: "完成",
});

const JOB_BADGE_META = Object.freeze({
  running: { badge: "收割中", cls: "bgm-run" },
  completed: { badge: "已完成", cls: "bgm-ok" },
  partial: { badge: "部分成功", cls: "bgm-warn" },
  failed: { badge: "失败", cls: "bgm-err" },
});

const EMPTY_RESULT_TEXT = "未发现可收割的 BGM。请确认已在剪映中点击「＋」加入时间线并保存草稿；仅搜索或收藏不会写入草稿。";
const IDLE_HINT_TEXT = "点击顶部「背景音乐收割」扫描剪映草稿中的 BGM 并备份到项目曲库；只读剪映草稿和缓存。";
const TERMINAL_HINT_TEXT = "可再次点击顶部「背景音乐收割」进行幂等收割；不会修改剪映草稿与缓存。";

function clampPercent(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(100, Math.round(n)));
}

function toInt(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.trunc(n));
}

export function isJobTerminal(job) {
  if (!job || typeof job !== "object") return false;
  return BGM_JOB_TERMINAL_STATUSES.includes(String(job.status || ""));
}

/** 第18期:关键词维护子任务是否仍在进行(pending/running)。 */
export function isKeywordUpdatePending(job) {
  if (!job || typeof job !== "object" || !job.result || typeof job.result !== "object") return false;
  const status = String(job.result.keyword_update_status || "");
  return status === "pending" || status === "running";
}

export function createBgmHarvestState() {
  return {
    phase: BGM_HARVEST_PHASE.IDLE,
    inFlight: false,
    jobId: null,
    job: null,
    alreadyRunning: false,
    error: null,
    uiError: null,
    pollAttempt: 0,
    pollNotice: "",
    staleCleared: false,
  };
}

export function isHarvestBusy(state) {
  if (!state) return false;
  return state.phase === BGM_HARVEST_PHASE.STARTING || state.phase === BGM_HARVEST_PHASE.RUNNING;
}

/** 按钮显示模型:启动/运行中禁用并显示「收割中…」,终态/空闲恢复。 */
export function getBgmHarvestButtonView(state) {
  const busy = isHarvestBusy(state);
  return {
    disabled: busy,
    busy,
    label: busy ? BGM_RUNNING_LABEL : BGM_BUTTON_LABEL,
  };
}

/** 点击「背景音乐收割」:同页面已在启动/运行中时忽略重复点击。 */
export function beginHarvest(state) {
  const current = state && typeof state === "object" ? state : createBgmHarvestState();
  if (isHarvestBusy(current)) {
    return { state: current, shouldFetch: false };
  }
  return {
    shouldFetch: true,
    state: {
      ...current,
      phase: BGM_HARVEST_PHASE.STARTING,
      inFlight: true,
      jobId: null,
      job: null,
      alreadyRunning: false,
      error: null,
      uiError: null,
      pollAttempt: 0,
      pollNotice: "",
      staleCleared: false,
    },
  };
}

/** 归一化 API/网络错误(不暴露堆栈;detail 截断到 200 字符)。 */
export function normalizeHarvestError(error) {
  const status = Number(error?.status ?? error?.code ?? error?.status_code ?? 0) || 0;
  const rawDetail = typeof error?.detail === "string"
    ? error.detail
    : (typeof error?.message === "string" ? error.message : "");
  const detail = rawDetail.slice(0, 200);
  let message;
  if (status === 400) message = "请求参数不合法";
  else if (status === 403) message = "来源或 CSRF 校验失败，请刷新页面后重试";
  else if (status === 404) message = "收割状态已丢失（服务可能已重启），请重新点击";
  else if (status === 500) message = "服务端内部错误";
  else if (status === 0) {
    message = /network|load failed|failed to connect/i.test(detail)
      ? "网络错误，无法连接监控服务"
      : "收割请求失败";
  } else message = status >= 500 ? "服务端内部错误" : "收割请求失败";
  return { status, message, detail };
}

/** POST /api/console/bgm/harvest 响应(202 新建 / 200 接管) → 运行态。 */
export function applyHarvestStarted(state, response) {
  if (!response || typeof response !== "object" || !response.job_id) {
    return applyHarvestFailure(state, { status: 0, detail: "响应格式异常" });
  }
  // POST 只返回作业摘要(非完整快照),统一先进入运行态再由 status GET 获取完整 job。
  const job = {
    job_id: String(response.job_id),
    status: "running",
    stage: "queued",
    stage_label: BGM_STAGE_LABELS.queued,
    started_at: response.started_at || null,
    finished_at: null,
    progress: { percent: 0, current: 0, total: 0, unit: "", indeterminate: true },
    current: null,
    counts: null,
    issues: [],
    issues_truncated: false,
    issues_total: 0,
    result: null,
    error: null,
  };
  return {
    ...state,
    phase: BGM_HARVEST_PHASE.RUNNING,
    inFlight: false,
    jobId: job.job_id,
    job,
    alreadyRunning: !!response.already_running,
    error: null,
    uiError: null,
    pollAttempt: 0,
    pollNotice: "",
    staleCleared: false,
  };
}

/** 标记一次 status GET 已发出(页面侧防堆叠:inFlight 时不再发起下一次)。 */
export function markPollStarted(state) {
  return { ...state, inFlight: true };
}

/** 应用 GET /bgm/harvest/{job_id} 的完整 job 快照。 */
export function applyJobSnapshot(state, { job } = {}) {
  if (!job || typeof job !== "object" || !job.job_id) {
    return applyHarvestFailure(state, { status: 0, detail: "响应格式异常" });
  }
  const terminal = isJobTerminal(job);
  return {
    ...state,
    phase: terminal ? BGM_HARVEST_PHASE.TERMINAL : BGM_HARVEST_PHASE.RUNNING,
    inFlight: false,
    jobId: String(job.job_id),
    job,
    error: null,
    uiError: null,
    pollAttempt: 0,
    pollNotice: "",
    staleCleared: false,
  };
}

/** POST 失败或响应不可解析:回到 idle 可重试,保留固定错误提示。 */
export function applyHarvestFailure(state, error) {
  const normalized = normalizeHarvestError(error);
  return {
    ...state,
    phase: BGM_HARVEST_PHASE.IDLE,
    inFlight: false,
    jobId: null,
    job: null,
    alreadyRunning: false,
    error: normalized,
    uiError: null,
    pollAttempt: 0,
    pollNotice: "",
  };
}

/**
 * status GET 失败:
 * - 404:服务重启/作业已被淘汰 → 停止轮询、清理陈旧 job id,提示重新点击;
 * - 其他(网络/5xx):保留 job,累计 pollAttempt 供退避,恢复后由快照清零。
 */
export function applyPollError(state, error) {
  const normalized = normalizeHarvestError(error);
  if (normalized.status === 404) {
    const stale = { ...normalized };
    return {
      ...state,
      phase: BGM_HARVEST_PHASE.IDLE,
      inFlight: false,
      jobId: null,
      job: null,
      alreadyRunning: false,
      error: stale,
      uiError: null,
      pollAttempt: 0,
      pollNotice: "",
      staleCleared: true,
    };
  }
  const attempt = toInt(state?.pollAttempt) + 1;
  return {
    ...state,
    phase: state?.phase === BGM_HARVEST_PHASE.STARTING
      ? BGM_HARVEST_PHASE.RUNNING
      : (state?.phase || BGM_HARVEST_PHASE.RUNNING),
    inFlight: false,
    uiError: normalized,
    pollAttempt: attempt,
    pollNotice: "进度查询失败，正在重试…",
  };
}

/** 页面初始化 /latest 恢复:job=null 清理陈旧 ID 回到 idle;运行中接管;终态展示。 */
export function restoreFromLatest(state, { job } = {}) {
  const base = state && typeof state === "object" ? state : createBgmHarvestState();
  if (!job || typeof job !== "object" || !job.job_id) {
    return {
      ...createBgmHarvestState(),
      staleCleared: !!(base.jobId || base.job),
      pollAttempt: 0,
    };
  }
  if (isJobTerminal(job)) {
    return {
      ...applyJobSnapshot(base, { job }),
      phase: BGM_HARVEST_PHASE.TERMINAL,
    };
  }
  return {
    ...base,
    phase: BGM_HARVEST_PHASE.RUNNING,
    inFlight: false,
    jobId: String(job.job_id),
    job,
    alreadyRunning: true,
    error: null,
    uiError: null,
    pollAttempt: 0,
    pollNotice: "",
    staleCleared: false,
  };
}

/** 是否应继续安排下一次轮询。

    第18期:job.status 终态后,若关键词维护子任务仍为 pending/running,继续短间隔
    轮询直到关键词子任务终态;收割失败的 job 关键词状态为 skipped,不会继续轮询。
*/
export function shouldSchedulePoll(state) {
  if (!state || typeof state !== "object") return false;
  if (state.phase !== BGM_HARVEST_PHASE.RUNNING && state.phase !== BGM_HARVEST_PHASE.TERMINAL) {
    return false;
  }
  if (!state.jobId) return false;
  if (state.inFlight) return false;
  if (!isJobTerminal(state.job)) return true;
  return isKeywordUpdatePending(state.job);
}

export function nextPollDelayMs({ attempt = 0, hidden = false } = {}) {
  const a = Math.max(0, Math.trunc(Number(attempt) || 0));
  let delay = a > 0
    ? BGM_HARVEST_BACKOFF_MS[Math.min(a - 1, BGM_HARVEST_BACKOFF_MS.length - 1)]
    : BGM_HARVEST_POLL_MS;
  if (hidden) delay = Math.max(delay, BGM_HARVEST_HIDDEN_POLL_MS);
  return delay;
}

export function getPollDelayMs(state, { hidden = false } = {}) {
  return nextPollDelayMs({ attempt: toInt(state?.pollAttempt), hidden: !!hidden });
}

export function formatBytes(n) {
  const v = Number(n);
  if (!Number.isFinite(v) || v <= 0) return "0 B";
  if (v < 1024) return `${Math.round(v)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let u = -1;
  let x = v;
  do {
    x /= 1024;
    u += 1;
  } while (x >= 1024 && u < units.length - 1);
  return `${x >= 100 ? x.toFixed(0) : x.toFixed(1)} ${units[u]}`;
}

function normalizeCounts(raw) {
  const keys = [
    "drafts_total", "drafts_ok", "drafts_failed", "music_records", "unique_tracks",
    "new_tracks", "updated_tracks", "exported_new", "exported_updated",
    "skipped_existing", "failed_items", "index_invalid_lines", "library_total",
    "manifest_total", "total_bytes", "issues_total",
  ];
  const out = {};
  for (const key of keys) out[key] = toInt(raw && raw[key]);
  return out;
}

function normalizeIssues(rawIssues, rawTotal) {
  const source = Array.isArray(rawIssues) ? rawIssues : [];
  const out = [];
  for (const item of source.slice(0, 100)) {
    if (!item || typeof item !== "object") continue;
    const level = item.level === "error" ? "error" : (item.level === "info" ? "info" : "warning");
    const message = String(item.message || item.code || "").slice(0, 500);
    if (!message) continue;
    out.push({
      level,
      levelLabel: level === "error" ? "错误" : (level === "info" ? "提示" : "警告"),
      code: String(item.code || ""),
      message,
    });
  }
  const total = Number.isFinite(Number(rawTotal)) && Number(rawTotal) >= out.length
    ? Math.trunc(Number(rawTotal))
    : out.length;
  return { issues: out, issuesTotal: total, issuesTruncated: total > out.length };
}

function buildCountsText(counts) {
  const c = counts;
  const draftPart = `草稿：${c.drafts_ok}/${c.drafts_total} 可读`
    + (c.drafts_failed ? `（失败 ${c.drafts_failed}）` : "");
  return [
    draftPart,
    `唯一曲目：${c.unique_tracks}`,
    `导出新增：${c.exported_new} · 更新：${c.exported_updated} · 跳过：${c.skipped_existing} · 失败：${c.failed_items}`,
  ].join(" · ");
}

function buildCurrentText(job, pollNotice) {
  if (pollNotice) return pollNotice;
  const progress = job?.progress && typeof job.progress === "object" ? job.progress : {};
  const current = job?.current && typeof job.current === "object" ? job.current : null;
  const stage = String(job?.stage || "");
  const verbs = {
    queued: "准备中",
    scanning_drafts: "正在扫描草稿",
    validating_tracks: "正在校验曲目",
    exporting_audio: "正在导出",
    refreshing_manifest: "正在刷新清单",
  };
  const parts = [];
  const total = toInt(progress.total);
  const cur = toInt(progress.current);
  let head = verbs[stage] || "正在处理";
  if (total > 0 && (stage === "exporting_audio" || stage === "scanning_drafts" || stage === "validating_tracks")) {
    head += ` ${Math.min(cur, total)}/${total}`;
  }
  parts.push(head);
  if (current) {
    const label = current.name
      ? String(current.name)
      : (current.music_id ? String(current.music_id) : (current.draft ? String(current.draft) : ""));
    if (label) parts.push(label);
  }
  return parts.join(" · ");
}

function buildResultSummary(status, counts, job, emptyResult) {
  if (status === "failed") {
    const message = String(job?.error?.message || job?.error?.code || "未知错误");
    return `收割失败：${message}`;
  }
  if (emptyResult) return EMPTY_RESULT_TEXT;
  const base = `本次新增 ${counts.new_tracks} 首 · 更新 ${counts.updated_tracks} 首 · 跳过 ${counts.skipped_existing} 首 · 失败 ${counts.failed_items} 首`;
  const libPart = `曲库共 ${counts.library_total} 首；音频总量 ${formatBytes(counts.total_bytes)}；清单已刷新`;
  if (status === "partial") {
    const draftPart = `草稿 ${counts.drafts_ok}/${counts.drafts_total} 可读`
      + (counts.drafts_failed ? `，${counts.drafts_failed} 份读取失败` : "");
    const itemPart = counts.failed_items ? `单曲失败 ${counts.failed_items} 首` : "";
    const parts = [base, libPart];
    const tail = [draftPart, itemPart, "其他可用曲目已处理"].filter(Boolean).join("；");
    parts.push(tail);
    return parts.join("；");
  }
  const noNewSuffix = counts.new_tracks === 0 && counts.library_total > 0 ? "；本次未新增" : "";
  return `${base}${noNewSuffix}；${libPart}`;
}

/** 第18期:关键词维护子状态文案(与 BGM 收割终态分开呈现)。 */
function buildKeywordStatusText(job, status) {
  const result = job?.result && typeof job.result === "object" ? job.result : null;
  const kw = result ? String(result.keyword_update_status || "") : "";
  if (!kw) return "";
  if (status === "failed") return "关键词维护未执行（背景音乐收割失败）";
  if (kw === "pending" || kw === "running") {
    return kw === "pending"
      ? "背景音乐更新已完成，关键词维护待处理…"
      : "背景音乐更新已完成，关键词维护处理中…";
  }
  if (kw === "completed") {
    const count = Array.isArray(result.added_theme_keywords) ? result.added_theme_keywords.length : 0;
    return count > 0
      ? `关键词维护已完成，新增 ${count} 个主题关键词`
      : "关键词维护已完成，未新增主题关键词";
  }
  if (kw === "skipped") return "关键词维护已跳过（本次无新增曲目）";
  if (kw === "failed") return "关键词维护失败（背景音乐收割不受影响）";
  return "";
}

/**
 * 左下方面板视图模型(纯函数,供 monitor.html 渲染):
 * 阶段中文、进度、当前项、计数、异常列表、结果摘要与空结果提示。
 */
export function getBgmHarvestPanelView(state) {
  const s = state && typeof state === "object" ? state : createBgmHarvestState();
  const phase = s.phase || BGM_HARVEST_PHASE.IDLE;
  const idleHint = { hintText: IDLE_HINT_TEXT };

  if (phase === BGM_HARVEST_PHASE.IDLE && s.error) {
    const message = String(s.error.message || "收割失败");
    const issues = [{ level: "error", levelLabel: "错误", code: String(s.error.status || ""), message }];
    return {
      active: true,
      busy: false,
      status: "failed",
      badgeLabel: "失败",
      badgeClass: "bgm-err",
      stageLabel: "",
      percent: 0,
      indeterminate: false,
      progressText: "失败",
      currentText: "",
      countsText: "",
      issues,
      issuesTotal: 1,
      issuesTruncated: false,
      resultSummary: `收割失败：${message}`,
      emptyResult: false,
      hintText: IDLE_HINT_TEXT,
    };
  }

  if (phase === BGM_HARVEST_PHASE.IDLE) {
    return {
      active: false,
      busy: false,
      status: "idle",
      badgeLabel: "尚未运行",
      badgeClass: "",
      stageLabel: "",
      percent: 0,
      indeterminate: false,
      progressText: "尚未运行",
      currentText: "",
      countsText: "",
      issues: [],
      issuesTotal: 0,
      issuesTruncated: false,
      resultSummary: "",
      emptyResult: false,
      hintText: s.staleCleared
        ? "上次收割状态已失效（服务可能已重启），请重新点击顶部「背景音乐收割」。"
        : IDLE_HINT_TEXT,
    };
  }

  if (phase === BGM_HARVEST_PHASE.STARTING) {
    return {
      active: true,
      busy: true,
      status: "starting",
      badgeLabel: "准备中",
      badgeClass: "bgm-run",
      stageLabel: "准备中",
      percent: 0,
      indeterminate: true,
      progressText: "准备中",
      currentText: "正在提交收割请求…",
      countsText: "",
      issues: [],
      issuesTotal: 0,
      issuesTruncated: false,
      resultSummary: "",
      emptyResult: false,
      hintText: "",
    };
  }

  const job = s.job && typeof s.job === "object" ? s.job : null;
  if (!job) {
    return {
      active: false,
      busy: false,
      status: "idle",
      badgeLabel: "尚未运行",
      badgeClass: "",
      stageLabel: "",
      percent: 0,
      indeterminate: false,
      progressText: "尚未运行",
      currentText: "",
      countsText: "",
      issues: [],
      issuesTotal: 0,
      issuesTruncated: false,
      resultSummary: "",
      emptyResult: false,
      hintText: IDLE_HINT_TEXT,
    };
  }

  const status = String(job.status || "running");
  const meta = JOB_BADGE_META[status] || JOB_BADGE_META.running;
  const counts = normalizeCounts(job.counts);
  const { issues, issuesTotal, issuesTruncated } = normalizeIssues(job.issues, job.issues_total);
  const progress = job.progress && typeof job.progress === "object" ? job.progress : {};
  const percent = clampPercent(progress.percent);
  const indeterminate = !!progress.indeterminate;

  if (isJobTerminal(job)) {
    const emptyResult = status === "completed"
      && counts.unique_tracks === 0
      && counts.new_tracks === 0
      && counts.library_total === 0
      && counts.manifest_total === 0;
    const resultSummary = buildResultSummary(status, counts, job, emptyResult);
    return {
      active: true,
      busy: false,
      status,
      badgeLabel: meta.badge,
      badgeClass: meta.cls,
      stageLabel: "",
      percent: 100,
      indeterminate: false,
      progressText: `${meta.badge} 100%`,
      currentText: "",
      countsText: buildCountsText(counts),
      issues,
      issuesTotal,
      issuesTruncated,
      resultSummary,
      emptyResult,
      keywordStatusText: buildKeywordStatusText(job, status),
      hintText: TERMINAL_HINT_TEXT,
    };
  }

  const stage = String(job.stage || "queued");
  const stageLabel = String(job.stage_label || BGM_STAGE_LABELS[stage] || stage);
  const progressText = indeterminate ? stageLabel : `${stageLabel} · ${percent}%`;
  return {
    active: true,
    busy: true,
    status: "running",
    badgeLabel: meta.badge,
    badgeClass: meta.cls,
    stageLabel,
    percent,
    indeterminate,
    progressText,
    currentText: buildCurrentText(job, s.pollNotice),
    countsText: buildCountsText(counts),
    issues,
    issuesTotal,
    issuesTruncated,
    resultSummary: "",
    emptyResult: false,
    hintText: "",
  };
}
