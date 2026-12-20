# 运行环境核对、安装与工具链整合结果（agents.md）

> 依据文档：`docs/第13期开发/两项目运行环境版本核对报告.md`；`docs/第16期开发/第16期_外置MediaCrawler删除前完整性核查_20261219.md`（§10 统一 venv）
> 核对与安装时间：2026-12-08（非 MC 各行为当日实测值，未逐项复测）；MC 相关行于 2026-12-20 按“内嵌 + 统一 venv”现状重写并复测
> 覆盖范围：`auto-video-editor`（下称 AVE）及其内嵌子系统 `vendor/MediaCrawler`（下称 MC）
> 执行原则：先核对本机已有版本，满足要求的跳过；只处理文档中明确提及的环境与程序；未改动与安装无关的项目文件
> 最新变更：2026-12-20 统一 venv 收尾——MC 说明全部改为内嵌口径，`pyproject.toml` / `requirements.txt` / 安装脚本 / 安装预检冒烟同步修正（见第 3、4 节）；2026-12-08 02:05 完成 Python 3.13 系统统一、用户级 PATH 修复与冗余副本回收站清理（见第 2 节）

---

## 0. MC 现行口径（先读这一节）

- **MC 位置**：内嵌在 AVE 仓库内 `vendor/MediaCrawler`（2026-12-19 合并方案 A，提交 `9b3b09e`），版本基线见该目录的 `MC_REVISION`（`72bf11f…`）。原外置同级目录 `kuaishou\MediaCrawler` 及其 3.11 venv 已于 2026-12-19 移入回收站，**不要再引用**。
- **解释器**：MC 子进程统一用运行 AVE 的 `sys.executable`（仓库根 `.venv`，Python 3.13），cwd=MC 根；MC **没有也不需要独立 venv**，不存在“必须保持 3.11”的契约。
- **依赖安装唯一入口**：仓库根执行 `pwsh -File scripts/install_unified_dependencies.ps1`（须用 pwsh 7）。依赖清单是仓库根 `requirements.txt`（MC 独有 19 项钉版、仅 Windows 安装），`pyproject.toml` 的 `dependencies` 同步声明同一组。
- **禁止**：不要在 `vendor/MediaCrawler/` 内执行 `uv sync` / `uv run` / `uv sync --python 3.11` —— 该目录自带的 `pyproject.toml` / `uv.lock` 是上游自己的安装入口，执行只会重建一个没人用的独立 venv。
- **安装预检**：`storyline_capabilities/mediacrawler_client.py` 的 `preflight_install()` 是唯一一份预检（根目录 / 入口脚本 / 统一解释器冒烟：版本下限 + `MC_SMOKE_IMPORTS` 入口闭包依赖导入 + JS 运行时）。启动日志（`start_production.ps1`）、任务登录闸门、安装脚本三处都调用它；预检失败一律 fail-closed，不回退 Bing。

---

## 1. 当前环境总览

