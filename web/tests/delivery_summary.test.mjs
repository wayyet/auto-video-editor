// /web/tests/delivery_summary.test.mjs
//
// 交付状态卡纯逻辑层单测(第四期阶段 1 G1 补强):progressSummaryOf 入口判定 +
// reduceDeliveryCard 状态归并。与 workflow_console.test.mjs 同一惯例,node --test 直跑。
import test from "node:test";
import assert from "node:assert/strict";

import {
  deliveryEffectsRow,
  progressSummaryOf,
  reduceDeliveryCard,
  shaNote,
  summaryFromQaReport,
  summaryFromExport,
} from "../static/delivery_summary.mjs";

function cardState() {
  const rows = ["artifacts", "draft_generated", "draft_published", "effects", "delivery_qa", "final_export"];
  const state = {};
  for (const key of rows) state[key] = { state: "pending", note: "", issues: [] };
  return state;
}

test("progressSummaryOf:仅 node.progress 且 payload.summary.event 存在时返回 summary", () => {
  const ok = progressSummaryOf({
    event_type: "node.progress",
    payload: { summary: { monitor_event: "progress", event: "draft.generated" } },
  });
  assert.equal(ok && ok.event, "draft.generated");

  // 非 node.progress / 无 payload / summary 缺 event → null
  assert.equal(progressSummaryOf({ event_type: "node.succeeded", payload: { summary: { event: "x" } } }), null);
  assert.equal(progressSummaryOf({ event_type: "node.progress", payload: {} }), null);
  assert.equal(progressSummaryOf({ event_type: "node.progress", payload: { summary: {} } }), null);
  assert.equal(progressSummaryOf(null), null);
});

test("progressSummaryOf:平铺旧形状(无 payload 层)→ null(修复前交付卡恒待发生的根因形状)", () => {
  assert.equal(
    progressSummaryOf({ event_type: "node.progress", summary: { event: "draft.generated" } }),
    null,
  );
});

test("reduceDeliveryCard:draft 生成/发布/发布失败 三态", () => {
  const s = cardState();
  let next = reduceDeliveryCard(s, { event: "draft.generated", draft_dir: "AutoVideo_x" });
  assert.equal(next.draft_generated.state, "ok");
  assert.equal(next.draft_generated.note, "AutoVideo_x");
  next = reduceDeliveryCard(next, { event: "draft.published", target: "剪映草稿库" });
  assert.equal(next.draft_published.state, "ok");
  next = reduceDeliveryCard(next, { event: "draft.publish_failed", reason: "注册失败" });
  assert.equal(next.draft_published.state, "warn");
  assert.ok(next.draft_published.note.includes("发布失败"));
});

test("reduceDeliveryCard:QA 三态 + sha 摘要 + 效果落盘行", () => {
  const s = cardState();
  const categories = {
    subtitles_zh: { status: "passed", required: true },
    transitions: { status: "failed", required: true },
    stickers: { status: "degraded", required: false },
    bgm: { status: "not_applicable", required: false },
  };
  let next = reduceDeliveryCard(s, {
    event: "delivery.qa_passed", skipped: false,
    sha256: { zh: { "draft_content.json": "a".repeat(64) } },
    categories,
  });
  assert.equal(next.delivery_qa.state, "ok");
  assert.ok(next.delivery_qa.note.includes("[SHA zh:"));
  // 第19期:必需失败 → 阻断失败 fail;并保留类别名
  assert.equal(next.effects.state, "fail");
  assert.ok(next.effects.note.includes("通过 1 / 降级 1 / 阻断失败 1 / 非阻断失败 0 / 不适用 1"));
  assert.ok(next.effects.note.includes("阻断类别：transitions"));

  next = reduceDeliveryCard(next, { event: "delivery.qa_passed", skipped: true });
  assert.equal(next.delivery_qa.state, "skip");
  next = reduceDeliveryCard(next, { event: "delivery.qa_issues", gate_failed: true, issue_count: 2, issues: [{}] });
  assert.equal(next.delivery_qa.state, "fail");
  assert.ok(next.delivery_qa.note.includes("阻断交付"));
  assert.equal(next.delivery_qa.issues.length, 1);
  next = reduceDeliveryCard(next, { event: "delivery.qa_issues", gate_failed: false, issue_count: 1 });
  assert.equal(next.delivery_qa.state, "warn");
  next = reduceDeliveryCard(next, { event: "delivery.qa_repair", retried: ["transitions"] });
  assert.ok(next.delivery_qa.note.includes("transitions"));
  // 2026-11-23 修复 §4.6:新事件分项 attempted/compiled/failed/replayed_hook
  next = reduceDeliveryCard(next, {
    event: "delivery.qa_repair",
    attempted: ["transitions"],
    compiled: ["zh"],
    failed: ["en"],
    replayed_hook: ["zh"],
  });
  assert.ok(next.delivery_qa.note.includes("尝试:transitions"));
  assert.ok(next.delivery_qa.note.includes("编译成功:zh"));
  assert.ok(next.delivery_qa.note.includes("编译失败:en"));
  assert.ok(next.delivery_qa.note.includes("hook 已重放:zh"));
  next = reduceDeliveryCard(next, { event: "delivery.qa_failed", blocked: ["voiceover_zh"] });
  assert.equal(next.delivery_qa.state, "fail");
});

