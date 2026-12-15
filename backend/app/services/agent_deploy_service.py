"""
Agent v1 安装 / 升级 / 诊断（管理通道后台作业，计划 6.4；修 N7、N8、N9、N10）

P1 及之前：经服务器下的 SSH 节点，把旧 ``agent/crawlo_agent.py`` 以 root 跑在 systemd 里，令牌明文写在
``ExecStart`` 命令行；部署在 async 路由里同步执行（每台最多 90 s，整个 API 被卡住）；重新部署不重启服务。

V3 P2：
- 作业表 ``server_job``：路由只写库排队并立即返回作业 ID（N7），由 scheduler / all 角色进程领取后在线程中执行
  （services/job_queue.py；api 角色不执行；陈旧 running / pending 自动置为 failed）；
- 只用 ``server_access``（SSH 管理通道）连接；首次连接记录主机指纹，之后指纹不符直接失败；
- 安装：生成一次性注册令牌 → 上传 ``agent/crawlo_agent_v1.py`` 与安装脚本 → 远端以 root（或 ``sudo -n``）执行
  安装脚本：建专用用户 ``crawlo-agent``、令牌文件 0600、写 systemd unit（``KillMode=process``，命令行不含令牌）
  → ``systemctl restart`` → 等待 Agent hello（N9、N10：校验 Python ≥ 3.10 与 systemd）；
- 升级：上传新文件后 ``systemctl restart``（N8），等待新的 hello；
- 诊断：采集服务状态、最近日志、Python 版本、到控制面的连通性；
- 一行安装命令（无 SSH 场景）：``curl .../agent-install/install.sh | sudo env CRAWLO_ENROLL_TOKEN=... sh -s -- --server URL``，
  与 SSH 作业执行同一个安装脚本。

安装脚本与 unit 是与 Agent 客户端（``agent/crawlo_agent_v1.py``）的衔接点：
``crawlo_agent_v1.py --server <URL> --state-dir /var/lib/crawlo-agent --enroll-token-file /var/lib/crawlo-agent/enroll_token``。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Dict, Optional

from app.core.config import settings
from app.core.time_utils import cn_now

logger = logging.getLogger(__name__)

# 仓库根目录：backend/app/services/agent_deploy_service.py -> parents[3]
_REPO_ROOT = Path(__file__).resolve().parents[3]
# Agent v1 客户端（另一组产出；合并前不存在时作业失败并提示）
AGENT_V1_SCRIPT = _REPO_ROOT / "agent" / "crawlo_agent_v1.py"

AGENT_USER = "crawlo-agent"
REMOTE_DIR = "/opt/crawlo-agent"
REMOTE_AGENT_PATH = f"{REMOTE_DIR}/crawlo_agent_v1.py"
STATE_DIR = "/var/lib/crawlo-agent"
ENROLL_TOKEN_FILE = f"{STATE_DIR}/enroll_token"
SERVICE_NAME = "crawlo-agent-v1"
LEGACY_SERVICE_NAME = "crawlo-agent"  # 旧 Agent（0.2.x）的 systemd 服务名
MIN_PYTHON = (3, 10)
JOB_TYPES = ("install", "upgrade", "diagnose")
JOB_LOG_MAX_CHARS = 64 * 1024

_URL_RE = re.compile(r"^https?://[A-Za-z0-9._~:/\-\[\]%]+$")
_VERSION_RE = re.compile(r"""^AGENT_VERSION\s*=\s*["']([^"']+)["']""", re.M)


class DeployError(Exception):
    """作业失败（消息写入作业摘要）"""


# ==================== 脚本与 unit ====================

def normalize_server_url(url: Optional[str]) -> str:
    url = (url or "").strip().rstrip("/")
    if not url or not _URL_RE.match(url):
        raise ValueError("控制面地址 server_url 不合法（形如 https://pilot.example.com）")
    return url


def agent_script_info() -> Optional[Dict[str, str]]:
    """Agent v1 客户端文件：{"path", "sha256", "version", "size"}；文件不存在返回 None"""
    path = Path(AGENT_V1_SCRIPT)
    if not path.is_file():
        return None
    data = path.read_bytes()
    m = _VERSION_RE.search(data.decode("utf-8", errors="replace"))
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(),
            "version": m.group(1) if m else None, "size": str(len(data))}


def render_unit(server_url: str, python: str = "${PY}") -> str:
    """systemd unit。``python`` 默认留给安装脚本展开（远端实际的 python3 路径）；命令行不含任何令牌。"""
    server_url = normalize_server_url(server_url)
    return f"""[Unit]