| 名称 | 文档要求版本 | 当前实际版本 | 安装路径 / 配置位置 | 验证结果 |
|---|---|---|---|---|
| Python（系统默认，PATH 首选） | — | 3.13.17 | `C:\Users\wayyet\AppData\Local\Programs\Python\Python313\python.exe` | ✅ 本次新装（winget --scope user，含 pip 26.2.2）；新进程任意目录 `python --version` = 3.13.17 |
| Python（统一 venv：AVE 运行环境，同时是 MC 子进程解释器） | 范围 `>=3.12,<3.15`（`pyproject.toml`，2026-12-20 已同步） | 3.13.17 | `auto-video-editor\.venv\Scripts\python.exe` | ✅ 2026-12-20 复测 `--version` = 3.13.17；MC 203 个 `.py` 在 3.13 下全部可编译 |
| opencv-python-headless（统一 venv） | 4.10.0.84 | 4.10.0.84 | `auto-video-editor\.venv\Lib\site-packages` | ✅ AVE 与 MC 共用 headless 发行版（MC 只用基础 API） |
| ffmpeg / ffprobe | 9.0.2，PATH 中可用 | 9.0.2-essentials_build-www.gyan.dev | `C:\ffmpeg\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe`、`ffprobe.exe`；已写入用户级 `Path` | ✅ SHA-256 与官方 `.sha256` 一致；`-version` 正常；对 `inputs/30s.mp4` 抽帧成功（82,538 字节） |
| uv | 可选 | 0.13.13 | `C:\Users\wayyet\.local\bin\uv.exe` | ✅ `uv --version` = `0.13.13 (f213d1e48 2026-12-04)`；新进程可直接调用。统一 venv 后 AVE 与 MC 的安装都不经过 uv，仅作备用工具保留 |
| Node.js | 26.14.0 LTS（下限 20.0.0） | 22.23.4 | `C:\Users\wayyet\.workbuddy\binaries\node\versions\22.23.4-6\node.exe` | ✅ 满足下限，未升级；`node --version` 正常 |
| npm | 11.21.3 | 10.9.9 | 随 Node 22.23.4 | ✅ 非项目依赖，未升级；`npm --version` 正常 |
| Docker | 需要（PostgreSQL 容器） | 29.10.1 | `C:\Program Files\Docker\Docker\resources\bin\docker.exe` | ✅ `docker ps`：`edb-postgres16` Up (healthy) |
| PostgreSQL 库 | `video_workflow` | `video_workflow` 存在 | `edb-postgres16` 容器 | ✅ `psql` 查询返回 `video_workflow` |
| 浏览器（CDP） | Chrome 或 Edge | Edge（无 Chrome） | `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` | ✅ 文件存在，`browser_launcher` 可自动探测 |
| MC 子进程解释器 | 与 AVE 同一解释器（`sys.executable`），不低于 `MC_MIN_UNIFIED_PYTHON`=(3,11) | 3.13.17 | 运行 AVE 的 `.venv`；cwd=`vendor/MediaCrawler` | ✅ 无独立 venv（`vendor/MediaCrawler/.venv` 不存在，2026-12-20 复测） |
| pip（统一 venv） | README 安装路径需要 | 26.2.2 | `.venv\Lib\site-packages\pip` | ✅ `pip --version` 正常 |
| MC 运行依赖 | 并入仓库根 `requirements.txt`（MC 独有 19 项，钉版、仅 Windows 安装） | 见第 3 节 | `.venv\Lib\site-packages` | ✅ 入口闭包 28 个第三方模块可导入、JS 运行时可用；`pip check` 无新增 broken |
| AVE↔MC 安装预检 | `preflight_install` 通过 | `(True, '', '')` | AVE 侧 `storyline_capabilities/mediacrawler_client.py` | ✅ 2026-12-20 复测约 2.5 秒；根目录 / 入口脚本 + 统一解释器冒烟（版本下限、`MC_SMOKE_IMPORTS`、`execjs.get()`） |
| playwright（python 包） | `>=1.61`（MC 侧要求） | 1.66.1 | `.venv\Lib\site-packages` | ✅ 作为 MC 独有依赖随 `requirements.txt` 安装；`pyproject.toml` test extra 下限已同步为 `>=1.61.0` |
| Playwright 浏览器驱动 | 标准模式需要；CDP 模式不需要 | 未下载 | `%LOCALAPPDATA%\ms-playwright`（不存在，2026-12-20 复测） | ⭕ 当前 CDP 模式使用 Edge，不影响运行；若切换标准模式，在仓库根执行 `.\.venv\Scripts\python.exe -m playwright install` |

---

## 2. Python 工具链整合（2026-12-08）

### 2.1 本机程序盘点

> 下表是 2026-12-08 的盘点快照。其中“MC venv 3.11.18 / uv 管理 3.11.18”等条目自 2026-12-19 统一 venv 起已失效：MC 不再有独立 venv；uv 管理的 3.11.18 解释器仍在磁盘，但已无项目使用。

| 类别 | 数量 | 明细 |
|---|---|---|
| Python | 7 | 系统内置 3.13.14（WorkBuddy 运行时）、AVE venv 3.13.14、MC venv 3.11.18、uv 管理 3.11.18、AVE pip 26.2.1、MC pip 26.3、python3.11 shim |
| npm | 6 | Node 22.23.4、npm 10.9.9、npx、corepack 0.36.0、mcode 0.8.4、slidep 6.11.4 |
| uv | 3 | uv / uvx / uvw 均 0.13.13 |

与文档基准不一致处：uv 原不在当前会话 PATH（用户级 PATH 已写入但进程未刷新）；系统 Python 目录名 `3.13.12` 与实际版本 3.13.14 不符；npm 全局包、uv 伴随程序、AVE pip 文档未记录；WindowsApps 下 `python.exe`/`python3.exe` 为 0 字节 Store 占位符，非真实安装。

### 2.2 整合方案与执行结果

