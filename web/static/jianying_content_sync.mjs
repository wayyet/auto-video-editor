// /web/static/jianying_content_sync.mjs
//
// 第17期:WorkflowMonitor「更新剪映内容」按钮纯逻辑层。
// 约束:本模块无 DOM / window / location / fetch / EventSource 依赖,
// 可在 Node 下直接 import 单测;所有副作用(请求/渲染)留在 monitor.html。

export const JIANYING_SYNC_PHASE = Object.freeze({
  IDLE: "idle",
  SYNCING: "syncing",
  SUCCESS: "success",
  PARTIAL: "partial",
  ERROR: "error",
});

export const JIANYING_SYNC_BUTTON_LABEL = "更新剪映内容";
export const JIANYING_SYNCING_LABEL = "同步中…";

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
  };
}

/** 按钮显示模型:同步中禁用 + 文案变「同步中…」,结束恢复。 */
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

/**
 * 开始同步。已在同步中 → shouldFetch=false(前端单飞,不发第二个请求)。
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
    },
  };
}

/** 归一化 API/网络错误(不暴露堆栈;detail 截断到 200 字符)。 */
export function normalizeSyncError(error) {
  const status = Number(error?.status ?? error?.code ?? 0) || 0;
  const rawDetail = typeof error?.detail === "string"
    ? error.detail
    : (typeof error?.message === "string" ? error.message : "");
  const detail = rawDetail.slice(0, 200);
  let message;
  if (status === 400) message = "请求参数不合法";
  else if (status === 403) message = "来源或 CSRF 校验失败，请刷新页面后重试";
  else if (status === 404) message = "任务不存在";
  else if (status === 503) message = "服务暂不可用（数据库/存储不可读）";
  else if (status === 500) message = "服务端内部错误";
  else if (status === 0) {
    message = /network|fetch|load failed/i.test(detail)
      ? "网络错误，无法连接监控服务"
      : (detail ? "同步失败" : "同步失败");
  } else message = "同步失败";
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
  const zhCount = countTextItems(text.zh);
  const enCount = countTextItems(text.en);

  if (text.status === "no_thread" || !snapshot.thread_id) {
    return `仅更新全局资源池 · 花字 ready ${flowerReady}/${flowerPool} · intro 缓存 ${introCache}/${introPool}`;
  }
  if (snapshot.status === "ok") {
    const parts = ["已同步", `中文 ${zhCount} 条`];
    if (enCount > 0) parts.push(`英文 ${enCount} 条`);
    parts.push(`花字 ready ${flowerReady}/${flowerPool}`);
    parts.push(`intro 缓存 ${introCache}/${introPool}`);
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
  const warnTail = warnCount > 0 && !reasons.length ? ` · 警告 ${warnCount} 条` : "";
  return head + tail + warnTail;
}

function isValidSnapshot(snapshot) {
  return !!snapshot
    && typeof snapshot === "object"
    && (snapshot.status === "ok" || snapshot.status === "partial");
}

/**
 * 应用成功响应:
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

/** 应用失败:保留上一次成功快照与摘要,按钮恢复可重试。 */
export function applySyncFailure(state, error) {
  const normalized = normalizeSyncError(error);
  return {
    ...state,
    phase: JIANYING_SYNC_PHASE.ERROR,
    inFlight: false,
    requestedThreadId: null,
    error: normalized,
    statusText: `同步失败：${normalized.message}`,
    staleNotice: "",
  };
}