Description=CrawloPilot Agent v1
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={AGENT_USER}
Group={AGENT_USER}
WorkingDirectory={STATE_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart={python} {REMOTE_AGENT_PATH} --server {server_url} --state-dir {STATE_DIR} --enroll-token-file {ENROLL_TOKEN_FILE}
Restart=always
RestartSec=5
# 任务进程是独立进程组、输出直接写文件：只杀守护进程本身，升级 / 重启不影响运行中的任务（计划 5.3）
KillMode=process
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=multi-user.target
"""


def install_script_url(server_url: str) -> str:
    return f"{normalize_server_url(server_url)}{settings.API_PREFIX}/agent-install/install.sh"


def agent_download_url(server_url: str) -> str:
    return f"{normalize_server_url(server_url)}{settings.API_PREFIX}/agent-install/crawlo_agent_v1.py"


def render_install_script(server_url: Optional[str] = None) -> str:
    """POSIX sh 安装脚本（一行安装命令与 SSH 作业共用）。

    参数：--server URL（必填，或渲染时给出默认值）、--agent-file PATH（不给则从控制面下载并校验 SHA-256）、
    --enroll-token-file PATH（或环境变量 CRAWLO_ENROLL_TOKEN；--upgrade 时不需要）、--upgrade、--stop-legacy、
    --python PATH。必须以 root 执行。"""
    info = agent_script_info()
    sha = info["sha256"] if info else ""
    default_url = normalize_server_url(server_url) if server_url else ""
    unit = render_unit("https://SERVER.invalid").replace("https://SERVER.invalid", "${SERVER_URL}")
    return f"""#!/bin/sh
# CrawloPilot Agent v1 安装脚本（由控制面生成；不含任何令牌）
set -eu
SERVER_URL="{default_url}"
AGENT_SHA256="{sha}"
AGENT_FILE=""
TOKEN_FILE=""
UPGRADE=0
STOP_LEGACY=0
PY="${{PYTHON:-}}"
fail() {{ echo "[crawlo-agent] 失败: $*" >&2; exit 1; }}
while [ $# -gt 0 ]; do
  case "$1" in
    --server) SERVER_URL="$2"; shift 2 ;;
    --agent-file) AGENT_FILE="$2"; shift 2 ;;
    --enroll-token-file) TOKEN_FILE="$2"; shift 2 ;;
    --python) PY="$2"; shift 2 ;;
    --upgrade) UPGRADE=1; shift ;;
    --stop-legacy) STOP_LEGACY=1; shift ;;
    *) fail "未知参数 $1" ;;
  esac
done
SERVER_URL="${{SERVER_URL%/}}"
case "$SERVER_URL" in http://*|https://*) ;; *) fail "缺少 --server（控制面地址）" ;; esac
[ "$(id -u)" = "0" ] || fail "需要 root 权限（sudo）"
command -v systemctl >/dev/null 2>&1 || fail "需要 systemd"
[ -n "$PY" ] || PY="$(command -v python3 || true)"
[ -n "$PY" ] || fail "找不到 python3"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= {MIN_PYTHON!r} else 1)' \\
  || fail "需要 Python >= {MIN_PYTHON[0]}.{MIN_PYTHON[1]}（当前 $("$PY" -V 2>&1)）"
echo "[crawlo-agent] Python: $("$PY" -V 2>&1) ($PY)"

