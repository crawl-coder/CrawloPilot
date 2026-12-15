# CrawloPilot 官方 runner 镜像（V3 P4，计划 5.4）
#
# 标签约定（docker/runner/build.sh 生成）：
#   crawlopilot/runner:<crawlo版本>-py<python小版本>            基础变体
#   crawlopilot/runner:<crawlo版本>-py<python小版本>-browser    浏览器变体（render + stealth + Chromium）
#
# 镜像内容：
#   - /opt/venv 虚拟环境（VIRTUAL_ENV/PATH 已配置），安装 crawlo[cli][==CRAWLO_VERSION]
#   - 非 root 用户 crawlo（uid/gid 10001），默认 WORKDIR /work
#   - 浏览器变体额外安装 playwright / camoufox / DrissionPage / cloakbrowser 与 Chromium、系统库
#
# 代码不进镜像：Agent 把代码包解到宿主 artifacts 的运行目录，只读挂载到容器 /app；
# 依赖层镜像 crawlopilot/env:<env_key> 由 Agent 以本镜像为 FROM 构建。

ARG PYTHON=3.12
ARG CRAWLO_VERSION=
ARG WITH_BROWSER=false

FROM python:${PYTHON}-slim

ARG PYTHON
ARG CRAWLO_VERSION
ARG WITH_BROWSER

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

# 非 root 运行用户（与 Agent 映射的 --user uid:gid 配合时仍为非 root）
RUN groupadd --gid 10001 crawlo \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash crawlo

RUN python -m venv /opt/venv

# 官方 runner 只安装 crawlo（含 cli extra）；项目 requirements 在依赖层镜像中安装
RUN if [ -n "$CRAWLO_VERSION" ]; then \
        pip install --no-cache-dir --disable-pip-version-check "crawlo[cli]==${CRAWLO_VERSION}"; \
    else \
        pip install --no-cache-dir --disable-pip-version-check "crawlo[cli]"; \
    fi

# 浏览器变体：系统库 + render/stealth extras + Chromium
RUN if [ "$WITH_BROWSER" = "true" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends \
            libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
            libdbus-1-3 libxkbcommon0 libatspi2.0-0 libxcomposite1 libxdamage1 \
            libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 libcairo2 libasound2 \
            libx11-6 libx11-xcb1 libxcb1 libxext6 libxi6 libxtst6 fonts-liberation \
        && rm -rf /var/lib/apt/lists/* \
        && if [ -n "$CRAWLO_VERSION" ]; then \
               pip install --no-cache-dir --disable-pip-version-check "crawlo[render,stealth]==${CRAWLO_VERSION}"; \
           else \
               pip install --no-cache-dir --disable-pip-version-check "crawlo[render,stealth]"; \
           fi \
        && python -m playwright install chromium \
        && chmod -R a+rX /ms-playwright; \
    fi

WORKDIR /work
USER crawlo

CMD ["python", "-m", "crawlo.cli", "--help"]
