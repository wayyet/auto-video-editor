# auto-video-editor 运行环境版本兼容性分析

> 分析对象：[`wayyet/auto-video-editor`](https://github.com/wayyet/auto-video-editor)  `main` 分支  
> 基准提交：[`76a4c095a789851d4188e232f49508d64c33b172`](https://github.com/wayyet/auto-video-editor/commit/76a4c095a789851d4188e232f49508d64c33b172)  
> 提交时间：2026-12-07 13:04:53 UTC  
> 分析日期：2026-12-07  
> 分析目标：确定 Python、Node.js/npm、uv 的建议安装版本，检查依赖声明、锁定文件、运行环境说明和构建/测试入口是否一致。

---

## 1. 执行结论

### 1.1 建议版本

| 工具 | 推荐版本 | 可接受范围 / 下限 | 是否项目强制依赖 | 结论 |
|---|---|---|---|---|
| Python（Linux 当前环境路径） | **CPython 3.14.10** | `3.14.x`；完整依赖的实际最低版本为 `3.12` | 是 | Linux 脚本默认使用名为 `auto-video-editor-linux-py314` 的虚拟环境；3.14.10 是当前 3.14 系列的已发布补丁版本。仍需对完整测试集做一次 3.14 验收。 |
| Python（Windows 保守基线） | **CPython 3.13.18** | `3.13.x` | 是 | README 明确记录的实测基线是 Python 3.13.11；选择同一次版本系列的较新补丁版，风险低于直接切换到未经完整测试的 3.15。 |
| Python（项目应声明的范围） | `>=3.12,<3.15` | 暂按 3.12、3.13、3.14 三个系列管理 | 是 | `numpy==2.5.3` 要求 Python `>=3.12`；3.15 暂不纳入项目承诺范围，直到完整测试矩阵通过。 |
| Node.js | **26.14.0 LTS** | `>=20.0.0`；建议使用仍受支持的 LTS 版本 | Linux 检查/Node 测试需要 | 前端测试使用 Node 原生测试运行器，并直接使用全局 `File`；该全局类从 Node 20.0.0 起提供。Node 26.14.0 是当前 LTS 版本。 |
| npm | **使用 Node 安装包自带的 npm 11.21.3** | 建议与 Node LTS 配套，不单独追最新版 | 否（仅文档图表工具） | 仓库根目录没有 `package.json`；npm 只对应 `docs/.../05_图表/package.json` 中的 Mermaid 校验依赖。 |
| uv | **0.13.13** | 建议固定 `0.13.x`，当前分析日使用 `0.13.13` | 否 | 仓库没有 `uv.lock`、`.python-version`，也没有 uv 启动脚本；uv 是可选安装/环境管理器，不是项目运行时依赖。 |

**最稳妥的实施口径：** Windows 开发环境优先使用 Python 3.13.18；Linux 继续遵循项目现有 `py314` 虚拟环境路径，使用 Python 3.14.10，并执行 `scripts/check_linux_env.sh` 和完整测试。不要把 Python 3.10/3.11 当作当前 `requirements.txt` 的可安装版本，也不要直接用 `uv sync` 替代现有 pip 安装流程。

### 1.2 关键发现

1. `pyproject.toml` 的 `requires-python = ">=3.10"` 与实际依赖不一致：`requirements.txt` 固定了 `numpy==2.5.3`，其 PyPI 元数据要求 Python `>=3.12`。当前项目的真实下限至少是 Python 3.12。
2. README 写着 Python 3.10+，同时记录的测试基线是 Python 3.13.11；Linux 脚本默认虚拟环境目录名却是 `auto-video-editor-linux-py314`。仓库没有 `.python-version`，脚本只检查解释器路径和虚拟环境身份，没有检查 `sys.version_info` 是否真为 3.14。
3. `requirements.txt` 比 `pyproject.toml` 完整得多。核心 LangGraph、LangChain、MCP 等依赖出现在 `requirements.txt`，但在 `pyproject.toml` 中被注释或未声明。直接运行 `uv sync` 会按不完整的项目依赖集同步环境，可能得到缺少运行时依赖的环境。
4. 仓库根目录没有 npm 项目配置、npm 锁文件或前端打包器配置。项目网页是原生 `.mjs` 文件；Node.js 用于执行 `web/tests/*.test.mjs`，npm 项目仅位于文档图表工具目录。
5. 没有 `uv.lock`、`package-lock.json`、`pnpm-lock.yaml`、`yarn.lock`、`.nvmrc`、`.node-version` 或 `.python-version`。`requirements.txt` 虽然固定了大量包版本，但没有哈希锁定，也不是跨平台构建锁文件。
6. `main` 分支最新提交信息明确记载本次按要求跳过了测试。因此，本报告是基于代码和配置的静态兼容性分析，不代表已在 Python 3.14 / Node 26 上完成实机测试。

---

## 2. 分析范围与证据清单

检查了以下文件和配置：

| 文件 / 目录 | 主要用途 | 对版本判断的价值 |
|---|---|---|
| [`pyproject.toml`](https://github.com/wayyet/auto-video-editor/blob/main/pyproject.toml) | Python 项目元数据、依赖、构建后端、pytest/ruff 配置 | Python 声明下限、依赖遗漏、构建包范围 |
| [`requirements.txt`](https://github.com/wayyet/auto-video-editor/blob/main/requirements.txt) | 主运行环境依赖快照 | 实际安装版本、底层依赖和最低 Python 版本 |
| [`requirements-local-dev.txt`](https://github.com/wayyet/auto-video-editor/blob/main/requirements-local-dev.txt) | 维护者本机 LangGraph 可编辑安装 | 是否可移植、是否应纳入普通安装 |
| [`README.md`](https://github.com/wayyet/auto-video-editor/blob/main/README.md) | 系统要求、Windows/Linux 安装、运行和测试说明 | 项目声明的基线及额外运行条件 |
| [`scripts/linux_env.sh`](https://github.com/wayyet/auto-video-editor/blob/main/scripts/linux_env.sh) | Linux 环境入口 | Linux 虚拟环境位置 |
| [`runtime/linux_env.py`](https://github.com/wayyet/auto-video-editor/blob/main/runtime/linux_env.py) | Linux 环境预检、启动和测试编排 | Python、Node、Docker、FFmpeg 实际门禁 |
| [`tests/conftest.py`](https://github.com/wayyet/auto-video-editor/blob/main/tests/conftest.py) | pytest 公共 fixture | 测试运行准备及外部程序依赖 |
| [`agent_gate/tests/conftest.py`](https://github.com/wayyet/auto-video-editor/blob/main/agent_gate/tests/conftest.py) | Agent Gate 测试环境 | PostgreSQL 测试库依赖 |
| [`web/tests/workflow_console.test.mjs`](https://github.com/wayyet/auto-video-editor/blob/main/web/tests/workflow_console.test.mjs) | Node 前端逻辑单测 | Node 原生测试 API 和 `File` 全局对象 |
| [`docs/.../05_图表/package.json`](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E5%88%86%E6%9E%90/auto-video-editor%E8%8A%82%E7%82%B9%E8%B0%83%E5%BA%8F-%E4%BB%A3%E7%A0%81%E4%B8%8E%E8%84%9A%E6%9C%AC%E5%8C%85/05_%E5%9B%BE%E8%A1%A8/package.json) | Mermaid 图表语法校验工具依赖 | npm 实际使用范围 |

仓库树中未发现：

- 根目录 `package.json`、`package-lock.json`、`pnpm-lock.yaml`、`yarn.lock`。
- `uv.lock`、`.python-version`。
- `.nvmrc`、`.node-version`。
- `.github/workflows/` 下的 CI 工作流文件。
- 独立的 `Makefile`、`tox.ini` 或统一跨平台构建脚本。

---

## 3. Python 版本与依赖兼容性

### 3.1 声明值与实际依赖要求不一致

`pyproject.toml` 当前声明：

```toml
[project]
requires-python = ">=3.10"
```

`tool.ruff.target-version` 也设置为 `py310`。但 `requirements.txt` 包含：

```text
numpy==2.5.3
opencv-python-headless==4.10.0.84
pillow==12.3.0
pydantic==2.13.5
pytest==9.1.1
pytest-asyncio==1.4.0
```

NumPy 2.5.3 的 PyPI 元数据显示 `Requires: Python >=3.12`，因此 Python 3.10/3.11 无法满足当前完整依赖集。项目文档的 Python 3.10+ 声明过宽，不能作为当前安装保证。

**判断：**

- 当前完整依赖的有效 Python 最低版本是 **3.12**，不是 3.10。
- `requires-python` 应改为 `>=3.12,<3.15`，前提是项目决定先正式支持 3.12、3.13、3.14。
- 不建议仅为了保留 Python 3.10 声明而降级 NumPy；这会偏离当前锁定依赖和已记录的测试基线。

### 3.2 代码语法与依赖版本的综合判断

项目使用 `TypedDict`、类型联合语法、`from __future__ import annotations`、async/await 等 Python 3.10 以后常见能力。`pyproject.toml` 中 `target-version = "py310"` 说明代码风格/语法目标至少按 Python 3.10 解析，但这不等于依赖栈仍兼容 Python 3.10。

决定安装下限的是依赖集合中更严格的包，而不是代码本身能否通过 Python 3.10 语法解析。当前明显的版本门槛来自 NumPy 2.5.3（Python `>=3.12`）。

### 3.3 建议 Python 版本

#### Windows

**推荐：CPython 3.13.18（3.13.x）。**

依据：

- README 明确记录项目在 Python 3.13.11 上实测通过。
- README 的完整测试基线记录为 Python 3.13.11、pytest 9.1.1、NumPy 2.5.3、OpenCV 4.10.0、FFmpeg 9.0.2。
- 3.13.18 与实测版本处于同一 Python 次版本系列，适合继续作为较保守的 Windows 开发基线。

说明：3.13.18 是 3.13 系列较新的补丁版本，但仓库文档实际记录的是 3.13.11。升级补丁后仍应执行测试，不能把它写成仓库已经实测通过的版本。

#### Linux

**推荐：CPython 3.14.10（3.14.x），但必须补做一次版本验收。**

依据：

- `scripts/linux_env.sh` 默认将解释器定位到 `~/.venvs/auto-video-editor-linux-py314/bin/python`。
- README 也明确要求 Linux 复用 `auto-video-editor-linux-py314` 虚拟环境。
- NumPy 2.5.3 的发行元数据包含 Python 3.14 支持信息。
- `runtime/linux_env.py` 会执行 `pip check`、导入 NumPy/OpenCV/Pytest/LangGraph/psycopg/pymediainfo/jieba、构建 LangGraph，并检查 FFmpeg、ffprobe、Node、Docker。

重要限制：Linux 环境脚本检查解释器是否位于指定虚拟环境路径，并检查其是否为 venv；它没有显式检查 Python 主次版本号。因此目录名含 `py314` 只是项目当前环境约定，不足以单独证明当前解释器实际为 Python 3.14。

#### Python 版本范围建议

| Python 版本 | 结论 | 原因 |
|---|---|---|
| 3.10.x | 不支持当前完整依赖集 | 与 NumPy 2.5.3 的 Python 下限冲突 |
| 3.11.x | 不支持当前完整依赖集 | 同上 |
| 3.12.x | 依赖层面可满足 | 是当前依赖集合的有效最低系列；项目没有提供该系列完整测试结果 |
| 3.13.x | 首选保守基线 | README 记录了 3.13.11 实测通过 |
| 3.14.x | Linux 推荐目标 | Linux venv 命名明确指向 py314；NumPy 支持，但需确认当前虚拟环境真实版本并执行完整测试 |
| 3.15.x | 暂不列入正式支持范围 | 虽然部分依赖已发布支持信息，但仓库没有 3.15 测试证据，也没有版本矩阵 |

### 3.4 依赖清单的职责与差异

`requirements.txt` 是目前 README 明确指定的公共 PyPI 安装来源，包含大量精确版本，例如：

- LangGraph：`langgraph==1.2.9`
- Checkpoint：`langgraph-checkpoint==4.1.1`、`langgraph-prebuilt==1.1.0`
- LangChain：`langchain-core==1.6.1`、`langchain-protocol==0.0.19`
- MCP：`mcp==1.26.0`
- PostgreSQL：`langgraph-checkpoint-postgres>=3.1,<4`、`psycopg[binary,pool]>=3.2`
- 数值/视觉：`numpy==2.5.3`、`opencv-python-headless==4.10.0.84`、`pillow==12.3.0`
- Web 服务：`fastapi==0.162.0`、`uvicorn[standard]==0.54.0`、`python-multipart==0.0.32`
- 测试：`pytest==9.1.1`、`pytest-asyncio==1.4.0`、`pytest-mock==3.15.1`

而 `pyproject.toml` 里 LangGraph、langgraph-checkpoint、langgraph-prebuilt 只以注释形式出现，LangChain/MCP 的完整运行依赖也没有在 `[project].dependencies` 中声明。由此产生三个后果：

1. `pip install -r requirements.txt` 是 README 当前支持的安装方式。
2. 单独执行 `pip install .` 或 `uv sync` 不能保证得到完整运行环境。
3. 不能把 `pyproject.toml` 当前依赖列表当成 `requirements.txt` 的等价替代品。

`requirements.txt` 虽然钉住很多直接和间接依赖版本，但没有哈希值，也没有按操作系统/架构拆分约束；它属于精确版本需求快照，不等同于带完整哈希和平台解析结果的可复现锁文件。

### 3.5 本地开发依赖不能用于普通安装

`requirements-local-dev.txt` 中存在维护者本机绝对路径：

```text
-e e:\documents\kuaishou\langgraph-main\libs\langgraph
-e e:\documents\kuaishou\langgraph-main\libs\checkpoint
-e e:\documents\kuaishou\langgraph-main\libs\prebuilt
```

该文件仅适用于对应路径真实存在的维护者 Windows 机器。其他开发者、Linux 机器和 CI 不能直接执行它。

**规则：** 普通开发和生产环境只使用 `requirements.txt`；只有确实要调试 LangGraph 源码，并且本机具备相应源码仓库时，才单独使用 `requirements-local-dev.txt`。不要在同一虚拟环境内把公共 PyPI 版本与本地 editable 版本混装。

### 3.6 Python 安装建议

#### Windows：Python 3.13.18 + uv 创建 venv，仍以 requirements.txt 为安装来源

```powershell
uv python install 3.13.18
uv venv --python 3.13.18 .venv
uv pip sync --python .venv\Scripts\python.exe requirements.txt

.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -c "import numpy, cv2, pytest, langgraph, psycopg; print('numpy=', numpy.__version__, 'cv2=', cv2.__version__)"
.\.venv\Scripts\python.exe -c "from graph import build_graph; from config import make_checkpointer; g=build_graph(checkpointer=make_checkpointer('memory')); print(type(g).__name__)"
```

如不使用 uv，等价的 Python/pip 安装方式：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

#### Linux：复用项目约定的 py314 venv 路径

```bash
uv python install 3.14.10
export AVE_LINUX_VENV="$HOME/.venvs/auto-video-editor-linux-py314"
uv venv --python 3.14.10 "$AVE_LINUX_VENV"
uv pip sync --python "$AVE_LINUX_VENV/bin/python" requirements.txt

./scripts/check_linux_env.sh
```

如果该目录已经有维护者的既有环境，不要直接覆盖重建；先检查：

```bash
"$HOME/.venvs/auto-video-editor-linux-py314/bin/python" --version
"$HOME/.venvs/auto-video-editor-linux-py314/bin/python" -m pip check
```

`check_linux_env.sh --install-deps` 会在项目选定的 Linux venv 中调用 pip 安装 `requirements.txt`。当前脚本没有 uv 安装步骤。

---

## 4. Node.js 与 npm 版本兼容性

### 4.1 项目实际如何使用 JavaScript

仓库前端位于 `web/`，包括 `.html`、`.mjs` 和浏览器原生 ES Modules。没有发现根目录 `package.json`、Vite、Webpack、TypeScript 编译配置或前端 bundle 构建入口。

Node.js 的实际用途主要是：

1. 执行 `web/tests/*.test.mjs` 的纯逻辑单元测试。
2. Linux 环境预检要求 PATH 中能够找到 `node`。
3. 运行文档图表校验目录中的 Mermaid 依赖（该功能是独立文档工具，不是网页运行时依赖）。

### 4.2 Node.js 最低版本判断

`web/tests/workflow_console.test.mjs` 使用：

```javascript
import test from "node:test";
import assert from "node:assert/strict";
```

测试还直接使用全局 `File` 构造视频对象。Node.js 官方文档记录：全局 `File` 类从 Node.js 20.0.0 起提供。因此：

- **技术下限：Node.js 20.0.0。**
- Node.js 20 系列目前已不在支持周期内，不建议新安装时选择。
- 当前推荐采用受支持的 LTS 版本，而不是只满足 API 的最低版本。

### 4.3 推荐 Node.js/npm 版本

**推荐：Node.js 26.14.0 LTS + 安装包自带 npm 11.21.3。**

保守替代：Node.js 24.23.0 LTS + 自带 npm 11.21.3。

选择依据：

- 两个版本均属于 Node.js LTS 线；Node 26 当前为 Active LTS，Node 24 为 Maintenance LTS。
- Node 26.14.0 官方发行档案列出的配套 npm 版本为 11.21.3。
- Node 24.23.0 的配套 npm 版本同样为 11.21.3。
- 两者均高于项目测试代码所需的 Node 20 `File` API 下限。

**npm 不需要单独追逐最新主版本。** 建议使用 Node 官方安装包或版本管理器安装 Node，同时使用其配套 npm；不要为了文档目录的 Mermaid 工具而在全局环境强行升级 npm 主版本。

### 4.4 npm 项目范围

仓库唯一找到的 `package.json` 位于：

```text
docs/分析/auto-video-editor节点调序-代码与脚本包/05_图表/package.json
```

内容声明：

```json
{
  "name": "mermaid-validate",
  "private": true,
  "type": "module",
  "dependencies": {
    "jsdom": "24.1.3",
    "mermaid": "11.17.2"
  }
}
```

该文件没有 `scripts` 字段，也没有配套 `package-lock.json`。依赖版本只固定了顶层包，间接依赖仍可能随时间变化。

因此：

- 不要在仓库根目录执行 `npm install`，根目录没有 npm 项目定义。
- 只有实际需要运行 Mermaid 校验工具时，才进入 `05_图表` 目录执行 `npm install`。
- 由于没有 lock 文件，暂时不能使用 `npm ci` 做严格锁文件安装。
- 如果 Mermaid 校验是长期维护流程，应提交 `package-lock.json`，以后使用 `npm ci`。

### 4.5 Node.js 安装与验证

```powershell
node --version
npm --version
node --test web/tests/*.test.mjs
```

如需安装文档图表工具：

```powershell
Set-Location "docs/分析/auto-video-editor节点调序-代码与脚本包/05_图表"
npm install
```

Linux 环境预检还会检查 `ffmpeg`、`ffprobe`、`node` 和 `docker` 是否存在；当前代码没有将 `npm` 列为 Linux 预检必需命令。

---

## 5. uv 版本与使用策略

### 5.1 当前项目状态

在当前 `main` 分支中没有发现：

- `uv.lock`
- `.python-version`
- `[tool.uv]` 配置
- README 中的 uv 安装/启动命令
- 使用 uv 的启动或测试脚本

Linux 环境脚本明确使用虚拟环境内的 Python 执行 `python -m pip install -r requirements.txt`；Windows README 也使用 `python -m pip`。

所以 uv 不是项目运行依赖，也不是当前仓库声明的强制版本。它可以作为开发者安装和管理 Python 的工具，但不应擅自改变项目现行依赖解析口径。

### 5.2 推荐版本

**推荐 uv 0.13.13。** 该版本于 2026-12-04 发布，是本分析日期已核对到的官方最新稳定版本。为避免团队成员使用差异过大的解析器行为，建议团队文档先统一在 `0.13.x`，需要可复现安装时固定 `0.13.13`。

### 5.3 当前阶段应该如何使用 uv

当前最安全的使用方法是让 uv 负责：

- 安装 CPython 解释器；
- 创建虚拟环境；
- 根据项目现有 `requirements.txt` 安装精确版本依赖。

示例：

```bash
uv python install 3.14.10
uv venv --python 3.14.10 .venv
uv pip sync --python .venv/bin/python requirements.txt
```

Windows 对应解释器路径：

```powershell
uv python install 3.13.18
uv venv --python 3.13.18 .venv
uv pip sync --python .venv\Scripts\python.exe requirements.txt
```

`uv pip sync` 读取给定 requirements 文件，并使目标环境与该文件列出的依赖保持一致；因此应只对项目专用虚拟环境运行，避免清除其他项目需要的包。

### 5.4 当前不应直接使用 `uv sync`

`uv sync` 是基于 `pyproject.toml` 和 `uv.lock` 的项目环境同步流程。当前仓库的 `pyproject.toml` 并没有完整声明运行依赖，尤其缺少/注释了关键 LangGraph 依赖。若直接运行 `uv sync`，uv 会依据不完整的项目声明解析环境，而不是自动把 `requirements.txt` 当成完整依赖真相。

**在修正依赖声明之前，禁止把以下命令作为标准安装命令：**

```bash
uv sync
uv run python scripts/run_workflow.py
```

### 5.5 正式迁移到 uv 的前置工作

若项目准备将 uv 设为唯一 Python 依赖管理器，应按以下顺序实施：

1. 将运行时直接依赖完整写入 `[project].dependencies`，包含 LangGraph、checkpoint、prebuilt、LangChain、MCP、PostgreSQL、FastAPI 等当前运行必需包。
2. 将测试依赖统一到 `[dependency-groups]` 或现有 optional-dependencies 中，明确 `pytest`、`pytest-asyncio`、`pytest-mock` 等测试包版本。
3. 评估 `playwright` 是否仍为实际测试依赖；当前 `pyproject.toml` 测试 extra 有它，而 `requirements.txt` 没有，需明确统一口径。
4. 将 `requires-python` 改为与 NumPy 2.5.3 相容的 `>=3.12,<3.15`。
5. 增加 `.python-version`，建议初始统一为 `3.14.10`；如果 Windows 必须继续使用 3.13，则增加平台矩阵或明确 Windows/Linux 不同解释器策略。
6. 使用固定 uv 版本生成并提交 `uv.lock`。
7. 在 CI 中使用 `uv sync --locked`，并验证 `uv.lock` 未过期。
8. 以 `uv.lock` 作为唯一依赖锁定来源，避免继续手工维护互相漂移的 `requirements.txt` 和 `pyproject.toml`。如仍需导出 requirements，应该由 uv 自动导出，而不是人工双写。

---

## 6. 构建、安装和测试脚本审查

### 6.1 Python 构建配置

`pyproject.toml` 使用：

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

`hatchling` 没有版本上限或精确版本锁定；没有发现仓库脚本显式执行 `python -m build`、`hatch build` 或 `uv build`。

此外，wheel 配置只包含：

```toml
[tool.hatch.build.targets.wheel]
packages = ["nodes", "draft_ops", "mcp_clients", "storyline", "db"]
```

但当前仓库运行流程还依赖根目录模块 `graph.py`、`config.py`、`state.py`，以及 `agent_gate`、`monitoring`、`runtime`、`assembly_capabilities`、`video_edit_capabilities`、`web` 等目录。它们没有出现在该 wheel 包列表中。

**影响：** 当前项目更像从 Git 工作树根目录直接运行的应用，而不是已准备好通过 wheel 安装的完整 Python 分发包。不能假设 `pip install .` 或 `uv build` 产物包含全部生产运行模块。

**建议：** 在明确是否需要 wheel 发布之前，以 README 的 requirements 安装方式和仓库根目录运行方式为准。若要发布 wheel，应补齐包目录、顶层模块声明和构建产物安装测试，再把 Hatchling 版本纳入构建锁定。

### 6.2 pytest 配置与测试分布

`pyproject.toml` 定义：

```toml
[tool.pytest.ini_options]
addopts = "-q --strict-markers"
testpaths = ["tests"]
asyncio_mode = "auto"
```

测试分布并不只有 `tests/`：

- `tests/unit/`
- `tests/integration/`
- `agent_gate/tests/`
- `web/tests/*.test.mjs`

由于 `testpaths` 只有 `tests`，在仓库根目录直接执行 `python -m pytest` 不会自动覆盖 `agent_gate/tests`，也不会执行 Node 测试。Agent Gate 的测试需要独立执行；Node 测试需要 `node --test`。

推荐测试命令：

```powershell
# Python 单元测试
python -m pytest tests/unit -ra

# Python 集成测试（需要相应 PostgreSQL、素材和外部程序）
python -m pytest tests/integration -ra

# Agent Gate 测试（需要 PostgreSQL；不可达时 fixture 会 skip）
python -m pytest agent_gate/tests -ra

# Web 原生 JavaScript 测试
node --test web/tests/*.test.mjs
```

Linux 统一入口：

```bash
./scripts/run_tests_linux.sh all
```

当前 `runtime/linux_env.py` 的 `all` 测试入口会分别运行 unit、integration、agent-gate 和 node 套件，并调用 `scripts/check_imports.py` 做导入检查。

### 6.3 测试环境还依赖的非 Python 程序

| 外部依赖 | 用途 | 缺失时的影响 |
|---|---|---|
| FFmpeg | 视频抽帧、媒体处理、真实渲染 | 部分慢速集成/e2e 测试失败或被跳过 |
| ffprobe | 媒体元信息读取 | 媒体探测和相关测试不可正常执行 |
| Node.js | `web/tests/*.test.mjs` | Linux 环境检查失败，Node 测试无法执行 |
| Docker | 本地 PostgreSQL 生命周期管理 | 无法按项目脚本启动本地 PG 容器；外部 PG 仍可作为替代连接目标 |
| PostgreSQL | checkpoint、Agent Gate 和数据库集成测试 | 相关集成测试失败或按 fixture 策略 skip |
| `inputs/30s.mp4` | 真实视频慢速 e2e 用例 | README 描述的部分 e2e 会 skip；pytest 退出码仍可能为 0 |

README 特别说明：`inputs/` 被 `.gitignore` 忽略，新 clone 默认没有 `inputs/30s.mp4`。缺少视频或 FFmpeg 时，部分 e2e 用例可能是 `skip` 而不是 `fail`，因此不能只看 pytest 退出码为 0 就判定完整测试通过。

### 6.4 最新提交的测试状态

当前 `main` 最新提交说明写明：本次按要求跳过测试执行，仅完成代码审查与提交。因此：

- 本次不能宣称最新提交已通过完整测试。
- README 中 Python 3.13.11 的测试基线是已有文档记录，不是对 2026-12-07 最新提交的重新验收。
- Python 3.14.10、Node 26.14.0 和 uv 0.13.13 的推荐是根据当前配置及官方兼容信息推断，必须通过项目测试命令验证后才能升级为正式支持矩阵。

---

## 7. 兼容性风险与修复优先级

| 优先级 | 问题 | 影响范围 | 建议处理 |
|---|---|---|---|
| P0 | `requires-python >=3.10` 与 NumPy 2.5.3 的 `>=3.12` 要求冲突 | Python 安装、构建元数据、uv/pip 解析 | 改为 `>=3.12,<3.15`，同步修改 README 的 Python 3.10+ 说明 |
| P0 | `pyproject.toml` 缺少 LangGraph 等核心依赖 | `pip install .`、`uv sync`、新开发环境 | 明确 `requirements.txt` 暂时是唯一安装真相；若迁移 uv，则先补齐项目依赖声明 |
| P0 | Linux venv 名称表示 py314，但脚本没有验证实际版本 | Linux 开发/部署环境可信度 | 在 `runtime/linux_env.py` 增加 `sys.version_info` 检查，并输出明确版本错误 |
| P1 | 无 `uv.lock` / `.python-version` | Python 环境复现 | 正式采用 uv 后提交锁文件和 Python 版本文件；迁移前不要混用 uv sync |
| P1 | `requirements-local-dev.txt` 包含维护者本机绝对路径 | 其他开发者和 CI 安装失败 | 保留为维护者私有说明或改为可配置路径/独立开发文档，避免普通安装误用 |
| P1 | 没有根 `package.json` / Node 版本文件 / npm lock | 新机器运行 Node 测试及文档图表校验 | 添加 `.node-version` 或 `.nvmrc`；为 Mermaid 工具提交 `package-lock.json` |
| P1 | pytest 默认发现范围不覆盖 Agent Gate 和 Node 测试 | 容易出现“主 pytest 通过但测试不完整” | 在 CI 或统一脚本中显式拆分运行所有测试套件 |
| P1 | Linux 测试需要 FFmpeg、ffprobe、Docker、PostgreSQL 和测试视频 | e2e、数据库和 Node 测试 | 增加依赖预检和测试报告摘要，区分 pass/fail/skip |
| P2 | Hatchling wheel 包列表遗漏多个运行模块 | wheel 安装、部署打包 | 明确 wheel 是否为支持的交付物；若是，补充包和顶层模块后做安装后 smoke test |
| P2 | 没有 CI 工作流和 Python/Node 版本矩阵证据 | 新版本升级质量控制 | 建立 Python 3.13/3.14、Node 24/26 的最小 CI 矩阵；完成验证后再扩展版本范围 |

---

## 8. 建议的正式环境基线

建议把以下内容作为下一次环境配置修订的初始基线：

```text
Python (Windows) : CPython 3.13.18
Python (Linux)   : CPython 3.14.10
Python support   : >=3.12,<3.15（需完成 3.12/3.13/3.14 测试后正式承诺）
Node.js          : 26.14.0 LTS
npm              : 11.21.3（随 Node 26.14.0 安装）
uv               : 0.13.13（可选管理工具，不是项目运行依赖）
Python packages  : 暂以 requirements.txt 为准
Node tests       : node --test web/tests/*.test.mjs
Python tests     : tests/unit + tests/integration + agent_gate/tests
Linux all tests  : ./scripts/run_tests_linux.sh all
```

### 8.1 版本验证命令

```powershell
python --version
python -m pip --version
uv --version
node --version
npm --version
```

```powershell
python -m pip check
python -c "import numpy, cv2, pytest, langgraph, psycopg; print(numpy.__version__, cv2.__version__, pytest.__version__)"
node --test web/tests/*.test.mjs
```

Linux 额外验证：

```bash
"$AVE_LINUX_VENV/bin/python" --version
./scripts/check_linux_env.sh
./scripts/run_tests_linux.sh all
```

### 8.2 升级规则

1. Python 只允许在项目声明范围内升级；切换主/次版本时必须新建虚拟环境，不要复用旧环境目录中的 `site-packages`。
2. NumPy、OpenCV 等含原生二进制扩展的依赖升级后，必须运行 import 检查和真实视频 e2e，不能只跑纯逻辑单元测试。
3. Node 升级后必须运行所有 `web/tests/*.test.mjs`；文档 Mermaid 校验工具也应独立验证。
4. uv 升级不应隐式改变 Python 项目依赖版本；锁文件应由明确的依赖更新任务产生并审核。
5. 任何一个测试套件被 skip 时，测试报告必须保留 skip 原因，不能把“无失败”简单表述为“全量通过”。

---

## 9. 尚需确认的事项

以下内容仅凭当前仓库静态配置无法完全确定：

1. **Linux 实际解释器版本：** `~/.venvs/auto-video-editor-linux-py314/bin/python` 当前究竟是 Python 3.14.x，还是仅目录名含 py314。需要在真实部署机器执行 `python --version`。
2. **Python 3.14 完整测试状态：** 代码和依赖具备较强兼容依据，但最新提交未执行测试；应在 3.14.10 环境运行 `./scripts/run_tests_linux.sh all`。
3. **Python 3.12 是否正式支持：** NumPy 依赖允许 3.12，但仓库尚无 Python 3.12 的完整测试基线。若项目只愿承诺实测系列，可以先承诺 3.13/3.14，并在 CI 补测 3.12 后再开放。
4. **Windows Python 3.14：** README 当前实测值为 3.13.11，不能仅凭 Linux venv 命名推定 Windows Python 3.14 同样通过。
5. **Node.js 使用范围：** Linux 环境预检明确要求 `node`，但没有要求 `npm`；需确认 Mermaid 文档验证工具是否属于每次开发/CI 的强制步骤。
6. **uv 迁移意图：** 仓库目前没有 uv 锁文件和 uv 脚本。需要由项目维护者决定是否把 uv 变成唯一依赖管理器，还是只把它作为可选工具。
7. **wheel 是否为正式部署方式：** 当前 Hatchling wheel 配置没有覆盖完整运行入口。如果实际仅从 Git 工作树启动，可以把 wheel 构建视为非目标；如果要发布安装包，则需要补齐 packaging。
8. **CI 状态：** 当前树中未发现 `.github/workflows/` 工作流文件，因此没有可引用的 CI Python/Node 版本矩阵或最新提交自动化测试记录。

---

## 10. 参考资料

### 项目内文件

- [main 分支最新提交](https://github.com/wayyet/auto-video-editor/commit/76a4c095a789851d4188e232f49508d64c33b172)
- [pyproject.toml](https://github.com/wayyet/auto-video-editor/blob/main/pyproject.toml)
- [requirements.txt](https://github.com/wayyet/auto-video-editor/blob/main/requirements.txt)
- [requirements-local-dev.txt](https://github.com/wayyet/auto-video-editor/blob/main/requirements-local-dev.txt)
- [README.md](https://github.com/wayyet/auto-video-editor/blob/main/README.md)
- [runtime/linux_env.py](https://github.com/wayyet/auto-video-editor/blob/main/runtime/linux_env.py)
- [scripts/linux_env.sh](https://github.com/wayyet/auto-video-editor/blob/main/scripts/linux_env.sh)
- [web/tests/workflow_console.test.mjs](https://github.com/wayyet/auto-video-editor/blob/main/web/tests/workflow_console.test.mjs)
- [文档 Mermaid 工具 package.json](https://github.com/wayyet/auto-video-editor/blob/main/docs/%E5%88%86%E6%9E%90/auto-video-editor%E8%8A%82%E7%82%B9%E8%B0%83%E5%BA%8F-%E4%BB%A3%E7%A0%81%E4%B8%8E%E8%84%9A%E6%9C%AC%E5%8C%85/05_%E5%9B%BE%E8%A1%A8/package.json)

### 官方版本与兼容性资料

- [Python 官方版本列表](https://www.python.org/doc/versions/)
- [NumPy 2.5.3 PyPI 元数据](https://pypi.org/project/numpy/2.5.3/)
- [opencv-python-headless 4.10.0.84 PyPI 发布页](https://pypi.org/project/opencv-python-headless/4.10.0.84/)
- [Node.js 官方发行周期](https://github.com/nodejs/Release)
- [Node.js v26.14.0 发布档案（含 npm 版本）](https://nodejs.org/en/download/archive/v26.14.0)
- [Node.js v24.23.0 发布档案](https://nodejs.org/en/download/archive/v24.23.0)
- [Node.js 全局 File API 文档](https://nodejs.org/download/release/v24.0.2/docs/api/globals.html)
- [uv 官方 Releases](https://github.com/astral-sh/uv/releases)
- [uv 项目与 pyproject.toml 管理指南](https://docs.astral.sh/uv/guides/projects/)
- [uv requirements 锁定和同步指南](https://docs.astral.sh/uv/pip/compile/)

---

## 最终判断

对于当前 `main` 分支，Python 是主运行环境，Node.js 是前端测试和环境检查所需的辅助运行时，npm 只服务于嵌套的 Mermaid 文档工具，uv 则是可选的 Python 工具链管理器。

在依赖配置正式统一之前，建议继续使用 `requirements.txt` 作为唯一可执行安装清单：Windows 采用 Python 3.13.18，Linux 按现有脚本使用 Python 3.14.10 虚拟环境；Node.js 采用 26.14.0 LTS；npm 使用配套 11.21.3；uv 使用 0.13.13 并仅通过 `uv pip sync` 安装现有 requirements 文件。

最需要优先修复的不是再升级工具版本，而是统一 `pyproject.toml`、`requirements.txt`、README 和 Linux 环境脚本中的 Python 版本声明，并补齐 uv/Node 的版本锁定与全量测试矩阵。
