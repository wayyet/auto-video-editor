import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

import {
  DEFAULT_RESOURCE_UPDATE_HINT,
  RESOURCE_UPDATE_PHASE,
  RESOURCE_UPDATE_POLL_MS,
  applyGroupCatalog,
  applyGroupCatalogFailure,
  applyResourceUpdateFailure,
  applyResourceUpdateJobSnapshot,
  applyResourceUpdateStarted,
  applyResourceUpdateStale,
  beginResourceUpdate,
  buildResourceUpdatePayload,
  createResourceUpdateState,
  getGroupButtonViews,
  getResourceUpdatePanelView,
  isResourceUpdateJobTerminal,
  normalizeGroupCatalog,
  normalizeResourceUpdateError,
  restoreResourceUpdateJob,
} from "../static/jianying_resource_update.mjs";
import { CONSOLE_API_PATHS } from "../static/workflow_console.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = resolve(__dirname, "..");
const MODULE_CODE = readFileSync(resolve(WEB_DIR, "static/jianying_resource_update.mjs"), "utf8");
const PAGE = readFileSync(resolve(WEB_DIR, "static/jianying_resource_update.html"), "utf8");
const MONITOR = readFileSync(resolve(WEB_DIR, "monitor.html"), "utf8");
const ARCHIVE_MODULE = readFileSync(resolve(WEB_DIR, "static/jianying_resource_archive.mjs"), "utf8");
const TID = "console-3a7d66ab5c63";

function catalogPayload(overrides = {}) {
  const base = {
    ok: true,
    schema_version: 2,
    action_semantics: "local_cache_sync_archive",
    action_text: "扫描本地缓存并归档",
    scope: "task_draft",
    scope_text: "当前任务草稿（必须提供 thread_id）",
    job_persistence: "process_memory",
    job_persistence_text: "作业记录只保存在当前服务进程内",
    groups: [
      {
        key: "text_bubble",
        label: "更新文字气泡",
        category: "文字装饰",
        description: "气泡",
        kinds: ["text_bubble"],
        enabled: false,
        blocking_reasons: ["文字气泡：尚未完成实机证据采集（T-04）"],
        kind_specs: [{ kind: "text_bubble", label: "文字气泡", enabled: false }],
      },
      {
        key: "font",
        label: "更新字体",
        category: "文字装饰",
        description: "字体",
        kinds: ["font"],
        enabled: true,
        blocking_reasons: [],
        kind_specs: [{ kind: "font", label: "字体", enabled: true }],
      },
      {
        key: "video_effects",
        label: "更新视频画面/人物特效",
        category: "视频效果",
        description: "特效",
        kinds: ["video_scene_effect", "video_character_effect"],
        enabled: true,
        blocking_reasons: ["人物特效：待实机采样"],
        kind_specs: [
          { kind: "video_scene_effect", label: "视频场景特效", enabled: true },
          { kind: "video_character_effect", label: "人物特效", enabled: false },
        ],
      },
    ],
  };
  return { ...base, ...overrides };
}

function readyState() {
  return applyGroupCatalog(createResourceUpdateState(), catalogPayload());
}

function runningJob(overrides = {}) {
  return {
    ok: true,
    job_id: "job-1",
    thread_id: TID,
    group_key: "video_effects",
    group_label: "更新视频画面/人物特效",
    status: "running",
    completion: null,
    has_warnings: false,
    blocking_issue_count: 0,
    stage: "scan",
    stage_label: "扫描草稿",
    percent: 30,
    current_text: "正在只读解析当前草稿资源候选…",
    result: null,
    issues: [],
    issue_count: 0,
    result_summary: "",
    error: null,
    persistence: "process_memory",
    started_at: "2026-12-24T00:00:00+08:00",
    finished_at: null,
    ...overrides,
  };
}

