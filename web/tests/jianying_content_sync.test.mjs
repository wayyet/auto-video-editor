// /web/tests/jianying_content_sync.test.mjs
//
// 第17期:WorkflowMonitor「更新文字/花字/动画」纯逻辑层 + 左下方计算状态面板 + 页面静态契约单测。
// 运行:node --test web/tests/*.test.mjs

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  JIANYING_CATEGORY_ORDER,
  JIANYING_JOB_POLL_MS,
  JIANYING_JOB_TERMINAL_STATUSES,
  JIANYING_SYNC_BUTTON_LABEL,
  JIANYING_SYNC_PHASE,
  JIANYING_SYNCING_LABEL,
  applyJobSnapshot,
  applyRefreshStarted,
  applySyncFailure,
  applySyncResult,
  beginSync,
  buildSyncPayload,
  computeSummary,
  createJianyingSyncState,
  getComputePanelView,
  getSyncButtonView,
  isJobTerminal,
  normalizeSyncError,
  restoreJobState,
  resolveRequestedThreadId,
} from "../static/jianying_content_sync.mjs";
import { CONSOLE_API_PATHS } from "../static/workflow_console.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = dirname(HERE);
const MONITOR_HTML = readFileSync(join(WEB_DIR, "monitor.html"), "utf-8");
const RESOURCE_PAGE_HTML = readFileSync(join(WEB_DIR, "static", "jianying_resource_update.html"), "utf-8");
const SYNC_MODULE_SRC = readFileSync(join(WEB_DIR, "static", "jianying_content_sync.mjs"), "utf-8");
const SYNC_MODULE_CODE = SYNC_MODULE_SRC.split("\n")
  .filter((line) => !line.trim().startsWith("//"))
  .join("\n");

const TID_A = "console-aaaaaaaaaaaa";
const TID_B = "console-bbbbbbbbbbbb";
const JOB_ID = "job-1111111111111111";

function okSnapshot(threadId = TID_A) {
  return {
    ok: true,
    status: "ok",
    snapshot_id: "snap-1",
    synced_at: "2026-12-21T12:00:00+08:00",
    thread_id: threadId,
    task_status: "completed",
    text_content: {
      status: "ok",
      source: "draft+spec",
      zh: { status: "ok", items: [{ text: "你好" }, { text: "世界" }], unmatched: [], warnings: [] },
      en: { status: "ok", items: [{ text: "Hello" }], unmatched: [], warnings: [] },
      opening_title: { status: "ok", text: "开场" },
      warnings: [],
    },
    flowers: {
      status: "ok",
      pool_size: 2,
      items: [
        { name: "花A", cache_status: "ready" },
        { name: "花B", cache_status: "cache_missing" },
      ],
      selection_preview: { status: "selected", selected: { name: "花A" } },
      draft_applied: [],
      orphan_materials: [],
      warnings: [],
    },
    text_animations: {
      status: "ok",
      intro_pool_size: 78,
      cache_available_count: 2,
      items: [],
      selection_preview: { status: "selected", selected: { name: "兔子弹跳" } },
      draft_applied: [],
      orphan_materials: [],
      opening_title_animation: { status: "ok", candidates: [], draft_applied: [] },
      warnings: [],
    },
    warnings: [],
    meta: { config_note: "配置按服务进程启动时加载" },
  };
}

function partialSnapshot(threadId = TID_A) {
  const snap = okSnapshot(threadId);
  snap.status = "partial";
  snap.text_content.status = "partial";
  snap.text_content.en = { status: "not_present", items: [], unmatched: [], warnings: [] };
  snap.text_animations.status = "partial";
  snap.warnings = ["en:draft_not_present", "compat_table_unavailable"];
  return snap;
}

function pendingCategory(key, label) {
  return {
    key, label, status: "pending", raw_status: "",
    success_count: 0, failure_count: 0, issue_count: 0, issues: [], summary: "",
  };
}

function runningJob(overrides = {}) {
  return {
    ok: true,
    job_id: JOB_ID,
    thread_id: TID_A,
    status: "running",
    stage: "text",
    stage_label: "计算文字",
    percent: 10,
    current_text: "正在计算文字（草稿与 spec）…",
    categories: {
      text: {
        key: "text", label: "文字", status: "running", raw_status: "",
        success_count: 0, failure_count: 0, issue_count: 0, issues: [], summary: "",
      },
      flowers: pendingCategory("flowers", "花字"),
      animations: pendingCategory("animations", "动画"),
    },
    success_count: 0,
    failure_count: 0,
    issues: [],
    issue_count: 0,
    result_summary: "",
    snapshot: null,
    error: null,
    ...overrides,
  };
}

