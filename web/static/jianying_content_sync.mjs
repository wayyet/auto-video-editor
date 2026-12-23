// /web/static/jianying_content_sync.mjs
//
// 第17期:WorkflowMonitor「更新文字/花字/动画」按钮纯逻辑层(含左下方计算进度面板视图)。
// 约束:本模块无 DOM / window / location / fetch / EventSource 依赖,
// 可在 Node 下直接 import 单测;所有副作用(请求/轮询/渲染)留在 monitor.html。

export const JIANYING_SYNC_PHASE = Object.freeze({
  IDLE: "idle",
  SYNCING: "syncing",
  SUCCESS: "success",
  PARTIAL: "partial",
  ERROR: "error",
});

export const JIANYING_SYNC_BUTTON_LABEL = "更新文字/花字/动画";
export const JIANYING_SYNCING_LABEL = "计算中…";

/** 计算作业轮询间隔(毫秒,页面 setTimeout 使用)。 */
export const JIANYING_JOB_POLL_MS = 600;

/** 后端 /jianying-content/refresh 作业终态集合。 */
export const JIANYING_JOB_TERMINAL_STATUSES = Object.freeze([
  "completed", "partial", "failed",
]);

/** 三个计算分类的固定展示顺序与中文名。 */
export const JIANYING_CATEGORY_ORDER = Object.freeze(["text", "flowers", "animations"]);
export const JIANYING_CATEGORY_LABELS = Object.freeze({
  text: "文字",
  flowers: "花字",
  animations: "动画",
});

const JOB_STATUS_META = Object.freeze({
  queued: { badge: "准备中", cls: "jy-run" },
  starting: { badge: "准备中", cls: "jy-run" },
  running: { badge: "计算中", cls: "jy-run" },
  completed: { badge: "已完成", cls: "jy-ok" },
  partial: { badge: "部分成功", cls: "jy-warn" },
  failed: { badge: "失败", cls: "jy-err" },
});

const CATEGORY_STATUS_META = Object.freeze({
  pending: { label: "等待中", cls: "" },
  running: { label: "计算中", cls: "jy-cat-running" },
  ok: { label: "成功", cls: "jy-cat-ok" },
  partial: { label: "部分成功", cls: "jy-cat-partial" },
  failed: { label: "失败", cls: "jy-cat-failed" },
  unavailable: { label: "失败", cls: "jy-cat-failed" },
  skipped: { label: "已跳过", cls: "" },
});

function clampPercent(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.min(100, Math.round(n)));
}

function threadLabel(threadId) {
  const tid = normalizeThreadId(threadId);
  return tid ? `任务 ${tid}` : "全局资源池";
}

/** 归一化 thread_id:空串/空白/非字符串 → null。 */
export function normalizeThreadId(value) {
  if (typeof value !== "string") return null;
  const tid = value.trim();
  return tid ? tid : null;
}

/**
 * 请求 thread_id 解析优先级(第17期 §7.1):
 * 输入框(trim 后非空) → 当前 SSE 订阅 liveThreadId → URL thread_id → null。
 */
export function resolveRequestedThreadId({ inputValue, liveThreadId, urlThreadId } = {}) {
  return (
    normalizeThreadId(inputValue)
    ?? normalizeThreadId(liveThreadId)
    ?? normalizeThreadId(urlThreadId)
    ?? null
  );
}

export function createJianyingSyncState() {
  return {
    phase: JIANYING_SYNC_PHASE.IDLE,
    inFlight: false,
    requestedThreadId: null,
    snapshot: null,
    lastGoodSnapshot: null,
    snapshotsByThread: {},
    error: null,
    summary: "",
    statusText: "",
    staleNotice: "",
    jobId: null,
    job: null,
    pollNotice: "",
  };
}

/** 按钮显示模型:计算中禁用 + 文案变「计算中…」,结束恢复。 */
export function getSyncButtonView(state) {
  const busy = state.phase === JIANYING_SYNC_PHASE.SYNCING || state.inFlight;
  return {
    disabled: busy,
    busy,
    label: busy ? JIANYING_SYNCING_LABEL : JIANYING_SYNC_BUTTON_LABEL,
  };
}

/** 请求体契约:{"thread_id": string|null};空 = 只取全局资源池快照。 */
export function buildSyncPayload(threadId) {
  return { thread_id: normalizeThreadId(threadId) };
}

