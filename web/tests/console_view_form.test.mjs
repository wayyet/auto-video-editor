// /web/tests/console_view_form.test.mjs
//
// 查看模式 prompt 回填纯逻辑单测（第 12 期 §4.4）：
// 真实值回填 / 兼容读取优先级 / 缺失时空 value + 缺失 placeholder /
// placeholder 不计入字数。node --test 直跑，与 workflow_console.test.mjs 同惯例。
import test from "node:test";
import assert from "node:assert/strict";

import {
  PROMPT_MISSING_PLACEHOLDER,
  resolveViewPrompt,
} from "../static/console_view_form.mjs";

test("resolveViewPrompt:user_request 优先，原样回填且 placeholder 不改写", () => {
  const r = resolveViewPrompt({
    initial_state: {
      storyline_targets: { user_request: "【主题】马六甲旅行\n【标题】海上清真寺", script_request: "另一值" },
    },
  });
  assert.equal(r.value, "【主题】马六甲旅行\n【标题】海上清真寺");
  assert.equal(r.missing, false);
  assert.equal(r.placeholder, null);
});

test("resolveViewPrompt:仅 script_request 时回落读取（历史字段兼容）", () => {
  const r = resolveViewPrompt({ initial_state: { storyline_targets: { script_request: "旧脚本请求" } } });
  assert.equal(r.value, "旧脚本请求");
  assert.equal(r.missing, false);
  assert.equal(r.placeholder, null);
});

test("resolveViewPrompt:initial_state 为 null（event_only）→ 空 value + 缺失 placeholder", () => {
  const r = resolveViewPrompt({
    initial_state: null,
    history: { metadata_completeness: "event_only", missing_fields: ["prompt"] },
  });
  assert.equal(r.value, "");
  assert.equal(r.missing, true);
  assert.equal(r.placeholder, PROMPT_MISSING_PLACEHOLDER);
});

test("resolveViewPrompt:纯空白 value 视作缺失，不回填模板", () => {
  const r = resolveViewPrompt({ initial_state: { storyline_targets: { user_request: "   \n  " } } });
  assert.equal(r.value, "   \n  "); // value 原样保留，不伪造
  assert.equal(r.missing, true);
  assert.equal(r.placeholder, PROMPT_MISSING_PLACEHOLDER);
});

test("resolveViewPrompt:placeholder 不计入字数（只统计真实 value.length）", () => {
  const r = resolveViewPrompt({ initial_state: null });
  assert.equal(r.value.length, 0);
  assert.ok(r.placeholder.length > 0);
  // 字数统计基于 value，不因占位文案变成非 0
  assert.equal(`${r.value.length} / 4000`, "0 / 4000");
});

test("resolveViewPrompt:detail / targets 形状异常时安全降级为缺失", () => {
  for (const bad of [null, undefined, {}, { initial_state: "not-a-dict" }, { initial_state: { storyline_targets: [] } }]) {
    const r = resolveViewPrompt(bad);
    assert.equal(r.value, "", `input=${JSON.stringify(bad)}`);
    assert.equal(r.missing, true);
    assert.ok(r.placeholder && r.placeholder.length > 0);
  }
});