if ! id {AGENT_USER} >/dev/null 2>&1; then
  NOLOGIN="$(command -v nologin || echo /usr/sbin/nologin)"
  if command -v useradd >/dev/null 2>&1; then
    useradd --system --home-dir {STATE_DIR} --no-create-home --shell "$NOLOGIN" {AGENT_USER}
  else
    adduser -S -D -H -h {STATE_DIR} -s "$NOLOGIN" {AGENT_USER}
  fi
  echo "[crawlo-agent] 已创建用户 {AGENT_USER}"
fi
install -d -m 0755 -o root -g root {REMOTE_DIR}
install -d -m 0700 -o {AGENT_USER} -g {AGENT_USER} {STATE_DIR}

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [ -z "$AGENT_FILE" ]; then
  AGENT_FILE="$TMP/crawlo_agent_v1.py"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$SERVER_URL{settings.API_PREFIX}/agent-install/crawlo_agent_v1.py" -o "$AGENT_FILE"
  else
    wget -q -O "$AGENT_FILE" "$SERVER_URL{settings.API_PREFIX}/agent-install/crawlo_agent_v1.py"
  fi
fi
if [ -n "$AGENT_SHA256" ]; then
  if command -v sha256sum >/dev/null 2>&1; then GOT="$(sha256sum "$AGENT_FILE" | cut -d' ' -f1)";
  else GOT="$(shasum -a 256 "$AGENT_FILE" | cut -d' ' -f1)"; fi
  [ "$GOT" = "$AGENT_SHA256" ] || fail "Agent 文件 SHA-256 不符（期望 $AGENT_SHA256，实际 $GOT）"
fi
install -m 0755 -o root -g root "$AGENT_FILE" {REMOTE_AGENT_PATH}

if [ "$UPGRADE" = "0" ]; then
  umask 077
  if [ -n "$TOKEN_FILE" ]; then
    install -m 0600 -o {AGENT_USER} -g {AGENT_USER} "$TOKEN_FILE" {ENROLL_TOKEN_FILE}
  elif [ -n "${{CRAWLO_ENROLL_TOKEN:-}}" ]; then
    printf '%s' "$CRAWLO_ENROLL_TOKEN" > {ENROLL_TOKEN_FILE}
    chown {AGENT_USER}:{AGENT_USER} {ENROLL_TOKEN_FILE}
    chmod 0600 {ENROLL_TOKEN_FILE}
  else
    fail "缺少注册令牌（--enroll-token-file 或环境变量 CRAWLO_ENROLL_TOKEN）"
  fi
fi

cat > /etc/systemd/system/{SERVICE_NAME}.service <<UNIT_EOF
{unit}UNIT_EOF
chmod 0644 /etc/systemd/system/{SERVICE_NAME}.service
systemctl daemon-reload
systemctl enable {SERVICE_NAME} >/dev/null 2>&1 || true
# 安装与升级都用 restart：已在运行的旧进程被替换（N8）；KillMode=process 不影响运行中的任务
systemctl restart {SERVICE_NAME}
if [ "$STOP_LEGACY" = "1" ]; then
  systemctl disable --now {LEGACY_SERVICE_NAME} >/dev/null 2>&1 || true
  echo "[crawlo-agent] 已停用旧 Agent 服务 {LEGACY_SERVICE_NAME}"