function partialResult(overrides = {}) {
  return {
    status: "completed_with_warnings",
    completion: "partial",
    has_warnings: true,
    blocking_issue_count: 0,
    candidate_count: 2,
    added: 1,
    updated: 0,
    unchanged: 1,
    skipped: 0,
    failed: 0,
    archive_only: 0,
    repaired: 0,
    issues: [
      {
        code: "source_missing",
        kind: "video_scene_effect",
        message: "客户端缓存缺失",
        severity: "warning",
        blocks_completion: false,
      },
    ],
    group_key: "video_effects",
    group_label: "更新视频画面/人物特效",
    kinds: ["video_scene_effect", "video_character_effect"],
    blocking_reasons: ["人物特效：待实机采样"],
    kind_results: [
      {
        kind: "video_scene_effect",
        label: "视频场景特效",
        enabled: true,
        blocked: false,
        blocking_reason: "",
        counts: {
          candidate: 2, added: 1, updated: 0, unchanged: 1, skipped: 0,
          failed: 0, source_ready: 2, invalid_identity: 0,
        },
      },
      {
        kind: "video_character_effect",
        label: "人物特效",
        enabled: false,
        blocked: true,
        blocking_reason: "待实机采样",
        counts: {
          candidate: 0, added: 0, updated: 0, unchanged: 0, skipped: 0,
          failed: 0, source_ready: 0, invalid_identity: 0,
        },
      },
    ],
    counts: {
      candidate: 2, added: 1, updated: 0, unchanged: 1,
      skipped: 0, failed: 0, archive_only: 0, repaired: 0,
    },
    ...overrides,
  };
}

test("module is pure logic without DOM/fetch/browser globals", () => {
  for (const token of ["document.", "window.", "fetch(", "EventSource", "localStorage", "location.", "innerHTML", "setTimeout", "setInterval"]) {
    assert.equal(MODULE_CODE.includes(token), false, `module must not contain ${token}`);
  }
  assert.equal(RESOURCE_UPDATE_POLL_MS, 1200);
  assert.match(DEFAULT_RESOURCE_UPDATE_HINT, /不主动云端下载/);
  assert.match(DEFAULT_RESOURCE_UPDATE_HINT, /不修改剪映草稿/);
  assert.match(DEFAULT_RESOURCE_UPDATE_HINT, /不自动授予 GUI verified/);
  assert.match(DEFAULT_RESOURCE_UPDATE_HINT, /服务重启后旧任务不可查询/);
});

test("normalize/apply group catalog keeps server-controlled flags and reasons", () => {
  const normalized = normalizeGroupCatalog(catalogPayload());
  assert.equal(normalized.groups.length, 3);
  assert.equal(normalized.groups[0].enabled, false);
  assert.deepEqual(normalized.groups[0].blockingReasons, ["文字气泡：尚未完成实机证据采集（T-04）"]);
  assert.equal(normalized.groups[1].enabled, true);
  assert.equal(normalized.actionText, "扫描本地缓存并归档");
  assert.equal(normalized.scope, "task_draft");

  const state = readyState();
  assert.equal(state.catalogLoaded, true);
  assert.equal(state.groups.length, 3);
  assert.equal(state.kindsByGroup.video_effects.length, 2);

  const bad = applyGroupCatalog(createResourceUpdateState(), { groups: [{ key: "" }, null, "x"] });
  assert.equal(bad.catalogLoaded, false);
  assert.match(bad.catalogError, /为空或格式异常/);
  const failed = applyGroupCatalogFailure(createResourceUpdateState(), { status: 500, detail: "内部错误" });
  assert.equal(failed.catalogLoaded, false);
  assert.equal(failed.catalogError, "内部错误");
});

