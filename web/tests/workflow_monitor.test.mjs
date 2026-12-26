// /web/tests/workflow_monitor.test.mjs
//
// workflow_monitor.mjs(前端纯逻辑层)的 Node 单测:事件归约状态机、
// Last-Event-ID 补发去重、并行活动节点、重试 attempt 历史、布局 key 隔离、
// 已走边投影、主图数据归一。不碰 DOM、不发 fetch —— 与 media_upload.test.mjs
// 同一惯例(pytest 包装见 openstoryline/tests/test_workflow_monitor_frontend.py)。
import test from "node:test";
import assert from "node:assert/strict";

import {
  API_PATHS,
  NODE_STATUS,
  RUN_STATE,
  activeNodeIds,
  applyEvent,
  computeCounts,
  computeCycleCounts,
  computeNodeOrder,
  createMonitorState,
  qaCyclePresentation,
  qaCycleRows,
  deriveRunState,
  edgeStates,
  finalizeSkipped,
  legacyLayoutKey,
  mainLayoutKey,
  normalizeMainGraph,
  nodeStatusPresentation,
} from "../static/workflow_monitor.mjs";
import { getLayoutCacheKey } from "../static/workflow_layout.mjs";

function ev(type, { id = null, node_id = null, attempt = 1, payload = {}, occurred_at = "2026-11-01T07:20:30.000Z", run_id = null } = {}) {
  return { id, event_type: type, node_id, attempt, payload, occurred_at, run_id };
}

// ---------------------------------------------------------------------------
// 1. 节点事件归约(§4.1 七态状态机)
// ---------------------------------------------------------------------------
test("started/succeeded/failed/waiting 状态机与耗时历史", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  assert.equal(s.nodes.a.status, NODE_STATUS.RUNNING);
  assert.equal(s.nodes.a.attempt, 1);

  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "a", payload: { duration_ms: 1250 } }));
  assert.equal(s.nodes.a.status, NODE_STATUS.DONE);
  assert.equal(s.nodes.a.durationMs, 1250);
  assert.deepEqual(s.nodes.a.durations, [1250]);

  applyEvent(s, ev("node.started", { id: 3, node_id: "b" }));
  applyEvent(s, ev("node.failed", { id: 4, node_id: "b", payload: { error: { type: "ValueError", message: "x" } } }));
  assert.equal(s.nodes.b.status, NODE_STATUS.FAILED);
  assert.equal(s.nodes.b.lastError.type, "ValueError");

  applyEvent(s, ev("node.started", { id: 5, node_id: "c" }));
  applyEvent(s, ev("node.waiting_input", { id: 6, node_id: "c", payload: { waiting_kind: "interrupt", detail: { checkpoints: ["①"] } } }));
  assert.equal(s.nodes.c.status, NODE_STATUS.WAITING);
  assert.equal(s.nodes.c.waitingKind, "interrupt");
  // interrupt 挂起不是失败,也不是完成
  assert.notEqual(s.nodes.c.status, NODE_STATUS.FAILED);

  // web 文件握手是另一种等待(§11.3)
  applyEvent(s, ev("node.waiting_input", { id: 7, node_id: "d", payload: { waiting_kind: "web_file_handshake" } }));
  assert.equal(s.nodes.d.waitingKind, "web_file_handshake");
});

test("retrying 保留历史不覆盖(§11.1)", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "r", attempt: 1 }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "r", payload: { duration_ms: 100 } }));
  applyEvent(s, ev("node.retrying", { id: 3, node_id: "r", attempt: 2 }));
  assert.equal(s.nodes.r.status, NODE_STATUS.RETRYING);
  assert.equal(s.nodes.r.attempt, 2);
  applyEvent(s, ev("node.started", { id: 4, node_id: "r", attempt: 2 }));
  applyEvent(s, ev("node.succeeded", { id: 5, node_id: "r", payload: { duration_ms: 80 } }));
  assert.deepEqual(s.nodes.r.durations, [100, 80]);
  assert.equal(s.nodes.r.status, NODE_STATUS.DONE);
});

test("resumed 从等待转回执行中", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "cp" }));
  applyEvent(s, ev("node.waiting_input", { id: 2, node_id: "cp", payload: { waiting_kind: "interrupt" } }));
  applyEvent(s, ev("node.resumed", { id: 3, node_id: "cp", attempt: 1 }));
  assert.equal(s.nodes.cp.status, NODE_STATUS.RUNNING);
  assert.equal(s.nodes.cp.resumed, true);
  assert.equal(s.nodes.cp.waitingKind, null);
});

