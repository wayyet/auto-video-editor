// 第17期:web/static/bgm_harvest.mjs 纯逻辑单测(Node 内置 test runner,无 DOM)
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import {
  BGM_HARVEST_PHASE,
  BGM_BUTTON_LABEL,
  BGM_RUNNING_LABEL,
  BGM_HARVEST_POLL_MS,
  BGM_HARVEST_HIDDEN_POLL_MS,
  applyHarvestFailure,
  applyHarvestStarted,
  applyJobSnapshot,
  applyPollError,
  beginHarvest,
  createBgmHarvestState,
  formatBytes,
  getBgmHarvestButtonView,
  getBgmHarvestPanelView,
  getPollDelayMs,
  isHarvestBusy,
  isKeywordUpdatePending,
  markPollStarted,
  nextPollDelayMs,
  restoreFromLatest,
  shouldSchedulePoll,
} from "../static/bgm_harvest.mjs";
import { CONSOLE_API_PATHS } from "../static/workflow_console.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const MODULE_PATH = join(__dirname, "..", "static", "bgm_harvest.mjs");

function startJob(state, jobId = "bgmh_abc", alreadyRunning = false) {
  return applyHarvestStarted(state, {
    job_id: jobId,
    status: "running",
    already_running: alreadyRunning,
    started_at: "2026-12-22T10:00:00+08:00",
  });
}

function runningSnapshot(overrides = {}) {
  const job = {
    job_id: "bgmh_abc",
    status: "running",
    stage: "exporting_audio",
    stage_label: "导出音频",
    started_at: "2026-12-22T10:00:00+08:00",
    finished_at: null,
    progress: { percent: 62, current: 4, total: 12, unit: "tracks", indeterminate: false },
    current: { draft: "AutoVideo_1", music_id: "7433506398824237095", name: "Payphone（自由进行曲）" },
    counts: {
      drafts_total: 6, drafts_ok: 4, drafts_failed: 2, music_records: 14, unique_tracks: 12,
      new_tracks: 8, updated_tracks: 4, exported_new: 8, exported_updated: 0,
      skipped_existing: 13, failed_items: 0, index_invalid_lines: 0,
      library_total: 21, manifest_total: 21, total_bytes: 49454609, issues_total: 2,
    },
    issues: [
      { level: "error", code: "draft_read_denied", message: "AutoVideo_2: 草稿读取被拒绝", target: "AutoVideo_2" },
      { level: "warning", code: "draft_duplicate", message: "重复曲目已合并", target: "7433506398824237095" },
    ],
    issues_truncated: false,
    issues_total: 2,
    result: null,
    error: null,
  };
  return { ...job, ...overrides };
}

function terminalSnapshot(status, overrides = {}) {
  const base = runningSnapshot({
    status,
    stage: "done",
    stage_label: status === "failed" ? "失败" : "完成",
    finished_at: "2026-12-22T10:00:08+08:00",
    progress: { percent: 100, current: 0, total: 0, unit: "", indeterminate: false },
    current: null,
    result: { new_files: ["1001_新曲.mp3"], new_files_truncated: false, new_files_total: 1 },
  });
  return { ...base, ...overrides };
}

test("初始状态:按钮可用、面板紧凑空闲、无异常", () => {
  const state = createBgmHarvestState();
  assert.equal(state.phase, BGM_HARVEST_PHASE.IDLE);
  const button = getBgmHarvestButtonView(state);
  assert.equal(button.disabled, false);
  assert.equal(button.busy, false);
  assert.equal(button.label, BGM_BUTTON_LABEL);
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.active, false);
  assert.equal(view.badgeLabel, "尚未运行");
  assert.equal(view.badgeClass, "");
  assert.equal(view.progressText, "尚未运行");
  assert.deepEqual(view.issues, []);
  assert.equal(view.resultSummary, "");
  assert.ok(view.hintText.includes("背景音乐收割"));
  assert.equal(shouldSchedulePoll(state), false);
});

