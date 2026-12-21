// /web/tests/jianying_content_sync.test.mjs
//
// 第17期:WorkflowMonitor「更新剪映内容」纯逻辑层 + 页面静态契约单测。
// 运行:node --test web/tests/*.test.mjs

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  JIANYING_SYNC_BUTTON_LABEL,
  JIANYING_SYNC_PHASE,
  JIANYING_SYNCING_LABEL,
  applySyncFailure,
  applySyncResult,
  beginSync,
  buildSyncPayload,
  computeSummary,
  createJianyingSyncState,
  getSyncButtonView,
  normalizeSyncError,
  resolveRequestedThreadId,
} from "../static/jianying_content_sync.mjs";
import { CONSOLE_API_PATHS } from "../static/workflow_console.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = dirname(HERE);
const MONITOR_HTML = readFileSync(join(WEB_DIR, "monitor.html"), "utf-8");
const SYNC_MODULE_SRC = readFileSync(join(WEB_DIR, "static", "jianying_content_sync.mjs"), "utf-8");
const SYNC_MODULE_CODE = SYNC_MODULE_SRC.split("\n")
  .filter((line) => !line.trim().startsWith("//"))
  .join("\n");

const TID_A = "console-aaaaaaaaaaaa";
const TID_B = "console-bbbbbbbbbbbb";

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

test("初始状态 idle 且按钮文案为「更新剪映内容」", () => {
  const state = createJianyingSyncState();
  assert.equal(state.phase, JIANYING_SYNC_PHASE.IDLE);
  assert.equal(state.inFlight, false);
  assert.equal(state.snapshot, null);
  const view = getSyncButtonView(state);
  assert.equal(view.disabled, false);
  assert.equal(view.label, JIANYING_SYNC_BUTTON_LABEL);
  assert.equal(JIANYING_SYNC_BUTTON_LABEL, "更新剪映内容");
});

test("点击进入 syncing:按钮禁用、文案「同步中…」;同步中再次点击不重复请求", () => {
  const initial = createJianyingSyncState();
  const first = beginSync(initial, TID_A);
  assert.equal(first.shouldFetch, true);
  assert.equal(first.state.phase, JIANYING_SYNC_PHASE.SYNCING);
  assert.equal(first.state.inFlight, true);
  assert.equal(first.state.requestedThreadId, TID_A);
  const view = getSyncButtonView(first.state);
  assert.equal(view.disabled, true);
  assert.equal(view.label, JIANYING_SYNCING_LABEL);
  assert.equal(JIANYING_SYNCING_LABEL, "同步中…");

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

test("错误归一化:400/403/404/503/500/网络", () => {
  assert.match(normalizeSyncError({ code: 400, message: "x" }).message, /参数不合法/);
  assert.match(normalizeSyncError({ code: 403, message: "x" }).message, /CSRF/);
  assert.match(normalizeSyncError({ code: 404, message: "x" }).message, /任务不存在/);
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

test("API 路径契约已加入 CONSOLE_API_PATHS", () => {
  assert.equal(CONSOLE_API_PATHS.syncJianyingContent, "/api/console/jianying-content/sync");
});

test("纯逻辑模块无 DOM/fetch/EventSource 依赖,可在 Node 直接 import", () => {
  assert.equal(typeof globalThis.window, "undefined");
  assert.equal(typeof globalThis.document, "undefined");
  assert.doesNotMatch(SYNC_MODULE_CODE, /\bEventSource\b/);
  assert.doesNotMatch(SYNC_MODULE_CODE, /\blocation\.reload\b/);
});

test("monitor.html 静态契约:按钮位置/状态区/详情容器/窄屏规则/无重载副作用", () => {
  // 按钮在 h1 后、threadInput 前
  const h1 = MONITOR_HTML.indexOf("<h1>Workflow Monitor</h1>");
  const btn = MONITOR_HTML.indexOf('id="btnSyncJianyingContent"');
  const status = MONITOR_HTML.indexOf('id="jianyingSyncStatus"');
  const input = MONITOR_HTML.indexOf('id="threadInput"');
  assert.ok(h1 > 0 && btn > h1 && status > btn && input > status);

  // 按钮 title 简短说明,不塞完整快照内容
  const btnTag = MONITOR_HTML.slice(btn - 80, btn + 260);
  assert.match(btnTag, /只读/);
  assert.ok(btnTag.length < 500);

  // 详情容器默认折叠/隐藏,限高可滚动
  assert.match(MONITOR_HTML, /<details id="jianyingContentDetails" class="jy-details" hidden>/);
  assert.match(MONITOR_HTML, /\.jy-details-body\{[^}]*max-height:45vh;[^}]*overflow:auto/);
  assert.match(MONITOR_HTML, /<span id="jianyingSyncStatus" role="status" aria-live="polite" aria-busy="false">/);

  // 状态色使用 CSS 变量(双主题兼容)
  assert.match(MONITOR_HTML, /#jianyingSyncStatus\.jy-success\{ color:var\(--chip-done-text\); \}/);
  assert.match(MONITOR_HTML, /#jianyingSyncStatus\.jy-partial\{ color:var\(--chip-wait-text\); \}/);
  assert.match(MONITOR_HTML, /#jianyingSyncStatus\.jy-error\{ color:var\(--err-text\); \}/);

  // 窄屏规则存在且 topbar 高度保持 52px
  assert.match(MONITOR_HTML, /@media \(max-width: 1200px\)\{ #meta\{ display:none; \} \}/);
  assert.match(MONITOR_HTML, /@media \(max-width: 1020px\)\{ #counts\{ display:none;/);
  assert.match(MONITOR_HTML, /#topbar\{\s*height:52px;/);

  // 同步逻辑块不重载页面/不重连 SSE/不调用历史加载
  const start = MONITOR_HTML.indexOf("第17期:更新剪映内容(只读;不改草稿、不触发工作流、不重连 SSE)");
  const end = MONITOR_HTML.indexOf("// 页面就绪即展示历史任务", start);
  assert.ok(start > 0 && end > start);
  const block = MONITOR_HTML.slice(start, end);
  assert.doesNotMatch(block, /location\.reload/);
  assert.doesNotMatch(block, /EventSource/);
  assert.doesNotMatch(block, /loadHistory\(/);
  assert.doesNotMatch(block, /subscribe\(/);
  assert.match(block, /CONSOLE_API_PATHS\.syncJianyingContent/);
  assert.match(block, /postJson\(/);
});