function completedJob(snapshot = okSnapshot(), overrides = {}) {
  const flowerIssues = [{
    level: "warning", category: "flowers", code: "flowers_cache_unavailable",
    message: "1 条启用花字本机缓存未就绪（就绪 1/2）",
  }];
  const animIssues = [{
    level: "warning", category: "animations", code: "animation_cache_unavailable",
    message: "76 条 intro 动画本机缓存不可用（可用 2/78）",
  }];
  return {
    ok: true,
    job_id: JOB_ID,
    thread_id: snapshot.thread_id,
    status: "completed",
    stage: "done",
    stage_label: "完成",
    percent: 100,
    current_text: "计算完成",
    categories: {
      text: {
        key: "text", label: "文字", status: "ok", raw_status: "ok",
        success_count: 3, failure_count: 0, issue_count: 0, issues: [],
        summary: "共 3 条 · 中文 2 条 · 英文 1 条 · 未匹配 0 条 · 来源 draft+spec",
      },
      flowers: {
        key: "flowers", label: "花字", status: "ok", raw_status: "ok",
        success_count: 1, failure_count: 1, issue_count: 1, issues: flowerIssues,
        summary: "资源池 2 条 · 就绪 1 · 可编译 1 · 草稿已应用 0",
      },
      animations: {
        key: "animations", label: "动画", status: "ok", raw_status: "ok",
        success_count: 2, failure_count: 76, issue_count: 1, issues: animIssues,
        summary: "intro 池 78 条 · 缓存可用 2 · verified 2 · SDK 兼容 78 · 草稿已应用 0 · Hook 候选可用 0/1",
      },
    },
    success_count: 6,
    failure_count: 77,
    issues: [...flowerIssues, ...animIssues],
    issue_count: 2,
    result_summary: "已完成 · 文字 3 条 · 花字 就绪 1/2 · 动画 缓存可用 2/78",
    snapshot,
    error: null,
    ...overrides,
  };
}

test("初始状态 idle 且按钮文案为「更新文字/花字/动画」", () => {
  const state = createJianyingSyncState();
  assert.equal(state.phase, JIANYING_SYNC_PHASE.IDLE);
  assert.equal(state.inFlight, false);
  assert.equal(state.snapshot, null);
  const view = getSyncButtonView(state);
  assert.equal(view.disabled, false);
  assert.equal(view.label, JIANYING_SYNC_BUTTON_LABEL);
  assert.equal(JIANYING_SYNC_BUTTON_LABEL, "更新文字/花字/动画");
  const panel = getComputePanelView(state);
  assert.equal(panel.active, false);
  assert.equal(panel.badgeLabel, "尚未计算");
  assert.equal(panel.percent, 0);
});

test("点击进入 syncing:按钮禁用、文案「计算中…」;计算中再次点击不重复请求", () => {
  const initial = createJianyingSyncState();
  const first = beginSync(initial, TID_A);
  assert.equal(first.shouldFetch, true);
  assert.equal(first.state.phase, JIANYING_SYNC_PHASE.SYNCING);
  assert.equal(first.state.inFlight, true);
  assert.equal(first.state.requestedThreadId, TID_A);
  const view = getSyncButtonView(first.state);
  assert.equal(view.disabled, true);
  assert.equal(view.label, JIANYING_SYNCING_LABEL);
  assert.equal(JIANYING_SYNCING_LABEL, "计算中…");

  const second = beginSync(first.state, TID_B);
  assert.equal(second.shouldFetch, false);
  assert.equal(second.state, first.state);
  assert.equal(second.state.requestedThreadId, TID_A);
});

test("请求 thread_id 优先级:输入框 → liveThreadId → URL → null", () => {
  assert.equal(
    resolveRequestedThreadId({ inputValue: "  console-1  ", liveThreadId: "console-2", urlThreadId: "console-3" }),
    "console-1",
  );
  assert.equal(
    resolveRequestedThreadId({ inputValue: "   ", liveThreadId: "console-2", urlThreadId: "console-3" }),
    "console-2",
  );
  assert.equal(
    resolveRequestedThreadId({ inputValue: "", liveThreadId: null, urlThreadId: "console-3" }),
    "console-3",
  );
  assert.equal(resolveRequestedThreadId({}), null);
  assert.deepEqual(buildSyncPayload(" console-1 "), { thread_id: "console-1" });
  assert.deepEqual(buildSyncPayload(""), { thread_id: null });
  assert.deepEqual(buildSyncPayload(null), { thread_id: null });
});

test("ok 快照 → success,摘要含中文/英文/花字 ready/intro 缓存", () => {
  const started = beginSync(createJianyingSyncState(), TID_A);
  const applied = applySyncResult(started.state, {
    snapshot: okSnapshot(),
    currentThreadId: TID_A,
  });
  assert.equal(applied.phase, JIANYING_SYNC_PHASE.SUCCESS);
  assert.equal(applied.inFlight, false);
  assert.equal(applied.snapshot.snapshot_id, "snap-1");
  assert.equal(applied.lastGoodSnapshot.snapshot_id, "snap-1");
  assert.match(applied.summary, /^已同步/);
  assert.match(applied.summary, /中文 2 条/);
  assert.match(applied.summary, /英文 1 条/);
  assert.match(applied.summary, /花字 ready 1\/2/);
  assert.match(applied.summary, /intro 缓存 2\/78/);
  assert.equal(getSyncButtonView(applied).disabled, false);
  assert.equal(getSyncButtonView(applied).label, JIANYING_SYNC_BUTTON_LABEL);
});

