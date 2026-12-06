# console-68615b19a105 历史提示词缺失排查报告

- 排查时间：2026-12-06 21:19–21:23 (GMT+8)
- 工作流 Thread ID：`console-68615b19a105`
- 涉及页面：`/console` 查看模式（`web/console.html`）
- 结论状态：**已定位 — 数据从未保存，属设计内降级展示，非前端缺陷**

---

## 1. 一句话结论

创建台左上方红框区域显示的【主题】【开场】【检索】【标题】四栏文字是输入框的 **placeholder 默认模板**，不是历史提示词；该任务的历史记录是 `event_only`（导入时只有事件），原始 `prompt` / `initial_state` 从未入库、磁盘任务目录也不存在，因此前端回填被跳过，输入框保持空值并渲染出模板占位文字。

---

## 2. 现象描述

![红框区域截图](./console-68615b19a105_screenshot.jpg)

| 位置 | 观察值 |
| --- | --- |
| `01 · 输入剪辑要求` 文本框 | 显示【主题】马来西亚吉隆坡武吉马六甲海上清真寺旅行Vlog /【开场】… /【检索】… /【标题】… 四栏模板 |
| 文本框左下角 | `0 / 2000`（字数统计为 0） |
| 右侧 `本次工作流` 面板 | `Thread ID: console-68615b19a105`、执行状态 `运行中` |
| 右侧横幅 | `历史数据不完整(只有事件记录;未保存原始提示词、视频、剪辑参数和交付文件;未记录字段:prompt, initial_state, video, controller;状态由最近事件「controller.started」推导为 running;进度未知;…表单中的默认值不是该任务的历史参数)` |
| 最近事件 | `controller.started`，payload 仅含 `run_id` / `agent=qoder` / `attempt_id`，无 prompt |

---

## 3. 证据链

### 3.1 界面层：模板文字 = placeholder，且 value 为空

`web/console.html:159-162` 定义了该文本框：

```html
<h2>01 · 输入剪辑要求</h2>
<textarea id="promptInput" spellcheck="false"
  placeholder="可按模板填写,四栏均为可选(整行删掉 = 该项走自动):&#10;【主题】…&#10;【开场】…&#10;【检索】…&#10;【标题】…"></textarea>
<div class="hint" id="promptCount">0 / 4000</div>
```

截图中的四栏文字与 `placeholder` 逐字对应。`promptCount` 取 `promptInput.value.length`，**placeholder 不计入字数**；显示 `0 / 2000` 证明 `value` 为空字符串。若真有历史提示词回填，此处应显示实际字数与用户原文。

### 3.2 代码层：回填只在有 initial_state 时发生

| 文件:行号 | 关键逻辑 | 与本案的关系 |
| --- | --- | --- |
| `web/console.html:594-602` `applyViewFormState()` | `const targets = detail.initial_state.storyline_targets \|\| {}`；`const prompt = targets.user_request \|\| targets.script_request \|\| ""`；`if (prompt) { promptInput.value = prompt }` | `initial_state = null` → `prompt = ""` → **跳过赋值**，textarea 保持空值 → 浏览器渲染 placeholder |
| `web/console.html:550-566` `historyBanner` | 按 `metadata_completeness` 映射 `event_only → "只有事件记录"`，拼接 `missing_fields`，并明确写 `表单中的默认值不是该任务的历史参数` | 截图右侧横幅即此模板生成，是系统主动告知降级，不是报错 |
| `web/history_service.py:476-537` `get_run_detail()` | `initial_state` 依次从磁盘 `initial_state.json`（经 allowlist）和 DB `initial_state_json` 读取 | 两条路径都取不到时返回 `None` |
| `web/history_service.py:459-473` `_missing_fields()` | 无 `user_request` / `script_request` → 记 `prompt`；`initial_state` 非 dict → 记 `initial_state`；`video_count=0` → 记 `videos`；无 `controller` → 记 `controller` | 与 API 返回的 `missing_fields` 完全一致 |

### 3.3 运行时实证（只读核验，未改代码、未重启服务）

**a) 详情 API 返回 200（排除数据库故障）：**

```bash
curl -s "http://127.0.0.1:7860/api/console/runs/console-68615b19a105"
```

关键字段摘录：

