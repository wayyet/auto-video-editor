// /web/static/console_view_form.mjs
//
// 创建台「查看模式」表单回填纯逻辑（第 12 期：历史提示词缺失问题治理 §4.4）。
//
// 纪律（与 docs/第12期开发/console_history_prompt_persistence_design_execution_plan.md 一致）：
// - 有可信历史值 → 回填 value，placeholder 交给调用方保留新建模板；
// - 无历史值 → value 保持空字符串，placeholder 改为明确的「未保存原始提示词」；
// - 绝不把 placeholder / 默认模板 / 事件推导值当作历史 prompt；
// - 字数统计只统计真实 value，placeholder 不计入（§4.4 要求 4）。

/** prompt 缺失时替换 textarea placeholder 的文案（不伪造历史值）。 */
export const PROMPT_MISSING_PLACEHOLDER = "该历史任务未保存原始提示词，无法回填历史内容。";

/**
 * 计算查看模式下 prompt 输入框的回填结果。
 *
 * 兼容读取优先级（§1.3 / §8.1）：storyline_targets.user_request > script_request。
 * 两条路径都取不到时 value 保持空，并给出缺失 placeholder。
 *
 * @param {unknown} detail 详情 API 载荷（console_service.get_console_run 的返回）
 * @returns {{value: string, missing: boolean, placeholder: string|null}}
 *   placeholder 为 null 表示「不要改写」，调用方保留新建模式的模板占位文字。
 */
export function resolveViewPrompt(detail) {
  const state = (detail && typeof detail === "object" && detail.initial_state) || {};
  const targets = (state && typeof state === "object" && state.storyline_targets) || {};
  const raw = targets.user_request || targets.script_request || "";
  const value = typeof raw === "string" ? raw : "";
  const missing = !value.trim();
  return {
    value,
    missing,
    placeholder: missing ? PROMPT_MISSING_PLACEHOLDER : null,
  };
}