test("点击开始:立即禁用并忽略同页面重复点击", () => {
  const initial = createBgmHarvestState();
  const started = beginHarvest(initial);
  assert.equal(started.shouldFetch, true);
  assert.equal(started.state.phase, BGM_HARVEST_PHASE.STARTING);
  assert.equal(isHarvestBusy(started.state), true);
  const button = getBgmHarvestButtonView(started.state);
  assert.equal(button.disabled, true);
  assert.equal(button.label, BGM_RUNNING_LABEL);
  const view = getBgmHarvestPanelView(started.state);
  assert.equal(view.badgeLabel, "准备中");
  assert.equal(view.busy, true);

  const again = beginHarvest(started.state);
  assert.equal(again.shouldFetch, false);
  assert.equal(again.state, started.state);

  // 已有运行中 job 时同样忽略
  const running = startJob(started.state);
  assert.equal(beginHarvest(running).shouldFetch, false);
  assert.equal(beginHarvest(running).state, running);
});

test("POST 202 新建与 POST 200 接管同 job_id", () => {
  const starting = beginHarvest(createBgmHarvestState()).state;
  const created = startJob(starting, "bgmh_same", false);
  assert.equal(created.phase, BGM_HARVEST_PHASE.RUNNING);
  assert.equal(created.jobId, "bgmh_same");
  assert.equal(created.alreadyRunning, false);
  assert.equal(getBgmHarvestButtonView(created).disabled, true);
  assert.equal(shouldSchedulePoll(created), true);

  // 模拟 POST 200(already_running=true)接管同一作业
  const attaching = beginHarvest(createBgmHarvestState()).state;
  const attached = startJob(attaching, "bgmh_same", true);
  assert.equal(attached.jobId, "bgmh_same");
  assert.equal(attached.alreadyRunning, true);
  assert.equal(attached.phase, BGM_HARVEST_PHASE.RUNNING);
  assert.equal(shouldSchedulePoll(attached), true);
});

test("运行中快照:阶段/百分比/当前曲目/计数/异常文案", () => {
  let state = startJob(createBgmHarvestState());
  state = markPollStarted(state);
  assert.equal(shouldSchedulePoll(state), false, "同一时刻最多一个状态请求在飞");
  state = applyJobSnapshot(state, { job: runningSnapshot() });
  assert.equal(state.inFlight, false);
  assert.equal(state.phase, BGM_HARVEST_PHASE.RUNNING);
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.status, "running");
  assert.equal(view.badgeLabel, "收割中");
  assert.equal(view.badgeClass, "bgm-run");
  assert.equal(view.stageLabel, "导出音频");
  assert.equal(view.percent, 62);
  assert.equal(view.progressText, "导出音频 · 62%");
  assert.equal(view.currentText, "正在导出 4/12 · Payphone（自由进行曲）");
  assert.ok(view.countsText.includes("草稿：4/6 可读（失败 2）"));
  assert.ok(view.countsText.includes("唯一曲目：12"));
  assert.ok(view.countsText.includes("导出新增：8"));
  assert.equal(view.issues.length, 2);
  assert.deepEqual(view.issues.map((it) => it.levelLabel), ["错误", "警告"]);
  assert.ok(view.issues[0].message.includes("草稿读取被拒绝"));
  assert.equal(view.resultSummary, "");
  assert.equal(view.hintText, "");
});

test("终态 completed:结果摘要/按钮恢复/停止轮询", () => {
  let state = startJob(createBgmHarvestState());
  const job = terminalSnapshot("completed");
  state = applyJobSnapshot(state, { job });
  assert.equal(state.phase, BGM_HARVEST_PHASE.TERMINAL);
  const button = getBgmHarvestButtonView(state);
  assert.equal(button.disabled, false);
  assert.equal(button.label, BGM_BUTTON_LABEL);
  assert.equal(shouldSchedulePoll(state), false);
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.status, "completed");
  assert.equal(view.badgeLabel, "已完成");
  assert.equal(view.badgeClass, "bgm-ok");
  assert.equal(view.percent, 100);
  assert.equal(view.emptyResult, false);
  assert.ok(view.resultSummary.includes("本次新增 8 首 · 更新 4 首 · 跳过 13 首 · 失败 0 首"));
  assert.ok(view.resultSummary.includes("曲库共 21 首"));
  assert.ok(view.resultSummary.includes("音频总量 47.2 MB"));
  assert.ok(view.resultSummary.includes("清单已刷新"));
  assert.ok(!view.resultSummary.includes("undefined"));
  assert.equal(view.issues.length, 2);
});