```json
{
  "ok": true,
  "record": { "agent": "qoder", "status": "unknown", "agent_source": "event_summary" },
  "initial_state": null,
  "state": "running",
  "history": {
    "run_kind": "workflow_only",
    "metadata_completeness": "event_only",
    "artifact_health": "unknown",
    "record_origin": "database_import",
    "imported_at": "2026-12-05T12:46:35Z",
    "last_event_type": "controller.started",
    "last_event_at": "2026-12-05T12:03:07.881000+00:00",
    "workflow_state": "running",
    "liveness": "unknown",
    "missing_fields": ["prompt", "initial_state", "videos", "controller"]
  },
  "artifacts": []
}
```

`ok=true` + HTTP 200 说明 PostgreSQL 可达，这不是「DB 不可达伪装成空列表」的故障场景；`agent=qoder` 是从事件摘要兜底投影出来的，不是原始记录字段。

**b) 磁盘任务目录不存在：**

```bash
ls -la outputs/console-68615b19a105
# ls: cannot access '.../outputs/console-68615b19a105': No such file or directory
```

因此也不存在可从磁盘补读的 `initial_state.json`。

---

## 4. 根因判定与已排除项

**主因：** 该记录由 `database_import` 于 2026-12-05 12:46 导入，导入源只有 `controller.started` 一条事件（`event_only`），原始提示词、视频、剪辑参数、交付文件均未保存。前端按既有设计如实降级，未伪造历史参数。

| 假设 | 判定 | 依据 |
| --- | --- | --- |
| 数据库不可达 / API 503 | 排除 | 详情 API 200、`ok=true` |
| 前端回填逻辑 bug | 排除 | 回填分支按 `initial_state` 有无正确执行；无数据时保持空值是预期行为 |
| 文件存在但被路径 allowlist 拒绝 / 路径损坏 | 排除 | 任务目录本身不存在；DB `initial_state_json` 亦为 null |
| 页面处于新建模式而非查看模式 | 排除 | 右侧已显示该 Thread ID 与历史完整性横幅 |
| 状态 `运行中` 表示任务真在运行 | 不成立 | `state` 由最近事件 `controller.started` 推导；`liveness=unknown`，无 per-run 心跳证据 |

---

## 5. 界面可确认的排查点（供测试 / 产品复核）

1. 文本框左下角计数：真有历史提示词会显示实际字数与原文；`0 / 2000` 即空值。
2. 文字是否带【主题】【开场】【检索】【标题】模板结构 —— 带则为 placeholder。
3. 右侧横幅括号内的完整性标签：`只有事件记录` 对应 `event_only`；核对 `未记录字段` 是否含 `prompt`、`initial_state`。
4. 核对右侧 `Thread ID` 与地址栏 / 监控页选中的任务一致，确认处于查看模式。
5. 点「查看完整监控 →」展开 `controller.started` 事件详情：payload 只有 `run_id` / `agent` / `attempt_id`。
6. 02 导入视频区为空、交付状态全部「待发生 / 未记录」，与 `event_only` 相互印证。
7. 状态旁「进程存活未知」提示：`running` 为事件推导状态，非真实存活证据。

---

## 6. 仍需补充的信息（若要追溯原始提示词去向）

截图本身已足够定位根因；若要进一步追查「原始 prompt 是否曾存在于别处」，需补充：

1. 该记录在 2026-12-05 导入前的来源：旧库 / 事件日志 / 备份 dump。
2. `controller.started` 事件的完整原始 payload（当前 API 只暴露摘要投影）。
3. 是否存在 `outputs/` 之外的历史输出目录（旧版本可能用了别的根）。

---

## 7. 可选改进建议（本次未实施）

- 当 `initial_state` 为空且 `missing_fields` 含 `prompt` 时，将 placeholder 临时替换为灰字「该历史任务未保存原始提示词」，避免用户误把模板当作历史内容。
- 横幅已声明「表单中的默认值不是该任务的历史参数」，当前行为符合预期；如认为是体验问题，按上述小改即可，无需变更数据层。

---

## 8. 关键字段速查

| 字段 | 值 | 含义 |
| --- | --- | --- |
| `metadata_completeness` | `event_only` | 只有事件记录 |
| `record_origin` | `database_import` | 事后从库导入，非原生 run |
| `initial_state` | `null` | 无初始参数，故无 `storyline_targets.user_request` |
| `missing_fields` | `prompt, initial_state, videos, controller` | 四项均未采集 |
| `last_event_type` | `controller.started` | 状态推导来源 |
| `liveness` | `unknown` | 无逐任务心跳证据 |
| `artifacts` | `[]` | 无结构化产物记录 |
| HTTP 状态 | `200 / ok=true` | DB 可达，非 503 故障 |