fi
systemctl is-active --quiet {SERVICE_NAME} || fail "服务未能启动：journalctl -u {SERVICE_NAME} -n 50"
echo "[crawlo-agent] 完成：{SERVICE_NAME} 已启动"
"""


def one_line_command(server_url: str, enroll_token: str) -> str:
    """无 SSH 场景的一行安装命令（令牌经环境变量交给安装脚本，写入 0600 文件，不进 unit / 命令行参数）"""
    url = normalize_server_url(server_url)
    return (f"curl -fsSL '{install_script_url(url)}' | "
            f"sudo env CRAWLO_ENROLL_TOKEN='{enroll_token}' sh -s -- --server '{url}'")


# ==================== SSH（测试里替换 ssh_connect） ====================

class SshSession:
    """管理通道的最小封装：执行命令、上传字节、主机指纹。基于 ssh_executor.SshConnection（TOFU known_hosts）。"""

    def __init__(self, host: str, port: int, user: str, password: Optional[str], key: Optional[str]):
        from app.services.ssh_executor import SshConnection
        self._conn = SshConnection(host=host, port=port, user=user, password=password, key=key)
        self._client = self._conn.connect()
        self.user = user

    def host_key_fingerprint(self) -> Optional[str]:
        transport = self._client.get_transport()
        key = transport.get_remote_server_key() if transport else None
        return fingerprint_of(key.asbytes()) if key is not None else None

    def run(self, command: str, timeout: int = 300):
        return self._conn.exec_command(command, timeout=timeout, get_pty=False)

    def put_bytes(self, data: bytes, remote_path: str, mode: int = 0o600) -> None:
        import io
        sftp = self._client.open_sftp()
        try:
            sftp.putfo(io.BytesIO(data), remote_path)
            sftp.chmod(remote_path, mode)
        finally:
            sftp.close()

    def close(self) -> None:
        self._conn.close()


def fingerprint_of(key_bytes: bytes) -> str:
    """OpenSSH 风格的 SHA256 指纹：SHA256:<base64 无填充>"""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key_bytes).digest()).decode("ascii").rstrip("=")


def ssh_connect(access, server) -> SshSession:
    from app.core.crypto import decrypt_or_plain
    secret = decrypt_or_plain(access.secret_enc) if access.secret_enc else None
    return SshSession(
        host=access.host or server.host,
        port=access.port or 22,
        user=access.user or "root",
        password=secret if access.auth_type == "password" else None,
        key=secret if access.auth_type == "key" else None,
    )


# ==================== 作业 ====================



class _JobLog:
    def __init__(self, db, job):
        self.db, self.job = db, job

    def __call__(self, line: str) -> None:
        stamp = cn_now().strftime("%H:%M:%S")
        text = (self.job.log or "") + f"[{stamp}] {line.rstrip()}\n"
        if len(text) > JOB_LOG_MAX_CHARS:
            text = "...（前面的日志已截断）\n" + text[-JOB_LOG_MAX_CHARS:]
        self.job.log = text
        self.db.commit()


def create_job(db, server, job_type: str, params: dict, created_by: Optional[int]):
    from app.models import ServerJob
    if job_type not in JOB_TYPES:
        raise ValueError(f"未知的作业类型：{job_type}")
    # 先回收该服务器的陈旧作业（执行进程中断留下的 running / 长期无人领取的 pending），避免服务器永久卡死
    from app.services import job_queue
    try:
        job_queue.recover_stale(db, "server", scope_id=server.id)
    except Exception as e:  # pragma: no cover
        db.rollback()
        logger.warning(f"回收服务器 {server.id} 的陈旧作业失败: {e}")
    running = db.query(ServerJob).filter(ServerJob.server_id == server.id,
                                         ServerJob.status.in_(("pending", "running"))).first()
    if running is not None:
        raise ValueError(f"该服务器已有进行中的作业 #{running.id}（{running.type}），请等待其结束")
    job = ServerJob(server_id=server.id, type=job_type, status="pending", params=params or {},
                    created_by=created_by, created_at=cn_now())
    db.add(job)
    db.flush()
    return job


def start_job(job_id: int) -> None:
    """提交作业（路由已提交作业行后调用）：api 角色只排队，scheduler / all 角色领取执行（services/job_queue.py）"""
    from app.services import job_queue
    job_queue.submit("server", job_id)


def wait_job(job_id: int, timeout: float = 30) -> bool:
    from app.services import job_queue
    return job_queue.wait("server", job_id, timeout)


def run_job(job_id: int) -> None:
    """同步领取并执行一个作业（条件 UPDATE 领取，已被领取 / 不再 pending 时直接返回）"""
    from app.core.database import SessionLocal
    from app.services import job_queue
    db = SessionLocal()
    try:
        if job_queue.claim(db, "server", job_id):
            execute_claimed(db, job_id)
    finally:
        db.close()


def execute_claimed(db, job_id: int) -> None:
    """执行已领取（status=running）的作业，写最终状态。由 job_queue 在工作线程中调用。"""
    from app.models import ServerJob
    job = db.get(ServerJob, job_id)
    if job is None or job.status != "running":
        return
    log = _JobLog(db, job)
    try:
        message = _execute(db, job, log)
        job.status, job.message = "succeeded", message
        log(f"成功：{message}")
    except DeployError as e:
        db.rollback()
        job.status, job.message = "failed", str(e)[:500]
        log(f"失败：{e}")
    except Exception as e:  # noqa: BLE001  作业不应让线程静默崩溃
        logger.exception(f"服务器作业 #{job_id} 异常")
        db.rollback()
        job.status, job.message = "failed", f"异常：{str(e)[:400]}"
        log(f"异常：{e}")
    job.finished_at = cn_now()
    db.commit()


def _display_path(path) -> str:
    try:
        return str(Path(path).relative_to(_REPO_ROOT))
    except ValueError:
        return str(path)


def _execute(db, job, log) -> str:
    from app.models import Server, ServerAccess
    server = db.get(Server, job.server_id)
    if server is None:
        raise DeployError("服务器已删除")
    access = db.query(ServerAccess).filter(ServerAccess.server_id == server.id).first()
    if access is None:
        raise DeployError("该服务器没有配置管理通道（SSH），请先在服务器详情里配置，或使用一行安装命令")
    params = job.params or {}
    server_url = params.get("server_url")
    if job.type != "diagnose":
        info = agent_script_info()
        if info is None:
            raise DeployError(f"控制面缺少 Agent v1 客户端文件 {_display_path(AGENT_V1_SCRIPT)}（Agent v1 客户端尚未合并？）")
        if job.type == "upgrade" and not server.token_hash:
            raise DeployError("该服务器还没有注册过 Agent v1，请先执行安装")
        log(f"Agent v1 文件：版本 {info['version'] or '未知'}，SHA-256 {info['sha256'][:16]}…")
    target = f"{access.user or 'root'}@{access.host or server.host}:{access.port or 22}"
    log(f"连接管理通道 {target}")
    try:
        ssh = ssh_connect(access, server)
    except Exception as e:
        raise DeployError(f"SSH 连接失败：{e}")
    try:
        fp = ssh.host_key_fingerprint()
        if fp:
            if access.host_key_fingerprint and access.host_key_fingerprint != fp:
                raise DeployError(f"主机指纹不符（记录 {access.host_key_fingerprint}，实际 {fp}），已中止")
            if not access.host_key_fingerprint:
                access.host_key_fingerprint = fp
                db.commit()
                log(f"首次连接，记录主机指纹 {fp}")
        sudo = "" if (access.user or "root") == "root" else "sudo -n "
        if job.type == "diagnose":
            return _diagnose(ssh, sudo, server_url, log)
        return _install_or_upgrade(db, server, ssh, sudo, server_url, job.type == "upgrade",
                                   bool(params.get("stop_legacy")), log)
    finally:
        try:
            ssh.close()
        except Exception:
            pass


def _run(ssh, cmd: str, log, timeout: int = 300, check: bool = True):
    out, err, code = ssh.run(cmd, timeout=timeout)
    for line in ((out or "") + ("\n" + err if err else "")).strip().splitlines()[-200:]:
        log(f"  | {line}")
    if check and code != 0:
        raise DeployError(f"远端命令失败（退出码 {code}）")
    return out, err, code


def _install_or_upgrade(db, server, ssh, sudo, server_url, upgrade, stop_legacy, log) -> str:
    from app.services.agent_v1 import issue_enroll_token
    info = agent_script_info()
    tmp = f"/tmp/crawlo-agent-{uuid.uuid4().hex[:12]}"
    _run(ssh, f"mkdir -m 700 {tmp}", log)
    try:
        ssh.put_bytes(Path(info["path"]).read_bytes(), f"{tmp}/crawlo_agent_v1.py", 0o644)
        ssh.put_bytes(render_install_script(server_url).encode("utf-8"), f"{tmp}/install.sh", 0o700)
        args = f"--server '{server_url}' --agent-file {tmp}/crawlo_agent_v1.py"
        if upgrade:
            args += " --upgrade"
        else:
            token, expires = issue_enroll_token(db, server)
            db.commit()
            ssh.put_bytes(token.encode("ascii"), f"{tmp}/enroll_token", 0o600)
            args += f" --enroll-token-file {tmp}/enroll_token"
            log(f"已生成注册令牌（有效期至 {expires.isoformat()}），以 0600 文件上传")
        if stop_legacy:
            args += " --stop-legacy"
        before_boot = server.boot_id
        if upgrade:
            server.agent_state = "upgrading"
            db.commit()
        log(f"执行安装脚本（{'升级' if upgrade else '安装'}）")
        _run(ssh, f"{sudo}sh {tmp}/install.sh {args}", log, timeout=600)
    finally:
        _run(ssh, f"{sudo}rm -rf {tmp}", log, check=False)
    return _wait_hello(db, server.id, before_boot, info.get("version"), log)


def _wait_hello(db, server_id: int, before_boot: Optional[str], version: Optional[str], log) -> str:
    from app.models import Server
    wait = max(0, int(settings.AGENT_INSTALL_HELLO_WAIT_SECONDS))
    log(f"等待 Agent hello（最长 {wait}s）")
    deadline = time.monotonic() + wait
    while True:
        db.expire_all()
        server = db.get(Server, server_id)
        if server and server.boot_id and server.boot_id != before_boot and server.agent_state in ("online", "incompatible"):
            if server.agent_state == "incompatible":
                raise DeployError(f"Agent 已启动但版本 {server.agent_version} 低于控制面最低要求")
            return f"Agent 已上线（版本 {server.agent_version or version or '未知'}）"
        if time.monotonic() >= deadline:
            raise DeployError(f"服务已启动，但 {wait}s 内没有收到 hello：请执行诊断，或在服务器上查看 "
                              f"journalctl -u {SERVICE_NAME}")
        time.sleep(min(2.0, max(0.05, deadline - time.monotonic())))


def _diagnose(ssh, sudo, server_url, log) -> str:
    checks = [
        ("服务状态", f"{sudo}systemctl is-active {SERVICE_NAME}; {sudo}systemctl status {SERVICE_NAME} --no-pager -n 0"),
        ("最近日志", f"{sudo}journalctl -u {SERVICE_NAME} -n 80 --no-pager"),
        ("旧 Agent", f"{sudo}systemctl is-active {LEGACY_SERVICE_NAME}"),
        ("Python", "command -v python3 && python3 -V"),
        ("文件", f"{sudo}ls -la {REMOTE_DIR} {STATE_DIR}"),
        ("磁盘", f"df -h {STATE_DIR} / 2>/dev/null | tail -n +1"),
    ]
    if server_url:
        checks.append(("连通性", f"curl -fsS -o /dev/null -w '%{{http_code}}\\n' '{server_url}/health' "
                                  f"|| wget -q -O /dev/null '{server_url}/health' && echo ok"))
    active = None
    for title, cmd in checks:
        log(f"== {title}")
        out, _, code = _run(ssh, f"{cmd} 2>&1", log, timeout=60, check=False)
        if title == "服务状态":
            active = (out or "").strip().splitlines()[0] if (out or "").strip() else f"exit {code}"
    return f"诊断完成（{SERVICE_NAME}: {active or '未知'}）"