test("终态 partial:部分成功摘要与草稿读取失败提示", () => {
  let state = startJob(createBgmHarvestState());
  const counts = {
    ...runningSnapshot().counts,
    new_tracks: 0, updated_tracks: 12, skipped_existing: 21,
    drafts_total: 6, drafts_ok: 4, drafts_failed: 2, failed_items: 0,
  };
  const job = terminalSnapshot("partial", { counts });
  state = applyJobSnapshot(state, { job });
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.status, "partial");
  assert.equal(view.badgeLabel, "部分成功");
  assert.equal(view.badgeClass, "bgm-warn");
  assert.equal(view.emptyResult, false);
  assert.ok(view.resultSummary.includes("本次新增 0 首 · 更新 12 首 · 跳过 21 首 · 失败 0 首"));
  assert.ok(view.resultSummary.includes("草稿 4/6 可读，2 份读取失败；其他可用曲目已处理"));
  assert.equal(getBgmHarvestButtonView(state).disabled, false);
});

test("终态 failed:固定错误文案,无 undefined", () => {
  let state = startJob(createBgmHarvestState());
  const job = terminalSnapshot("failed", {
    error: { code: "fatal_draft_root_missing", message: "草稿根目录不存在，无法收割" },
    issues: [{ level: "error", code: "fatal_draft_root_missing", message: "草稿根目录不存在，无法收割", target: "" }],
    issues_total: 1,
  });
  state = applyJobSnapshot(state, { job });
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.status, "failed");
  assert.equal(view.badgeLabel, "失败");
  assert.equal(view.badgeClass, "bgm-err");
  assert.equal(view.resultSummary, "收割失败：草稿根目录不存在，无法收割");
  assert.equal(view.issues[0].levelLabel, "错误");
  assert.equal(getBgmHarvestButtonView(state).disabled, false);
  assert.ok(!view.resultSummary.includes("undefined"));
  assert.equal(shouldSchedulePoll(state), false);
});

test("0 条曲目与 indeterminate 不产生 NaN;空结果给出明确文案", () => {
  let state = startJob(createBgmHarvestState());
  const zeroCounts = Object.fromEntries(Object.keys(runningSnapshot().counts).map((k) => [k, 0]));
  const running = runningSnapshot({
    stage: "scanning_drafts",
    stage_label: "扫描草稿",
    progress: { percent: 0, current: 0, total: 0, unit: "drafts", indeterminate: true },
    current: null,
    counts: zeroCounts,
    issues: [],
    issues_total: 0,
  });
  state = applyJobSnapshot(state, { job: running });
  let view = getBgmHarvestPanelView(state);
  assert.equal(Number.isFinite(view.percent), true);
  assert.equal(view.percent, 0);
  assert.equal(view.indeterminate, true);
  assert.equal(view.progressText, "扫描草稿");
  assert.ok(!view.countsText.includes("NaN"));
  assert.ok(!view.progressText.includes("NaN"));
  assert.ok(!view.currentText.includes("NaN"));
  assert.equal(view.issuesTotal, 0);

  const terminal = terminalSnapshot("completed", {
    counts: zeroCounts,
    issues: [],
    issues_total: 0,
    result: { new_files: [], new_files_truncated: false, new_files_total: 0 },
  });
  state = applyJobSnapshot(state, { job: terminal });
  view = getBgmHarvestPanelView(state);
  assert.equal(view.emptyResult, true);
  assert.equal(
    view.resultSummary,
    "未发现可收割的 BGM。请确认已在剪映中点击「＋」加入时间线并保存草稿；仅搜索或收藏不会写入草稿。",
  );
  assert.ok(!view.resultSummary.includes("NaN"));
  assert.deepEqual(view.issues, []);
});

test("异常列表最多 100 条并保留总数与截断标记", () => {
  let state = startJob(createBgmHarvestState());
  const issues = Array.from({ length: 120 }, (_, i) => ({
    level: i % 3 === 0 ? "error" : "warning",
    code: "code",
    message: `异常 ${i}`,
    target: "draft",
  }));
  const job = terminalSnapshot("partial", { issues, issues_total: 120, issues_truncated: true });
  state = applyJobSnapshot(state, { job });
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.issues.length, 100);
  assert.equal(view.issuesTotal, 120);
  assert.equal(view.issuesTruncated, true);
  assert.equal(view.issues[0].levelLabel, "错误");
  assert.equal(view.issues[1].levelLabel, "警告");
});