test("partial 快照 → partial,摘要显示未生成/不完整原因", () => {
  const started = beginSync(createJianyingSyncState(), TID_A);
  const snap = partialSnapshot();
  snap.text_content.zh.items = [{ text: "一" }, { text: "二" }];
  snap.text_content.en.items = [];
  const applied = applySyncResult(started.state, { snapshot: snap, currentThreadId: TID_A });
  assert.equal(applied.phase, JIANYING_SYNC_PHASE.PARTIAL);
  assert.equal(applied.snapshot.status, "partial");
  assert.match(applied.summary, /^部分同步 · 文字 2 条/);
  assert.match(applied.summary, /英文草稿未生成/);
  assert.match(applied.summary, /动画状态不完整/);
  assert.match(applied.summary, /警告 2 条/);
  assert.equal(applied.error, null);
});

test("无任务快照 → 仅全局资源池摘要", () => {
  const snap = partialSnapshot();
  snap.thread_id = null;
  snap.status = "partial";
  snap.text_content.status = "no_thread";
  snap.text_content.zh = { status: "no_thread", items: [], unmatched: [], warnings: [] };
  snap.text_content.en = { status: "no_thread", items: [], unmatched: [], warnings: [] };
  const summary = computeSummary(snap);
  assert.match(summary, /^仅更新全局资源池/);
  assert.match(summary, /花字 ready 1\/2/);
  assert.match(summary, /intro 缓存 2\/78/);
});

test("错误归一化:400/403/404/409/503/500/网络", () => {
  assert.match(normalizeSyncError({ code: 400, message: "x" }).message, /参数不合法/);
  assert.match(normalizeSyncError({ code: 403, message: "x" }).message, /CSRF/);
  assert.match(normalizeSyncError({ code: 404, message: "x" }).message, /任务不存在/);
  assert.match(
    normalizeSyncError({ status: 404, detail: "计算状态已丢失（服务可能已重启）" }).message,
    /计算状态已丢失/,
  );
  assert.match(normalizeSyncError({ code: 409, detail: "已有其它任务的计算正在进行" }).message, /已有其它任务/);
  assert.match(normalizeSyncError({ code: 503, message: "x" }).message, /服务暂不可用/);
  assert.match(normalizeSyncError({ code: 500, message: "x" }).message, /内部错误/);
  assert.match(normalizeSyncError(new TypeError("Failed to fetch")).message, /网络错误/);
  const normalized = normalizeSyncError({ code: 500, detail: "a".repeat(300) });
  assert.equal(normalized.detail.length, 200);
});

test("失败不覆盖上一次成功快照,按钮恢复可重试", () => {
  let state = beginSync(createJianyingSyncState(), TID_A).state;
  state = applySyncResult(state, { snapshot: okSnapshot(), currentThreadId: TID_A });
  const good = state.snapshot;
  const goodSummary = state.summary;

  state = beginSync(state, TID_A).state;
  state = applySyncFailure(state, { code: 503, message: "service unavailable" });
  assert.equal(state.phase, JIANYING_SYNC_PHASE.ERROR);
  assert.equal(state.snapshot, good);
  assert.equal(state.lastGoodSnapshot, good);
  assert.equal(state.summary, goodSummary);
  assert.match(state.statusText, /^同步失败：/);
  assert.match(state.error.message, /服务暂不可用/);
  assert.equal(getSyncButtonView(state).disabled, false);
  const panel = getComputePanelView(state);
  assert.equal(panel.active, true);
  assert.equal(panel.badgeLabel, "失败");
  assert.equal(panel.successCount, 0);
  assert.equal(panel.failureCount, 1);
  assert.equal(panel.issues.length, 1);
  assert.match(panel.resultSummary, /计算失败：/);

  // 可重试
  const retry = beginSync(state, TID_A);
  assert.equal(retry.shouldFetch, true);
  assert.equal(retry.state.phase, JIANYING_SYNC_PHASE.SYNCING);
  assert.equal(retry.state.error, null);
});

test("请求期间切换任务:旧响应不覆盖当前显示,按 thread_id 缓存并提示", () => {
  let state = beginSync(createJianyingSyncState(), TID_A).state;
  state = applySyncResult(state, { snapshot: okSnapshot(TID_A), currentThreadId: TID_A });
  const currentSnap = state.snapshot;

  // 用户发起对 B 的同步,随后又切回 A(或响应返回时当前选择为 B)
  state = beginSync(state, TID_B).state;
  const stale = applySyncResult(state, { snapshot: okSnapshot(TID_B), currentThreadId: TID_A });
  assert.equal(stale.phase, JIANYING_SYNC_PHASE.IDLE);
  assert.equal(stale.snapshot, currentSnap);
  assert.equal(stale.lastGoodSnapshot, currentSnap);
  assert.equal(stale.snapshotsByThread[TID_B].thread_id, TID_B);
  assert.match(stale.staleNotice, new RegExp(TID_B));
  assert.match(stale.staleNotice, new RegExp(TID_A));
  assert.match(stale.statusText, /未覆盖当前显示/);
});

