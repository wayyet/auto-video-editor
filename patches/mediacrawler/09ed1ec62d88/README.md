# MediaCrawler 快手登录探针分类补丁（revision 09ed1ec62d88）

| 项 | 内容 |
|---|---|
| 目标 revision | `09ed1ec62d885dab422a53de999f52ac0bd4966b`（上游固定版本） |
| 目标文件 | `<MC_ROOT>/media_platform/kuaishou/client.py` |
| 目标方法 | `KuaiShouClient.probe_login_state()` |
| 补丁真相源 | 本目录 `ks_login_probe.py`（分类器）+ `apply_patch.py`（注入器） |
| 根因 | GraphQL `UNAUTHENTICATED`/`No Login` 被裸 `except Exception` 折叠成 `CHECK_ERROR` |
| 计划依据 | `docs/第14期开发/检索节点登录闸门审查与人工登录关卡修复计划-20261210.md` §7 Phase 1 |

## 分类纪律

- `errors[].extensions.code == "UNAUTHENTICATED"` 且 `path[0] == "visionProfileUserList"` → `NOT_LOGGED_IN`（`authentication`/`AUTH_REQUIRED`）
- 探针成功（`result == 1`）→ `LOGGED_IN`
- 网络/超时/HTTP/JSON 损坏/签名失败/协议字段缺失/未知 GraphQL 错误/path 不匹配 → `CHECK_ERROR`
- **禁止** `except Exception: return NOT_LOGGED_IN`；不做全局字符串包含判断

## 应用

```powershell
# dry-run（默认只检查，不写入）
py -3 patches/mediacrawler/09ed1ec62d88/apply_patch.py

# 实际应用（写入外部安装副本，自动备份 + SHA 校验）
py -3 patches/mediacrawler/09ed1ec62d88/apply_patch.py --apply
```

- 脚本通过 `config.STORYLINE_WEB_TOPIC_MC_PROJECT_ROOT` 解析 MC 根（非硬编码绝对路径）。
- `--apply` 前校验：`client.py` SHA 必须等于下方基线或已补丁哈希；`git rev-parse HEAD` 必须等于目标 revision；分类器文件 SHA 必须等于本目录真相源。
- 打补丁采用原子替换（临时文件 + `os.replace`），原文件备份为同目录 `.bak.before-login-probe-patch`。
- 幂等：检测到已注入标记时直接返回 `already_patched`，不重复写入。

## SHA-256 记录

| 文件 | 状态 | SHA-256 |
|---|---|---|
| `client.py` | 补丁前基线 | `a49b4a3fafbbf85a2813dd63e4f2aebe5b2fd1041d10ea56a429193a8b809ff9` |
| `client.py` | 补丁后（见应用输出） | 由 `--apply` 打印并记录到 `reports/stage14_phase1_delivery.md` |
| `ks_login_probe.py` | 补丁真相源 | 由本目录文件内容计算，`--apply` 校验 |

## 回滚

用同目录 `.bak.before-login-probe-patch` 覆盖 `client.py`，删除注入的
`from ks_login_probe import ...` 行与补丁标记块即可。分类器文件为独立新增，
不删除也不影响上游代码路径（仅在补丁方法中被 import）。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_ks_login_probe_classification.py -q
```
