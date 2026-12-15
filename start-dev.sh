#!/bin/bash

# CrawloPilot 快速启动脚本（优化版）
# 一键启动前后端服务
# 支持: 命令行参数、conda 环境检测、PID 管理、健康检查、环境选择

set -e

# 颜色
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

# 获取项目根目录
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

# 默认配置
MODE="start"
USE_CONDA=true
# 首次生成 .env 时使用的数据库：mysql（默认，读 .env.example）或 sqlite（--local）
DB_PROFILE="mysql"
# V3 P2：可选地以子进程起调度进程（后端改为 PROCESS_ROLE=api）与本机 Agent
WITH_SCHEDULER=false
WITH_LOCAL_AGENT=false
LOCAL_AGENT_DIR="${CRAWLO_LOCAL_AGENT_DIR:-$PROJECT_ROOT/.local-agent}"

# 解析参数
while [[ $# -gt 0 ]]; do
    case $1 in
        --stop|-s)   MODE="stop"; shift ;;
        --restart|-r) MODE="restart"; shift ;;
        --local|-l)  DB_PROFILE="sqlite"; shift ;;
        --remote|-p) DB_PROFILE="mysql"; shift ;;
        --no-conda)  USE_CONDA=false; shift ;;
        --with-scheduler)   WITH_SCHEDULER=true; shift ;;
        --with-local-agent) WITH_LOCAL_AGENT=true; shift ;;
        --help|-h)
            echo "用法: ./start-dev.sh [选项]"
            echo ""
            echo "选项:"
            echo "  -s, --stop      停止服务"
            echo "  -r, --restart   重启服务"
            echo "  -l, --local     首次生成 .env 时使用本机 SQLite（无需 MySQL）"
            echo "  -p, --remote    首次生成 .env 时使用 MySQL（.env.example 中的连接）[默认]"
            echo ""
            echo "  .env 已存在时不会被修改，以上两个选项只影响首次生成。"
            echo "  --no-conda      不使用 conda 虚拟环境"
            echo "  --with-scheduler    调度器与周期任务以独立子进程运行（后端 PROCESS_ROLE=api，调度进程 PROCESS_ROLE=scheduler）"
            echo "  --with-local-agent  起本机 Agent 子进程（状态目录 .local-agent/，可用 CRAWLO_LOCAL_AGENT_DIR 覆盖）；"
            echo "                      \"本地\"运行会交给它执行（仍需 .env 中 LOCAL_EXECUTOR_ENABLED=true，仅管理员）"
            echo "  不带这两个选项时行为不变：单个后端进程（PROCESS_ROLE=all）。--stop 会一并停止它们。"
            echo "  -h, --help      显示帮助"
            exit 0 ;;
        *) echo "未知参数: $1 (使用 -h 查看帮助)"; exit 1 ;;
    esac
done

# 日志目录
mkdir -p logs

# ====== 辅助函数 ======

stop_service() {
    local name=$1
    local port=$2
    local pidfile="logs/${name}.pid"
    if [ -f "$pidfile" ]; then
        local pid=$(cat "$pidfile")
        if kill -0 "$pid" 2>/dev/null; then
            # uvicorn --reload 是 supervisor + worker 双进程：只杀主进程会留下孤儿 worker
            # 继续持有监听端口。先 TERM 子进程与主进程，等待最多 5 秒，仍未退出再强制结束
            # （只针对 PID 文件里记录的本脚本启动的进程）。
            pkill -TERM -P "$pid" 2>/dev/null || true
            kill "$pid" 2>/dev/null || true
            for _ in 1 2 3 4 5; do
                kill -0 "$pid" 2>/dev/null || break
                sleep 1
            done
            if kill -0 "$pid" 2>/dev/null; then
                pkill -9 -P "$pid" 2>/dev/null || true
                kill -9 "$pid" 2>/dev/null || true
            fi
            echo -e "  ${YELLOW}已停止 $name (PID: $pid)${NC}"
        else
            echo -e "  ${YELLOW}$name 进程不存在 (PID: $pid)${NC}"
        fi
        rm -f "$pidfile"
    else
        echo -e "  ${YELLOW}$name PID 文件不存在${NC}"
    fi
    # 不按端口杀进程（可能误杀别的服务）；只提示
    if [ -n "$port" ] && check_port "$port"; then
        echo -e "  ${YELLOW}端口 $port 仍被占用（PID: $(lsof -ti:"$port" | tr '\n' ' ')），请确认后手动处理${NC}"
    fi
}

