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
  assert.match(panel.hintText, /不会自动授予资源 verified/);
  assert.match(panel.hintText, /归档成功不等于剪映能够渲染该资源/);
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
  assert.equal(doneView.countsText, "候选 16 · 新增 16 · 更新 0 · 未变化 0 · 跳过 0 · 失败 0");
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

test("API 路径与 Monitor 静态契约:按钮/面板在 #left 内且独立轮询", () => {
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResources, "/api/console/jianying-content/archive");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesLatest, "/api/console/jianying-content/archive/latest");
  assert.equal(CONSOLE_API_PATHS.archiveJianyingResourcesStatus("job-1"), "/api/console/jianying-content/archive/job-1");
  assert.equal(JIANYING_ARCHIVE_POLL_MS > 0, true);

  assert.match(MONITOR_HTML, /id="btnArchiveJianyingResources"[^>]*>归档当前草稿资源<\/button>/);
  assert.match(MONITOR_HTML, /id="btnArchiveJianyingResources"[^>]*title="[^"]*resource\/[^"]*"/);
  const left = MONITOR_HTML.indexOf('<div id="left">');
  const compute = MONITOR_HTML.indexOf('<section id="jyComputePanel"');
  const archive = MONITOR_HTML.indexOf('<section id="jyArchivePanel"');
  const nodes = MONITOR_HTML.indexOf('id="nodes"');
  assert.ok(left > 0 && compute > left && archive > compute && nodes > archive);
  for (const id of ["jyArchiveBadge", "jyArchiveProgress", "jyArchiveBar", "jyArchiveCurrent", "jyArchiveCounts", "jyArchiveIssues", "jyArchiveResult", "jyArchiveHint"]) {
    assert.match(MONITOR_HTML, new RegExp(`id="${id}"`));
  }
  assert.match(MONITOR_HTML, /CONSOLE_API_PATHS\.archiveJianyingResourcesStatus/);
  assert.match(MONITOR_HTML, /CONSOLE_API_PATHS\.archiveJianyingResourcesLatest/);
  assert.doesNotMatch(MODULE_CODE, /\bEventSource\b/);
  assert.doesNotMatch(MODULE_CODE, /\blocation\.reload\b/);
  assert.doesNotMatch(MODULE_CODE, /\bfetch\s*\(/);
  assert.doesNotMatch(MODULE_CODE, /\bdocument\b/);
});