export function isJobTerminal(job) {
  if (!job || typeof job !== "object") return false;
  return JIANYING_JOB_TERMINAL_STATUSES.includes(String(job.status || ""));
}

function formatJobProgressText(job) {
  if (!job || typeof job !== "object") return "";
  if (!isJobTerminal(job)) {
    const pct = clampPercent(job.percent);
    return `${job.current_text || JIANYING_SYNCING_LABEL} · ${pct}%`;
  }
  return String(job.result_summary || job.current_text || "");
}

/**
 * 开始计算。已在计算中 → shouldFetch=false(前端单飞,不发第二个请求)。
 */
export function beginSync(state, threadId) {
  if (state.phase === JIANYING_SYNC_PHASE.SYNCING || state.inFlight) {
    return { state, shouldFetch: false };
  }
  return {
    shouldFetch: true,
    state: {
      ...state,
      phase: JIANYING_SYNC_PHASE.SYNCING,
      inFlight: true,
      requestedThreadId: normalizeThreadId(threadId),
      error: null,
      statusText: JIANYING_SYNCING_LABEL,
      staleNotice: "",
      jobId: null,
      job: null,
      pollNotice: "",
    },
  };
}

/** 归一化 API/网络错误(不暴露堆栈;detail 截断到 200 字符)。 */
export function normalizeSyncError(error) {
  const status = Number(error?.status ?? error?.code ?? error?.status_code ?? 0) || 0;
  const rawDetail = typeof error?.detail === "string"
    ? error.detail
    : (typeof error?.message === "string" ? error.message : "");
  const detail = rawDetail.slice(0, 200);
  let message;
  if (status === 400) message = "请求参数不合法";
  else if (status === 403) message = "来源或 CSRF 校验失败，请刷新页面后重试";
  else if (status === 404) {
    message = /计算状态|过期|job/i.test(detail)
      ? "计算状态已丢失（服务可能已重启），请重新点击"
      : "任务不存在";
  } else if (status === 409) {
    message = detail ? detail.slice(0, 200) : "已有其它任务的计算正在进行，请稍后再试";
  } else if (status === 503) message = "服务暂不可用（数据库/存储不可读）";
  else if (status === 500) message = "服务端内部错误";
  else if (status === 0) {
    message = /network|fetch|load failed/i.test(detail)
      ? "网络错误，无法连接监控服务"
      : (detail ? "计算失败" : "计算失败");
  } else message = "计算失败";
  return { status, message, detail };
}

function countTextItems(section) {
  return Array.isArray(section?.items) ? section.items.length : 0;
}

function countReadyFlowers(flowers) {
  const items = Array.isArray(flowers?.items) ? flowers.items : [];
  return items.filter((it) => it && it.cache_status === "ready").length;
}

function flowerPoolSize(flowers) {
  const n = Number(flowers?.pool_size);
  if (Number.isFinite(n)) return n;
  return Array.isArray(flowers?.items) ? flowers.items.length : 0;
}

function introPoolSize(animations) {
  const n = Number(animations?.intro_pool_size);
  if (Number.isFinite(n)) return n;
  return Array.isArray(animations?.items) ? animations.items.length : 0;
}

function introCacheCount(animations) {
  const n = Number(animations?.cache_available_count);
  return Number.isFinite(n) ? n : 0;
}

function outroPoolSize(animations) {
  const n = Number(animations?.outro_pool_size);
  return Number.isFinite(n) ? n : 0;
}

function outroCacheCount(animations) {
  if (!animations || animations.outro_cache_available_count === undefined || animations.outro_cache_available_count === null) {
    return null;
  }
  const n = Number(animations.outro_cache_available_count);
  return Number.isFinite(n) ? n : null;
}

/**
 * 摘要字符串(第17期 §7.1):
 * - 无任务:"仅更新全局资源池 · 花字 ready X/Y · intro 缓存 A/B"
 * - ok:"已同步 · 中文 N 条 · 英文 M 条 · 花字 ready X/Y · intro 缓存 A/B"
 * - partial:"部分同步 · 文字 T 条 · 原因…"
 */