test("业务结果追加警告但不改变 done 计数与边投影", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "search" }));
  applyEvent(s, ev("node.succeeded", {
    id: 2,
    node_id: "search",
    payload: {
      duration_ms: 12,
      summary: {
        business_result: {
          outcome: "business_failed",
          error_code: "IRRELEVANT_RESULTS",
          message: "0/10",
        },
      },
    },
  }));

  assert.equal(s.nodes.search.status, NODE_STATUS.DONE);
  assert.equal(s.nodes.search.businessOutcome, "business_failed");
  assert.equal(s.nodes.search.businessDetail.error_code, "IRRELEVANT_RESULTS");
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.DONE, "business_failed"), {
    label: "已完成·业务失败",
    warning: true,
  });
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.DONE, "degraded"), {
    label: "已完成·降级",
    warning: true,
  });
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.DONE, "no_results"), {
    label: "已完成·无结果",
    warning: true,
  });
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.DONE, "skipped"), {
    label: "已完成·已跳过",
    warning: true,
  });
  assert.equal(computeCounts(s).done, 1);
  const { traversed } = edgeStates([{ id: "search->END", from: "search", to: "END" }], s);
  assert.equal(traversed.has("search->END"), false, "未完成运行仍不提前点亮 END");

  applyEvent(s, ev("node.retrying", { id: 3, node_id: "search", attempt: 2 }));
  assert.equal(s.nodes.search.businessOutcome, null);
  assert.equal(s.nodes.search.businessDetail, null);
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.RETRYING, "business_failed"), {
    label: "重试中",
    warning: false,
  });
});

// ---------------------------------------------------------------------------
// 2. 并行:多节点同时 running(§11.2)
// ---------------------------------------------------------------------------
test("并行超步:两个节点同时活动", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "b1" }));
  applyEvent(s, ev("node.started", { id: 2, node_id: "b2" }));
  assert.deepEqual(activeNodeIds(s).sort(), ["b1", "b2"]);
  const counts = computeCounts(s);
  assert.equal(counts.running, 2);
  applyEvent(s, ev("node.succeeded", { id: 3, node_id: "b1", payload: {} }));
  assert.deepEqual(activeNodeIds(s), ["b2"]);
});

// ---------------------------------------------------------------------------
// 3. Last-Event-ID 补发去重 + 游标
// ---------------------------------------------------------------------------
test("重放去重:id <= cursor 不重复应用;null id 照常应用不推进游标", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "a", payload: { duration_ms: 5 } }));
  const r = applyEvent(s, ev("node.started", { id: 2, node_id: "a" })); // 重连补发重叠
  assert.equal(r.applied, false);
  assert.equal(s.nodes.a.status, NODE_STATUS.DONE, "重复事件不得把 done 打回 running");
  assert.equal(s.cursor, 2);

  const r2 = applyEvent(s, ev("node.started", { id: null, node_id: "degraded" }));
  assert.equal(r2.applied, true, "存储降级(无 id)事件照常应用");
  assert.equal(s.cursor, 2, "无 id 不推进游标");
});

// ---------------------------------------------------------------------------
// 4. run.* 与 branch.selected
// ---------------------------------------------------------------------------
test("run 状态机 + branch.selected 记录", () => {
  const s = createMonitorState();
  applyEvent(s, ev("run.started", { id: 1, run_id: "run-x" }));
  assert.equal(s.run.state, RUN_STATE.RUNNING);
  assert.equal(s.runId, "run-x");
  applyEvent(s, ev("branch.selected", { id: 2, node_id: "gate", payload: { label: "join:b1+b2:gate", inferred: true, detail: { from: ["b1", "b2"], to: "gate" } } }));
  assert.equal(s.branches.length, 1);
  assert.deepEqual(s.branches[0].from, ["b1", "b2"]);
  applyEvent(s, ev("run.interrupted", { id: 3 }));
  assert.equal(s.run.state, RUN_STATE.WAITING_HUMAN);
  applyEvent(s, ev("run.resumed", { id: 4 }));
  assert.equal(s.run.state, RUN_STATE.RUNNING);
  applyEvent(s, ev("run.completed", { id: 5 }));
  assert.equal(s.run.state, RUN_STATE.COMPLETED);

  const s2 = createMonitorState();
  applyEvent(s2, ev("run.failed", { id: 1 }));
  assert.equal(s2.run.state, RUN_STATE.FAILED);
  applyEvent(s2, ev("run.cancelled", { id: 2, payload: { summary: { accepted: true } } }));
  assert.equal(s2.run.state, RUN_STATE.CANCELLING);
  applyEvent(s2, ev("controller.finished", { id: 3, payload: { summary: { outcome: "cancelled" } } }));
  assert.equal(s2.run.state, RUN_STATE.CANCELLED);
});

test("controller 事件映射 drive 终态", () => {
  const s = createMonitorState();
  applyEvent(s, ev("controller.started", { id: 1 }));
  assert.equal(s.run.state, RUN_STATE.RUNNING);
  applyEvent(s, ev("controller.finished", { id: 2, payload: { summary: { outcome: "ask_human" } } }));
  assert.equal(s.run.state, RUN_STATE.WAITING_HUMAN);
  applyEvent(s, ev("controller.finished", { id: 3, payload: { summary: { outcome: "budget" } } }));
  assert.equal(s.run.state, RUN_STATE.BUDGET_EXHAUSTED);
});

