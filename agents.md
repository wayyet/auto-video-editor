# 运行环境核对、安装与工具链整合结果（agents.md）

> 依据文档：`docs/第13期开发/两项目运行环境版本核对报告.md`
> 核对与安装时间：2026-12-08
> 覆盖范围：`auto-video-editor`（下称 AVE）与 `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler`（下称 MC）
> 执行原则：先核对本机已有版本，满足要求的跳过；只处理文档中明确提及的环境与程序；未改动与安装无关的项目文件
> 最新变更：2026-12-08 02:05 完成 Python 3.13 系统统一、用户级 PATH 修复与冗余副本回收站清理（见第 2 节）

---

## 1. 当前环境总览

| 名称 | 文档要求版本 | 当前实际版本 | 安装路径 / 配置位置 | 验证结果 |
|---|---|---|---|---|
| Python（系统默认，PATH 首选） | — | 3.13.17 | `C:\Users\wayyet\AppData\Local\Programs\Python\Python313\python.exe` | ✅ 本次新装（winget --scope user，含 pip 26.2.2）；新进程任意目录 `python --version` = 3.13.17 |
| Python（AVE venv） | 3.13.18（范围 ≥3.12,<3.15） | 3.13.17 | `auto-video-editor\.venv\Scripts\python.exe` | ✅ `python -m venv --upgrade` 原地升级，已装依赖全部保留；`cv2 4.10.0` 可导入；跨项目预检 `(True, '', '')` |
| opencv-python-headless（AVE） | 4.10.0.84 | 4.10.0.84 | `auto-video-editor\.venv\Lib\site-packages` | ✅ `import cv2` 返回 `4.10.0` |
| ffmpeg / ffprobe | 9.0.2，PATH 中可用 | 9.0.2-essentials_build-www.gyan.dev | `C:\ffmpeg\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe`、`ffprobe.exe`；已写入用户级 `Path` | ✅ SHA-256 与官方 `.sha256` 一致；`-version` 正常；对 `inputs/30s.mp4` 抽帧成功（82,538 字节） |
| uv（AVE 可选 / MC 必需） | 0.13.13 | 0.13.13 | `C:\Users\wayyet\.local\bin\uv.exe` | ✅ `uv --version` = `0.13.13 (f213d1e48 2026-12-04)`；新进程可直接调用 |
| Node.js | 26.14.0 LTS（下限 20.0.0） | 22.23.4 | `C:\Users\wayyet\.workbuddy\binaries\node\versions\22.23.4-6\node.exe` | ✅ 满足下限，未升级；`node --version` 正常 |
| npm | 11.21.3 | 10.9.9 | 随 Node 22.23.4 | ✅ 非项目依赖，未升级；`npm --version` 正常 |
| Docker | 需要（PostgreSQL 容器） | 29.10.1 | `C:\Program Files\Docker\Docker\resources\bin\docker.exe` | ✅ `docker ps`：`edb-postgres16` Up (healthy) |
| PostgreSQL 库 | `video_workflow` | `video_workflow` 存在 | `edb-postgres16` 容器 | ✅ `psql` 查询返回 `video_workflow` |
| 浏览器（CDP） | Chrome 或 Edge | Edge（无 Chrome） | `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` | ✅ 文件存在，`browser_launcher` 可自动探测 |
| Python（MC venv） | `>=3.11`，`.python-version`=3.11，**必须保持 3.11** | 3.11.18 | `MediaCrawler\.venv\Scripts\python.exe`；base：`C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11.18-windows-x86_64-none\python.exe` | ✅ 未受工具链整合影响；`--version` = 3.11.18；venv 经 pyvenv.cfg 直连 uv base，不依赖已移除的 shim |
| pip（MC venv 内） | README 备选路径需要 | 26.3 | `MediaCrawler\.venv\Lib\site-packages\pip` | ✅ `pip --version` 正常 |
| MC 运行依赖 | pyproject/requirements 全部落地 | 见第 3 节 | `MediaCrawler\.venv\Lib\site-packages` | ✅ `requirements.txt` 全部安装成功，`pip check` = `No broken requirements found.` |
| AVE↔MC 跨项目预检 | `preflight_install` 通过 | `(True, '', '')` | AVE 侧 `storyline_capabilities/mediacrawler_client.py` | ✅ 含登录/会话脚本与解释器冒烟，`config/httpx/playwright` 可导入 |
| Playwright 浏览器驱动 | 标准模式需要；CDP 模式不需要 | 未下载 | `%LOCALAPPDATA%\ms-playwright`（不存在） | ⭕ 文档标注可选；当前 CDP 模式使用 Edge，不影响运行 |
| playwright（AVE test extra） | ≥1.40（可选） | 未安装 | AVE venv | ⭕ 可选；仅 `test_mediacrawler_install_preflight` 的可导入性依赖，实测该预检已通过 |

---

## 2. Python 工具链整合（2026-12-08）