test("网络错误退避:1500/3000/5000,恢复后回到 800;隐藏页至少 2000", () => {
  assert.equal(BGM_HARVEST_POLL_MS, 800);
  assert.equal(nextPollDelayMs({ attempt: 0 }), 800);
  assert.equal(nextPollDelayMs({ attempt: 1 }), 1500);
  assert.equal(nextPollDelayMs({ attempt: 2 }), 3000);
  assert.equal(nextPollDelayMs({ attempt: 3 }), 5000);
  assert.equal(nextPollDelayMs({ attempt: 9 }), 5000);
  assert.equal(nextPollDelayMs({ attempt: 0, hidden: true }), BGM_HARVEST_HIDDEN_POLL_MS);
  assert.equal(nextPollDelayMs({ attempt: 1, hidden: true }), 2000);
  assert.equal(nextPollDelayMs({ attempt: 3, hidden: true }), 5000);

  let state = applyJobSnapshot(startJob(createBgmHarvestState()), { job: runningSnapshot() });
  assert.equal(getPollDelayMs(state), 800);
  state = applyPollError(state, { status: 0, message: "Failed to fetch" });
  assert.equal(state.pollAttempt, 1);
  assert.equal(state.pollNotice, "进度查询失败，正在重试…");
  assert.equal(state.phase, BGM_HARVEST_PHASE.RUNNING);
  assert.equal(state.jobId, "bgmh_abc");
  assert.equal(getPollDelayMs(state), 1500);
  assert.equal(getBgmHarvestPanelView(state).currentText, "进度查询失败，正在重试…");

  state = applyPollError(state, { status: 502, detail: "bad gateway" });
  assert.equal(state.pollAttempt, 2);
  assert.equal(getPollDelayMs(state), 3000);
  state = applyPollError(state, { status: 0, message: "network" });
  assert.equal(state.pollAttempt, 3);
  assert.equal(getPollDelayMs(state), 5000);
  state = applyPollError(state, { status: 0, message: "network" });
  assert.equal(state.pollAttempt, 4);
  assert.equal(getPollDelayMs(state), 5000);

  // 成功快照清零退避
  state = applyJobSnapshot(state, { job: runningSnapshot() });
  assert.equal(state.pollAttempt, 0);
  assert.equal(state.pollNotice, "");
  assert.equal(state.uiError, null);
  assert.equal(getPollDelayMs(state), 800);
});

test("轮询 404:清理陈旧 job id、停止轮询并提示重新点击", () => {
  let state = applyJobSnapshot(startJob(createBgmHarvestState()), { job: runningSnapshot() });
  state = applyPollError(state, { status: 404, detail: "收割作业不存在或已过期" });
  assert.equal(state.phase, BGM_HARVEST_PHASE.IDLE);
  assert.equal(state.jobId, null);
  assert.equal(state.job, null);
  assert.equal(state.staleCleared, true);
  assert.equal(state.error.status, 404);
  assert.ok(state.error.message.includes("重新点击"));
  assert.equal(shouldSchedulePoll(state), false);
  const view = getBgmHarvestPanelView(state);
  assert.equal(view.status, "failed");
  assert.equal(view.badgeLabel, "失败");
  assert.ok(view.resultSummary.includes("收割失败"));
  assert.equal(getBgmHarvestButtonView(state).disabled, false);
});

test("POST 失败回到 idle 可重试,保留固定错误提示", () => {
  const starting = beginHarvest(createBgmHarvestState()).state;
  const failed = applyHarvestFailure(starting, { status: 403, detail: "csrf" });
  assert.equal(failed.phase, BGM_HARVEST_PHASE.IDLE);
  assert.equal(failed.jobId, null);
  assert.equal(failed.inFlight, false);
  assert.equal(failed.error.status, 403);
  assert.equal(getBgmHarvestButtonView(failed).disabled, false);
  assert.equal(beginHarvest(failed).shouldFetch, true);
  const view = getBgmHarvestPanelView(failed);
  assert.equal(view.status, "failed");
  assert.ok(view.resultSummary.includes("CSRF"));
});