// ---------------------------------------------------------------------------
// 5. finalizeSkipped:只在终态后给"未执行"节点
// ---------------------------------------------------------------------------
test("finalizeSkipped 仅终态生效,且不动禁用/不可达节点", () => {
  const schemaNodes = [
    { id: "a", kind: "task", enabled: true, reachable: true },
    { id: "off", kind: "task", enabled: false, reachable: false }, // QC 关闭
    { id: "term", kind: "terminal", enabled: true, reachable: true },
  ];
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "a", payload: {} }));
  assert.equal(finalizeSkipped(s, schemaNodes), 0, "非终态不标记");
  applyEvent(s, ev("run.completed", { id: 3 }));
  const marked = finalizeSkipped(s, schemaNodes);
  assert.equal(marked, 0, "a 已执行、off 禁用、term 是 terminal —— 没有可标的");
  assert.equal(s.nodes.off, undefined, "禁用节点不标 skipped");
  assert.equal(s.nodes.term, undefined, "terminal 不标 skipped");
});

test("finalizeSkipped 终态后标记未执行节点", () => {
  const schemaNodes = [
    { id: "a", kind: "task", enabled: true, reachable: true },
    { id: "z", kind: "task", enabled: true, reachable: true },
  ];
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "a", payload: {} }));
  applyEvent(s, ev("run.completed", { id: 3 }));
  assert.equal(finalizeSkipped(s, schemaNodes), 1);
  assert.equal(s.nodes.z.status, NODE_STATUS.SKIPPED);
  assert.equal(s.nodes.a.status, NODE_STATUS.DONE, "已执行节点不受影响");
});

// ---------------------------------------------------------------------------
// 6. 已走边投影
// ---------------------------------------------------------------------------
test("edgeStates:双端执行过才点亮;END 边单侧判定;running 目标边 active", () => {
  const edges = [
    { id: "START->a", from: "START", to: "a" },
    { id: "a->b1", from: "a", to: "b1" },
    { id: "a->b2", from: "a", to: "b2" },
    { id: "b1->END", from: "b1", to: "END" },
  ];
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "a", payload: {} }));
  applyEvent(s, ev("node.started", { id: 3, node_id: "b1" }));

  const { traversed, active } = edgeStates(edges, s);
  assert.ok(traversed.has("START->a"), "START 边单侧判定");
  assert.ok(traversed.has("a->b1"));
  assert.ok(!traversed.has("a->b2"), "未命中的并行分支不点亮(不预判跳过)");
  assert.ok(active.has("a->b1"), "目标节点 running → active");
  assert.equal(traversed.has("b1->END"), false, "END 边在对侧未完成前不点亮(仅 started)");
});

test("edgeStates:END 门边未命中不点亮;单出边源完成后点亮", () => {
  // gate 有两条出边:gate->other(走了)与 gate->END(条件门未命中)
  const edges = [
    { id: "gate->other", from: "gate", to: "other" },
    { id: "gate->END", from: "gate", to: "END" },
    { id: "last->END", from: "last", to: "END" },
  ];
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "gate" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "gate", payload: {} }));
  applyEvent(s, ev("node.started", { id: 3, node_id: "other" }));
  applyEvent(s, ev("node.started", { id: 4, node_id: "last" }));
  applyEvent(s, ev("node.succeeded", { id: 5, node_id: "last", payload: {} }));
  // 运行未完成:END 边一律不点亮(即使源已 done)
  let { traversed } = edgeStates(edges, s);
  assert.equal(traversed.has("gate->END"), false, "运行未完成不点亮 END 门边");
  assert.equal(traversed.has("last->END"), false, "运行未完成不点亮 END 边");

  applyEvent(s, ev("run.completed", { id: 6 }));
  ({ traversed } = edgeStates(edges, s));
  assert.equal(traversed.has("gate->END"), false, "gate 的其它出边已走 → END 门边未命中,不点亮");
  assert.ok(traversed.has("gate->other"), "实际走出的边点亮");
  assert.ok(traversed.has("last->END"), "单出边源完成 + 运行完成 → END 边点亮");
});

test("edgeStates:挂起(等待人工)时 END 边不点亮", () => {
  const edges = [{ id: "cp->END", from: "cp", to: "END" }];
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "cp" }));
  applyEvent(s, ev("node.succeeded", { id: 2, node_id: "cp", payload: {} }));
  applyEvent(s, ev("run.interrupted", { id: 3 }));
  const { traversed } = edgeStates(edges, s);
  assert.equal(traversed.has("cp->END"), false, "挂起 ≠ 走到终点");
});

// ---------------------------------------------------------------------------
// 7. 布局 key 隔离(§6.2-F 第 7 条)
// ---------------------------------------------------------------------------
test("布局 key:主图带 mode+schema_version;旧子流程 key 不变", () => {
  assert.equal(mainLayoutKey("auto_video_editor_main", "human", 1), "wf_layout_auto_video_editor_main_human_v1");
  assert.equal(mainLayoutKey("auto_video_editor_main", "auto", 1), "wf_layout_auto_video_editor_main_auto_v1");
  assert.notEqual(mainLayoutKey("wf", "human", 1), mainLayoutKey("wf", "auto", 1));
  assert.notEqual(mainLayoutKey("wf", "human", 1), mainLayoutKey("wf", "human", 2));
  assert.equal(legacyLayoutKey("video_editing_pipeline"), "node_layout_video_editing_pipeline");
});