export function computeSummary(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return "";
  const text = snapshot.text_content || {};
  const flowers = snapshot.flowers || {};
  const animations = snapshot.text_animations || {};
  const flowerReady = countReadyFlowers(flowers);
  const flowerPool = flowerPoolSize(flowers);
  const introCache = introCacheCount(animations);
  const introPool = introPoolSize(animations);
  const outroCache = outroCacheCount(animations);
  const outroPool = outroPoolSize(animations);
  const outroSuffix = (outroPool > 0 || outroCache !== null)
    ? ` · 出场动画缓存 ${outroCache === null ? "未计算" : outroCache}/${outroPool}`
    : "";
  const zhCount = countTextItems(text.zh);
  const enCount = countTextItems(text.en);

  if (text.status === "no_thread" || !snapshot.thread_id) {
    return `仅更新全局资源池 · 花字 ready ${flowerReady}/${flowerPool} · intro 缓存 ${introCache}/${introPool}${outroSuffix}`;
  }
  if (snapshot.status === "ok") {
    const parts = ["已同步", `中文 ${zhCount} 条`];
    if (enCount > 0) parts.push(`英文 ${enCount} 条`);
    parts.push(`花字 ready ${flowerReady}/${flowerPool}`);
    parts.push(`intro 缓存 ${introCache}/${introPool}`);
    if (outroPool > 0 || outroCache !== null) {
      parts.push(`出场动画缓存 ${outroCache === null ? "未计算" : outroCache}/${outroPool}`);
    }
    return parts.join(" · ");
  }

  const reasons = [];
  const zhStatus = text.zh?.status;
  const enStatus = text.en?.status;
  if (zhStatus === "not_present") reasons.push("中文草稿未生成");
  else if (zhStatus === "partial") reasons.push("中文草稿部分可用");
  else if (zhStatus === "unavailable") reasons.push("中文草稿不可读");
  if (enStatus === "not_present") reasons.push("英文草稿未生成");
  else if (enStatus === "partial") reasons.push("英文草稿部分可用");
  else if (enStatus === "unavailable") reasons.push("英文草稿不可读");
  if (animations.status === "partial") reasons.push("动画状态不完整");
  else if (animations.status === "unavailable") reasons.push("动画资源池不可读");
  if (flowers.status === "partial") reasons.push("花字状态不完整");
  else if (flowers.status === "unavailable") reasons.push("花字资源池不可读");
  const total = zhCount + enCount;
  const head = `部分同步 · 文字 ${total} 条`;
  const tail = reasons.length ? ` · ${reasons.slice(0, 3).join(" · ")}` : "";
  const warnCount = Array.isArray(snapshot.warnings) ? snapshot.warnings.length : 0;
  const warnTail = warnCount > 0 ? ` · 警告 ${warnCount} 条` : "";
  return head + tail + warnTail;
}

function isValidSnapshot(snapshot) {
  return !!snapshot
    && typeof snapshot === "object"
    && (snapshot.status === "ok" || snapshot.status === "partial");
}

/**
 * 应用同步响应(旧的单次 /sync 契约保留;新页面走 /refresh 作业流程)。
 * - 若用户已切换选择(currentThreadId !== 请求时冻结的 threadId),不覆盖当前快照,
 *   按 thread_id 缓存旧快照并提示;
 * - 否则保存当前快照与上一次成功快照,生成 success/partial 显示模型。
 */
export function applySyncResult(state, { snapshot, currentThreadId } = {}) {
  if (!isValidSnapshot(snapshot)) {
    return applySyncFailure(state, { status: 0, detail: "响应格式异常" });
  }
  const requested = normalizeThreadId(state.requestedThreadId);
  const current = normalizeThreadId(currentThreadId);
  const key = normalizeThreadId(snapshot.thread_id) || "__global__";
  const snapshotsByThread = { ...(state.snapshotsByThread || {}), [key]: snapshot };

  if (current !== requested) {
    const requestedLabel = requested ? `任务 ${requested}` : "全局资源池";
    const currentLabel = current ? `任务 ${current}` : "全局资源池";
    const notice = `${requestedLabel} 同步完成；当前已选择${currentLabel}，未覆盖当前显示`;
    return {
      ...state,
      phase: JIANYING_SYNC_PHASE.IDLE,
      inFlight: false,
      requestedThreadId: null,
      jobId: null,
      job: null,
      snapshotsByThread,
      error: null,
      statusText: notice,
      staleNotice: notice,
    };
  }

  const summary = computeSummary(snapshot);
  const phase = snapshot.status === "partial"
    ? JIANYING_SYNC_PHASE.PARTIAL
    : JIANYING_SYNC_PHASE.SUCCESS;
  return {
    ...state,
    phase,
    inFlight: false,
    requestedThreadId: null,
    snapshot,
    lastGoodSnapshot: snapshot,
    snapshotsByThread,
    error: null,
    summary,
    statusText: summary,
    staleNotice: "",
  };
}