check_port() {
    local port=$1
    if lsof -ti:"$port" >/dev/null 2>&1; then
        return 0  # 端口被占用
    else
        return 1  # 端口空闲
    fi
}

wait_for_service() {
    local url=$1
    local name=$2
    local max_attempts=${3:-15}
    echo -n "  等待 $name 就绪..."
    for i in $(seq 1 "$max_attempts"); do
        if curl -sf "$url" >/dev/null 2>&1; then
            echo -e " ${GREEN}OK${NC}"
            return 0
        fi
        sleep 1
        echo -n "."
    done
    echo -e " ${RED}超时${NC}"
    return 1
}

activate_conda() {
    if [ "$USE_CONDA" = true ]; then
        local conda_sh=""
        # 查找 conda
        for candidate in \
            "$HOME/software/miniconda3/etc/profile.d/conda.sh" \
            "$HOME/miniconda3/etc/profile.d/conda.sh" \
            "$HOME/anaconda3/etc/profile.d/conda.sh" \
            "/opt/miniconda3/etc/profile.d/conda.sh"; do
            if [ -f "$candidate" ]; then
                conda_sh="$candidate"
                break
            fi
        done

        if [ -n "$conda_sh" ]; then
            # shellcheck disable=SC1090
            source "$conda_sh"
            conda activate crawlo_pilot 2>/dev/null && \
                echo -e "  ${GREEN}conda: crawlo_pilot${NC}" || \
                echo -e "  ${YELLOW}conda: crawlo_pilot 未找到，使用系统 Python${NC}"
        else
            echo -e "  ${YELLOW}conda 未找到，使用系统 Python${NC}"
        fi
    fi
}

setup_env() {
    if [ -f .env ]; then
        if [ "$DB_PROFILE" = "sqlite" ]; then
            echo -e "  ${YELLOW}.env 已存在，--local 不生效（如需 SQLite，请在 .env 中设置 DATABASE_TYPE=sqlite）${NC}"
        fi
        return
    fi
    echo "  创建 .env（来源: .env.example，数据库: ${DB_PROFILE}）..."
    cp .env.example .env
    # 首次生成时填入随机密钥与初始管理员口令（只写入 .env，不打印）；本地开发打开 DEBUG
    python3 - "$DB_PROFILE" <<'PYEOF'
import re, secrets, sys
profile = sys.argv[1]
path = ".env"
text = open(path, encoding="utf-8").read()

def set_var(text, key, value):
    # 优先替换未注释的同名项，其次是被注释掉的示例行，都没有则追加
    line = f"{key}={value}"
    for pattern in (rf"^{key}=.*$", rf"^#\s*{key}=.*$"):
        regex = re.compile(pattern, re.M)
        if regex.search(text):
            return regex.sub(lambda _m: line, text, count=1)
    return text.rstrip("\n") + f"\n{line}\n"

for key in ("JWT_SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY"):
    text = set_var(text, key, secrets.token_urlsafe(48))
text = set_var(text, "INITIAL_ADMIN_PASSWORD", secrets.token_urlsafe(12))
text = set_var(text, "DEBUG", "true")
if profile == "sqlite":
    text = set_var(text, "DATABASE_TYPE", "sqlite")
open(path, "w", encoding="utf-8").write(text)
PYEOF
    echo -e "  ${GREEN}已生成随机密钥；初始管理员口令见 .env 中的 INITIAL_ADMIN_PASSWORD${NC}"
}

# ====== 命令处理 ======

case "$MODE" in
    stop)
        echo -e "${CYAN}=========================================${NC}"
        echo -e "${CYAN}  CrawloPilot 停止服务${NC}"
        echo -e "${CYAN}=========================================${NC}"
        stop_service backend 18000
        stop_service frontend 3000
        [ -f logs/scheduler.pid ] && stop_service scheduler
        [ -f logs/local-agent.pid ] && stop_service local-agent
        echo -e "${GREEN}  全部停止${NC}"
        exit 0
        ;;
    restart)
        echo -e "${CYAN}=========================================${NC}"
        echo -e "${CYAN}  CrawloPilot 重启服务${NC}"
        echo -e "${CYAN}=========================================${NC}"
        stop_service backend 18000
        stop_service frontend 3000
        [ -f logs/scheduler.pid ] && stop_service scheduler
        [ -f logs/local-agent.pid ] && stop_service local-agent
        echo ""
        # 继续启动流程
        ;;
esac

# ====== 启动流程 ======

echo -e "${CYAN}=========================================${NC}"
echo -e "${CYAN}  CrawloPilot 快速启动${NC}"
echo -e "${CYAN}=========================================${NC}"
echo ""