// 第5期阶段1:TB 带算法版本后缀,LR/缺省保持历史格式(零迁移);双函数同规则。
test("布局 key:TB/LR 方向隔离,LR 缓存不被 TB 覆盖", () => {
  assert.equal(
    mainLayoutKey("auto_video_editor_main", "auto", 6, "tb"),
    "wf_layout_auto_video_editor_main_auto_v6_tb_v1"
  );
  assert.equal(mainLayoutKey("auto_video_editor_main", "auto", 6, "lr"), "wf_layout_auto_video_editor_main_auto_v6");
  assert.equal(mainLayoutKey("auto_video_editor_main", "auto", 6), "wf_layout_auto_video_editor_main_auto_v6");
  assert.notEqual(
    mainLayoutKey("auto_video_editor_main", "auto", 6, "tb"),
    mainLayoutKey("auto_video_editor_main", "auto", 6, "lr")
  );
  // 与 workflow_layout.mjs::getLayoutCacheKey 同规则(单一来源常量)
  assert.equal(
    mainLayoutKey("auto_video_editor_main", "auto", 6, "tb"),
    getLayoutCacheKey({ workflowId: "auto_video_editor_main", mode: "auto", schemaVersion: 6, direction: "tb" })
  );
  assert.equal(
    mainLayoutKey("auto_video_editor_main", "auto", 6, "lr"),
    getLayoutCacheKey({ workflowId: "auto_video_editor_main", mode: "auto", schemaVersion: 6, direction: "lr" })
  );
});

// ---------------------------------------------------------------------------
// 8. deriveRunState / API 路径
// ---------------------------------------------------------------------------
test("deriveRunState 与后端快照同规则", () => {
  assert.equal(deriveRunState("run.completed"), "completed");
  assert.equal(deriveRunState("run.interrupted"), "waiting_human");
  assert.equal(deriveRunState("node.started"), "running");
  assert.equal(deriveRunState("node.succeeded"), "idle");
  assert.equal(deriveRunState("run.cancelled"), "cancelled");
  assert.equal(deriveRunState("controller.finished", { payload: { summary: { outcome: "crashed" } } }), "crashed");
  assert.equal(deriveRunState(undefined), "no_events");
  assert.equal(API_PATHS.runEvents("video 001"), "/api/workflow/runs/video%20001/events");
});

// ---------------------------------------------------------------------------
// 9. normalizeMainGraph:edges → dependencies/next_nodes
// ---------------------------------------------------------------------------
test("normalizeMainGraph 推导依赖与后继,保留元数据", () => {
  const schema = {
    workflow_id: "auto_video_editor_main",
    schema_version: 1,
    mode: "human",
    flags: { ASSEMBLY_QC_GATE_ENABLED: true },
    nodes: [
      { id: "START", name: "开始", kind: "terminal" },
      { id: "a", name: "A", kind: "task" },
      { id: "b", name: "B", kind: "task" },
      { id: "END", name: "结束", kind: "terminal" },
    ],
    edges: [
      { id: "START->a", from: "START", to: "a", kind: "normal" },
      { id: "a->b", from: "a", to: "b", kind: "normal" },
      { id: "b->END", from: "b", to: "END", kind: "normal" },
    ],
  };
  const g = normalizeMainGraph(schema);
  const byId = Object.fromEntries(g.nodes.map((n) => [n.id, n]));
  assert.deepEqual(byId.a.dependencies, ["START"]);
  assert.deepEqual(byId.a.next_nodes, ["b"]);
  assert.deepEqual(byId.b.dependencies, ["a"]);
  assert.equal(g.workflow_meta.id, "auto_video_editor_main");
  assert.equal(g.edges.length, 3);
});

// ---------------------------------------------------------------------------
// 10. computeNodeOrder:节点状态面板的执行顺序序号(与节点图视图同规则)
// ---------------------------------------------------------------------------
// 注意:涉及"同深度内排序"的用例用 ASCII 名(Alpha/Beta/Gamma)——
// localeCompare 对 CJK 的排序依赖运行时 ICU,不在单测里钉死;
// 中文排序行为与 node_map.html 在同一浏览器运行时下天然一致。
test("computeNodeOrder 线性链:只编 task 节点,1 起,START/END 不入映射", () => {
  const schema = {
    workflow_id: "auto_video_editor_main",
    schema_version: 2,
    mode: "auto",
    nodes: [
      { id: "START", name: "开始", kind: "terminal" },
      { id: "a", name: "载入媒体", kind: "task" },
      { id: "b", name: "分镜切分", kind: "task" },
      { id: "END", name: "结束", kind: "terminal" },
    ],
    edges: [
      { id: "START->a", from: "START", to: "a", kind: "normal" },
      { id: "a->b", from: "a", to: "b", kind: "normal" },
      { id: "b->END", from: "b", to: "END", kind: "normal" },
    ],
  };
  const order = computeNodeOrder(schema);
  assert.equal(order.size, 2);
  assert.equal(order.get("a"), 1);
  assert.equal(order.get("b"), 2);
  assert.equal(order.has("START"), false, "terminal 不编号");
  assert.equal(order.has("END"), false, "terminal 不编号");
});

