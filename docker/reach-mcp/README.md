# reach-mcp + SearxNG 容器配置

第九期「英文线」海外检索（reach-mcp）与 Web 搜索源（SearxNG）的 Docker 部署配置。
对应项目内调用方：`storyline_capabilities/reach_client.py`、`nodes/storyline/node_search_web_topic_en.py`。

## 前置条件

1. Docker Desktop 运行（WSL2 后端），镜像拉取经代理，配置见 `../../docs/docker-proxy-setup.md`。
2. 宿主 SOCKS5 代理监听 `0.0.0.0:1088`（MobaXterm MoTTY 动态转发），供容器访问境外站点；
   仅绑 `127.0.0.1` 的代理（如 Karing 3067）容器不可达。
3. 容器镜像 `reach-mcp-local:socks` 由本目录 `Dockerfile` 构建：锁定上游 digest + 补装 `socksio`。

## 首次启动

```bash
cd docker/reach-mcp
cp .env.example .env
cp searxng-settings.yml.example searxng-settings.yml
# 编辑 searxng-settings.yml, 将 secret_key 替换为本机随机值:
#   python -c "import secrets; print(secrets.token_hex(16))"
# 按需在 .env 填入可选 API key; 不填则运行在免费源模式
docker compose up -d
```

服务监听 `127.0.0.1:8765`，MCP 端点 `http://127.0.0.1:8765/mcp`。
验收：`docker compose ps` 两容器均 Up；客户端 initialize 握手成功。

## 安全说明

- `.env` 与 `searxng-settings.yml` 含真实凭据，已在 `.gitignore` 排除，请勿提交。
- `docker-compose.yml` 的 `ports` 仅绑 `127.0.0.1`，勿改为全网卡绑定。
- `.bak-20261120` 文件为历史配置（旧镜像 + 全网卡绑定），仅本地留存，不入库。