test("reduceDeliveryCard:导出三态", () => {
  const s = cardState();
  let next = reduceDeliveryCard(s, { event: "export.succeeded", output_path: "out.mp4" });
  assert.equal(next.final_export.state, "ok");
  next = reduceDeliveryCard(next, { event: "export.failed", reason: "编码失败" });
  assert.equal(next.final_export.state, "fail");
  next = reduceDeliveryCard(next, { event: "export.skipped", reason: "" });
  assert.equal(next.final_export.state, "skip");
  assert.equal(next.final_export.note, "未启用");
});

test("reduceDeliveryCard:未知事件返回 null;纯函数不改入参", () => {
  const s = cardState();
  const snapshot = JSON.stringify(s);
  assert.equal(reduceDeliveryCard(s, { event: "node.progress" }), null);
  assert.equal(reduceDeliveryCard(s, null), null);
  assert.equal(reduceDeliveryCard(null, { event: "draft.generated" }), null);
  const next = reduceDeliveryCard(s, { event: "draft.generated", draft_dir: "x" });
  assert.equal(JSON.stringify(s), snapshot, "入参不得被修改");
  assert.notEqual(next, s, "必须返回新对象");
});

test("交付快照摘要:QA 报告与导出状态可归约", () => {
  const qa = summaryFromQaReport({
    passed: false,
    gate_failed: true,
    error_texts: ["missing"],
    node_issues: ["missing"],
    categories: { transitions: { status: "failed", required: true, counts: { total: 1 } } },
    sha256: { zh: { "draft_content.json": "abc123" } },
  });
  assert.equal(qa.event, "delivery.qa_issues");
  const card = reduceDeliveryCard(cardState(), qa);
  assert.equal(card.delivery_qa.state, "fail");
  assert.equal(card.effects.state, "fail");
  assert.equal(summaryFromExport("skipped", {}).event, "export.skipped");
  assert.equal(summaryFromExport("failed", { issues: ["ffmpeg"] }).reason, "ffmpeg");
  assert.equal(summaryFromExport("unknown", {}), null);
});

test("deliveryEffectsRow 与 shaNote 子构造器", () => {
  const row = deliveryEffectsRow({
    a: { status: "passed", required: true },
    b: { status: "passed", required: false },
    c: { status: "degraded", required: false },
  });
  assert.equal(row.state, "warn");
  assert.equal(
    row.note,
    "通过 2 / 降级 1 / 阻断失败 0 / 非阻断失败 0 / 不适用 0；非阻断问题：c",
  );
  assert.deepEqual(deliveryEffectsRow({}).note, "");
  assert.equal(shaNote(null), "");
  assert.equal(
    shaNote({ zh: { "draft_content.json": "ab".repeat(32) }, en: { "draft_content.json": "cd".repeat(32) } }),
    ` [SHA zh:${"ab".repeat(6)}… / en:${"cd".repeat(6)}…]`,
  );
});

test("deliveryEffectsRow:非必需失败降级为 warn 并列出类别(不显示阻断失败)", () => {
  const categories = {
    subtitles_zh: { status: "passed", required: true },
    text_flower: { status: "degraded", required: false },
    effect_rotation: { status: "failed", required: false },
    stickers: { status: "not_applicable", required: false },
  };
  const row = deliveryEffectsRow(categories);
  assert.equal(row.state, "warn");
  assert.match(row.note, /通过 1 \/ 降级 1 \/ 阻断失败 0 \/ 非阻断失败 1 \/ 不适用 1/);
  assert.match(row.note, /非阻断问题：text_flower、effect_rotation/);
});

test("deliveryEffectsRow:必需类别 degraded 也按阻断失败处理", () => {
  const row = deliveryEffectsRow({
    subtitles_zh: { status: "degraded", required: true },
    bgm: { status: "passed", required: false },
  });
  assert.equal(row.state, "fail");
  assert.match(row.note, /阻断失败 1/);
  assert.match(row.note, /阻断类别：subtitles_zh/);
});

test("deliveryEffectsRow:后端 blocking 为权威阻断口径(优先于 required)", () => {
  const fail = deliveryEffectsRow({
    duration_target: { status: "failed", required: true, blocking: true },
    subtitles_zh: { status: "failed", required: true, blocking: false },
  });
  assert.equal(fail.state, "fail");
  assert.match(fail.note, /阻断失败 1/);
  assert.match(fail.note, /阻断类别：duration_target/);
  assert.match(fail.note, /非阻断问题：subtitles_zh/);

  const warn = deliveryEffectsRow({
    duration_target: { status: "degraded", required: false, blocking: true },
  });
  assert.equal(warn.state, "fail");
  assert.match(warn.note, /阻断类别：duration_target/);
});