test("computeNodeOrder 并行 fan-out:深度取最长链,同深度按中文名 localeCompare 排序", () => {
  // id 故意与名字序交错(p1=Beta/p2=Gamma/p3=Alpha):若实现误按 id 排序会立刻暴露
  const schema = {
    workflow_id: "auto_video_editor_main",
    schema_version: 2,
    mode: "auto",
    nodes: [
      { id: "START", name: "开始", kind: "terminal" },
      { id: "a", name: "生成文案", kind: "task" },
      { id: "p1", name: "Beta", kind: "task" },
      { id: "p2", name: "Gamma", kind: "task" },
      { id: "p3", name: "Alpha", kind: "task" },
      { id: "z", name: "时间线规划", kind: "task" },
      { id: "END", name: "结束", kind: "terminal" },
    ],
    edges: [
      { id: "START->a", from: "START", to: "a", kind: "normal" },
      { id: "a->p1", from: "a", to: "p1", kind: "normal" },
      { id: "a->p2", from: "a", to: "p2", kind: "normal" },
      { id: "a->p3", from: "a", to: "p3", kind: "normal" },
      { id: "p1->z", from: "p1", to: "z", kind: "normal" },
      { id: "p2->z", from: "p2", to: "z", kind: "normal" },
      { id: "p3->z", from: "p3", to: "z", kind: "normal" },
      { id: "z->END", from: "z", to: "END", kind: "normal" },
    ],
  };
  const order = computeNodeOrder(schema);
  assert.equal(order.get("a"), 1);
  assert.equal(order.get("p3"), 2); // Alpha(同深度按名序)
  assert.equal(order.get("p1"), 3); // Beta
  assert.equal(order.get("p2"), 4); // Gamma
  assert.equal(order.get("z"), 5);  // 汇聚节点深度 = 并行列深度 + 1
});

test("computeNodeOrder 回环/自环不炸:回边按 0 贡献跳过,不发散(与 computeDepths 同构)", () => {
  // QA 重试回环(q->g)+ node_07 式自环(r->r):迭代松弛会不收敛,DFS 必须跳过。
  // 本用例从环内 g 进入(q 尚在访问中,回边贡献 0):g 经 q 绕回计为深度 3,
  // s/q 沿 DAG 链取真实深度 —— 与 node_map.html::computeDepths 同算法同序输入,
  // 结果必然一致;深度并列的 g/r 用 ASCII 名钉死列内名序。
  const schema = {
    workflow_id: "auto_video_editor_main",
    schema_version: 2,
    mode: "auto",
    nodes: [
      { id: "START", name: "开始", kind: "terminal" },
      { id: "g", name: "Group", kind: "task" },
      { id: "s", name: "Script", kind: "task" },
      { id: "q", name: "QA", kind: "task" },
      { id: "r", name: "Render", kind: "task" },
      { id: "END", name: "结束", kind: "terminal" },
    ],
    edges: [
      { id: "START->g", from: "START", to: "g", kind: "normal" },
      { id: "g->s", from: "g", to: "s", kind: "normal" },
      { id: "s->q", from: "s", to: "q", kind: "normal" },
      { id: "q->g", from: "q", to: "g", kind: "conditional" }, // QA 未过,重试:回边
      { id: "q->r", from: "q", to: "r", kind: "conditional" },
      { id: "r->r", from: "r", to: "r", kind: "normal" },      // 自环
      { id: "r->END", from: "r", to: "END", kind: "normal" },
    ],
  };
  const order = computeNodeOrder(schema);
  assert.equal(order.get("s"), 1); // 深度 1(s 不受回边影响)
  assert.equal(order.get("q"), 2); // 深度 2
  assert.deepEqual([order.get("g"), order.get("r")], [3, 4], "深度并列 3,按名序 Group<Render;回边/自环不得把深度顶上天");
});

test("computeNodeOrder 异常入参:返回空 Map(面板回退字母序)", () => {
  assert.equal(computeNodeOrder(null).size, 0);
  assert.equal(computeNodeOrder(undefined).size, 0);
  assert.equal(computeNodeOrder({ nodes: "nope" }).size, 0);
  assert.equal(computeNodeOrder({ nodes: [], edges: [] }).size, 0);
});