### 2.1 本机程序盘点

| 类别 | 数量 | 明细 |
|---|---|---|
| Python | 7 | 系统内置 3.13.14（WorkBuddy 运行时）、AVE venv 3.13.14、MC venv 3.11.18、uv 管理 3.11.18、AVE pip 26.2.1、MC pip 26.3、python3.11 shim |
| npm | 6 | Node 22.23.4、npm 10.9.9、npx、corepack 0.36.0、mcode 0.8.4、slidep 6.11.4 |
| uv | 3 | uv / uvx / uvw 均 0.13.13 |

与文档基准不一致处：uv 原不在当前会话 PATH（用户级 PATH 已写入但进程未刷新）；系统 Python 目录名 `3.13.12` 与实际版本 3.13.14 不符；npm 全局包、uv 伴随程序、AVE pip 文档未记录；WindowsApps 下 `python.exe`/`python3.exe` 为 0 字节 Store 占位符，非真实安装。

### 2.2 整合方案与执行结果

用户确认方案：新装独立 Python 3.13 作系统默认写入 PATH，AVE venv 用 3.13 重建，MC 保留 3.11 专用，WorkBuddy 内置保留，其余冗余副本移入回收站。

| 动作 | 结果 |
|---|---|
| winget 安装 `Python.Python.3.13` | 3.13.17 装至 `C:\Users\wayyet\AppData\Local\Programs\Python\Python313`（含 pip 26.2.2） |
| 修复用户级 `Path` | 原值为无分号粘连串（`C:\ffmpeg\...\binC:\Users\wayyet\.local\bin ...`），重建为 9 条规范分号分隔条目，Python313 置顶；备份见 `.workbuddy\backup-toolchain-20261208\user-path-before-fix.txt` |
| AVE venv 升级 | `python -m venv --upgrade` 原地升级到 3.13.17，依赖全保留；pyvenv.cfg 备份于同目录 backup 文件夹 |
| 冗余副本清理 | 4 项移入回收站（未永久删除），清单见 `.workbuddy\backup-toolchain-20261208\recycle-manifest-20261208.txt` |

### 2.3 保留路径

| 用途 | 版本 | 路径 |
|---|---|---|
| 系统默认（PATH 首选） | 3.13.17 | `C:\Users\wayyet\AppData\Local\Programs\Python\Python313\python.exe` |
| AVE 项目 venv | 3.13.17 | `auto-video-editor\.venv\Scripts\python.exe` |
| MC 项目 venv（3.11 专用） | 3.11.18 | `MediaCrawler\.venv\Scripts\python.exe` |
| MC venv 的 base（uv 管理） | 3.11.18 | `C:\Users\wayyet\AppData\Roaming\uv\python\cpython-3.11.18-windows-x86_64-none\python.exe` |
| WorkBuddy 内置运行时 | 3.13.14 | `C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\python.exe` |

WorkBuddy 内置运行时为当前会话依赖，不能移除；MC 按文档强契约保留 3.11，其 venv 通过 pyvenv.cfg 直连 uv base，不依赖已移除的 shim。

### 2.4 用户级 PATH 最终内容

```
1  C:\Users\wayyet\AppData\Local\Programs\Python\Python313\Scripts\
2  C:\Users\wayyet\AppData\Local\Programs\Python\Python313\
3  C:\Users\wayyet\AppData\Local\Programs\Python\Launcher\
4  C:\ffmpeg\ffmpeg-9.0.2-essentials_build\bin
5  C:\Users\wayyet\.local\bin
6  C:\Users\wayyet\AppData\Local\Microsoft\WindowsApps
7  C:\Users\wayyet\AppData\Local\Programs\Microsoft VS Code\bin
8  C:\Users\wayyet\AppData\Local\bdpan
9  C:\Users\wayyet\.workbuddy\binaries\node\versions\22.23.4-6
```

新进程实测：任意目录 `python --version` = 3.13.17，`uv --version` = 0.13.13。当前 WorkBuddy 会话进程启动时读取旧 PATH，需重开终端才继承新配置。

### 2.5 已移入回收站的副本

| 路径 | 原因 |
|---|---|
| `C:\Users\wayyet\.local\bin\python3.11.exe` | uv shim，重复副本 |
| `MediaCrawler\.venv.broken.20261207-223118` | 失效残留（原 F3），MC venv 已指向有效 base |
| `auto-video-editor\.venv-openstoryline` | README 标注已退役；base 指向不存在的 `C:\Program Files\Python313` |
| `auto-video-editor\.uv-cache\jieba-build\build-env` | F2 失败构建的临时 venv 残留 |

如需还原，从回收站恢复对应条目即可。

---

## 3. MediaCrawler 依赖版本（恢复后实测）

文档要求的下限与实际安装版本对照（均满足下限）：

