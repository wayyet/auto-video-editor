import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

import {
  ARCHIVE_HINT_TEXT,
  ARCHIVE_PHASE,
  JIANYING_ARCHIVE_POLL_MS,
  applyArchiveFailure,
  applyArchiveJobSnapshot,
  applyArchiveStarted,
  beginArchive,
  buildArchivePayload,
  createArchiveState,
  getArchiveButtonView,
  getArchivePanelView,
  getArchiveStatusView,
  isArchiveJobTerminal,
  normalizeArchiveError,
  restoreArchiveJob,
} from "../static/jianying_resource_archive.mjs";
import { CONSOLE_API_PATHS } from "../static/workflow_console.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WEB_DIR = resolve(__dirname, "..");
const MODULE_CODE = readFileSync(resolve(WEB_DIR, "static/jianying_resource_archive.mjs"), "utf8");
const MONITOR_HTML = readFileSync(resolve(WEB_DIR, "monitor.html"), "utf8");
const RESOURCE_PAGE_HTML = readFileSync(resolve(WEB_DIR, "static/jianying_resource_update.html"), "utf8");
const TID = "console-3a7d66ab5c63";

function runningJob(overrides = {}) {
  return {
    ok: true,
    job_id: "job-a",
    thread_id: TID,
    status: "running",
    stage: "prepare",
    stage_label: "校验资源",
    percent: 52,
    current_text: "正在校验缓存完整性并暂存资源包…",
    result: null,
    issues: [],
    error: null,
    ...overrides,
  };
}

function completedJob(overrides = {}) {
  return {
    ok: true,
    job_id: "job-a",
    thread_id: TID,
    status: "completed",
    stage: "done",
    stage_label: "完成",
    percent: 100,
    current_text: "归档完成",
    result: {
      status: "completed",
      candidate_count: 16,
      added: 16,
      updated: 0,
      unchanged: 0,
      skipped: 0,
      failed: 0,
      archive_only: 0,
      repaired: 0,
      issues: [],
      registry_version: "abc",
      projection_status: "updated",
    },
    issues: [],
    error: null,
    ...overrides,
  };
}

