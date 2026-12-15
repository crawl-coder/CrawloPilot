# CrawloPilot 本机 Agent（协议 v1）镜像：docker-compose.yml 的 local-agent 服务（profile local-agent）
#   docker build -f agent/Dockerfile -t crawlopilot-agent .
#
# - 只包含 agent/crawlo_agent_v1.py（单文件、纯标准库）；爬虫依赖由 Agent 按代码包建 venv 安装
# - 非 root 用户 crawlo-agent（uid 10001，与后端镜像的 appuser 相同：setup-local-agent 写入的注册令牌文件
#   归 10001 所有，Agent 能读取并在注册成功后删除）
# - 状态目录 /var/lib/crawlo-agent 应挂命名卷（节点令牌、代码包缓存、venv、运行目录、heartbeat 心跳文件）
# - 不需要控制面的 .env、docker.sock 或数据库：只通过 HTTP 访问 api-server
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# git：爬虫依赖里的 git+ 地址
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 crawlo-agent \
    && mkdir -p /var/lib/crawlo-agent \
    && chown crawlo-agent:crawlo-agent /var/lib/crawlo-agent \
    && chmod 0750 /var/lib/crawlo-agent

WORKDIR /opt/crawlo-agent
# 代码归 root、对运行用户只读
COPY agent/crawlo_agent_v1.py /opt/crawlo-agent/crawlo_agent_v1.py

USER crawlo-agent

# 心跳文件超过 90 秒（心跳间隔 15 秒）未更新视为不健康
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import sys,time; sys.exit(0 if time.time()-float(open('/var/lib/crawlo-agent/heartbeat').read())<90 else 1)" || exit 1

CMD ["python", "crawlo_agent_v1.py", "--server", "http://api-server:18000", \
     "--state-dir", "/var/lib/crawlo-agent", \
     "--enroll-token-file", "/var/lib/crawlo-agent/enroll_token", "--insecure"]