test("初始化恢复 /latest:null 清理陈旧 ID,运行中接管,终态直接展示", () => {
  const stale = { ...createBgmHarvestState(), jobId: "bgmh_stale", job: runningSnapshot() };
  const cleared = restoreFromLatest(stale, { job: null });
  assert.equal(cleared.phase, BGM_HARVEST_PHASE.IDLE);
  assert.equal(cleared.jobId, null);
  assert.equal(cleared.job, null);
  assert.equal(cleared.staleCleared, true);
  assert.equal(shouldSchedulePoll(cleared), false);

  const running = restoreFromLatest(createBgmHarvestState(), { job: runningSnapshot() });
  assert.equal(running.phase, BGM_HARVEST_PHASE.RUNNING);
  assert.equal(running.jobId, "bgmh_abc");
  assert.equal(running.alreadyRunning, true);
  assert.equal(running.inFlight, false);
  assert.equal(shouldSchedulePoll(running), true);
  assert.equal(getBgmHarvestButtonView(running).disabled, true);

  const terminal = restoreFromLatest(createBgmHarvestState(), { job: terminalSnapshot("completed") });
  assert.equal(terminal.phase, BGM_HARVEST_PHASE.TERMINAL);
  assert.equal(shouldSchedulePoll(terminal), false);
  assert.equal(getBgmHarvestButtonView(terminal).disabled, false);
  assert.ok(getBgmHarvestPanelView(terminal).resultSummary.includes("本次新增 8 首"));
});

test("Console API 路径常量与后端路由一致", () => {
  assert.equal(CONSOLE_API_PATHS.harvestBgm, "/api/console/bgm/harvest");
  assert.equal(CONSOLE_API_PATHS.harvestBgmLatest, "/api/console/bgm/harvest/latest");
  assert.equal(
    CONSOLE_API_PATHS.harvestBgmStatus("bgmh_a/b"),
    "/api/console/bgm/harvest/bgmh_a%2Fb",
  );
});

test("纯逻辑模块:无浏览器全局对象/网络请求/事件源/外部 import", () => {
  const source = readFileSync(MODULE_PATH, "utf8");
  const codeOnly = source
    .split("\n")
    .filter((line) => !line.trim().startsWith("//"))
    .join("\n");
  for (const banned of ["document", "window", "localStorage", "sessionStorage", "fetch", "EventSource", "location", "XMLHttpRequest"]) {
    assert.equal(new RegExp(`\\b${banned}\\b`).test(codeOnly), false, `不应出现 ${banned}`);
  }
  assert.equal(/^\s*import\s/m.test(codeOnly), false, "不应 import 任何模块");
  assert.equal(formatBytes(49454609), "47.2 MB");
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(-5), "0 B");
});

// ---------------------------------------------------------------------------
// 第18期:关键词维护子状态独立、终态后继续轮询、安全渲染契约
// ---------------------------------------------------------------------------
test("关键词子状态 pending/running:job 终态后仍继续轮询,完成后停止", () => {
  const pendingJob = terminalSnapshot("completed", {
    result: {
      new_files: [],
      new_files_truncated: false,
      new_files_total: 0,
      added_keywords: [],
      added_theme_keywords: [],
      keyword_themes: [],
      keyword_table: { tags: [], total_keywords: 0 },
      keyword_update_status: "pending",
      keyword_update_error: null,
    },
  });
  assert.equal(isKeywordUpdatePending(pendingJob), true);
  let state = applyJobSnapshot(startJob(createBgmHarvestState()), { job: pendingJob });
  assert.equal(state.phase, BGM_HARVEST_PHASE.TERMINAL);
  assert.equal(shouldSchedulePoll(state), true);
  assert.equal(getBgmHarvestButtonView(state).disabled, false);
  let view = getBgmHarvestPanelView(state);
  assert.ok(view.resultSummary.includes("本次新增 8 首"), "BGM 终态摘要仍为成功");
  assert.ok(view.keywordStatusText.includes("关键词维护"));
  assert.ok(!view.keywordStatusText.includes("失败"));

  const runningJob = terminalSnapshot("completed", {
    result: { ...pendingJob.result, keyword_update_status: "running" },
  });
  state = applyJobSnapshot(state, { job: runningJob });
  assert.equal(shouldSchedulePoll(state), true);
  assert.ok(getBgmHarvestPanelView(state).keywordStatusText.includes("处理中"));

  const completedJob = terminalSnapshot("completed", {
    result: {
      ...pendingJob.result,
      added_keywords: ["新曲"],
      added_theme_keywords: ["圣诞节", "Christmas"],
      keyword_update_status: "completed",
      keyword_update_error: null,
    },
  });
  state = applyJobSnapshot(state, { job: completedJob });
  assert.equal(state.phase, BGM_HARVEST_PHASE.TERMINAL);
  assert.equal(shouldSchedulePoll(state), false);
  view = getBgmHarvestPanelView(state);
  assert.ok(view.keywordStatusText.includes("已完成"));
  assert.ok(view.keywordStatusText.includes("2 个主题关键词"));
  assert.equal(view.keywordStatusText.includes("undefined"), false);
});

