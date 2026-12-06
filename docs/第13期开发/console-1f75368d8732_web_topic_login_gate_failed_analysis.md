# console-1f75368d8732「网页话题检索」执行失败根因分析

> 分析日期：2026-12-07
> 对象 Thread ID：`console-1f75368d8732`（run_id `run-160c09d035d6`）
> 现象：AI 内容明细页 `01 · 网页话题检索` 红标「执行失败」，说明写「MediaCrawler 登录预检未通过: 小红书(xhs), 抖音(dy), 快手(ks), B站(bili)」，同时 `01B · 英文话题检索(海外)` 绿标「已完成」。

---

## 0. 结论摘要（TL;DR）

**不是登录过期，也不是平台反爬：MediaCrawler 的安装根目录配置指向了仓库搬迁前已不存在的 OneDrive 旧路径，登录预检在「路径是否存在」这一步就 abort，浏览器从未启动过。**

- 决定性证据：`outputs/console-1f75368d8732/storyline/search_web_topic.json` 中 4 个平台的 `state` 均为 `CHECK_ERROR`、`elapsed_ms` 全为 `0`，`message` 明确写「MediaCrawler 安装根目录不存在: `C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler`」，`browser_session.launch_count=0`。
- 失效点：`config.py:189-192` 的 `STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 应用默认值仍是搬迁前绝对路径。
- 无法覆盖：仓库无 `.env`（只有 `.env.example`，且其中未列该变量）；`start_production.ps1` 的环境注入列表与默认值注入块（376-377、434 行）也没有这个变量；Windows 用户级/机器级环境变量为空。
- 设计行为正确：登录闸门失败按 **fail-closed** 处理，既不跑 MC 平台链、也不回退 Bing。红标是如实反映配置错误，不是缺陷。
- 真实位置可用：`C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler` 下 `main.py` 与 `.venv\Scripts\python.exe` 均存在，`preflight()` 的三项检查可以过。

---

## 1. 背景与现象

- 用户在创建台提交任务（导入 2 个 MOV：37.5 MB + 76.7 MB），`console_run.json` 记录 `created_at: 2026-12-06T18:52:15+00:00`、`status: starting`、`controller: agent_gate`、`run_id: run-160c09d035d6`。
- 中文检索节点产物 `searched_at: 2026-12-06T18:56:31+00:00`（北京 12-07 02:56:31），落盘 `status: failed`、`error_code: LOGIN_GATE_FAILED`、`search_web_topic: []`、`preview_urls: []`。
- 英文线 `search_web_topic_en.json` 同时刻 `18:56:38+00:00` 返回 `status: ok`，`ReachMCP(海外检索)` 取回 6 条（web 5 / youtube 1，reddit `no_results`，`partial_success=true`）。
- 下游 `02 · 文案模板推荐`、`03 · 生成文案` 已完成（用的是英文线素材），`04/05` 字幕节点停在「等待生成」。

---

## 2. 现场证据（事实，非推测）

### 2.1 检索产物（决定性）

文件：`outputs/console-1f75368d8732/storyline/search_web_topic.json`

| 字段 | 值 |
| --- | --- |
| `status` | `failed` |
| `error_code` | `LOGIN_GATE_FAILED` |
| `engine` | `MediaCrawler(小红书)` |
| `provider` / `requested_provider` | `mediacrawler` |
| `message` | `MediaCrawler 登录预检未通过: 小红书(xhs), 抖音(dy), 快手(ks), B站(bili); 已阻断平台链与 Bing 回退(在弹出的浏览器窗口完成扫码后重试)` |
| `searched_at` | `2026-12-06T18:56:31+00:00` |
| `diagnostics.login_preflight.verdict` | `failed` |
| `diagnostics.login_preflight.elapsed_ms` | `4` |
| `diagnostics.login_preflight.browser_session` | `{"launch_count": 0, "startup_error": true, "closed": true}` |

逐平台结果（`diagnostics.login_preflight.results`）：

| platform | state | login_attempted | elapsed_ms | message |
| --- | --- | --- | --- | --- |
| xhs | `CHECK_ERROR` | false | 0 | MediaCrawler 安装根目录不存在: `C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler` |
| dy | `CHECK_ERROR` | false | 0 | 同上 |
| ks | `CHECK_ERROR` | false | 0 | 同上 |
| bili | `CHECK_ERROR` | false | 0 | 同上 |

**读法**：`elapsed_ms=0` + `launch_count=0` + `login_attempted=false` ≡ 压根没到「打开浏览器 / 检查 Cookie」那一步，是文件系统检查就短路返回了。所谓「登录预检未通过」是闸门对外统一的失败话术，不是登录态结论。

### 2.2 路径对比

| 路径 | 是否存在 | 说明 |
| --- | --- | --- |
| `C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler` | ❌ 不存在 | `C:\Users\wayyet\OneDrive` 下只剩 `desktop.ini`，`Downloads` 子树已不存在 |
| `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler` | ✅ 存在 | `main.py` 存在；`.venv\Scripts\python.exe` 存在 |

即：仓库连同同级 `MediaCrawler` 已整体从 OneDrive 迁移到 `C:\Users\wayyet\Downloads\开发代码\kuaishou\`，但配置里的绝对路径没跟着改。旁证：`.venv/Scripts/automation.py` 第 1 行 shebang 仍写着旧的 OneDrive 解释器路径，属同一次搬迁的残留。

### 2.3 配置解析实测

在仓库根用项目 venv 导入 `config`（模拟服务进程启动时的解析）：

```
MC_PROJECT_ROOT = C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler
exists          = False
platform chain  = xhs ('dy',)      # config 默认
login_gate      = True
```

Windows 环境变量检查（`[Environment]::GetEnvironmentVariable(...,'User'/'Machine')`）均为空，当前 shell 进程内也为空 → **不存在任何覆盖源，只能吃死默认值**。

平台链为何是 4 个而不是 config 默认的 2 个：`start_production.ps1:434` 在 unset 时注入 `STORYLINE_WEB_TOPIC_MC_FALLBACK_PLATFORMS='dy,ks,bili'`（2026-11-21 `console-1d98fe3a7bec` 定案），于是运行时链 = `xhs + dy,ks,bili`（链序：xhs, dy, ks, bili），与产物 `platform_chain` 完全一致——这也反向证明服务确实按本仓库脚本启动、只是漏了根目录变量。

### 2.4 涉及的配置代码

`config.py:189-192`：

```python
STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT: str = os.environ.get(
    "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT",
    r"C:\Users\wayyet\OneDrive\Downloads\开发代码\kuaishou\MediaCrawler",
).strip()
```

该默认值由 `d5d4eaf`（2026-11-19，`feat(web-topic): 网页话题检索接入 MediaCrawler 子进程适配器`）引入，当时仓库确实在 OneDrive 下，属"当时正确、搬迁后失效"的绝对路径硬编码。

`config.py:238-246` 同时说明这是 import 期常量：`STORYLINE_WEB_TOPIC_MC_LOGIN_GATE` 等"修改后须重启工作流进程"。

---

## 3. 失败链路（代码级）

```
节点 storyline_search_web_topic (中文线)
  └─ search_web_topic.py:1539   login_gate_enabled = True(默认)
      └─ for platform in ("xhs","dy","ks","bili"):
           verify_login(project_root=opts["project_root"], ...)   # :1566
             └─ mediacrawler_client.preflight(project_root)        # :214
                  ├─ resolve_root(project_root).is_dir()  → False  # :220-221
                  │     return False, "MediaCrawler 安装根目录不存在: ..."
                  └─ (main.py / venv 两项检查根本没执行到)
           → state = MC_LOGIN_STATE_CHECK_ERROR，失败的平台入 failed_platforms  # :1584-1585
      └─ verdict != "pass"                                        # :1594
          → 返回 error_code="LOGIN_GATE_FAILED"，items=[]          # :1599-1614
          → 平台链不执行、Bing 回退不执行（fail-closed，注释在 :1534-1537）