test("button views: disabled groups show server reason; thread and catalog required", () => {
  const notLoaded = getGroupButtonViews(createResourceUpdateState(), { threadId: TID });
  assert.equal(notLoaded.length, 0);

  const state = readyState();
  const withoutThread = getGroupButtonViews(state, { threadId: "" });
  const bubble = withoutThread.find((v) => v.key === "text_bubble");
  assert.equal(bubble.disabled, true);
  assert.match(bubble.disabledReason, /T-04/);
  const font = withoutThread.find((v) => v.key === "font");
  assert.equal(font.disabled, true);
  assert.match(font.disabledReason, /thread_id/);

  const withThread = getGroupButtonViews(state, { threadId: TID });
  const bubble2 = withThread.find((v) => v.key === "text_bubble");
  assert.equal(bubble2.disabled, true);
  assert.match(bubble2.disabledReason, /T-04/);
  assert.match(bubble2.title, /T-04/);
  const font2 = withThread.find((v) => v.key === "font");
  assert.equal(font2.disabled, false);
  assert.equal(font2.enabled, true);
  assert.equal(font2.label, "更新字体");

  const busy = { ...state, inFlight: true, phase: RESOURCE_UPDATE_PHASE.RUNNING, groupKey: "font" };
  const busyViews = getGroupButtonViews(busy, { threadId: TID });
  const fontBusy = busyViews.find((v) => v.key === "font");
  assert.equal(fontBusy.busy, true);
  assert.equal(fontBusy.disabled, true);
  assert.equal(fontBusy.label, "更新中…");
  const other = busyViews.find((v) => v.key === "video_effects");
  assert.equal(other.disabled, true);
  assert.match(other.disabledReason, /已有其它资源更新任务进行中/);
});

test("beginResourceUpdate guards thread/group/enabled and builds exact payload", () => {
  const state = readyState();
  const noThread = beginResourceUpdate(state, { threadId: "", groupKey: "font" });
  assert.equal(noThread.shouldFetch, false);
  assert.equal(noThread.state.phase, RESOURCE_UPDATE_PHASE.FAILED);
  assert.match(noThread.state.statusText, /thread_id/);

  const disabled = beginResourceUpdate(state, { threadId: TID, groupKey: "text_bubble" });
  assert.equal(disabled.shouldFetch, false);
  assert.equal(disabled.state.phase, RESOURCE_UPDATE_PHASE.FAILED);
  assert.equal(disabled.state.error.status, 409);
  assert.match(disabled.state.error.detail, /T-04/);

  const unknown = beginResourceUpdate(state, { threadId: TID, groupKey: "legacy_text" });
  assert.equal(unknown.shouldFetch, false);
  assert.equal(unknown.state.error.detail, "未知资源分组");

  const ok = beginResourceUpdate(state, { threadId: ` ${TID} `, groupKey: " video_effects " });
  assert.equal(ok.shouldFetch, true);
  assert.equal(ok.state.inFlight, true);
  assert.equal(ok.state.phase, RESOURCE_UPDATE_PHASE.STARTING);
  assert.equal(ok.state.threadId, TID);
  assert.equal(ok.state.groupKey, "video_effects");
  assert.equal(ok.state.groupLabel, "更新视频画面/人物特效");
  assert.equal(ok.state.groups.length, 3, "catalog must be preserved while starting");
  assert.deepEqual(buildResourceUpdatePayload(" tid ", " font "), { thread_id: "tid", group_key: "font" });

  const again = beginResourceUpdate(ok.state, { threadId: TID, groupKey: "font" });
  assert.equal(again.shouldFetch, false);
  assert.equal(again.state, ok.state);
});