/** 应用启动作业响应(POST /jianying-content/refresh 的 202 返回)。 */
export function applyRefreshStarted(state, { job } = {}) {
  if (!job || typeof job !== "object" || !job.job_id) {
    return applySyncFailure(state, { status: 0, detail: "响应格式异常" });
  }
  const jobThread = normalizeThreadId(job.thread_id);
  const requested = normalizeThreadId(state.requestedThreadId) ?? jobThread;
  return {
    ...state,
    phase: JIANYING_SYNC_PHASE.SYNCING,
    inFlight: true,
    requestedThreadId: requested,
    jobId: job.job_id,
    job,
    pollNotice: "",
    error: null,
    statusText: formatJobProgressText(job),
    staleNotice: "",
  };
}

/**
 * 应用轮询/启动返回的作业快照:
 * - 运行中:更新进度与当前阶段(面板实时刷新);
 * - 终态:成功/部分成功写入快照;失败保留上一次成功快照;
 * - 终态返回时若当前选择的 thread_id 已变化,不覆盖当前显示,按 thread_id 缓存并提示。
 */
export function applyJobSnapshot(state, { job, currentThreadId } = {}) {
  if (!job || typeof job !== "object" || !job.job_id) {
    return applySyncFailure(state, { status: 0, detail: "响应格式异常" });
  }
  const jobThread = normalizeThreadId(job.thread_id);
  const requested = normalizeThreadId(state.requestedThreadId) ?? jobThread;
  const current = normalizeThreadId(currentThreadId);

  if (!isJobTerminal(job)) {
    return {
      ...state,
      phase: JIANYING_SYNC_PHASE.SYNCING,
      inFlight: true,
      requestedThreadId: requested,
      jobId: job.job_id,
      job,
      pollNotice: "",
      error: null,
      statusText: formatJobProgressText(job),
      staleNotice: "",
    };
  }

  if (current !== requested) {
    const notice = `${threadLabel(requested)} 计算完成；当前已选择${threadLabel(current)}，未覆盖当前显示`;
    const snapshotsByThread = { ...(state.snapshotsByThread || {}) };
    if (isValidSnapshot(job.snapshot)) {
      const key = normalizeThreadId(job.snapshot.thread_id) || "__global__";
      snapshotsByThread[key] = job.snapshot;
    }
    return {
      ...state,
      phase: JIANYING_SYNC_PHASE.IDLE,
      inFlight: false,
      requestedThreadId: null,
      jobId: null,
      job: null,
      snapshotsByThread,
      error: null,
      pollNotice: "",
      statusText: notice,
      staleNotice: notice,
    };
  }

  if (String(job.status || "") === "failed") {
    const err = {
      status: job.error?.status_code,
      detail: job.error?.message || job.result_summary || "",
    };
    return applySyncFailure(state, err, job);
  }

  const snapshot = job.snapshot;
  if (!isValidSnapshot(snapshot)) {
    return applySyncFailure(state, { status: 0, detail: "响应格式异常" }, job);
  }
  const key = normalizeThreadId(snapshot.thread_id) || "__global__";
  const snapshotsByThread = { ...(state.snapshotsByThread || {}), [key]: snapshot };
  const summary = computeSummary(snapshot);
  const phase = snapshot.status === "partial"
    ? JIANYING_SYNC_PHASE.PARTIAL
    : JIANYING_SYNC_PHASE.SUCCESS;
  return {
    ...state,
    phase,
    inFlight: false,
    requestedThreadId: null,
    jobId: null,
    job,
    snapshot,
    lastGoodSnapshot: snapshot,
    snapshotsByThread,
    error: null,
    summary,
    statusText: summary || formatJobProgressText(job),
    staleNotice: "",
    pollNotice: "",
  };
}

