#!/usr/bin/env bash
# 构建 CrawloPilot 官方 runner 镜像（V3 P4）。只有维护者发布镜像时运行；Agent 不调用本脚本。
#
# 用法：
#   CRAWLO_VERSION=1.8.0 PYTHON=3.12 WITH_BROWSER=false ./docker/runner/build.sh
#   CRAWLO_VERSION=1.8.0 PYTHON=3.12 WITH_BROWSER=true  ./docker/runner/build.sh
#
# 生成标签：
#   crawlopilot/runner:<crawlo版本>-py<python小版本>[-browser]
# 与 Agent 的 runner_image() 选择规则一致（agent/crawlo_agent_v1.py）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CRAWLO_VERSION="${CRAWLO_VERSION:-1.8.0}"
PYTHON="${PYTHON:-3.12}"
WITH_BROWSER="${WITH_BROWSER:-false}"
PREFIX="${RUNNER_IMAGE_PREFIX:-crawlopilot/runner}"
DOCKER_BIN="${DOCKER_BIN:-docker}"

case "$WITH_BROWSER" in
  true|1|yes|TRUE) WITH_BROWSER="true" ;;
  *) WITH_BROWSER="false" ;;
esac

TAG="${PREFIX}:${CRAWLO_VERSION}-py${PYTHON}"
if [ "$WITH_BROWSER" = "true" ]; then
  TAG="${TAG}-browser"
fi

echo "构建 ${TAG}（CRAWLO_VERSION=${CRAWLO_VERSION}, PYTHON=${PYTHON}, WITH_BROWSER=${WITH_BROWSER}）"
"$DOCKER_BIN" build \
  --build-arg "CRAWLO_VERSION=${CRAWLO_VERSION}" \
  --build-arg "PYTHON=${PYTHON}" \
  --build-arg "WITH_BROWSER=${WITH_BROWSER}" \
  -t "${TAG}" \
  -f "${SCRIPT_DIR}/Dockerfile" \
  "${SCRIPT_DIR}"

echo "已构建 ${TAG}"