test("响应格式异常按失败处理", () => {
  const state = beginSync(createJianyingSyncState(), TID_A).state;
  const failed = applySyncResult(state, { snapshot: { status: "weird" }, currentThreadId: TID_A });
  assert.equal(failed.phase, JIANYING_SYNC_PHASE.ERROR);
  assert.match(failed.error.detail, /响应格式异常/);
});

test("计算作业:启动与运行中阶段驱动面板进度/当前状态/分类", () => {
  assert.equal(JIANYING_JOB_POLL_MS, 600);
  assert.deepEqual(JIANYING_JOB_TERMINAL_STATUSES, ["completed", "partial", "failed"]);
  assert.deepEqual(JIANYING_CATEGORY_ORDER, ["text", "flowers", "animations"]);
  assert.equal(isJobTerminal(runningJob()), false);
  assert.equal(isJobTerminal(completedJob()), true);

  const started = beginSync(createJianyingSyncState(), TID_A).state;
  const startedState = applyRefreshStarted(started, { job: runningJob() });
  assert.equal(startedState.jobId, JOB_ID);
  assert.equal(startedState.phase, JIANYING_SYNC_PHASE.SYNCING);
  assert.equal(startedState.inFlight, true);
  assert.match(startedState.statusText, /正在计算文字/);
  assert.match(startedState.statusText, /10%/);

  let view = getComputePanelView(startedState);
  assert.equal(view.active, true);
  assert.equal(view.busy, true);
  assert.equal(view.badgeLabel, "计算中");
  assert.equal(view.badgeClass, "jy-run");
  assert.equal(view.percent, 10);
  assert.match(view.stageLabel, /计算文字/);
  assert.equal(view.currentText, "正在计算文字（草稿与 spec）…");
  assert.equal(view.categories.length, 3);
  assert.equal(view.categories[0].statusLabel, "计算中");
  assert.equal(view.categories[1].statusLabel, "等待中");
  assert.equal(view.taskLabel, `任务 ${TID_A}`);
  assert.equal(getSyncButtonView(startedState).label, "计算中…");

  // 第二阶段:文字完成、花字计算中
  const stage2 = runningJob({
    stage: "flowers",
    stage_label: "计算花字",
    percent: 45,
    current_text: "正在计算花字（资源池与缓存）…",
    categories: {
      text: {
        key: "text", label: "文字", status: "ok", raw_status: "ok",
        success_count: 3, failure_count: 0, issue_count: 0, issues: [], summary: "共 3 条",
      },
      flowers: {
        key: "flowers", label: "花字", status: "running", raw_status: "",
        success_count: 0, failure_count: 0, issue_count: 0, issues: [], summary: "",
      },
      animations: pendingCategory("animations", "动画"),
    },
    success_count: 3,
  });
  const state2 = applyJobSnapshot(startedState, { job: stage2, currentThreadId: TID_A });
  view = getComputePanelView(state2);
  assert.equal(view.percent, 45);
  assert.equal(view.categories[0].statusLabel, "成功");
  assert.equal(view.categories[0].successCount, 3);
  assert.equal(view.categories[1].statusLabel, "计算中");
  assert.equal(view.successCount, 3);
});

test("计算作业完成:success 写入快照,面板展示成功/失败数量、异常提示与最终结果", () => {
  let state = applyRefreshStarted(beginSync(createJianyingSyncState(), TID_A).state, { job: runningJob() });
  state = applyJobSnapshot(state, { job: completedJob(), currentThreadId: TID_A });
  assert.equal(state.phase, JIANYING_SYNC_PHASE.SUCCESS);
  assert.equal(state.inFlight, false);
  assert.equal(state.jobId, null);
  assert.equal(state.job.status, "completed");
  assert.equal(state.snapshot.snapshot_id, "snap-1");
  assert.match(state.summary, /^已同步/);
  assert.equal(getSyncButtonView(state).disabled, false);
  assert.equal(getSyncButtonView(state).label, JIANYING_SYNC_BUTTON_LABEL);

  const view = getComputePanelView(state);
  assert.equal(view.active, true);
  assert.equal(view.badgeLabel, "已完成");
  assert.equal(view.badgeClass, "jy-ok");
  assert.equal(view.percent, 100);
  assert.equal(view.successCount, 6);
  assert.equal(view.failureCount, 77);
  assert.equal(view.issueCount, 2);
  assert.equal(view.issues.length, 2);
  assert.equal(view.issues[0].level, "warning");
  assert.match(view.issues[0].message, /花字本机缓存未就绪/);
  assert.match(view.issues[1].message, /intro 动画本机缓存不可用/);
  assert.match(view.resultSummary, /^已完成/);
  assert.equal(view.categories[0].statusLabel, "成功");
  assert.equal(view.categories[1].successCount, 1);
  assert.equal(view.categories[1].failureCount, 1);
  assert.match(view.categories[1].summary, /就绪 1/);
});