test("job snapshots drive phases and per-kind panel view", () => {
  const startedState = beginResourceUpdate(readyState(), { threadId: TID, groupKey: "video_effects" }).state;
  let state = applyResourceUpdateStarted(startedState, { job: runningJob() });
  assert.equal(state.phase, RESOURCE_UPDATE_PHASE.RUNNING);
  assert.equal(state.inFlight, true);
  assert.equal(isResourceUpdateJobTerminal(state.job), false);
  let view = getResourceUpdatePanelView(state);
  assert.equal(view.busy, true);
  assert.equal(view.badgeLabel, "更新中");
  assert.equal(view.percent, 30);
  assert.match(view.progressText, /30%/);
  assert.equal(view.showResult, false);

  const partialJob = runningJob({
    status: "completed_with_warnings",
    completion: "partial",
    has_warnings: true,
    percent: 100,
    stage: "done",
    stage_label: "完成",
    current_text: "资源更新完成（部分成功）",
    result: partialResult(),
    issues: partialResult().issues,
    issue_count: 1,
    result_summary: "更新视频画面/人物特效：候选 2",
  });
  state = applyResourceUpdateJobSnapshot(state, { job: partialJob });
  assert.equal(state.phase, RESOURCE_UPDATE_PHASE.PARTIAL);
  assert.equal(state.inFlight, false);
  view = getResourceUpdatePanelView(state);
  assert.equal(view.phase, RESOURCE_UPDATE_PHASE.PARTIAL);
  assert.equal(view.badgeLabel, "部分成功");
  assert.equal(view.badgeClass, "jy-warn");
  assert.equal(view.completion, "partial");
  assert.equal(view.hasWarnings, true);
  assert.equal(view.showResult, true);
  assert.match(view.resultSummary, /更新视频画面\/人物特效/);
  assert.match(view.countsText, /候选 2/);
  assert.match(view.countsText, /新增 1/);
  assert.match(view.countsText, /未变化 1/);
  assert.equal(view.kindRows.length, 2);
  const sceneRow = view.kindRows[0];
  assert.equal(sceneRow.kind, "video_scene_effect");
  assert.equal(sceneRow.blocked, false);
  assert.equal(sceneRow.candidate, 2);
  assert.equal(sceneRow.identityValid, 2);
  assert.equal(sceneRow.cacheReady, 2);
  assert.equal(sceneRow.added, 1);
  assert.equal(sceneRow.unchanged, 1);
  const characterRow = view.kindRows[1];
  assert.equal(characterRow.blocked, true);
  assert.equal(characterRow.blockingReason, "待实机采样");
  assert.deepEqual(view.blockingReasons, ["人物特效：待实机采样"]);
  assert.equal(view.issues.length, 1);
  assert.equal(view.issues[0].level, "warning");
  assert.equal(view.issues[0].levelLabel, "警告");
});

test("identity-invalid counts and error codes map to blocking issues", () => {
  const job = runningJob({
    status: "completed_with_warnings",
    completion: "partial",
    result: partialResult({
      issues: [
        { code: "invalid_identity", kind: "video_scene_effect", message: "身份不合法", severity: "error" },
        { code: "copy_failed", kind: "video_scene_effect", message: "复制失败", severity: "error" },
      ],
      kind_results: [
        {
          kind: "video_scene_effect",
          label: "视频场景特效",
          enabled: true,
          blocked: false,
          blocking_reason: "",
          counts: { candidate: 3, added: 0, updated: 0, unchanged: 0, skipped: 0, failed: 2, source_ready: 1, invalid_identity: 1 },
        },
      ],
      blocking_issue_count: 1,
    }),
  });
  const state = applyResourceUpdateJobSnapshot(readyState(), { job });
  const view = getResourceUpdatePanelView(state);
  assert.equal(view.blockingIssueCount, 1);
  assert.equal(view.kindRows[0].identityValid, 2);
  assert.equal(view.kindRows[0].cacheReady, 1);
  assert.equal(view.kindRows[0].failed, 2);
  const invalid = view.issues.find((it) => it.code === "invalid_identity");
  const copy = view.issues.find((it) => it.code === "copy_failed");
  assert.equal(invalid.level, "error");
  assert.equal(copy.level, "error");
});