```

`mediacrawler_client.py:214-228` 的 `preflight()` 顺序是：`root.is_dir()` → `main.py` 存在 → `.venv` python 存在。第一项就失败，因此报错信息只提到"根目录不存在"，看不到后续两项——这也是排障时容易被"登录"二字误导的地方。

`search_web_topic.py:1534-1537` 的原始注释已经把设计意图写清楚：

> 闸门失败 = 不跑链、不回退 Bing(fail-closed)，不得伪装成 NETWORK_ERROR/NO_RESULTS。

结论：**代码行为正确，配置数据错误。** 若此处静默回退 Bing，用户会拿到一份看起来正常、实际与"素材—话题"无关的检索结果，比红标更危险。

---

## 4. 影响面判定：系统性配置失效，非偶发

`outputs/*/storyline/search_web_topic.json` 全量盘点：

| Thread | status | error_code | login_preflight.platform_chain | searched_at |
| --- | --- | --- | --- | --- |
| console-654141c9890e | ok | – | – | 2026-11-20T18:58:42Z |
| console-1d98fe3a7bec | ok | – | `[xhs, dy]` | 2026-11-21T14:33:46Z |
| console-3e866b87d5d6 | cache_hit | – | `[xhs, dy, ks, bili]` | 2026-11-21T19:14:46Z |
| console-4f97c7818e4c | cache_hit | – | `[xhs, dy, ks, bili]` | 2026-11-23T08:43:38Z |
| console-8956e4f14bf1 | failed | `IRRELEVANT_RESULTS` | – | 2026-11-29T04:58:25Z |
| console-cf2d5d005d6a | **failed** | **`LOGIN_GATE_FAILED`** | `[xhs, dy, ks, bili]` | 2026-12-06T18:02:25Z |
| console-1f75368d8732 | **failed** | **`LOGIN_GATE_FAILED`** | `[xhs, dy, ks, bili]` | 2026-12-06T18:56:31Z |

- 最后一次**真实调用 MC 成功**是 2026-11-21T14:33:46Z（搬迁前）。
- 11-21 / 11-23 的 `cache_hit` 没有触达 MC（闸门只在 cache miss 时执行），所以"看起来正常"掩盖了路径早已失效的事实。
- 12-06 两次失败（18:02Z 与 18:56Z）报错**逐字相同**，`console-cf2d5d005d6a` 的诊断也完全一致（同样 4 平台全 `CHECK_ERROR`、`launch_count=0`）→ 配置级问题，重试不会自愈。
- 另一个隐性影响：`detect_revision()` 在根目录缺失时返回 `"unknown"`，而 cache key 依赖 revision → 旧缓存命中的 key 失效，后续每次运行都会真实走闸门，因此**失败会稳定复现**，不会退回缓存。

---

## 5. 附带发现：本 run 的 drive 子进程已死（与检索失败相互独立）

截图里 `04 · 中文字幕(0 条) 等待生成` / `05 · 英文字幕(0 条) 等待生成` 挂住，不是页面没刷新：

- `outputs/console-1f75368d8732/agent_gate/events.jsonl` 末条：`2026-12-06T18:57:08Z`，`agent_session n=2`，`returncode=70`，`status=failed`，`error={"category":"internal","code":"RUNTIME_SHUTDOWN_FAILED","message":"Runtime shutdown did not complete cleanly.","retryable":false}`，`durationMs=122642`。之后无任何新事件。
- `GET /api/console/runs/console-1f75368d8732` 的 `gate` 块：`state="orphaned"`，`drive.pid=28440 alive=false`，`worker` 仍 `running` 且 `pending_tasks=2`，`pending_task_ids=["t_9870246aa0c4e237","t_f8e5776af33b8f7c"]`（恰好对应 `storyline_recommend_text` 与 `storyline_generate_voiceover` 两个节点），`next_action="answer_tasks"`。
- `agent_gate/status.json` 仍在刷新心跳（`worker` 进程活着），`console_run.json` 的 `status` 至今为 `starting`。

结论：**检索失败只是让中文线没有素材（软失败，pipeline 继续用英文线跑完 02/03）；真正让任务停在 04/05 的是 drive（agent 会话）异常退出**。两件事需分开处理。

---

## 6. 修复方案

### 6.1 方案 A（推荐）：默认值改为按仓库相对推导

与 `start_production.ps1:392-396` 的 `CONSOLE_OUTPUTS_ROOT = Join-Path $RepoRoot 'outputs'` 同思路，让路径随仓库搬迁自动跟随，去掉绝对路径硬编码。

`config.py`（189-192 行附近）改为：

```python
_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT: str = os.environ.get(
    "STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT",
    os.path.join(os.path.dirname(_REPO_ROOT), "MediaCrawler"),
).strip()
```

> 说明：约定 MediaCrawler 与 `auto-video-editor` 同级（当前实际布局如此）。若将来挪到别处，仍可用环境变量覆盖。

### 6.2 方案 B（配套）：启动脚本显式钉死 + 备份还原

`start_production.ps1` 备份数组补一项（376-377 行区块）：

```powershell
'STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT'   # 20261207:MC 安装根随仓库搬迁动态推导,防残留外部路径
```

并在 396 行 `CONSOLE_OUTPUTS_ROOT` 之后加无条件注入：

```powershell
$env:STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT = Join-Path (Split-Path $RepoRoot -Parent) 'MediaCrawler'
```

`.env.example` 补一行（当前完全未列该变量，是文档缺口）：

```bash
# MediaCrawler 本地安装根(与 auto-video-editor 同级;默认由 config.py 按仓库相对推导)
STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT=C:/path/to/kuaishou/MediaCrawler
```

### 6.3 生效前提

`STORYLINE_WEB_TOPIC_MC_*` 均为 import 期模块常量（`config.py:237` 注释：修改后须重启工作流进程）。改完必须按 `restart-video-editor` 的 6 步流程重启，随后新任务才会用新路径。

---

## 7. 验证清单（修复后逐项打勾）

1. `python -c "import config; print(config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT)"` → 指向 `C:\Users\wayyet\Downloads\开发代码\kuaishou\MediaCrawler`，且 `os.path.isdir(...) is True`。
2. 直接调用 `mediacrawler_client.preflight(root)` → 返回 `(True, "")`（三项检查全过）。
3. 新建一个任务，确认 `search_web_topic.json` 的 `login_preflight.results[*].state` 不再是 `CHECK_ERROR`，且出现 `browser_session.launch_count >= 1`。
4. 若因未登录而失败，应看到 `state=NOT_LOGGED_IN` 且 `login_attempted=true`（会弹二维码）——这才叫"真的需要扫码"，可与本次的 `CHECK_ERROR/elapsed_ms=0` 明确区分。
5. 回归：`pytest tests/unit/test_mediacrawler_client.py tests/unit/test_storyline_search_web_topic_mc.py tests/unit/nodes/test_node_search_web_topic.py` 全绿。

---

## 8. 待决策项

1. **4 平台链的扫码成本**：路径修好后，闸门会对 `xhs,dy,ks,bili` 逐个要求扫码（最坏 4 次、单平台超时 750s、整链预算 3000s）。可考虑收窄生产链回 `xhs` 或 `xhs,dy`（`start_production.ps1:434`），或临时 `STORYLINE_WEB_TOPIC_MC_LOGIN_GATE=0` 先验证检索链路本身。
2. **是否需要 fail-closed 降级策略**：MC 不可用（配置/环境问题）与 MC 未登录，目前共用 `LOGIN_GATE_FAILED` 一个出口。区分出 `MC_ROOT_UNRESOLVED` 这类配置错误码，可让前端直接提示"路径配置错误"而不是"请扫码"，减少这一类误判。
3. **drive 进程 `RUNTIME_SHUTDOWN_FAILED`**：属另一条独立缺陷线（agent 会话 returncode 70 → pending task 永久滞留、`console_run.json` 状态不收敛），建议单独立项排查。

---

## 9. 附录：复现命令

```bash
# 1) 复现配置解析结果
.venv/Scripts/python.exe -c "import config,os;r=config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT;print(r, os.path.isdir(r))"

# 2) 查看失败现场
python -c "import json;d=json.load(open('outputs/console-1f75368d8732/storyline/search_web_topic.json',encoding='utf-8'));print(d['error_code']);[print(r['platform'],r['state'],r['elapsed_ms'],r['message']) for r in d['diagnostics']['login_preflight']['results']]"

# 3) 查看 drive 存活与滞留任务
curl -s --noproxy '*' http://127.0.0.1:7860/api/console/runs/console-1f75368d8732 | python -c "import json,sys;d=json.load(sys.stdin);print(d['gate'])"

# 4) 全量任务检索状态盘点
python - <<'PY'
import json,glob,os
for f in sorted(glob.glob('outputs/console-*/storyline/search_web_topic.json')):
    d=json.load(open(f,encoding='utf-8'))
    print(f.split(os.sep)[0], d.get('status'), d.get('error_code'), d.get('searched_at'))
PY
```