test("指标 DTO:有领域 metrics 时主体按分类分母展示,分类 badge 使用真实状态", () => {
  const metrics = {
    text: { total: 3, readable: 3, unreadable: 0, ambiguous: 0, unmatched: 0, structural_issue_count: 0 },
    flowers: {
      collection_status: "ok", availability_status: "partial",
      pool_total: 2, enabled: 2, verified: 2, cache_ready: 1, cache_missing: 1,
    },
    animations: {
      intro: { pool_total: 78, verified: 2, cache_ready: 2, cache_missing: 76 },
      outro: { pool_total: 46, verified: 2, cache_ready: 1, cache_missing: 45 },
      loop: { pool_total: 52, verified: 0, cache_ready: null, cache_missing: null },
    },
    draft_associations: {
      materials_present: 34, segment_references: 17, ambiguous_associations: 0, gui_verified: "unknown",
    },
  };
  const baseJob = completedJob();
  const job = {
    ...baseJob,
    metrics,
    categories: {
      text: {
        ...baseJob.categories.text,
        badge_label: "可解析",
        collection_status: "ok",
        availability_status: "ready",
        metrics: metrics.text,
      },
      flowers: {
        ...baseJob.categories.flowers,
        badge_label: "资源库已读取 / 缓存部分可用",
        collection_status: "ok",
        availability_status: "partial",
        metrics: metrics.flowers,
      },
      animations: {
        ...baseJob.categories.animations,
        badge_label: "资源库已读取 / 缓存部分可用",
        collection_status: "ok",
        availability_status: "partial",
        metrics: metrics.animations,
      },
    },
  };
  const started = applyRefreshStarted(beginSync(createJianyingSyncState(), TID_A).state, {
    job: runningJob(),
  });
  const state = applyJobSnapshot(started, { job, currentThreadId: TID_A });
  const view = getComputePanelView(state);
  assert.equal(view.categories[0].statusLabel, "可解析");
  assert.equal(view.categories[0].displayText, "文本可解析 3/3");
  assert.equal(view.categories[1].statusLabel, "资源库已读取 / 缓存部分可用");
  assert.equal(view.categories[1].displayText, "花字缓存就绪 1/2");
  assert.equal(view.categories[2].statusLabel, "资源库已读取 / 缓存部分可用");
  assert.equal(
    view.categories[2].displayText,
    "入场动画缓存可用 2/78 · 出场动画缓存可用 1/46",
  );
  assert.ok(view.metrics);
  assert.equal(view.metrics.draft_associations.gui_verified, "unknown");
  assert.match(view.metricsText, /文本可解析 3\/3/);
  assert.match(view.metricsText, /花字缓存就绪 1\/2/);
  assert.match(view.metricsText, /入场动画缓存可用 2\/78/);
  assert.match(view.metricsText, /出场动画缓存可用 1\/46/);
  assert.doesNotMatch(view.metricsText, /成功 6/);
  // 兼容字段仍保留(供旧客户端)
  assert.equal(view.successCount, 6);
  assert.equal(view.failureCount, 77);
});

test("计算作业部分成功 → partial;失败作业 → error 且保留旧快照、面板显示失败异常", () => {
  let state = applyRefreshStarted(beginSync(createJianyingSyncState(), TID_A).state, { job: runningJob() });
  const partialJob = completedJob(partialSnapshot(), {
    status: "partial",
    result_summary: "部分成功 · 文字 2 条 · 异常/警告 2 条",
  });
  state = applyJobSnapshot(state, { job: partialJob, currentThreadId: TID_A });
  assert.equal(state.phase, JIANYING_SYNC_PHASE.PARTIAL);
  assert.equal(state.snapshot.status, "partial");
  assert.equal(getComputePanelView(state).badgeLabel, "部分成功");
  const goodSnapshot = state.snapshot;

  const failedJob = runningJob({
    status: "failed",
    percent: 10,
    current_text: "计算失败：任务不存在",
    result_summary: "计算失败：任务不存在",
    error: { status_code: 404, message: "任务不存在" },
    issues: [{
      level: "error", category: "text", code: "compute_failed", message: "任务不存在",
    }],
    issue_count: 1,
    categories: {
      text: {
        key: "text", label: "文字", status: "failed", raw_status: "unavailable",
        success_count: 0, failure_count: 1, issue_count: 1,
        issues: [{ level: "error", category: "text", code: "compute_failed", message: "任务不存在" }],
        summary: "",
      },
      flowers: pendingCategory("flowers", "花字"),
      animations: pendingCategory("animations", "动画"),
    },
    failure_count: 1,
  });
  state = beginSync(state, TID_A).state;
  state = applyRefreshStarted(state, { job: runningJob() });
  state = applyJobSnapshot(state, { job: failedJob, currentThreadId: TID_A });
  assert.equal(state.phase, JIANYING_SYNC_PHASE.ERROR);
  assert.equal(state.inFlight, false);
  assert.equal(state.snapshot, goodSnapshot);
  assert.equal(state.lastGoodSnapshot, goodSnapshot);
  assert.equal(state.job.status, "failed");
  assert.match(state.statusText, /^同步失败：/);
  assert.match(state.error.message, /任务不存在/);
  const view = getComputePanelView(state);
  assert.equal(view.active, true);
  assert.equal(view.badgeLabel, "失败");
  assert.equal(view.badgeClass, "jy-err");
  assert.equal(view.issues.length, 1);
  assert.equal(view.issues[0].level, "error");
  assert.match(view.issues[0].message, /任务不存在/);
  assert.match(view.resultSummary, /^计算失败：/);
  assert.equal(view.categories[0].statusLabel, "失败");
  assert.equal(getSyncButtonView(state).disabled, false);
});