test("关键词子状态 failed/skipped 不影响 BGM 成功摘要与轮询停止", () => {
  for (const [kwStatus, expectText] of [
    ["failed", "关键词维护失败"],
    ["skipped", "关键词维护已跳过"],
  ]) {
    const job = terminalSnapshot("completed", {
      result: {
        new_files: [],
        new_files_truncated: false,
        new_files_total: 0,
        keyword_update_status: kwStatus,
        keyword_update_error: kwStatus === "failed" ? "write_failed" : null,
      },
    });
    const state = applyJobSnapshot(startJob(createBgmHarvestState()), { job });
    assert.equal(shouldSchedulePoll(state), false);
    const view = getBgmHarvestPanelView(state);
    assert.equal(view.status, "completed");
    assert.ok(view.resultSummary.includes("本次新增 8 首"));
    assert.ok(view.keywordStatusText.includes(expectText));
  }
});

test("旧版终态快照(无 keyword_update_status)保持原行为:停止轮询且无关键词状态文案", () => {
  const job = terminalSnapshot("completed");
  const state = applyJobSnapshot(startJob(createBgmHarvestState()), { job });
  assert.equal(shouldSchedulePoll(state), false);
  assert.equal(getBgmHarvestPanelView(state).keywordStatusText, "");
});

test("restoreFromLatest:终态但关键词 pending 时恢复后继续轮询", () => {
  const job = terminalSnapshot("completed", {
    result: {
      new_files: [],
      new_files_truncated: false,
      new_files_total: 0,
      keyword_update_status: "pending",
      keyword_update_error: null,
    },
  });
  const state = restoreFromLatest(createBgmHarvestState(), { job });
  assert.equal(state.phase, BGM_HARVEST_PHASE.TERMINAL);
  assert.equal(shouldSchedulePoll(state), true);
});

test("前端静态契约:关键词状态节点存在、联动主题词且安全渲染(无 innerHTML 注入)", () => {
  const html = readFileSync(
    join(__dirname, "..", "static", "jianying_resource_update.html"),
    "utf8",
  );
  assert.ok(html.includes('id="bgmKeywordPanel"'));
  assert.ok(html.includes('id="bgmKeywordStatus"'));
  assert.ok(html.includes('id="bgmKeywordAdded"'));
  assert.ok(html.includes("added_theme_keywords"));
  assert.ok(html.includes("view.keywordStatusText"));
  assert.ok(html.includes("本次新增主题关键词"));
  // 关键词 chip 使用 textContent 写入,不拼接 innerHTML
  const fnStart = html.indexOf("function renderBgmKeywordTable");
  assert.ok(fnStart > 0);
  const fnEnd = html.indexOf("function renderBgmHarvest", fnStart);
  assert.ok(fnEnd > fnStart);
  const fnSource = html.slice(fnStart, fnEnd);
  assert.ok(fnSource.includes("textContent"));
  assert.equal(/innerHTML\s*\+?=/.test(fnSource.replace('bgmKeywordList.innerHTML = "";', "")), false);
  assert.equal(/insertAdjacentHTML|outerHTML\s*=/.test(fnSource), false);
});
