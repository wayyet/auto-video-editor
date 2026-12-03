# reach-mcp 本地叠加镜像：在上游固定 digest 基础上补装 httpx 的 SOCKS 依赖
# 依据：docs/第九期开发/网页话题检索双线中英分离-reach-mcp英文线-设计审查与修订执行计划-20261120.md
# 回滚：docker-compose.yml 的 image 改回 ghcr.io/xyonium/reach-mcp:latest 并删除本文件
FROM ghcr.io/xyonium/reach-mcp@sha256:a584251da6d3d9d4872090ec024878ce2deea2a058488f777110ef109913befb

RUN pip install --no-cache-dir socksio
