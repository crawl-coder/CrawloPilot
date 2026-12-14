# CrawloPilot 后端镜像
# 构建上下文为仓库根目录（见 docker-compose.yml 的 x-backend-build），
# 以便把 agent/crawlo_agent.py 一并放进镜像（一键部署 Agent 时下发）。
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
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/uploads \
    && chown appuser:appuser /data/uploads

WORKDIR /app

COPY backend/requirements.txt .
RUN pip install -r requirements.txt

# 代码归 root、对运行用户只读
COPY backend/ /app/
# agent_deploy_service 按 <仓库根>/agent/crawlo_agent.py 定位脚本；/app/app/services 上溯三级即 /
COPY agent/crawlo_agent.py /agent/crawlo_agent.py

USER appuser

EXPOSE 18000

# 镜像里没有 curl，用 python 标准库探测
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18000/health', timeout=5)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "18000"]