test("作业终态返回时任务已切换:不覆盖当前显示并缓存快照", () => {
  let state = applyRefreshStarted(beginSync(createJianyingSyncState(), TID_A).state, { job: runningJob() });
  state = applyJobSnapshot(state, { job: completedJob(okSnapshot(TID_A)), currentThreadId: TID_A });
  const currentSnap = state.snapshot;

  state = beginSync(state, TID_B).state;
  const jobB = completedJob(okSnapshot(TID_B), { job_id: "job-b", thread_id: TID_B });
  state = applyRefreshStarted(state, { job: runningJob({ job_id: "job-b", thread_id: TID_B }) });
  const stale = applyJobSnapshot(state, { job: jobB, currentThreadId: TID_A });
  assert.equal(stale.phase, JIANYING_SYNC_PHASE.IDLE);
  assert.equal(stale.inFlight, false);
  assert.equal(stale.snapshot, currentSnap);
  assert.equal(stale.lastGoodSnapshot, currentSnap);
  assert.equal(stale.snapshotsByThread[TID_B].thread_id, TID_B);
  assert.match(stale.staleNotice, new RegExp(TID_B));
  assert.match(stale.staleNotice, new RegExp(TID_A));
  assert.match(stale.statusText, /未覆盖当前显示/);
  const view = getComputePanelView(stale);
  assert.equal(view.active, false);
  assert.equal(view.badgeLabel, "尚未计算");
  assert.match(view.staleNotice, new RegExp(TID_B));
});

test("restoreJobState:运行中恢复轮询,终态匹配恢复快照,不匹配只展示面板", () => {
  const initial = createJianyingSyncState();
  assert.equal(restoreJobState(initial, { job: null, currentThreadId: TID_A }), initial);

  const running = restoreJobState(initial, { job: runningJob(), currentThreadId: TID_A });
  assert.equal(running.phase, JIANYING_SYNC_PHASE.SYNCING);
  assert.equal(running.inFlight, true);
  assert.equal(running.jobId, JOB_ID);
  assert.equal(getSyncButtonView(running).disabled, true);

  const matched = restoreJobState(initial, { job: completedJob(), currentThreadId: TID_A });
  assert.equal(matched.phase, JIANYING_SYNC_PHASE.SUCCESS);
  assert.equal(matched.snapshot.snapshot_id, "snap-1");
  assert.equal(getComputePanelView(matched).badgeLabel, "已完成");

  const jobB = completedJob(okSnapshot(TID_B), { job_id: "job-b", thread_id: TID_B });
  const mismatched = restoreJobState(initial, { job: jobB, currentThreadId: TID_A });
  assert.equal(mismatched.phase, JIANYING_SYNC_PHASE.IDLE);
  assert.equal(mismatched.snapshot, null);
  assert.equal(mismatched.job.status, "completed");
  assert.match(mismatched.staleNotice, new RegExp(TID_B));
  assert.match(mismatched.staleNotice, new RegExp(TID_A));
  const view = getComputePanelView(mismatched);
  assert.equal(view.active, true);
  assert.equal(view.badgeLabel, "已完成");
  assert.match(view.staleNotice, /未覆盖当前显示/);
  assert.equal(view.taskLabel, `任务 ${TID_B}`);
});

test("API 路径契约已加入 CONSOLE_API_PATHS(含计算作业接口)", () => {
  assert.equal(CONSOLE_API_PATHS.syncJianyingContent, "/api/console/jianying-content/sync");
  assert.equal(CONSOLE_API_PATHS.refreshJianyingContent, "/api/console/jianying-content/refresh");
  assert.equal(CONSOLE_API_PATHS.refreshJianyingContentLatest, "/api/console/jianying-content/refresh/latest");
  assert.equal(
    CONSOLE_API_PATHS.refreshJianyingContentStatus("job-1"),
    "/api/console/jianying-content/refresh/job-1",
  );
});

test("纯逻辑模块无 DOM/fetch/EventSource 依赖,可在 Node 直接 import", () => {
  assert.equal(typeof globalThis.window, "undefined");
  assert.equal(typeof globalThis.document, "undefined");
  assert.doesNotMatch(SYNC_MODULE_CODE, /\bEventSource\b/);
  assert.doesNotMatch(SYNC_MODULE_CODE, /\blocation\.reload\b/);
});