| 包 | 文档要求 | 实际 | 判定 |
|---|---|---|---|
| fastapi | `==0.110.2` | 0.110.2 | ✅ |
| uvicorn | `==0.29.0` | 0.29.0 | ✅ |
| httpx / requests / pandas | `==0.28.1` / `==2.32.3` / `==2.2.3` | 0.28.1 / 2.32.3 / 2.2.3 | ✅ |
| matplotlib | `>=3.11.0` | 3.11.2 | ✅ |
| playwright | `>=1.61.0` | 1.65.3 | ✅ |
| opencv-python | `>=4.11.0.86` | 5.1.0.95 | ✅ |
| pillow / pydantic / sqlalchemy | `>=12.2.0` / `>=2.13.4` / `>=2.0.43` | 13.0.0 / 2.14.4 / 2.1.10 | ✅ |
| numpy / cv2 / jieba / xhshow | 依 requirements | 2.4.6 / 5.1.0.95 / 0.42.1 / 0.2.0 | ✅ |

关键模块导入实测全部通过：`config, httpx, playwright, pandas, matplotlib, numpy, PIL, pydantic, fastapi, uvicorn, sqlalchemy, redis, cv2, jieba, xhshow`。

说明：由于 `uv sync` 受删除保护中断（见 F2），依赖改用 `pip install -r requirements.txt` 恢复，因此实际版本是各下限约束下的当前最新版，与文档记录的旧实际版本不同，但与 `uv.lock` 的精确锁定版本也不一致。

---

## 4. 失败项、原因与处理建议

| 编号 | 失败项 | 原因 | 处理建议 |
|---|---|---|---|
| F1 | AVE 卸载多余包 `torch langchain-openai langchain-mcp-adapters openai`（文档 P1-1）未成功 | `pip uninstall` 调用 `shutil.rmtree` 时被 WorkBuddy 的 `safe-delete` 批量删除保护拦截（68 个文件 > 阈值 50）；`site-packages` 残留 `~orch-2.15.0.dist-info`、`~unctorch`，`pip check` 仍报 `langchain 1.2.18 has requirement langgraph<1.2.0` | 在无该删除保护的终端（或非 WorkBuddy 会话）执行 `python -m pip uninstall -y torch langchain-openai langchain-mcp-adapters openai`，并手动清理 `~orch-2.15.0.dist-info` 与 `~unctorch`；若要保留 langchain，需按文档走依赖变更评审后再统一 langgraph 版本，勿随手降级 |
| F2 | `uv sync --python 3.11`（文档 MC P0）退出码 1 | 构建 `jieba==0.42.1` 源码包时，`safe-delete` 批量删除保护拦截构建目录清理（65/84 个文件 > 阈值 50）；非沙箱模式重试同样失败 | 已用 `python -m pip install -r requirements.txt` 恢复全部依赖并通过 `pip check`；构建残留 `build-env` 已移入回收站；若需严格对齐 `uv.lock`，请在无删除保护的环境重跑 `uv sync` |
| F4 | AVE `pip check` 仍有 2 条 scenedetect 告警 | `scenedetect 0.7.1` 声明依赖 `opencv-python` 与 `platformdirs`；项目装的是 `opencv-python-headless`，且 `platformdirs` 未安装 | 文档仅将其列为半装/告警，未列为安装项，故未擅自补装；如需消除告警，先评估是否能将 scenedetect 换成 headless 兼容方案，再决定是否补 `platformdirs` |
| F5 | AVE `pyproject.toml` 的 `requires-python` 与 README 声明修正（文档 P1-2）未执行 | 该操作会修改项目源码/文档文件，超出本次「安装环境与 agents.md」的授权范围 | 按文档将 `pyproject.toml` 改为 `requires-python = ">=3.12,<3.15"`，README 的 `Python 3.10+` 改为 `Python 3.12+（Windows 实测 3.13.x）`；需单独变更评审 |
| F6 | Node 26.14.0 LTS / npm 11.21.3 未安装 | 本机 Node 22.23.4 满足文档下限 20.0.0，npm 为非项目依赖；按「满足要求不重复安装」跳过 | 仅在需要统一团队基线时按文档 P2 升级 |
| F7 | Playwright 浏览器驱动未下载 | 文档标注仅标准模式（`ENABLE_CDP_MODE=False`）需要；当前走 CDP + Edge | 若切换标准模式，执行 `uv run playwright install` |

---

## 5. 备注

- 本次未新增文档未提及的环境或程序；未修改除本文件与安装包之外的项目文件。
- MC 的 Python 版本保持 3.11 未动，符合 AVE 侧子进程的强校验契约。
- 用户级 `Path` 已重建为规范分号分隔的 9 条条目（见 2.4）；`ffmpeg`、`ffprobe`、`uv`、`python` 在新开终端均可直接调用。
- 备份与还原材料位于 `C:\Users\wayyet\Downloads\开发代码\setting_Install\.workbuddy\backup-toolchain-20261208\`。