用户确认方案：新装独立 Python 3.13 作系统默认写入 PATH，AVE venv 用 3.13 重建，MC 保留 3.11 专用，WorkBuddy 内置保留，其余冗余副本移入回收站。
（2026-12-19 §10 更新：MC 不再保留 3.11 专用 venv，已并入仓库根 `.venv`，见第 0、3 节。）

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
| AVE 项目 venv（= MC 子进程的统一解释器） | 3.13.17 | `auto-video-editor\.venv\Scripts\python.exe` |
| WorkBuddy 内置运行时 | 3.13.14 | `C:\Users\wayyet\.workbuddy\binaries\python\versions\3.13.12\python.exe` |

WorkBuddy 内置运行时为当前会话依赖，不能移除。MC 已无独立 venv：子进程用运行 AVE 的 `sys.executable`，cwd=MC 根；原 `MediaCrawler\.venv` 已随外置目录移入回收站（2026-12-19），其 base（uv 管理的 3.11.18）已无项目使用。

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

## 3. MediaCrawler 依赖版本（统一 venv，2026-12-20 实测）

MC 独有依赖钉在仓库根 `requirements.txt`，每条都带 `; sys_platform == "win32"`（只在 Windows 安装；Linux 生产入口固定 `bing_html`，且 `pandas==2.2.3` 没有 Python 3.14 轮子）。`pyproject.toml` 的 `dependencies` 声明同一组版本与标记，两处须同步修改。

| 包 | requirements.txt（MC 段） | 实际 | 判定 |
|---|---|---|---|
| aiofiles | `==23.2.1` | 23.2.1 | ✅ |
| aiomysql | `==0.2.0` | 0.2.0 | ✅ |
| aiosqlite | `==0.22.1` | 0.22.1 | ✅ |
| alembic | `==1.20.1` | 1.20.1 | ✅ |
| asyncmy | `==0.3.0` | 0.3.0 | ✅ |
| asyncpg | `==0.32.0` | 0.32.0 | ✅ |
| motor | `==3.7.1` | 3.7.1 | ✅ |
| openpyxl | `==3.1.5` | 3.1.5 | ✅ |
| pandas | `==2.2.3` | 2.2.3 | ✅ |
| parsel | `==1.9.1` | 1.9.1 | ✅ |
| pyexecjs（导入名 `execjs`） | `==1.5.1` | 1.5.1 | ✅ |
| pyhumps（导入名 `humps`） | `==3.8.0` | 3.8.0 | ✅ |
| redis | `==4.6.0` | 4.6.0 | ✅ |
| sqlalchemy | `==2.1.10` | 2.1.10 | ✅ |
| typer | `==0.29.5` | 0.29.5 | ✅ |
| wordcloud | `==1.9.6` | 1.9.6 | ✅ |
| xhshow | `==0.2.0` | 0.2.0 | ✅ |
| matplotlib | `==3.11.2` | 3.11.2 | ✅ |
| playwright | `==1.66.1` | 1.66.1 | ✅ |

与 AVE 同包的沿用 AVE 段钉版：fastapi 0.162.0、uvicorn 0.54.0、httpx 0.28.1、requests 2.34.2、jieba 0.42.1、numpy 2.5.3、opencv-python-headless 4.10.0.84、pillow 12.3.0、pydantic 2.13.5、tenacity 9.1.4、websockets 16.1.1、typing_extensions 4.16.0。

MC 自带 `pyproject.toml` 里的 `cryptography` 与 `python-dotenv` 不在清单内：MC 源码不 import `cryptography`（统一 venv 里的 50.0.2 是此前手工安装的孤儿包），也不调用 dotenv（只用 `os.getenv` 读进程环境）。

入口闭包冒烟清单 `MC_SMOKE_IMPORTS`（2026-12-20 实测全部可导入）：`config` + `PIL`、`aiofiles`、`aiomysql`、`cv2`、`execjs`、`httpx`、`humps`、`jieba`、`matplotlib.pyplot`、`motor.motor_asyncio`、`numpy`、`pandas`、`parsel`、`playwright._impl._errors`、`playwright.async_api`、`pydantic`、`redis`、`redis.exceptions`、`requests`、`sqlalchemy`、`sqlalchemy.ext.asyncio`、`sqlalchemy.ext.declarative`、`sqlalchemy.orm`、`tenacity`、`typer`、`typing_extensions`、`wordcloud`、`xhshow`；另确认 JS 运行时可用（`execjs.get()`，douyin/zhihu 的 help.py 在 import 期就需要）。清单与入口闭包的一致性由 `tests/unit/test_mediacrawler_smoke_contract.py` 锁定。

---

## 4. 失败项、原因与处理建议

