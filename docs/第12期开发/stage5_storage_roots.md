# 阶段 5 输出根与 allowlist 配置报告

> 生成时间：2026-12-05 21:15 GMT+8

## 现状

| 项 | 值 |
|---|---|
| `CONSOLE_OUTPUTS_ROOT` | `<仓库>/outputs`（代码默认值；无 `.env` 覆盖） |
| `CONSOLE_STORAGE_ROOT_KEY` | `console_primary` |
| `CONSOLE_STORAGE_ROOTS_JSON` | `""`（空；无旧根登记） |
| 盘点来源根 | 仅 `console_primary`，无旧根路径证据 |
| 文档示例 `D:\auto-video-editor-data\outputs` | 不存在 |
| 文档示例 `E:\old-auto-video-editor\outputs` | 不存在 |
| `console_run.json` 中绝对路径前缀 | 未发现任何盘符路径 |

## 防护验证（实测）

`web.history_service` 行为：

| 输入 | 结果 |
|---|---|
| `_root_for_key('console_primary')` | 正常解析到主根 |
| `_root_for_key(None)`（旧数据空 key） | 受控回退主根 |
| `_root_for_key('legacy_root_01')` | **fail-closed**：未知 key |
| `_root_for_key('../evil')` / `C:/x` | **fail-closed**：未知 key |
| `resolve_recorded_path` 传入 `../outputs/evil`、`C:/Windows`、`//server/share/x` | 拒绝并返回 `None`，记录告警 |
| 合法相对路径 `inputs/30s.mp4` | 正常解析 |

**结论：allowlist 与路径穿越防护已生效，无需代码修复。**

## 未达成项（需用户决策，不阻塞后续阶段）

1. **主根仍在仓库内**：文档阶段 5 目标是把输出根迁到仓库外持久化目录（如 `D:\auto-video-editor-data\outputs`），使代码仓库迁移/重装不改变任务文件根路径。当前无该目录、无 `.env`、无证据表明用户已选定替代路径。
2. **不虚构 legacy root**：盘点未发现任何旧根证据，按"无证据不补录"原则不添加 `legacy_root_01`。
3. **不搬移源目录**：文档明确"暂不搬移或删除源目录"，且 7565 个文件 / 4.1 GB 的复制与 hash 校验属独立高风险阶段。

建议：确认一个仓库外持久化根后，再单独立项执行"复制到新根 → 核 hash → 更新 artifact root mapping → 切换 `CONSOLE_OUTPUTS_ROOT`"，本轮不擅自变更。

## 阶段 5 验收

- [x] allowlist 防护与 fail-closed 已验证
- [x] importer `--source-root` 与服务主根 key 一致
- [x] 未虚构旧根、未搬移文件
- [ ] 仓库外持久根未配置（遗留决策项）