test("初始状态:空闲提示与只读边界文案", () => {
  const state = createArchiveState();
  assert.equal(state.phase, ARCHIVE_PHASE.IDLE);
  const btn = getArchiveButtonView(state);
  assert.equal(btn.disabled, false);
  assert.equal(btn.label, "归档当前草稿资源");
  const panel = getArchivePanelView(state);
  assert.equal(panel.active, false);
  assert.equal(panel.badgeLabel, "尚未归档");
  assert.match(panel.hintText, /不修改剪映草稿/);
  assert.match(panel.hintText, /不调用剪映客户端、不主动下载资源/);
  assert.match(panel.hintText, /不会自动授予资源 verified/);
  assert.match(panel.hintText, /归档成功不等于剪映能够渲染该资源/);
  assert.match(panel.hintText, /仅项目归档存在、剪映客户端缓存缺失的资源不会进入草稿编译/);
  assert.match(panel.hintText, /服务进程内/);
  assert.doesNotMatch(panel.hintText, /已渲染|花字已写入剪映/);
  assert.match(ARCHIVE_HINT_TEXT, /只写项目 resource\//);
});

test("空 thread_id 不发起请求并给出错误提示", () => {
  const started = beginArchive(createArchiveState(), "   ");
  assert.equal(started.shouldFetch, false);
  assert.equal(started.state.phase, ARCHIVE_PHASE.ERROR);
  assert.match(started.state.statusText, /请先选择当前任务/);
});

test("点击归档:立即禁用、请求体仅含 thread_id、运行/完成/部分成功/失败状态", () => {
  const started = beginArchive(createArchiveState(), TID);
  assert.equal(started.shouldFetch, true);
  assert.deepEqual(buildArchivePayload(TID), { thread_id: TID });
  assert.equal(started.state.inFlight, true);
  assert.equal(getArchiveButtonView(started.state).disabled, true);
  assert.equal(getArchiveStatusView(started.state).className, "jy-syncing");

  const running = applyArchiveStarted(started.state, { job: runningJob() });
  assert.equal(running.phase, ARCHIVE_PHASE.SYNCING);
  assert.equal(running.inFlight, true);
  const runView = getArchivePanelView(running);
  assert.equal(runView.busy, true);
  assert.equal(runView.badgeLabel, "归档中");
  assert.equal(runView.percent, 52);
  assert.match(runView.currentText, /正在校验/);

  const done = applyArchiveJobSnapshot(running, { job: completedJob() });
  assert.equal(done.phase, ARCHIVE_PHASE.SUCCESS);
  assert.equal(done.inFlight, false);
  const doneView = getArchivePanelView(done);
  assert.equal(doneView.badgeLabel, "已完成");
  assert.equal(doneView.badgeClass, "jy-ok");
  assert.equal(
    doneView.countsText,
    "候选 16 · 新增 16 · 更新 0 · 未变化 0 · 仅归档存在 0 · 源缺失跳过 0 · 失败 0 · 阻断问题 0",
  );
  assert.equal(doneView.archiveOnlyNotice, "");
  assert.match(doneView.resultSummary, /资源包已归档/);
  assert.doesNotMatch(doneView.resultSummary, /已写入剪映/);
  assert.equal(getArchiveButtonView(done).disabled, false);

  const partialJob = completedJob({
    status: "completed_with_warnings",
    result: {
      ...completedJob().result,
      skipped: 1,
      failed: 0,
      issues: [{ code: "source_missing", kind: "animation", effect_id: "40877554", message: "资源缓存目录不存在，已跳过" }],
    },
    issues: [{ code: "source_missing", kind: "animation", effect_id: "40877554", message: "资源缓存目录不存在，已跳过" }],
  });
  const partial = applyArchiveJobSnapshot(running, { job: partialJob });
  assert.equal(partial.phase, ARCHIVE_PHASE.PARTIAL);
  assert.equal(getArchivePanelView(partial).badgeLabel, "部分成功");
  assert.equal(getArchivePanelView(partial).issues.length, 1);

  const failedJob = completedJob({
    status: "failed",
    result: null,
    error: { status_code: 409, message: "归档写入锁被占用，请稍后重试" },
  });
  const failed = applyArchiveJobSnapshot(running, { job: failedJob });
  assert.equal(failed.phase, ARCHIVE_PHASE.ERROR);
  const failedView = getArchivePanelView(failed);
  assert.equal(failedView.badgeLabel, "失败");
  assert.match(failedView.resultSummary, /归档失败/);
  assert.match(failedView.resultSummary, /锁被占用/);
  assert.equal(getArchiveButtonView(failed).disabled, false);
});

test("新 completion 字段:complete+普通提示显示已完成（有提示）,不再误判部分成功", () => {
  const hintIssue = {
    code: "duplicate_ref_in_segment",
    kind: "flower",
    effect_id: "7407340226189757733",
    md5: "",
    message: "同段存在重复引用",
    severity: "info",
    blocks_completion: false,
    source_scope: "draft",
  };
  const hintJob = completedJob({
    status: "completed_with_warnings",
    completion: "complete",
    has_warnings: true,
    blocking_issue_count: 0,
    issues: [hintIssue],
    result: {
      ...completedJob().result,
      status: "completed_with_warnings",
      completion: "complete",
      has_warnings: true,
      blocking_issue_count: 0,
      issues: [hintIssue],
    },
  });
  const started = applyArchiveStarted(beginArchive(createArchiveState(), TID).state, {
    job: runningJob(),
  });
  const state = applyArchiveJobSnapshot(started, { job: hintJob });
  assert.equal(state.phase, ARCHIVE_PHASE.SUCCESS);
  const view = getArchivePanelView(state);
  assert.equal(view.completion, "complete");
  assert.equal(view.hasWarnings, true);
  assert.equal(view.blockingIssueCount, 0);
  assert.equal(view.badgeLabel, "已完成（有提示）");
  assert.equal(view.badgeClass, "jy-ok");
  assert.equal(view.issues.length, 1);
  assert.equal(view.issues[0].severity, "info");
  assert.equal(view.issues[0].levelLabel, "提示");
  assert.match(view.resultSummary, /资源包已归档（有提示）/);

  // completion=partial(source_missing) 仍展示部分成功,且 severity 映射为警告/错误
  const partialJob = completedJob({
    status: "completed_with_warnings",
    completion: "partial",
    has_warnings: true,
    blocking_issue_count: 1,
    issues: [{
      code: "source_missing", message: "资源缓存目录不存在，已跳过",
      severity: "warning", blocks_completion: true, source_scope: "resource",
    }],
    result: {
      ...completedJob().result,
      skipped: 1,
      completion: "partial",
      has_warnings: true,
      blocking_issue_count: 1,
      issues: [{
        code: "source_missing", message: "资源缓存目录不存在，已跳过",
        severity: "warning", blocks_completion: true, source_scope: "resource",
      }],
    },
  });
  const partialState = applyArchiveJobSnapshot(started, { job: partialJob });
  assert.equal(partialState.phase, ARCHIVE_PHASE.PARTIAL);
  const partialView = getArchivePanelView(partialState);
  assert.equal(partialView.badgeLabel, "部分成功");
  assert.equal(partialView.completion, "partial");
  assert.equal(partialView.issues[0].level, "warning");
  assert.equal(partialView.issues[0].levelLabel, "警告");
});

test("archive_only 结果:区分仅归档存在与客户端缓存缺失,展示 issue code 与下一步提示", () => {
  const archiveOnlyIssue = {
    code: "client_cache_missing_archive_present",
    kind: "animation",
    effect_id: "40877554",
    md5: "00b40103690bfb45e0125592b6ec0f5c",
    message: "剪映客户端缓存缺失，但项目归档副本完整，按未变化处理；如需在草稿中使用，请先在剪映 GUI 打开草稿触发缓存下载",
    severity: "info",
    blocks_completion: false,
    source_scope: "resource",
  };
  const job = completedJob({
    status: "completed_with_warnings",
    completion: "complete",
    has_warnings: true,
    blocking_issue_count: 0,
    issues: [archiveOnlyIssue],
    result: {
      ...completedJob().result,
      status: "completed_with_warnings",
      completion: "complete",
      has_warnings: true,
      blocking_issue_count: 0,
      unchanged: 1,
      archive_only: 1,
      issues: [archiveOnlyIssue],
    },
  });
  const started = applyArchiveStarted(beginArchive(createArchiveState(), TID).state, {
    job: runningJob(),
  });
  const state = applyArchiveJobSnapshot(started, { job });
  assert.equal(state.phase, ARCHIVE_PHASE.SUCCESS);
  const view = getArchivePanelView(state);
  assert.equal(view.badgeLabel, "已完成（有提示）");
  assert.equal(view.counts.archive_only, 1);
  assert.match(view.countsText, /仅归档存在 1/);
  assert.match(view.countsText, /阻断问题 0/);
  assert.match(view.archiveOnlyNotice, /剪映客户端缓存缺失/);
  assert.match(view.archiveOnlyNotice, /剪映 GUI 打开草稿/);
  assert.match(view.resultSummary, /其中 1 个资源仅项目归档存在/);
  assert.equal(view.issues[0].code, "client_cache_missing_archive_present");
  assert.equal(view.blockingIssueCount, 0);

  // 阻断问题数来自 result/job 字段,并展示在 countsText
  const blocked = completedJob({
    status: "completed_with_warnings",
    completion: "partial",
    has_warnings: true,
    blocking_issue_count: 2,
    result: {
      ...completedJob().result,
      completion: "partial",
      failed: 2,
      blocking_issue_count: 2,
      issues: [{
        code: "archive_target_corrupt",
        message: "项目归档目录与注册表摘要不一致且无法从客户端缓存修复，需人工处理",
        severity: "error",
        blocks_completion: true,
        source_scope: "resource",
      }],
    },
  });
  const blockedState = applyArchiveJobSnapshot(runningJobState(), { job: blocked });
  assert.equal(blockedState.phase, ARCHIVE_PHASE.PARTIAL);
  const blockedView = getArchivePanelView(blockedState);
  assert.match(blockedView.countsText, /阻断问题 2/);
  assert.equal(blockedView.blockingIssueCount, 2);
  assert.equal(blockedView.issues[0].level, "error");
  assert.equal(blockedView.issues[0].code, "archive_target_corrupt");
});

function runningJobState() {
  const started = beginArchive(createArchiveState(), TID);
  return applyArchiveStarted(started.state, { job: runningJob() });
}

test("错误归一化与轮询终止判断", () => {
  assert.equal(normalizeArchiveError({ status: 404 }).detail, "任务不存在");
  assert.equal(normalizeArchiveError({ status: 409 }).detail, "已有归档写入任务正在进行，请稍后重试");
  assert.equal(normalizeArchiveError({ status: 400, detail: "thread_id 形状非法" }).detail, "thread_id 形状非法");
  assert.equal(isArchiveJobTerminal({ status: "running" }), false);
  assert.equal(isArchiveJobTerminal({ status: "completed" }), true);
  assert.equal(isArchiveJobTerminal({ status: "completed_with_warnings" }), true);
  assert.equal(isArchiveJobTerminal({ status: "failed" }), true);
  const errState = applyArchiveFailure(beginArchive(createArchiveState(), TID).state, { status: 404, detail: "任务不存在" });
  assert.equal(errState.phase, ARCHIVE_PHASE.ERROR);
  assert.equal(errState.inFlight, false);
});

test("restoreArchiveJob:运行中恢复轮询;任务不匹配时给出提示且不覆盖当前任务", () => {
  const initial = createArchiveState();
  assert.equal(restoreArchiveJob(initial, { job: null, currentThreadId: TID }), initial);
  const restored = restoreArchiveJob(initial, { job: runningJob(), currentThreadId: TID });
  assert.equal(restored.phase, ARCHIVE_PHASE.SYNCING);
  assert.equal(restored.inFlight, true);
  const other = restoreArchiveJob(initial, { job: runningJob(), currentThreadId: "console-other0000000" });
  assert.match(other.staleNotice, /未覆盖当前显示任务/);
  assert.equal(other.inFlight, false);
  const staleView = getArchivePanelView(other);
  assert.match(staleView.staleNotice, /未覆盖当前显示任务/);
  assert.equal(staleView.hintText, ARCHIVE_HINT_TEXT);
});

test("API 路径与资源更新页静态契约:归档按钮/状态/面板已迁移且独立轮询", () => {
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResources, "/api/console/jianying-content/archive");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesLatest, "/api/console/jianying-content/archive/latest");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesStatus("job-1"), "/api/console/jianying-content/archive/job-1");
  assert.equal(JIANYING_ARCHIVE_POLL_MS > 0, true);

  const page = RESOURCE_PAGE_HTML;
  assert.match(page, /id="btnArchiveJianyingResources"(?=[^>]*title="[^"]*resource\/[^"]*")[^>]*>归档当前草稿资源<\/button>/);
  assert.match(page, /<span id="jianyingArchiveStatus" role="status" aria-live="polite" aria-busy="false">/);
  const compute = page.indexOf('<section id="jyComputePanel"');
  const archive = page.indexOf('<section id="jyArchivePanel"');
  assert.ok(compute > 0 && archive > compute);
  for (const id of [
    "jyArchiveBadge", "jyArchiveStage", "jyArchiveProgress", "jyArchiveBar",
    "jyArchiveCurrent", "jyArchiveCounts", "jyArchiveIssues", "jyArchiveResult", "jyArchiveHint",
  ]) {
    assert.match(page, new RegExp(`id="${id}"`));
  }
  assert.match(page, /#jyArchivePanel\{[^}]*flex:0 0 auto;[^}]*max-height:220px;[^}]*overflow:auto;/);
  assert.match(page, /#jianyingArchiveStatus\.jy-syncing\{ color:var\(--chip-run-text\); \}/);
  assert.match(page, /#jianyingArchiveStatus\.jy-success\{ color:var\(--chip-done-text\); \}/);
  assert.match(page, /#jianyingArchiveStatus\.jy-partial\{ color:var\(--chip-wait-text\); \}/);
  assert.match(page, /#jianyingArchiveStatus\.jy-error\{ color:var\(--err-text\); \}/);
  assert.match(page, /CONSOLE_API_PATHS\.archiveJianyingResourcesStatus/);
  assert.match(page, /CONSOLE_API_PATHS\.archiveJianyingResourcesLatest/);
  // 归档边界提示与 issue code 渲染
  assert.match(page, /不调用剪映客户端、不主动下载资源/);
  assert.match(page, /服务重启后旧任务不可查询/);
  assert.match(page, /const codePrefix = it\.code \?/);

  // 原页不再包含归档按钮/状态/面板
  for (const id of ["btnArchiveJianyingResources", "jianyingArchiveStatus", "jyArchivePanel", "jyArchiveBadge"]) {
    assert.ok(!MONITOR_HTML.includes(`id="${id}"`), `monitor.html 不应再包含归档 ID: ${id}`);
  }
  assert.doesNotMatch(MODULE_CODE, /\bEventSource\b/);
  assert.doesNotMatch(MODULE_CODE, /\blocation\.reload\b/);
  assert.doesNotMatch(MODULE_CODE, /\bfetch\s*\(/);
  assert.doesNotMatch(MODULE_CODE, /\bdocument\b/);
});

test("资源更新页:归档无 thread_id 禁用/不提交,latest 不匹配不接管", () => {
  const page = RESOURCE_PAGE_HTML;
  assert.match(page, /btnArchiveJianyingResources\.disabled = btnView\.disabled \|\| !pageThreadId;/);
  assert.match(page, /ARCHIVE_NO_THREAD_HINT/);
  assert.match(page, /当前未选择任务：归档当前草稿资源需要先从 Workflow Monitor 选择或订阅任务。/);

  // 点击处理先拦截空 thread,再调用 beginArchive/postJson
  const clickStart = page.indexOf('btnArchiveJianyingResources.addEventListener("click"');
  const clickEnd = page.indexOf("function cleanupArchivePolling", clickStart);
  assert.ok(clickStart > 0 && clickEnd > clickStart);
  const clickBlock = page.slice(clickStart, clickEnd);
  const guardIdx = clickBlock.indexOf("if (!pageThreadId)");
  const beginIdx = clickBlock.indexOf("beginArchive(archiveState, pageThreadId)");
  const postIdx = clickBlock.indexOf("postJson(");
  assert.ok(guardIdx > 0 && beginIdx > guardIdx && postIdx > beginIdx);
  assert.match(clickBlock, /buildArchivePayload\(pageThreadId\)/);

  // 初始化 latest:页面 thread 或 job thread 为空/不相等时不恢复
  const initStart = page.indexOf("页面初始化恢复最近一次归档作业");
  const initEnd = page.indexOf("</script>", initStart);
  assert.ok(initStart > 0 && initEnd > initStart);
  const initBlock = page.slice(initStart, initEnd);
  const guard = initBlock.indexOf("if (!pageThreadId || !jobThread || jobThread !== pageThreadId)");
  const restore = initBlock.indexOf("restoreArchiveJob(");
  assert.ok(guard > 0 && restore > guard);
  assert.match(initBlock, /staleLatestNotice\("归档", job\.thread_id\)/);
  assert.match(page, /最近一次作业属于其他任务/);
});