| 编号 | 失败项 | 原因 | 处理建议 |
|---|---|---|---|
| F1 | AVE 卸载多余包 `torch langchain-openai langchain-mcp-adapters openai`（文档 P1-1）未成功 | `pip uninstall` 调用 `shutil.rmtree` 时被 WorkBuddy 的 `safe-delete` 批量删除保护拦截（68 个文件 > 阈值 50）；`site-packages` 残留 `~orch-2.15.0.dist-info`、`~unctorch`，`pip check` 仍报 `langchain 1.2.18 has requirement langgraph<1.2.0` | 在无该删除保护的终端（或非 WorkBuddy 会话）执行 `python -m pip uninstall -y torch langchain-openai langchain-mcp-adapters openai`，并手动清理 `~orch-2.15.0.dist-info` 与 `~unctorch`；若要保留 langchain，需按文档走依赖变更评审后再统一 langgraph 版本，勿随手降级 |
| F2 | ~~`uv sync --python 3.11`（文档 MC P0）退出码 1~~ | 构建 `jieba==0.42.1` 源码包时被删除保护拦截 | **已失效（2026-12-19）**：统一 venv 后不再对 MC 执行 `uv sync`，也不要在 `vendor/MediaCrawler/` 内运行 `uv sync` / `uv run`。依赖安装入口是 `pwsh -File scripts/install_unified_dependencies.ps1` |
| F4 | AVE `pip check` 仍有 2 条 scenedetect 告警 | `scenedetect 0.7.1` 声明依赖 `opencv-python` 与 `platformdirs`；项目装的是 `opencv-python-headless`，且 `platformdirs` 未安装 | 文档仅将其列为半装/告警，未列为安装项，故未擅自补装；如需消除告警，先评估是否能将 scenedetect 换成 headless 兼容方案，再决定是否补 `platformdirs` |
| F5 | ~~AVE `pyproject.toml` 的 `requires-python` 与 README 声明修正（文档 P1-2）未执行~~ | 当时超出授权范围 | **已完成（2026-12-20）**：`requires-python = ">=3.12,<3.15"`；README 改为 `Python 3.12+`；`dependencies` 并入 MC 独有依赖（与 `requirements.txt` 同一组版本与平台标记），test extra 的 playwright 下限提到 `>=1.61.0` |
| F6 | Node 26.14.0 LTS / npm 11.21.3 未安装 | 本机 Node 22.23.4 满足文档下限 20.0.0，npm 为非项目依赖；按「满足要求不重复安装」跳过 | 仅在需要统一团队基线时按文档 P2 升级 |
| F7 | Playwright 浏览器驱动未下载 | 文档标注仅标准模式（`ENABLE_CDP_MODE=False`）需要；当前走 CDP + Edge | 若切换标准模式，在仓库根执行 `.\.venv\Scripts\python.exe -m playwright install`（统一 venv，不要再用 `uv run`） |
| F8 | ~~统一 venv 相对 `requirements.txt` 缺 `httptools`、`watchfiles`（`uvicorn[standard]` 的 extras）~~ | 安装脚本此前未在该 venv 完整跑完 | **已补装（2026-12-20，用户确认）**：在仓库根执行 `pwsh -File scripts/install_unified_dependencies.ps1`，只新增 `httptools 0.9.0`、`watchfiles 1.3.0`，`pip check` 仍只有 3 条遗留告警。注意：此后 uvicorn（`--http auto`）的 HTTP 解析实现由 `h11_impl` 变为 `httptools_impl`，自下次重启起对 7860 监控服务生效；补装后已用最小 ASGI 应用在同一 venv 验证 GET、SSE 分块、POST 请求体均正常，**7860 正式服务须在下次重启后回归** |

---

## 5. 备注

- MC 已无独立 venv：子进程解释器 = 运行 AVE 的 `sys.executable`，cwd=`vendor/MediaCrawler`；入口脚本依赖由 `preflight_install()` 冒烟把守，启动日志、任务登录预检、安装脚本三处用同一份。
- MC 相关单测：`tests/unit/test_mediacrawler_client.py`、`test_mediacrawler_install_preflight.py`、`test_mediacrawler_smoke_contract.py`、`test_start_production_mc_root.py`、`test_config_mc_project_root.py`。
- 用户级 `Path` 已重建为规范分号分隔的 9 条条目（见 2.4）；`ffmpeg`、`ffprobe`、`uv`、`python` 在新开终端均可直接调用。
- 备份与还原材料位于 `C:\Users\wayyet\Downloads\开发代码\setting_Install\.workbuddy\backup-toolchain-20261208\`。