// ---------------------------------------------------------------------------
// 第15期 P0-2:并行节点中断状态对账
// ---------------------------------------------------------------------------
test("run.interrupted 收敛 unfinished_nodes,不动 done/waiting,不伪造成功", () => {
  const s = createMonitorState();
  applyEvent(s, ev("run.started", { id: 1 }));
  applyEvent(s, ev("node.started", { id: 2, node_id: "parallel_a", attempt: 1 }));
  applyEvent(s, ev("node.succeeded", { id: 3, node_id: "parallel_a", payload: { duration_ms: 100 } }));
  applyEvent(s, ev("node.started", { id: 4, node_id: "parallel_b", attempt: 2 }));
  applyEvent(s, ev("node.started", { id: 5, node_id: "login_gate", attempt: 1 }));
  applyEvent(s, ev("node.waiting_input", { id: 6, node_id: "login_gate" }));
  applyEvent(s, ev("run.interrupted", {
    id: 7,
    payload: {
      reason: "等待人工操作(login_gate)",
      detail: { node_id: "login_gate", interrupt_count: 1, unfinished_nodes: [{ node_id: "parallel_b", attempt: 2 }] },
    },
  }));
  assert.equal(s.nodes.parallel_b.status, NODE_STATUS.INTERRUPTED);
  assert.equal(s.nodes.parallel_b.attempt, 2);
  assert.equal(s.nodes.parallel_b.interruptedReason, "run.interrupted");
  assert.equal(s.nodes.parallel_a.status, NODE_STATUS.DONE, "已成功兄弟节点不得误标中断");
  assert.equal(s.nodes.parallel_a.durations.length, 1, "旧 attempt 历史耗时保留");
  assert.equal(s.nodes.login_gate.status, NODE_STATUS.WAITING);
  assert.deepEqual(nodeStatusPresentation(NODE_STATUS.INTERRUPTED), { label: "本轮中断", warning: false });
  assert.equal(s.run.state, RUN_STATE.WAITING_HUMAN);
  assert.deepEqual(activeNodeIds(s), [], "interrupted 不计入执行中");
  assert.equal(computeCounts(s).running, 0);
  assert.equal(computeCounts(s).interrupted, 1);
  assert.equal(computeCounts(s).done, 1);
});

test("旧 run.interrupted 无 unfinished_nodes 时兼容:不把节点解释为中断", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("run.interrupted", { id: 2 }));
  assert.equal(s.nodes.a.status, NODE_STATUS.RUNNING);
  assert.deepEqual(activeNodeIds(s), ["a"]);
});

test("run 终态(completed/failed/cancelled)收敛活动节点,恢复可切回 running", () => {
  for (const terminal of ["run.completed", "run.failed", "run.cancelled"]) {
    const s = createMonitorState();
    applyEvent(s, ev("node.started", { id: 1, node_id: "orphan", attempt: 3 }));
    applyEvent(s, ev(terminal, {
      id: 2,
      payload: { detail: { unfinished_nodes: [{ node_id: "orphan", attempt: 3 }] } },
    }));
    assert.equal(s.nodes.orphan.status, NODE_STATUS.INTERRUPTED, `${terminal} 后不得残留 running`);
    assert.deepEqual(activeNodeIds(s), []);
    const skipped = finalizeSkipped(s, [{ id: "orphan", kind: "task", enabled: true }]);
    assert.equal(skipped, 0, "interrupted 节点不被标成 skipped");
    assert.equal(s.nodes.orphan.status, NODE_STATUS.INTERRUPTED);
    // 真实恢复/重试:状态切回 running,中断证据清空,历史不清空
    applyEvent(s, ev("node.resumed", { id: 3, node_id: "orphan", attempt: 3 }));
    assert.equal(s.nodes.orphan.status, NODE_STATUS.RUNNING);
    assert.equal(s.nodes.orphan.interruptedReason, null);
    assert.deepEqual(activeNodeIds(s), ["orphan"]);
  }
});

test("interrupted 的边投影:touched 但不 active;重放去重后状态一致", () => {
  const s = createMonitorState();
  const schemaEdges = [{ id: "a->b", from: "a", to: "b" }];
  applyEvent(s, ev("node.started", { id: 1, node_id: "a" }));
  applyEvent(s, ev("node.started", { id: 2, node_id: "b" }));
  applyEvent(s, ev("run.interrupted", {
    id: 3,
    payload: { detail: { unfinished_nodes: [{ node_id: "b", attempt: 1 }] } },
  }));
  const projected = edgeStates(schemaEdges, s);
  assert.equal(projected.traversed.has("a->b"), true, "中断节点确曾执行,边仍点亮");
  assert.equal(projected.active.has("a->b"), false, "中断节点不再是活动边");
  // SSE 重连补发同一 event id:不得把 interrupted 打回别的状态
  const replay = applyEvent(s, ev("run.interrupted", {
    id: 3,
    payload: { detail: { unfinished_nodes: [{ node_id: "b", attempt: 1 }] } },
  }));
  assert.equal(replay.applied, false);
  assert.equal(s.nodes.b.status, NODE_STATUS.INTERRUPTED);
  assert.equal(computeCounts(s).interrupted, 1);
});