test("complete and failed jobs produce terminal phases", () => {
  let state = applyResourceUpdateStarted(
    beginResourceUpdate(readyState(), { threadId: TID, groupKey: "font" }).state,
    { job: runningJob({ group_key: "font", group_label: "更新字体" }) },
  );
  const completeJob = runningJob({
    job_id: "job-2",
    group_key: "font",
    group_label: "更新字体",
    status: "completed",
    completion: "complete",
    has_warnings: false,
    percent: 100,
    stage: "done",
    result: {
      status: "completed",
      completion: "complete",
      has_warnings: false,
      blocking_issue_count: 0,
      candidate_count: 1,
      added: 1,
      updated: 0,
      unchanged: 0,
      skipped: 0,
      failed: 0,
      issues: [],
      kind_results: [
        {
          kind: "font", label: "字体", enabled: true, blocked: false, blocking_reason: "",
          counts: { candidate: 1, added: 1, updated: 0, unchanged: 0, skipped: 0, failed: 0, source_ready: 1, invalid_identity: 0 },
        },
      ],
    },
  });
  state = applyResourceUpdateJobSnapshot(state, { job: completeJob });
  assert.equal(isResourceUpdateJobTerminal(completeJob), true);
  assert.equal(state.phase, RESOURCE_UPDATE_PHASE.COMPLETED);
  assert.equal(getResourceUpdatePanelView(state).badgeLabel, "已完成");

  const failedJob = runningJob({
    status: "failed",
    completion: "failed",
    error: { status_code: 409, message: "资源分组尚未启用：测试原因" },
    issues: [{ code: "resource_group_not_enabled", message: "资源分组尚未启用：测试原因", severity: "error" }],
  });
  const failedState = applyResourceUpdateJobSnapshot(state, { job: failedJob });
  assert.equal(failedState.phase, RESOURCE_UPDATE_PHASE.FAILED);
  assert.equal(failedState.inFlight, false);
  const failedView = getResourceUpdatePanelView(failedState);
  assert.equal(failedView.badgeLabel, "失败");
  assert.match(failedView.resultSummary, /资源更新失败/);
  assert.equal(failedView.issues[0].level, "error");
});

test("request failures normalize status codes and never leak raw objects", () => {
  assert.equal(normalizeResourceUpdateError({ status: 400 }).detail, "请求参数不合法");
  assert.equal(normalizeResourceUpdateError({ status: 403 }).detail, "来源或 CSRF 校验失败，请刷新页面后重试");
  assert.equal(normalizeResourceUpdateError({ status: 404 }).detail, "任务不存在");
  assert.match(normalizeResourceUpdateError({ status: 409 }).detail, /尚未启用|正在进行/);
  assert.equal(normalizeResourceUpdateError({ status: 503 }).detail, "服务暂不可用（数据库/存储不可读）");
  const state = applyResourceUpdateFailure(readyState(), { status: 404, detail: "资源更新状态已丢失" });
  assert.equal(state.phase, RESOURCE_UPDATE_PHASE.FAILED);
  assert.equal(state.inFlight, false);
  assert.equal(state.statusText, "资源更新失败：资源更新状态已丢失");
  const bad = applyResourceUpdateStarted(state, { job: null });
  assert.equal(bad.phase, RESOURCE_UPDATE_PHASE.FAILED);
  assert.equal(bad.error.detail, "响应格式异常");
});

test("restoreResourceUpdateJob marks other-task jobs stale and restores same-task jobs", () => {
  const initial = readyState();
  const stale = restoreResourceUpdateJob(initial, {
    job: runningJob({ thread_id: "console-other", group_key: "font" }),
    currentThreadId: TID,
  });
  assert.equal(stale.phase, RESOURCE_UPDATE_PHASE.STALE);
  assert.equal(stale.inFlight, false);
  assert.match(stale.staleNotice, /console-other/);
  const staleView = getResourceUpdatePanelView(stale);
  assert.equal(staleView.active, true);
  assert.match(staleView.staleNotice, /当前显示任务/);
  assert.equal(getResourceUpdatePanelView(applyResourceUpdateStale(initial, "旧任务")).phase, RESOURCE_UPDATE_PHASE.STALE);

  const restored = restoreResourceUpdateJob(initial, {
    job: runningJob({ job_id: "job-9", thread_id: TID, group_key: "font", group_label: "更新字体" }),
    currentThreadId: TID,
  });
  assert.equal(restored.phase, RESOURCE_UPDATE_PHASE.RUNNING);
  assert.equal(restored.jobId, "job-9");
  assert.equal(restored.groupLabel, "更新字体");
  assert.equal(restored.threadId, TID);
});

