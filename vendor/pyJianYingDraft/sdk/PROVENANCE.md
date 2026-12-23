# pyJianYingDraft vendored 来源记录(第10期 效果模块迁移 阶段0)

## 上游信息

| 项目 | 值 |
|---|---|
| 上游仓库 | https://github.com/GuanYixuan/pyJianYingDraft |
| 锁定 commit | `1e228479dda361e312e85f6037002346cf6dca9a` |
| 版本 | 0.3.1(2026-10-14) |
| 引入日期 | 2026-11-21 |
| 许可证 | Apache License 2.0(见本目录 `LICENSE`) |
| 引入方式 | 整包源码 vendor(上游该 commit 无 pyproject.toml/setup.py,无法 pip 安装锁定 commit) |

## 目录

- `pyJianYingDraft/` — 引入时为上游包原样拷贝;2026-12-21 第17期已按下方补丁台账在
  `animation.py` / `text_segment.py` / `_script_file_segments.py` 三处打入本地补丁
  (**当前非零修改**)。含 `assets/draft_content_template.json`、
  `assets/draft_meta_info.json`(DraftFolder.create_draft 模板)与全部 `metadata/` 枚举。
- 旧的 `vendor/pyJianYingDraft/metadata/`(仓库根另一份 5 文件旧版元数据)**保持不动**:
  它是 `scripts/build_resource_library.py` 的只读 AST 扫描源,升级会令旧 GUI 实证对
  新二进制不成立(scripts/build_resource_library.py "vendor 同名换资源"警示)。

## 运行时依赖(不在本目录,装进 .venv)

上游 requirements.txt 声明 `pymediainfo` / `imageio` / `uiautomation>=2`:

- `pymediainfo==7.0.1`(win_amd64 wheel 自带 MediaInfo.dll,`MediaInfo.can_parse()=True` 已验证)
- `imageio`(仅 gif 时长探测用到)
- `uiautomation`(纯 Python;`pyJianYingDraft/__init__.py:23` 顶层 import
  `jianying_controller` → 必须 presence 安装;本项目只 import 包不调用 GUI 自动导出,
  项目最终导出走 FFmpeg)

## 本地补丁台账

| 日期 | 补丁 | 说明 |
|---|---|---|
| 2026-11-21 | (无) | 原样引入,零修改 |
| 2026-12-21 | `pyJianYingDraft/animation.py` | **第17期花字/文字动画修复**:`Animation` 增加 `metadata`;导出 `effect_id`、`md5`、分类字段、`path`、`trailable`、`visible`、`has_virtual`、`matting_backwards` 等字段;动画 ID 按组 ID 与动画类型组合。**不新增下载能力**。回归:`tests/unit/test_jianying_sdk_phase4.py`、`tests/unit/test_jianying_sdk_phase5.py` |
| 2026-12-21 | `pyJianYingDraft/text_segment.py` | **第17期花字/文字动画修复**:`TextEffect` 增加 `effect_id` / `resource_id` 双 ID 与 `metadata`;按 GUI 真实样本导出原生花字字段;`add_effect()` / `add_animation()` 可接收 metadata;不伪造客户端 `request_id`。**不新增下载能力**。回归:`tests/unit/test_text_flower_sdk_native.py`、`tests/unit/test_jianying_sdk_phase4.py` |
| 2026-12-21 | `pyJianYingDraft/_script_file_segments.py` | **第17期草稿结构完整性修复**:贴纸段、文本段引用的 `speed.global_id` 补登记 `materials.speeds`,避免发布前引用校验误报悬空 ref。回归:`tests/unit/test_jianying_sdk_phase6.py`、`tests/unit/test_jianying_sdk_phase4.py`、`tests/unit/test_text_flower_sdk_native.py` |

> 2026-12-23 第18期复核基线:项目仓库 HEAD `cb6ea4e92bdd584c6537dfd5823c65fa7f8de1f7`;上游锁定 commit `1e228479dda361e312e85f6037002346cf6dca9a`(版本 `0.3.1`)。本轮确认上述三个文件与上游对应文件内容不同,且均不含云端下载/缓存归档逻辑;其他 vendor 文件未逐文件 diff。后续升级 SDK 时必须对 `pyJianYingDraft/` 全目录执行差异检查,禁止用上游整目录覆盖本地补丁。花字/文字动画 GUI 证据见 `docs/第17期开发/花字审计证据_20261221/采集说明.md`。第18期复核与修复方案见 `docs/第18期开发/第18期_pyJianYingDraft资源下载与本地归档_复核与修复方案_20261223.md`。

## 版本核查记录

| 日期 | 结论 |
|---|---|
| 2026-11-21 | 核查上游 main 分支(共 221 commits):最新提交即 `1e22847`(0.3.1 版本
  bump,2026-10-14),此后无新提交 —— **本目录锁定的就是上游最新分支 + 最新发布版**。
  维持钉版,不浮动 main。升级 SOP:换 commit → 重跑
  `scripts/build_sdk_compatibility.py` 资源交叉表 → 跑
  `tests/unit/test_jianying_sdk_phase1~7.py` 全部单测 → GUI 实证重验(vendor 换资源
  后旧 GUI 实证对新二进制不成立)→ 在本表登记。升级触发条件:①上游修复已知限制
  (花字 effect_id/resource_id 双 ID 分离接口、「快门」「水墨」枚举);②需要支持
  剪映 10.8 新版草稿(FallbackLoader)。 |

约束(迁移设计文档 §8.3):扩展 SDK(如花字 effect_id/resource_id 双 ID 接口)必须
在此表登记补丁差异并配回归测试;禁止跟随上游浮动 main。