// ---------------------------------------------------------------------------
// 第20期:执行 attempt 历史 + QA 轮次(与节点状态计数分开)
// ---------------------------------------------------------------------------
test("第20期:每个执行 attempt 一条历史记录;同一 attempt 的事件只更新不追加", () => {
  const s = createMonitorState();
  assert.deepEqual(s.cycles, []);
  applyEvent(s, ev("node.started", { id: 1, node_id: "gate", attempt: 1 }));
  applyEvent(s, ev("node.progress", {
    id: 2, node_id: "gate", attempt: 1, payload: { summary: { event: "login_gate.approval_reuse_candidate" } },
  }));
  applyEvent(s, ev("node.waiting_input", { id: 3, node_id: "gate", attempt: 1, payload: { waiting_kind: "interrupt" } }));
  applyEvent(s, ev("node.resumed", { id: 4, node_id: "gate", attempt: 1 }));
  applyEvent(s, ev("node.succeeded", { id: 5, node_id: "gate", attempt: 1, payload: { duration_ms: 900 } }));
  assert.equal(s.nodes.gate.history.length, 1, "恢复(resumed)不是新的执行 attempt");
  assert.deepEqual(s.nodes.gate.history[0], {
    attempt: 1,
    startedAt: "2026-11-01T07:20:30.000Z",
    endedAt: "2026-11-01T07:20:30.000Z",
    status: "done",
    durationMs: 900,
    lastProgress: { event: "login_gate.approval_reuse_candidate" },
  });

  // 下一轮:节点被重新启动 → 追加新记录,旧记录保留
  applyEvent(s, ev("node.retrying", { id: 6, node_id: "gate", attempt: 2 }));
  assert.equal(s.nodes.gate.history[1].status, "retrying");
  applyEvent(s, ev("node.started", { id: 7, node_id: "gate", attempt: 2 }));
  applyEvent(s, ev("node.failed", {
    id: 8, node_id: "gate", attempt: 2, payload: { duration_ms: 300, error: { type: "X" } },
  }));
  assert.deepEqual(s.nodes.gate.history.map((h) => [h.attempt, h.status]), [[1, "done"], [2, "failed"]]);
  assert.deepEqual(s.nodes.gate.durations, [900, 300]);
  // 节点计数仍按 node_id 聚合,不因 attempt 历史翻倍
  assert.equal(computeCounts(s).failed, 1);
  assert.equal(computeCounts(s).done, 0);
  assert.equal(computeCounts(s).touched, 1);
});

test("第20期:终态/中断事件没有对应 attempt 记录时不凭空补历史", () => {
  const s = createMonitorState();
  // 订阅晚于节点启动:只收到终态
  applyEvent(s, ev("node.waiting_input", { id: 1, node_id: "late", payload: { waiting_kind: "interrupt" } }));
  assert.equal(s.nodes.late.status, NODE_STATUS.WAITING);
  assert.deepEqual(s.nodes.late.history, []);
  // finalizeSkipped 新建的节点与 ensureNode 同形
  const s2 = createMonitorState();
  s2.run.state = RUN_STATE.COMPLETED;
  finalizeSkipped(s2, [{ id: "never", kind: "task" }]);
  assert.deepEqual(s2.nodes.never.history, []);
});

test("第20期:run 终态收敛时,当前 attempt 记录标为 interrupted", () => {
  const s = createMonitorState();
  applyEvent(s, ev("node.started", { id: 1, node_id: "b", attempt: 2 }));
  applyEvent(s, ev("run.interrupted", {
    id: 2,
    payload: { detail: { unfinished_nodes: [{ node_id: "b", attempt: 2 }] } },
  }));
  assert.equal(s.nodes.b.status, NODE_STATUS.INTERRUPTED);
  assert.deepEqual(s.nodes.b.history.map((h) => h.status), ["interrupted"]);
  applyEvent(s, ev("node.resumed", { id: 3, node_id: "b", attempt: 2 }));
  assert.deepEqual(s.nodes.b.history.map((h) => [h.status, h.endedAt]), [["running", null]]);
});

function qaRoute(id, summary) {
  const s = createMonitorState();
  applyEvent(s, ev("node.progress", {
    id, node_id: "storyline_qa_gate", attempt: 1,
    payload: { summary: { monitor_event: "progress", event: "qa_route", ...summary } },
  }));
  return s;
}