test("API path constants keep legacy archive paths and add scoped resource paths", () => {
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResources, "/api/console/jianying-content/archive");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesLatest, "/api/console/jianying-content/archive/latest");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesStatus("a/b"), "/api/console/jianying-content/archive/a%2Fb");
  assert.equal(CONSOLE_API_PATHS.jianyingResourceGroups, "/api/console/jianying-resources/groups");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourceGroup, "/api/console/jianying-resources/archive");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourceGroupLatest, "/api/console/jianying-resources/archive/latest");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourceGroupStatus("x y"), "/api/console/jianying-resources/archive/x%20y");
});

test("page keeps existing three buttons/panels intact and adds seven grouped disabled buttons", () => {
  for (const marker of [
    'id="btnSyncJianyingContent"', 'id="btnArchiveJianyingResources"', 'id="btnHarvestBgm"',
    "更新文字/花字/动画", "归档当前草稿资源", "背景音乐收割",
    'id="jyComputePanel"', 'id="jyArchivePanel"', 'id="bgmHarvestPanel"',
    'import { CONSOLE_API_PATHS', "CONSOLE_API_PATHS.archiveJianyingResources,",
    "buildArchivePayload(pageThreadId)",
  ]) {
    assert.ok(PAGE.includes(marker), `page missing legacy marker: ${marker}`);
  }
  // monitor 页不承载资源更新按钮
  assert.equal(MONITOR.includes("btnResourceGroup-"), false);
  assert.equal(MONITOR.includes("jyResourceGroupPanel"), false);

  const expectedButtons = [
    ["text_bubble", "更新文字气泡"],
    ["font", "更新字体"],
    ["transition", "更新转场"],
    ["video_effects", "更新视频画面/人物特效"],
    ["filter", "更新滤镜"],
    ["sticker", "更新贴纸"],
    ["audio_effects", "更新音频场景音/音色/声音成曲"],
  ];
  for (const [key, label] of expectedButtons) {
    const re = new RegExp(`<button[^>]*id="btnResourceGroup-${key}"[^>]*data-group-key="${key}"[^>]*disabled[^>]*>${label}</button>`);
    assert.match(PAGE, re, `missing grouped button ${key}`);
  }
  assert.match(PAGE, /id="resourceGroupToolbar"/);
  for (const category of ["文字装饰", "视频效果", "贴纸", "音频"]) {
    assert.ok(PAGE.includes(`data-category="${category}"`), `missing category ${category}`);
  }
  // 接线约定:服务端快照驱动禁用/原因、显式 payload、无任务先拦截、清理轮询
  assert.ok(PAGE.includes('from "/static/jianying_resource_update.mjs"'));
  assert.ok(PAGE.includes("applyGroupCatalog(resourceUpdateState, data)"));
  assert.ok(PAGE.includes("getGroupButtonViews(resourceUpdateState, { threadId: pageThreadId })"));
  assert.ok(PAGE.includes("btn.disabled = view.disabled;"));
  assert.ok(PAGE.includes("CONSOLE_API_PATHS.jianyingResourceGroups"));
  assert.ok(PAGE.includes("CONSOLE_API_PATHS.archiveJianyingResourceGroup,"));
  assert.ok(PAGE.includes("CONSOLE_API_PATHS.archiveJianyingResourceGroupStatus(jobId)"));
  assert.ok(PAGE.includes("CONSOLE_API_PATHS.archiveJianyingResourceGroupLatest"));
  assert.ok(PAGE.includes("buildResourceUpdatePayload(pageThreadId, groupKey)"));
  assert.ok(PAGE.includes('id="jyResourceGroupPanel"'));
  const clickAt = PAGE.indexOf('resourceGroupToolbar.querySelectorAll("button[data-group-key]")');
  const guardAt = PAGE.indexOf("if (!pageThreadId)", clickAt);
  const payloadAt = PAGE.indexOf("buildResourceUpdatePayload(pageThreadId, groupKey)", clickAt);
  assert.ok(clickAt > 0 && guardAt > clickAt && payloadAt > guardAt, "no-thread guard must precede POST");
  assert.ok(PAGE.includes("window.addEventListener(\"pagehide\", cleanupResourcePolling)"));
  // 旧模块未被改写
  assert.equal(ARCHIVE_MODULE.includes("resourceGroup"), false);
});