# 1. 环境检查
echo -e "${BLUE}[1/7]${NC} 检查环境..."
setup_env
activate_conda

# 2. 检查依赖
echo -e "${BLUE}[2/7]${NC} 检查后端依赖..."
cd backend
if [ "$USE_CONDA" = true ]; then
    PIP_BIN=pip
else
    PIP_BIN=pip3
fi
if ! "$PIP_BIN" install -r requirements.txt -q; then
    echo -e "  ${RED}后端依赖安装失败（见上方输出）${NC}"
    exit 1
fi
echo -e "${GREEN}  ✓ 后端依赖就绪${NC}"

# 3. 前端依赖
echo -e "${BLUE}[3/7]${NC} 检查前端依赖..."
cd ../frontend
if [ ! -d "node_modules" ]; then
    echo "  安装前端依赖..."
    npm ci
fi
echo -e "${GREEN}  ✓ 前端依赖就绪${NC}"

# 4. 数据库初始化
echo -e "${BLUE}[4/7]${NC} 初始化数据库..."
cd ../backend
# scripts/migrate.py：alembic upgrade head（停在旧迁移链上的存量库先对比补齐、再改记到新基线），
# 然后幂等运行 init_db.py。任何一步失败都直接退出，不再吞掉错误。
if ! python scripts/migrate.py; then
    echo -e "  ${RED}✗ 数据库迁移 / 初始化失败（见上方输出）${NC}"
    exit 1
fi
echo -e "${GREEN}  ✓ 数据库就绪${NC}"

# 5. 清理旧进程
echo -e "${BLUE}[5/7]${NC} 检查端口..."
cd "$PROJECT_ROOT"
# 只停止本脚本上次启动并记录在 PID 文件里的进程；不按端口 kill，避免误杀其他服务
[ -f logs/backend.pid ] && stop_service backend
[ -f logs/frontend.pid ] && stop_service frontend
[ -f logs/scheduler.pid ] && stop_service scheduler
[ -f logs/local-agent.pid ] && stop_service local-agent
for port in 18000 3000; do
    if check_port "$port"; then
        echo -e "  ${RED}✗ 端口 $port 被其他进程占用（PID: $(lsof -ti:"$port" | tr '\n' ' ')），请先手动停止${NC}"
        exit 1
    fi
done
cd backend
echo -e "${GREEN}  ✓ 端口空闲${NC}"

# 6. 启动后端
echo -e "${BLUE}[6/7]${NC} 启动后端服务..."
# 使用 nohup 启动，确保 conda 环境继承
PYTHON_BIN=$(which python)
BACKEND_ROLE=all
if [ "$WITH_SCHEDULER" = true ]; then
    # .env 以 override 方式加载（会覆盖这里设置的环境变量），因此 .env 里不能写 PROCESS_ROLE
    if grep -qE '^[[:space:]]*PROCESS_ROLE=' "$PROJECT_ROOT/.env"; then
        echo -e "  ${RED}✗ --with-scheduler 需要 .env 中不设置 PROCESS_ROLE（它会覆盖子进程的角色），请注释掉后重试${NC}"
        exit 1
    fi
    BACKEND_ROLE=api
fi
# watchfiles 返回绝对路径，reload-exclude 必须用绝对路径才能匹配（uvicorn 0.27）
RELOAD_EXCLUDE_UPLOADS="$(pwd)/uploads"
PROCESS_ROLE="$BACKEND_ROLE" nohup "$PYTHON_BIN" -m uvicorn app.main:app \
    --host 0.0.0.0 \
    --port 18000 \
    --reload \
    --reload-dir app \
    --reload-exclude "$RELOAD_EXCLUDE_UPLOADS" \
    > ../logs/backend.log 2>&1 &
BACKEND_PID=$!
echo $BACKEND_PID > ../logs/backend.pid

# 等待后端就绪
if wait_for_service "http://localhost:18000/readyz" "后端" 20; then
    echo -e "${GREEN}  ✓ 后端已启动 (PID: $BACKEND_PID, PROCESS_ROLE=$BACKEND_ROLE)${NC}"
else
    echo -e "${RED}  ✗ 后端启动失败（或迁移版本不是代码的 head），查看日志: tail -f logs/backend.log${NC}"
    exit 1
fi