test("第20期:qa_route 进度事件归纳 QA 轮次,与节点执行 attempt 分开计数", () => {
  const s = createMonitorState();
  const first = {
    signal: "storyline_qa_retry", reason: "总时长超限", actual_ms: 47314, target_ms: 35000,
    min_acceptable_duration_ms: 32000, max_acceptable_duration_ms: 38000, retry_count: 1,
    retry_limit: 3, duration_status: "too_long", cycle_id: 1, next_cycle_id: 2,
    distance_ms: 9314, previous_actual_ms: null, improvement_ms: null, no_improvement_streak: 0,
  };
  // 事故回放:第 1 轮 47.3s 超限 → 时长重试
  applyEvent(s, ev("node.progress", {
    id: 1, node_id: "storyline_qa_gate", attempt: 1,
    payload: { summary: { monitor_event: "progress", event: "qa_route", ...first } },
  }));
  assert.deepEqual(pick(computeCycleCounts(s)), { decided: 1, current_cycle: 1, retries: 1, stopped: 0 });
  assert.equal(s.nodes.storyline_qa_gate.lastProgress.signal, "storyline_qa_retry");
  // 其它节点的进度事件不产生 QA 轮次
  applyEvent(s, ev("node.progress", {
    id: 2, node_id: "storyline_generate_voiceover", attempt: 1,
    payload: { summary: { monitor_event: "progress", event: "voiceover.duration_fit_accepted" } },
  }));
  assert.equal(s.cycles.length, 1);
  // 第 2 轮:qa_gate 被重新启动(执行 attempt 2)后再次裁决;仍是 47.3s、没有改善 → 提前终止
  applyEvent(s, ev("node.started", { id: 3, node_id: "storyline_qa_gate", attempt: 2 }));
  applyEvent(s, ev("node.progress", {
    id: 4, node_id: "storyline_qa_gate", attempt: 2,
    payload: { summary: { monitor_event: "progress", event: "qa_route", ...first,
      signal: "storyline_qa_stopped", retry_count: 1, cycle_id: 2, previous_actual_ms: 47314,
      improvement_ms: 0, no_improvement_streak: 1, stop_reason: "no_improvement" } },
  }));
  assert.deepEqual(pick(computeCycleCounts(s)), { decided: 2, current_cycle: 2, retries: 1, stopped: 1 });
  const rows = qaCycleRows(s);
  assert.deepEqual(rows.map((r) => [r.seq, r.label, r.tone]),
    [[1, "时长重试", "wait"], [2, "提前终止重试", "wait"]]);
  assert.equal(rows[0].detail, "总时长超限");
  assert.match(rows[1].detail, /不会更接近/);
  assert.equal(rows[1].actual_ms, 47314);
  // SSE 重连补发同一轮(新 event id、同一 cycle_id):覆盖而不是重复计数
  applyEvent(s, ev("node.progress", {
    id: 5, node_id: "storyline_qa_gate", attempt: 2,
    payload: { summary: { monitor_event: "progress", event: "qa_route", ...first,
      signal: "storyline_qa_stopped", cycle_id: 2, stop_reason: "no_improvement" } },
  }));
  assert.equal(s.cycles.length, 2);
  // 节点状态计数不受 QA 轮次影响:两轮裁决只对应一个 qa_gate 节点(按 node_id 聚合)
  assert.equal(Object.keys(s.nodes).length, 2);
  assert.equal(s.nodes.storyline_qa_gate.attempt, 2);
  assert.equal(computeCounts(s).running, 1);
  assert.deepEqual(s.nodes.storyline_qa_gate.history.map((h) => h.attempt), [2]);
});

function pick(c) {
  return { decided: c.decided, current_cycle: c.current_cycle, retries: c.retries, stopped: c.stopped };
}

test("第20期:QA 放行不等于通过 —— 带 stop_reason 的 done 显示为停止重试", () => {
  assert.deepEqual(
    { ...qaCyclePresentation({ signal: "storyline_qa_done", duration_status: "within_tolerance" }) },
    { label: "通过", detail: "", tone: "done" },
  );
  const exhausted = qaCyclePresentation({
    signal: "storyline_qa_done", duration_status: "too_long", stop_reason: "retry_limit",
  });
  assert.equal(exhausted.label, "停止重试(放行到下一节点)");
  assert.equal(exhausted.detail, "重试次数已用尽");
  assert.equal(exhausted.tone, "wait");
  assert.equal(qaCyclePresentation({ signal: "storyline_qa_done_empty" }).tone, "done");
  const failed = qaCyclePresentation({ signal: "storyline_qa_failed", reason: "CLIP_SPEED_INVALID" });
  assert.deepEqual([failed.label, failed.detail, failed.tone], ["检查失败", "CLIP_SPEED_INVALID", "fail"]);
  assert.equal(qaCyclePresentation({ signal: "storyline_qa_new_signal" }).label, "storyline_qa_new_signal");
  assert.deepEqual(qaCycleRows(createMonitorState()), []);
  assert.deepEqual(pick(computeCycleCounts(createMonitorState())),
    { decided: 0, current_cycle: 0, retries: 0, stopped: 0 });
});

test("第20期:没有 cycle_id 的旧 qa_route 事件按到达顺序保留,排在有轮次的记录之后", () => {
  const s = qaRoute(1, { signal: "storyline_qa_failed", reason: "PLAN_CONTRACT_INVALID" });
  applyEvent(s, ev("node.progress", {
    id: 2, node_id: "storyline_qa_gate", attempt: 1,
    payload: { summary: { event: "qa_route", signal: "storyline_qa_retry", cycle_id: 2 } },
  }));
  applyEvent(s, ev("node.progress", {
    id: 3, node_id: "storyline_qa_gate", attempt: 1,
    payload: { summary: { event: "qa_route", signal: "storyline_qa_retry", cycle_id: 1 } },
  }));
  const rows = qaCycleRows(s);
  assert.deepEqual(rows.map((r) => [r.seq, r.cycle_id]), [[1, 1], [2, 2], [3, null]]);
  assert.equal(rows[2].label, "检查失败");
  assert.equal(computeCycleCounts(s).current_cycle, 2);
});

test("第20期:QA 轮次记录有上限,异常情况下不会无限增长", () => {
  const s = createMonitorState();
  for (let i = 1; i <= 60; i += 1) {
    applyEvent(s, ev("node.progress", {
      id: i, node_id: "storyline_qa_gate", attempt: i,
      payload: { summary: { event: "qa_route", signal: "storyline_qa_retry", cycle_id: i } },
    }));
  }
  assert.equal(s.cycles.length, 50);
  assert.equal(computeCycleCounts(s).current_cycle, 60, "当前轮次仍取最大 cycle_id");
});