/** 应用失败:保留上一次成功快照与摘要,按钮恢复可重试;job 可选(失败作业保留面板信息)。 */
export function applySyncFailure(state, error, job = null) {
  const normalized = normalizeSyncError(error);
  return {
    ...state,
    phase: JIANYING_SYNC_PHASE.ERROR,
    inFlight: false,
    requestedThreadId: null,
    jobId: null,
    job: job ?? null,
    pollNotice: "",
    error: normalized,
    statusText: `同步失败：${normalized.message}`,
    staleNotice: "",
  };
}

/**
 * 页面初始化恢复最近一次计算作业:
 * - 运行中:接管轮询状态(按钮禁用);
 * - 终态且任务与当前选择一致:恢复快照与面板结果;
 * - 终态但任务不一致:只在面板显示上次结果,不覆盖当前任务的详情。
 */
export function restoreJobState(state, { job, currentThreadId } = {}) {
  if (!job || typeof job !== "object" || !job.job_id) return state;
  const jobThread = normalizeThreadId(job.thread_id);
  const current = normalizeThreadId(currentThreadId);
  if (!isJobTerminal(job)) {
    return {
      ...state,
      phase: JIANYING_SYNC_PHASE.SYNCING,
      inFlight: true,
      requestedThreadId: jobThread,
      jobId: job.job_id,
      job,
      pollNotice: "",
      error: null,
      statusText: formatJobProgressText(job),
      staleNotice: "",
    };
  }
  if (jobThread !== current) {
    const notice = `上次计算属于${threadLabel(jobThread)}；当前选择${threadLabel(current)}，未覆盖当前显示`;
    return {
      ...state,
      jobId: null,
      job,
      phase: JIANYING_SYNC_PHASE.IDLE,
      inFlight: false,
      requestedThreadId: null,
      error: null,
      statusText: notice,
      staleNotice: notice,
    };
  }
  return applyJobSnapshot(
    { ...state, requestedThreadId: jobThread },
    { job, currentThreadId: current },
  );
}

function _categoryBadgeMeta(status, meta, raw) {
  if (!raw || (status !== "ok" && status !== "partial")) {
    return { statusLabel: meta.label, cls: meta.cls };
  }
  const badgeLabel = String(raw.badge_label || "").trim();
  if (badgeLabel) {
    const availability = String(raw.availability_status || "");
    return {
      statusLabel: badgeLabel,
      cls: availability === "ready" ? "jy-cat-ok" : "jy-cat-partial",
    };
  }
  if (raw.collection_status && raw.availability_status) {
    const collection = String(raw.collection_status);
    const availability = String(raw.availability_status);
    const prefix = collection === "ok" ? "资源库已读取" : "资源库部分异常";
    const suffix = availability === "ready" ? "缓存可用" : (availability === "partial" ? "缓存部分可用" : "缓存不可用");
    return {
      statusLabel: `${prefix} / ${suffix}`,
      cls: availability === "ready" ? "jy-cat-ok" : "jy-cat-partial",
    };
  }
  return { statusLabel: meta.label, cls: meta.cls };
}

function _categoryDisplayText(key, status, metrics, successCount, failureCount) {
  if (status === "pending" || status === "skipped" || status === "running") return "—";
  if (!metrics || typeof metrics !== "object") {
    return `成功 ${successCount} / 失败 ${failureCount}`;
  }
  if (key === "text") {
    const total = Number(metrics.total);
    const readable = Number(metrics.readable);
    if (Number.isFinite(total) && Number.isFinite(readable)) {
      return `文本可解析 ${readable}/${total}`;
    }
  }
  if (key === "flowers") {
    const ready = Number(metrics.cache_ready);
    const pool = Number(metrics.pool_total);
    if (Number.isFinite(ready) && Number.isFinite(pool)) {
      return `花字缓存就绪 ${ready}/${pool}`;
    }
  }
  if (key === "animations") {
    const intro = metrics.intro && typeof metrics.intro === "object" ? metrics.intro : null;
    const outro = metrics.outro && typeof metrics.outro === "object" ? metrics.outro : null;
    const parts = [];
    if (intro) {
      const ready = Number(intro.cache_ready);
      const pool = Number(intro.pool_total);
      if (Number.isFinite(ready) && Number.isFinite(pool)) {
        parts.push(`入场动画缓存可用 ${ready}/${pool}`);
      }
    }
    if (outro) {
      const pool = Number(outro.pool_total);
      if (Number.isFinite(pool)) {
        const ready = outro.cache_ready === null || outro.cache_ready === undefined
          ? "未计算"
          : String(Number(outro.cache_ready));
        parts.push(`出场动画缓存可用 ${ready}/${pool}`);
      }
    }
    if (parts.length) return parts.join(" · ");
  }
  return `成功 ${successCount} / 失败 ${failureCount}`;
}