test("deliveryEffectsRow:旧事件缺 required 保守显示 warn,不记通过也不记不适用", () => {
  const row = deliveryEffectsRow({
    subtitles_zh: { status: "passed" },
    transitions: { status: "failed" },
    bgm: { status: "not_applicable" },
  });
  assert.equal(row.state, "warn");
  assert.match(row.note, /通过 0 /);
  assert.match(row.note, /不适用 1/);
  assert.match(row.note, /必需性未知 2/);
  assert.match(row.note, /必需性未知类别：subtitles_zh、transitions/);
  // 未知必需性不得当成阻断失败
  assert.match(row.note, /阻断失败 0/);
});

test("deliveryEffectsRow:未知状态单独计 unknown,不计入不适用", () => {
  const row = deliveryEffectsRow({
    a: { status: "passed", required: true },
    b: { status: "mystery", required: true },
    c: null,
  });
  assert.equal(row.state, "warn");
  assert.match(row.note, /不适用 0/);
  assert.match(row.note, /未知状态 2/);
});


// P2-4:assembly.qc 事件 → Assembly QC 行
test("reduceDeliveryCard:assembly.qc pass → ok 行,note 带候选/patch/修复摘要", () => {
  const state = cardState();
  const next = reduceDeliveryCard(state, {
    event: "assembly.qc",
    qc_status: "pass",
    final_status: "submitted",
    candidate_clip_count: 3,
    patch_ops: 1,
    repair_rounds: 1,
    retry_count: 1,
    warning_count: 0,
  });
  assert.ok(next);
  const row = next.assembly_qc;
  assert.equal(row.state, "ok");
  assert.match(row.note, /候选 3 clips/);
  assert.match(row.note, /patch 1 ops/);
  assert.match(row.note, /修复 1 轮/);
  assert.match(row.note, /final:submitted/);
});

test("reduceDeliveryCard:assembly.qc 结构性错误 blocked → fail 行", () => {
  const next = reduceDeliveryCard(cardState(), {
    event: "assembly.qc",
    qc_status: "escalated",
    final_status: "blocked",
  });
  assert.equal(next.assembly_qc.state, "fail");
});

test("reduceDeliveryCard:assembly.qc 警告降级 → warn 行 + 警告计数", () => {
  const next = reduceDeliveryCard(cardState(), {
    event: "assembly.qc",
    qc_status: "pass_with_warnings",
    final_status: "submitted",
    warning_count: 2,
  });
  assert.equal(next.assembly_qc.state, "warn");
  assert.match(next.assembly_qc.note, /警告 2/);
});

test("reduceDeliveryCard:assembly.qc 错误数单列(与警告分开)", () => {
  // P2(20261117):后端把 error_count 与 warning_count 分开上报,交付卡
  // 不混淆错误数量与根因数量(同根因传导失败已在后端去重)
  const next = reduceDeliveryCard(cardState(), {
    event: "assembly.qc",
    qc_status: "escalated",
    final_status: "submitted",
    error_count: 2,
    warning_count: 6,
  });
  assert.equal(next.assembly_qc.state, "warn");
  assert.match(next.assembly_qc.note, /错误 2/);
  assert.match(next.assembly_qc.note, /警告 6/);
});

test("reduceDeliveryCard:assembly.qc 无候选 → skip 行", () => {
  const next = reduceDeliveryCard(cardState(), {
    event: "assembly.qc",
    qc_status: "unknown",
    final_status: "not_available",
  });
  assert.equal(next.assembly_qc.state, "skip");
});

test("reduceDeliveryCard:assembly.qc escalated 但 final 已提交 → warn 行 + final:submitted", () => {
  // P1(20261117):后端已把真实提交结果带进事件;QC escalated(非结构性)与
  // final submitted 并存是合法口径,交付卡不得再把 submitted 显示成 not_available
  const next = reduceDeliveryCard(cardState(), {
    event: "assembly.qc",
    qc_status: "escalated",
    final_status: "submitted",
  });
  assert.equal(next.assembly_qc.state, "warn");
  assert.match(next.assembly_qc.note, /final:submitted/);
});

test("reduceDeliveryCard:assembly.qc 归并不改入参(纯函数)", () => {
  const state = cardState();
  const snapshot = JSON.stringify(state);
  reduceDeliveryCard(state, { event: "assembly.qc", qc_status: "pass" });
  assert.equal(JSON.stringify(state), snapshot);
});

test("P1-08:not_recorded 状态不被无关事件覆盖,相关事件仍可更新", () => {
  // event-only 历史:交付行标注"未记录",SSE 重放 controller.started 等无关事件
  // 不得把它们重新渲染成 pending。
  const state = cardState();
  for (const key of Object.keys(state)) {
    state[key] = { state: "not_recorded", note: "无交付事件/产物证据", issues: [] };
  }
  const noise = reduceDeliveryCard(state, { event: "unknown.event" });
  for (const key of Object.keys(state)) {
    assert.equal((noise && noise[key] ? noise[key] : state[key]).state, "not_recorded");
  }
  // 真实交付事件到来时,该行正常从 not_recorded 收敛为 ok
  const next = reduceDeliveryCard(state, { event: "draft.generated", draft_dir: "draft_x" });
  assert.equal(next.draft_generated.state, "ok");
  assert.equal(next.final_export.state, "not_recorded");
});