# 6a. 调度进程（可选）
if [ "$WITH_SCHEDULER" = true ]; then
    echo "  启动调度进程..."
    PROCESS_ROLE=scheduler SCHEDULER_HEARTBEAT_FILE="$PROJECT_ROOT/logs/scheduler.heartbeat" \
        nohup "$PYTHON_BIN" -m app.worker > ../logs/scheduler.log 2>&1 &
    SCHEDULER_PID=$!
    echo $SCHEDULER_PID > ../logs/scheduler.pid
    sleep 2
    if kill -0 "$SCHEDULER_PID" 2>/dev/null; then
        echo -e "${GREEN}  ✓ 调度进程已启动 (PID: $SCHEDULER_PID)${NC}"
    else
        echo -e "${RED}  ✗ 调度进程启动失败，查看日志: tail -f logs/scheduler.log${NC}"
        exit 1
    fi
fi

# 6b. 本机 Agent（可选）
if [ "$WITH_LOCAL_AGENT" = true ]; then
    echo "  启动本机 Agent（状态目录: $LOCAL_AGENT_DIR）..."
    if ! grep -qiE '^[[:space:]]*LOCAL_EXECUTOR_ENABLED=(1|true|yes|on)[[:space:]]*$' "$PROJECT_ROOT/.env"; then
        echo -e "  ${YELLOW}⚠ .env 中 LOCAL_EXECUTOR_ENABLED 未开启：\"本地\"运行仍会被拒绝（可显式选择本机服务器作为目标）${NC}"
    fi
    mkdir -p "$LOCAL_AGENT_DIR"
    chmod 700 "$LOCAL_AGENT_DIR"
    # 幂等：确保有本机服务器；未注册时写注册令牌（已注册时不写）
    if ! "$PYTHON_BIN" scripts/setup_local_agent.py --token-file "$LOCAL_AGENT_DIR/enroll_token"; then
        echo -e "  ${RED}✗ 准备本机服务器失败（见上方输出）${NC}"
        exit 1
    fi
    # 回环地址的 http 不需要 --insecure
    nohup "$PYTHON_BIN" ../agent/crawlo_agent_v1.py --server http://127.0.0.1:18000 \
        --state-dir "$LOCAL_AGENT_DIR" --enroll-token-file "$LOCAL_AGENT_DIR/enroll_token" \
        > ../logs/local-agent.log 2>&1 &
    AGENT_PID=$!
    echo $AGENT_PID > ../logs/local-agent.pid
    sleep 3
    if kill -0 "$AGENT_PID" 2>/dev/null; then
        echo -e "${GREEN}  ✓ 本机 Agent 已启动 (PID: $AGENT_PID)${NC}"
    else
        echo -e "${RED}  ✗ 本机 Agent 启动失败，查看日志: tail -f logs/local-agent.log${NC}"
        echo -e "  ${YELLOW}（状态目录丢失但服务器已注册时：python scripts/setup_local_agent.py --token-file $LOCAL_AGENT_DIR/enroll_token --reenroll）${NC}"
        exit 1
    fi
fi

# 7. 启动前端
echo -e "${BLUE}[7/7]${NC} 启动前端服务..."
cd ../frontend
nohup npm run dev \
    > ../logs/frontend.log 2>&1 &
FRONTEND_PID=$!
echo $FRONTEND_PID > ../logs/frontend.pid

# 等待前端就绪
if wait_for_service "http://localhost:3000" "前端" 15; then
    echo -e "${GREEN}  ✓ 前端已启动 (PID: $FRONTEND_PID)${NC}"
else
    echo -e "${YELLOW}  ⚠ 前端可能仍在编译中${NC}"
fi

# 完成
echo ""
echo -e "${CYAN}=========================================${NC}"
echo -e "${GREEN}  启动完成！${NC}"
echo -e "${CYAN}=========================================${NC}"
echo ""
echo -e "${GREEN}访问地址:${NC}"
echo -e "  ${CYAN}前端界面:${NC} http://localhost:3000"
echo -e "  ${CYAN}API 文档:${NC} http://localhost:18000/docs"
echo -e "  ${CYAN}健康检查:${NC} http://localhost:18000/readyz（存活 /livez，兼容 /health）"
echo ""
echo -e "${GREEN}日志:${NC}"
echo -e "  ${CYAN}tail -f logs/backend.log${NC}"
echo -e "  ${CYAN}tail -f logs/frontend.log${NC}"
[ "$WITH_SCHEDULER" = true ] && echo -e "  ${CYAN}tail -f logs/scheduler.log${NC}"
[ "$WITH_LOCAL_AGENT" = true ] && echo -e "  ${CYAN}tail -f logs/local-agent.log${NC}"
echo ""
echo -e "${GREEN}停止服务:${NC}"
echo -e "  ${CYAN}./start-dev.sh --stop${NC}"
echo ""