function normalizeCategory(key, raw) {
  const label = raw?.label || JIANYING_CATEGORY_LABELS[key] || key;
  const status = String(raw?.status || "pending");
  const meta = CATEGORY_STATUS_META[status] || { label: status || "—", cls: "" };
  const badge = _categoryBadgeMeta(status, meta, raw);
  const issues = Array.isArray(raw?.issues) ? raw.issues : [];
  const successCount = Number(raw?.success_count) || 0;
  const failureCount = Number(raw?.failure_count) || 0;
  const metrics = raw?.metrics && typeof raw.metrics === "object" ? raw.metrics : null;
  return {
    key,
    label,
    status,
    statusLabel: badge.statusLabel,
    cls: badge.cls,
    collectionStatus: String(raw?.collection_status || ""),
    availabilityStatus: String(raw?.availability_status || ""),
    verificationStatus: String(raw?.verification_status || ""),
    cacheStatus: String(raw?.cache_status || ""),
    recoveryHint: String(raw?.recovery_hint || ""),
    metrics,
    displayText: _categoryDisplayText(key, status, metrics, successCount, failureCount),
    successCount,
    failureCount,
    issueCount: Number(raw?.issue_count) || issues.length || 0,
    summary: String(raw?.summary || ""),
    issues,
  };
}

function _metricsTextFromMetrics(metrics) {
  if (!metrics || typeof metrics !== "object") return "";
  const parts = [];
  const text = metrics.text;
  if (text && Number.isFinite(Number(text.total))) {
    parts.push(`文本可解析 ${Number(text.readable) || 0}/${Number(text.total) || 0}`);
  }
  const flowers = metrics.flowers;
  if (flowers && Number.isFinite(Number(flowers.pool_total))) {
    parts.push(`花字缓存就绪 ${Number(flowers.cache_ready) || 0}/${Number(flowers.pool_total) || 0}`);
  }
  const anims = metrics.animations;
  if (anims) {
    const intro = anims.intro || {};
    if (Number.isFinite(Number(intro.pool_total))) {
      parts.push(`入场动画缓存可用 ${Number(intro.cache_ready) || 0}/${Number(intro.pool_total) || 0}`);
    }
    const outro = anims.outro || {};
    if (Number.isFinite(Number(outro.pool_total))) {
      const ready = outro.cache_ready === null || outro.cache_ready === undefined
        ? "未计算"
        : String(Number(outro.cache_ready) || 0);
      parts.push(`出场动画缓存可用 ${ready}/${Number(outro.pool_total) || 0}`);
    }
  }
  return parts.join(" · ");
}