test("剪映资源更新页静态契约:按钮/状态/计算面板与双主题样式已迁移", () => {
  const page = RESOURCE_PAGE_HTML;
  assert.match(page, /<title>剪映资源更新<\/title>/);
  assert.match(page, /<h1>剪映资源更新<\/h1>/);
  assert.match(page, /<a id="backToMonitor" href="\/">← 返回 Workflow Monitor<\/a>/);
  assert.match(page, /id="btnTheme"/);
  assert.match(page, /id="resourceToolbar"/);
  assert.match(page, /id="taskContextBar"/);

  // 工具栏顺序:更新文字/花字/动画 → 状态 → 归档 → 状态 → BGM
  const toolbar = page.slice(page.indexOf('<div id="resourceToolbar">'), page.indexOf('<div id="taskContextBar"'));
  const syncBtn = toolbar.indexOf('id="btnSyncJianyingContent"');
  const syncStatus = toolbar.indexOf('id="jianyingSyncStatus"');
  const archiveBtn = toolbar.indexOf('id="btnArchiveJianyingResources"');
  const archiveStatus = toolbar.indexOf('id="jianyingArchiveStatus"');
  const bgmBtn = toolbar.indexOf('id="btnHarvestBgm"');
  assert.ok(syncBtn > 0 && syncStatus > syncBtn && archiveBtn > syncStatus
    && archiveStatus > archiveBtn && bgmBtn > archiveStatus);
  assert.match(page, /id="btnSyncJianyingContent"[^>]*>更新文字\/花字\/动画<\/button>/);
  assert.doesNotMatch(page, />更新剪映内容<\/button>/);

  // 按钮 title 简短说明,不塞完整快照内容
  const syncAt = page.indexOf('id="btnSyncJianyingContent"');
  const btnTag = page.slice(syncAt - 80, syncAt + 260);
  assert.match(btnTag, /只读/);
  assert.ok(btnTag.length < 500);

  // 四个面板顺序:关键词表 → BGM → 计算 → 归档(位于主内容区)
  const mainStart = page.indexOf('<main id="resourceMain">');
  const keyword = page.indexOf('<section id="bgmKeywordPanel"');
  const harvest = page.indexOf('<section id="bgmHarvestPanel"');
  const compute = page.indexOf('<section id="jyComputePanel"');
  const archive = page.indexOf('<section id="jyArchivePanel"');
  assert.ok(mainStart > 0 && keyword > mainStart && harvest > keyword && compute > harvest && archive > compute);

  assert.match(page, /<section id="jyComputePanel" aria-label="文字\/花字\/动画计算状态">/);
  assert.match(page, /<span id="jyComputeBadge" class="st" role="status" aria-live="polite">尚未计算<\/span>/);
  for (const id of [
    "jyComputeBadge", "jyComputeStage", "jyComputeProgress", "jyComputeBar",
    "jyComputeCurrent", "jyComputeCategories", "jyComputeCounts", "jyComputeIssues",
    "jyComputeResult", "jyComputeHint",
  ]) {
    assert.match(page, new RegExp(`id="${id}"`));
  }
  assert.match(page, /id="jyComputeProgress" class="jy-progress" role="progressbar"/);
  assert.match(page, /id="jyComputeBar" class="jy-bar"/);
  assert.match(page, /<span id="jianyingSyncStatus" role="status" aria-live="polite" aria-busy="false">/);

  // 面板样式保持原有约束并复用双主题变量
  assert.match(page, /#jyComputePanel\{[^}]*flex:0 0 auto;[^}]*max-height:220px;[^}]*overflow:auto;/);
  assert.match(page, /\.jy-progress\{[^}]*background:var\(--border\);/);
  assert.match(page, /\.jy-bar\{[^}]*background:var\(--st-run\);/);
  assert.match(page, /\.jy-issues\{[^}]*max-height:72px;[^}]*overflow:auto;/);
  assert.match(page, /#jyComputeBadge\.jy-ok\{ color:var\(--chip-done-text\); border-color:var\(--st-done\); \}/);
  assert.match(page, /#jyComputeBadge\.jy-warn\{ color:var\(--chip-wait-text\); border-color:var\(--st-wait\); \}/);
  assert.match(page, /#jyComputeBadge\.jy-err\{ color:var\(--chip-fail-text\); border-color:var\(--st-fail\); \}/);
  assert.match(page, /#jianyingSyncStatus\.jy-success\{ color:var\(--chip-done-text\); \}/);
  assert.match(page, /#jianyingSyncStatus\.jy-partial\{ color:var\(--chip-wait-text\); \}/);
  assert.match(page, /#jianyingSyncStatus\.jy-error\{ color:var\(--err-text\); \}/);
  assert.match(page, /html\[data-theme="light"\]/);
  assert.match(page, /localStorage\.getItem\("wf_monitor_theme"\)/);
  assert.match(page, /#topbar\{\s*height:52px;/);

  // 模块接线:refresh 作业、严格任务匹配、BroadcastChannel 通知;不触碰 SSE/历史
  assert.match(page, /from "\/static\/jianying_content_sync\.mjs"/);
  assert.match(page, /CONSOLE_API_PATHS\.refreshJianyingContent\b/);
  assert.match(page, /CONSOLE_API_PATHS\.refreshJianyingContentStatus/);
  assert.match(page, /CONSOLE_API_PATHS\.refreshJianyingContentLatest/);
  assert.match(page, /postJson\(/);
  assert.match(page, /ensureCsrf\(/);
  assert.match(page, /getComputePanelView\(/);
  assert.match(page, /scheduleJianyingPoll\(/);
  assert.match(page, /isJobTerminal\(/);
  assert.match(page, /restoreJobState\(/);
  assert.match(page, /new BroadcastChannel\(JIANYING_SNAPSHOT_CHANNEL\)/);
  assert.match(page, /jianying_snapshot_updated/);
  assert.match(page, /function resolveResourcePageThreadId\(\)/);
  assert.match(page, /localStorage\.getItem\("wf_monitor_thread"\)/);
  assert.doesNotMatch(page, /\bEventSource\b/);
  assert.doesNotMatch(page, /loadHistory\(/);
  assert.doesNotMatch(page, /location\.reload/);
  assert.doesNotMatch(page, /\bsubscribe\(/);
});

test("原页迁移后反向隔离与正向保留:入口/详情/历史/SSE/topbar", () => {
  const html = MONITOR_HTML;
  for (const id of [
    "btnSyncJianyingContent", "jianyingSyncStatus",
    "btnArchiveJianyingResources", "jianyingArchiveStatus", "btnHarvestBgm",
    "bgmKeywordPanel", "bgmHarvestPanel", "jyComputePanel", "jyArchivePanel",
  ]) {
    assert.ok(!html.includes(`id="${id}"`), `monitor.html 不应再包含迁移 ID: ${id}`);
  }
  assert.doesNotMatch(html, /getComputePanelView\(|scheduleJianyingPoll\(|restoreJobState\(/);
  assert.doesNotMatch(html, /currentMonitorThreadId/);

  // 保留历史任务、节点区、右侧详情与快照 renderer
  assert.match(html, /<div id="history">/);
  assert.match(html, /<div id="nodes">/);
  assert.match(html, /<details id="jianyingContentDetails" class="jy-details" hidden>/);
  assert.match(html, /<summary id="jianyingDetailsSummary">剪映内容快照详情<\/summary>/);
  assert.match(html, /\.jy-details-body\{[^}]*max-height:45vh;[^}]*overflow:auto/);
  assert.match(html, /function currentJianyingThreadId\(\)/);
  assert.match(html, /new EventSource\(API_PATHS\.runEvents\(tid\)\)/);
  assert.match(html, /loadHistory\(/);

  // 入口按钮与 URL 传参调用原有 currentJianyingThreadId()
  assert.match(html, /id="btnJianyingResourceUpdate"[^>]*>剪映资源更新<\/button>/);
  assert.match(html, /btnJianyingResourceUpdate\.addEventListener\("click"/);
  assert.match(html, /const threadId = currentJianyingThreadId\(\);/);
  assert.match(html, /new URL\("\/static\/jianying_resource_update\.html", location\.origin\)/);
  assert.match(html, /url\.searchParams\.set\("thread_id", threadId\)/);
  assert.match(html, /window\.open\(url\.href, "_blank", "noopener,noreferrer"\)/);

  // 原页 topbar 动作区/主题/响应式规则保留
  assert.match(html, /\.topbar-actions\{ display:flex; align-items:center; gap:10px; margin-left:auto; \}/);
  assert.match(html, /href="\/console"/);
  assert.match(html, /href="\/node-map"/);
  assert.match(html, /id="btnTheme"/);
  assert.match(html, /#topbar\{\s*height:52px;/);
  assert.match(html, /@media \(max-width: 1200px\)\{ #meta\{ display:none; \} \}/);
  assert.match(html, /@media \(max-width: 1020px\)\{\s*#counts\{ display:none;/);
  assert.match(html, /@media \(max-width: 760px\)\{ #chip\{ display:none; \} \}/);

  // 右侧快照详情桥接(按 thread_id 过滤)
  assert.match(html, /new BroadcastChannel\(JIANYING_SNAPSHOT_CHANNEL\)/);
  assert.match(html, /jianying_snapshot_updated/);
  assert.match(html, /CONSOLE_API_PATHS\.refreshJianyingContentLatest/);
  assert.match(html, /refreshMonitorJianyingDetails/);
  assert.match(html, /normalizeThreadId\(msg\.thread_id\) !== normalizeThreadId\(currentJianyingThreadId\(\)\)/);
  assert.match(html, /normalizeThreadId\(job\.thread_id\) !== normalizeThreadId\(currentJianyingThreadId\(\)\)/);
  assert.match(html, /addEventListener\("pageshow"/);
  assert.match(html, /addEventListener\("focus"/);
  assert.match(html, /addEventListener\("pagehide"/);
});

test("页面层 latest 恢复严格校验 thread_id:不匹配不恢复也不发布快照", () => {
  const page = RESOURCE_PAGE_HTML;
  const initStart = page.indexOf("页面初始化恢复最近一次计算作业");
  const initEnd = page.indexOf("第17期:背景音乐收割", initStart);
  assert.ok(initStart > 0 && initEnd > initStart);
  const block = page.slice(initStart, initEnd);
  const matchIdx = block.indexOf("threadIdsMatch(job.thread_id, pageThreadId)");
  const restoreIdx = block.indexOf("restoreJobState(");
  assert.ok(matchIdx > 0 && restoreIdx > matchIdx);
  assert.match(block, /staleLatestNotice\("计算", job\.thread_id\)/);
  assert.match(page, /最近一次作业属于其他任务/);
  assert.ok(block.indexOf("publishJianyingSnapshot(") > restoreIdx);
});
