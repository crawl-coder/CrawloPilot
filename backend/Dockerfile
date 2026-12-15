# CrawloPilot 后端镜像
# 构建上下文为仓库根目录（见 docker-compose.yml 的 x-backend-build），
# 以便把 Agent v1 客户端 agent/crawlo_agent_v1.py 一并放进镜像（一键安装 / 一行安装命令时下发）。
#   docker build -f backend/Dockerfile -t crawlopilot-backend .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UPLOAD_DIR=/data/uploads

# git：爬虫的 Git 克隆 / 拉取；openssh-client：SSH 协议的 Git 地址
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

# 非 root 用户；上传目录归它所有（命名卷首次挂载时继承此属主）
# /var/lib/crawlo-agent：compose 的 setup-local-agent 在这里写本机 Agent 的注册令牌（命名卷 local-agent-state，
# 与 agent/Dockerfile 的 crawlo-agent 同为 uid 10001，无论哪个容器先挂载，卷的属主都是 10001）
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/uploads /var/lib/crawlo-agent \
    && chown appuser:appuser /data/uploads /var/lib/crawlo-agent \
    && chmod 0750 /var/lib/crawlo-agent

WORKDIR /app

COPY backend/requirements.txt .
RUN pip install -r requirements.txt

# 代码归 root、对运行用户只读
COPY backend/ /app/
# 旧 Agent（0.2.x，旧协议 /api/v1/nodes/agent/*）脚本：后端已没有任何接口读取或下发它（旧 Agent 只能手工安装），
# LEGACY_EXECUTORS=false（3.0 默认）时旧协议整体 410，更用不到。保留 COPY 仅供 3.0 过渡期手工取用，3.1 删除。
COPY agent/crawlo_agent.py /agent/crawlo_agent.py
# Agent v1 客户端：一行安装 / 一键安装下发（agent_deploy_service 按 <仓库根>/agent/crawlo_agent_v1.py 定位，
# /app/app/services 上溯三级即 /；AGENT_V1_SCRIPT、/api/agent/v1/releases）
COPY agent/crawlo_agent_v1.py /agent/crawlo_agent_v1.py

USER appuser

EXPOSE 18000

# 镜像里没有 curl，用 python 标准库探测 /readyz（数据库可用 + 迁移版本等于代码的 head）。
# 同一镜像的 scheduler / migrate / setup-local-agent 服务在 docker-compose.yml 里覆盖或关闭健康检查。
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18000/readyz', timeout=5)" || exit 1

# 默认：HTTP API（PROCESS_ROLE 默认 all；compose 里 api-server 设为 api，调度进程用 python -m app.worker）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "18000"]