function normalizeIssues(rawIssues, categories) {
  const source = Array.isArray(rawIssues) && rawIssues.length
    ? rawIssues
    : categories.flatMap((cat) => (Array.isArray(cat.issues) ? cat.issues : []));
  const out = [];
  const seen = new Set();
  for (const item of source) {
    if (!item || typeof item !== "object") continue;
    const level = item.level === "error" ? "error" : "warning";
    const message = String(item.message || item.code || "").slice(0, 300);
    if (!message) continue;
    const key = `${level}|${item.category || ""}|${item.code || ""}|${message}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      level,
      levelLabel: level === "error" ? "错误" : "警告",
      category: String(item.category || ""),
      code: String(item.code || ""),
      message,
    });
  }
  return out;
}

/**
 * 左下方计算状态面板视图模型(纯函数,供 monitor.html 渲染):
 * 包含当前状态徽标、进度百分比、当前阶段/文案、三分类成功/失败数量、
 * 异常提示列表与最终结果。
 */
export function getComputePanelView(state) {
  const job = state?.job && typeof state.job === "object" ? state.job : null;
  const phaseError = state?.phase === JIANYING_SYNC_PHASE.ERROR && state?.error;
  const jobFailed = !!job && String(job.status || "") === "failed";

  if (phaseError && !jobFailed) {
    const message = String(state.error?.message || "计算失败");
    return {
      active: true,
      busy: false,
      status: "failed",
      badgeLabel: "失败",
      badgeClass: "jy-err",
      percent: 0,
      stageLabel: "",
      progressText: "失败",
      currentText: `计算失败：${message}`,
      categories: [],
      metrics: null,
      metricsText: "",
      countsText: "",
      successCount: 0,
      failureCount: 1,
      issueCount: 1,
      issues: [{ level: "error", levelLabel: "错误", category: "system", code: "request_failed", message }],
      resultSummary: `计算失败：${message}`,
      taskLabel: "",
      staleNotice: String(state?.staleNotice || ""),
    };
  }

  if (!job) {
    return {
      active: false,
      busy: false,
      status: "idle",
      badgeLabel: "尚未计算",
      badgeClass: "",
      percent: 0,
      stageLabel: "",
      progressText: "尚未计算",
      currentText: "",
      categories: [],
      metrics: null,
      metricsText: "",
      countsText: "",
      successCount: 0,
      failureCount: 0,
      issueCount: 0,
      issues: [],
      resultSummary: "",
      taskLabel: "",
      staleNotice: String(state?.staleNotice || ""),
    };
  }

  const status = String(job.status || "running");
  const meta = JOB_STATUS_META[status] || JOB_STATUS_META.running;
  const percent = clampPercent(job.percent);
  const rawCategories = job.categories || {};
  const categories = JIANYING_CATEGORY_ORDER.map((key) => {
    let raw;
    if (Array.isArray(rawCategories)) {
      raw = rawCategories.find((item) => item && item.key === key);
    } else {
      raw = rawCategories[key];
    }
    return normalizeCategory(key, raw || {});
  });
  const issues = normalizeIssues(job.issues, categories);
  const successCount = Number(job.success_count) || categories.reduce((sum, c) => sum + c.successCount, 0);
  const rawFailureCount = Number(job.failure_count) || categories.reduce((sum, c) => sum + c.failureCount, 0);
  const failureCount = status === "failed" ? Math.max(1, rawFailureCount) : rawFailureCount;
  const terminal = isJobTerminal(job);
  const stageLabel = terminal
    ? ""
    : [job.stage_label || "", `${percent}%`].filter(Boolean).join(" · ");
  const currentText = String(state?.pollNotice || job.current_text || "");
  const resultSummary = String(
    job.result_summary
    || (status === "failed" ? `计算失败：${job.error?.message || "未知错误"}` : ""),
  );
  const metrics = job.metrics && typeof job.metrics === "object" ? job.metrics : null;
  let metricParts = _metricsTextFromMetrics(metrics);
  if (!metricParts) {
    const catTexts = categories
      .filter((cat) => cat.metrics && cat.displayText && cat.displayText !== "—")
      .map((cat) => cat.displayText);
    if (catTexts.length) metricParts = catTexts.join(" · ");
  }
  const issueCount = issues.length || Number(job.issue_count) || 0;
  // 主体口径:有领域 metrics 时不再展示总 成功/失败 作为整体指标;旧 job 无 metrics 时才回退
  const countsText = metricParts
    ? `${metricParts}${issueCount ? ` · 异常提示 ${issueCount} 条` : ""}`
    : `成功 ${successCount} · 失败 ${failureCount} · 异常提示 ${issueCount} 条`;
  return {
    active: true,
    busy: state?.phase === JIANYING_SYNC_PHASE.SYNCING || !!state?.inFlight,
    status,
    badgeLabel: meta.badge,
    badgeClass: meta.cls,
    percent,
    stageLabel,
    progressText: stageLabel || `${meta.badge} ${percent}%`,
    currentText,
    categories,
    metrics,
    metricsText: countsText,
    countsText,
    // 兼容字段(已弃用):保留旧客户端读取,不作为页面主体指标
    successCount,
    failureCount,
    issueCount,
    issues,
    resultSummary,
    taskLabel: normalizeThreadId(job.thread_id) ? `任务 ${normalizeThreadId(job.thread_id)}` : "仅全局资源池",
    staleNotice: String(state?.staleNotice || ""),
  };
}
