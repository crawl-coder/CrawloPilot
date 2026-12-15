"""P2 merge: 服务器与节点合并（计划 4.4、第 8 节"节点"、附录 B.1）、运行目标、管理通道作业

Revision ID: p2_merge
Revises: p2_servers
Create Date: 2026-12-15

结构：
- task_instance：+ target（JSON，创建时的目标）、server_name（服务器名称快照，服务器删除后保留）；
- schedule：+ target（JSON）、server_id（外键 server.id，索引）；
- 新表 server_job（管理通道上的安装 / 升级 / 诊断作业）。

回填（幂等；node 表不删，旧执行器继续可用，3.1 删除）：
1. 没有 server_id 的 node 按 ``ssh_host``（空则 ``host``，去空白、小写）归并：已有同 host 的 server 直接关联，
   否则新建一台 server（名称取该组第一个节点名，重名时加 ``-node<id>``；复制标签、系统信息；
   status=UNKNOWN、admin_state=active、agent_state=never_enrolled、team_id 为空 = 全平台共享）。
2. 按节点类型写入所属 server：
   - agent：**令牌不迁移**。旧 Agent（0.2.x）继续用原令牌走旧接口 ``/api/v1/nodes/agent/*``（node 表），
     v1 令牌格式 ``cpn_<prefix>_<secret>`` 与旧令牌不兼容；server.capabilities 标 ``legacy_agent: true``、
     ``legacy_agent_version``，界面据此提示"需升级"。升级路径：安装 Agent v1（enroll）→ 停用旧 Agent。
   - ssh：没有 server_access 的 server 新建一行：host（与 server.host 相同时留空）、port、user、auth_type
     （有私钥为 key，否则 password）、secret_enc（**密文原样迁移**，与 node 上的加密方式相同）、
     host_key_fingerprint（取控制面 known_hosts 文件里该主机的公钥算 SHA256 指纹，找不到留空，首次连接时记录）；
     同一台 server 有多个 SSH 节点时取 id 最小的；capabilities 标 ``legacy_ssh: true``。
   - docker：只在 capabilities 标 ``legacy_docker: true``（"可能有 Docker"）。
   注意：Agent v1 hello 会用上报的能力覆盖 capabilities，届时这些标记随之消失（界面的"旧通道"提示改由 node 表实时计算）。
3. schedule.server_id ← node.server_id（经 schedule.node_id）。
4. task_instance.server_id ← node.server_id：**只回填终态运行**（成功 / 失败 / 超时 / 取消 / 失联）。
   活跃的旧运行仍由旧执行器管理，若写上 server_id，v1 Agent 的对账会把它们当成"本服务器持有却没上报"判 LOST。

downgrade：删除新增列与 server_job 表。回填产生的 server、server_access 行与 node.server_id 关联保留
（P2 servers 版本的代码可以直接使用），不做数据回滚。
"""
import base64
import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'p2_merge'
down_revision: Union[str, None] = 'p2_servers'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TERMINAL_STATUSES = ('SUCCESS', 'FAILED', 'TIMEOUT', 'CANCELLED', 'LOST')


def _now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)


def known_hosts_path() -> Path:
    """与 app/services/ssh_executor.SSH_KNOWN_HOSTS 相同的位置（不导入 paramiko）"""
    env = os.environ.get("SSH_KNOWN_HOSTS")
    if env:
        return Path(env)
    from app.core.config import settings
    return Path(settings.UPLOAD_DIR) / "ssh_known_hosts"


def load_known_hosts(path: Optional[Path] = None) -> Dict[str, str]:
    """{"host" 或 "[host]:port": "SHA256:..."}；同一主机多种密钥类型时取文件里的第一个"""
    path = path or known_hosts_path()
    out: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("|"):
            continue  # 哈希过的主机名无法反查
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            blob = base64.b64decode(parts[2])
        except Exception:
            continue
        fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
        for host in parts[0].split(","):
            out.setdefault(host.lower(), fp)
    return out


def _fingerprint(known: Dict[str, str], host: str, port: int) -> Optional[str]:
    key = host.lower() if not port or port == 22 else f"[{host.lower()}]:{port}"
    return known.get(key)


def upgrade() -> None:
    op.create_table('server_job',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('server_id', sa.BigInteger(), nullable=False),
    sa.Column('type', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
    sa.Column('params', sa.JSON(), nullable=True),
    sa.Column('log', sa.Text(), nullable=True),
    sa.Column('message', sa.String(length=512), nullable=True),
    sa.Column('created_by', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('started_at', sa.DateTime(), nullable=True),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['server_id'], ['server.id'], name='fk_server_job_server_id', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('server_job', schema=None) as batch_op:
        batch_op.create_index('ix_server_job_server_created', ['server_id', 'created_at'], unique=False)

    with op.batch_alter_table('schedule', schema=None) as batch_op:
        batch_op.add_column(sa.Column('target', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('server_id', sa.BigInteger(), nullable=True))
        batch_op.create_index(batch_op.f('ix_schedule_server_id'), ['server_id'], unique=False)
        batch_op.create_foreign_key('fk_schedule_server_id', 'server', ['server_id'], ['id'])

    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.add_column(sa.Column('target', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('server_name', sa.String(length=128), nullable=True))

    merge_nodes(op.get_bind())


def merge_nodes(bind, known: Optional[Dict[str, str]] = None) -> dict:
    """数据回填（幂等）。返回统计，便于测试与 dry-run 报告。"""
    known = load_known_hosts() if known is None else known
    stats = {"servers_created": 0, "nodes_linked": 0, "access_created": 0, "schedules": 0, "runs": 0}
    node = sa.table('node', sa.column('id', sa.BigInteger), sa.column('name', sa.String), sa.column('host', sa.String),
                    sa.column('port', sa.Integer), sa.column('connect_type', sa.String),
                    sa.column('ssh_host', sa.String), sa.column('ssh_port', sa.Integer),
                    sa.column('ssh_user', sa.String), sa.column('ssh_pwd', sa.String), sa.column('ssh_key', sa.Text),
                    sa.column('labels', sa.JSON), sa.column('os_type', sa.String), sa.column('os_version', sa.String),
                    sa.column('cpu_cores', sa.Integer), sa.column('memory_total', sa.BigInteger),
                    sa.column('disk_total', sa.BigInteger), sa.column('agent_version', sa.String),
                    sa.column('server_id', sa.BigInteger))
    server = sa.table('server', sa.column('id', sa.BigInteger), sa.column('name', sa.String),
                      sa.column('host', sa.String), sa.column('labels', sa.JSON), sa.column('status', sa.String),
                      sa.column('os_type', sa.String), sa.column('os_version', sa.String),
                      sa.column('cpu_cores', sa.Integer), sa.column('memory_total', sa.BigInteger),
                      sa.column('disk_total', sa.BigInteger), sa.column('capabilities', sa.JSON),
                      sa.column('admin_state', sa.String), sa.column('agent_state', sa.String),
                      sa.column('is_local', sa.Boolean), sa.column('slots_total', sa.Integer),
                      sa.column('created_at', sa.DateTime), sa.column('updated_at', sa.DateTime))
    access = sa.table('server_access', sa.column('id', sa.BigInteger), sa.column('server_id', sa.BigInteger),
                      sa.column('host', sa.String), sa.column('port', sa.Integer), sa.column('user', sa.String),
                      sa.column('auth_type', sa.String), sa.column('secret_enc', sa.Text),
                      sa.column('host_key_fingerprint', sa.String), sa.column('created_at', sa.DateTime),
                      sa.column('updated_at', sa.DateTime))
    now = _now()

    # ---- 1. 未关联的节点按主机归并 ----
    servers = bind.execute(sa.select(server.c.id, server.c.name, server.c.host)).fetchall()
    by_host = {}
    for sid, _name, host in servers:
        by_host.setdefault((host or "").strip().lower(), sid)
    names = {name for _sid, name, _host in servers}
    orphans = bind.execute(sa.select(node).where(node.c.server_id.is_(None)).order_by(node.c.id)).mappings().fetchall()
    for n in orphans:
        key = ((n["ssh_host"] or n["host"] or "").strip()).lower()
        if not key:
            continue
        sid = by_host.get(key)
        if sid is None:
            name = n["name"] or key
            if name in names:
                name = f"{name}-node{n['id']}"
            names.add(name)
            bind.execute(server.insert().values(
                name=name[:128], host=key, labels=n["labels"] if isinstance(n["labels"], dict) else {},
                status='UNKNOWN', os_type=n["os_type"], os_version=n["os_version"], cpu_cores=n["cpu_cores"] or 0,
                memory_total=n["memory_total"] or 0, disk_total=n["disk_total"] or 0, admin_state='active',
                agent_state='never_enrolled', is_local=False, slots_total=0, created_at=now, updated_at=now))
            # 轻量 table 没有主键信息，按唯一的 name 取回 id（两种方言通用）
            sid = bind.execute(sa.select(server.c.id).where(server.c.name == name[:128])).scalar()
            by_host[key] = sid
            stats["servers_created"] += 1
        bind.execute(node.update().where(node.c.id == n["id"]).values(server_id=sid))
        stats["nodes_linked"] += 1

    # ---- 2. 按节点类型写入服务器 ----
    nodes = bind.execute(sa.select(node).where(node.c.server_id.isnot(None)).order_by(node.c.id)).mappings().fetchall()
    has_access = {r[0] for r in bind.execute(sa.select(access.c.server_id))}
    flags: Dict[int, dict] = {}
    server_hosts = {r[0]: r[1] for r in bind.execute(sa.select(server.c.id, server.c.host))}
    for n in nodes:
        sid = n["server_id"]
        kind = (n["connect_type"] or "").lower()
        f = flags.setdefault(sid, {})
        if kind == "agent":
            f["legacy_agent"] = True
            if n["agent_version"]:
                f["legacy_agent_version"] = n["agent_version"]
        elif kind == "docker":
            f["legacy_docker"] = True
        elif kind == "ssh":
            f["legacy_ssh"] = True
            if sid not in has_access:
                host = (n["ssh_host"] or n["host"] or "").strip()
                port = n["ssh_port"] or 22
                secret = n["ssh_key"] or n["ssh_pwd"]
                server_host = (server_hosts.get(sid) or "").strip()
                bind.execute(access.insert().values(
                    server_id=sid,
                    host=None if host.lower() == server_host.lower() else host,
                    port=port,
                    user=n["ssh_user"] or "root",
                    auth_type="key" if n["ssh_key"] else "password",
                    secret_enc=secret,
                    host_key_fingerprint=_fingerprint(known, host, port) if host else None,
                    created_at=now, updated_at=now))
                has_access.add(sid)
                stats["access_created"] += 1
    for sid, f in flags.items():
        caps = bind.execute(sa.select(server.c.capabilities).where(server.c.id == sid)).scalar()
        caps = dict(caps) if isinstance(caps, dict) else {}
        merged = {**caps, **f}
        if merged != caps:
            bind.execute(server.update().where(server.c.id == sid).values(capabilities=merged))

    # ---- 3/4. 调度与历史运行的 server_id ----
    node_server = {n["id"]: n["server_id"] for n in nodes}
    sched = sa.table('schedule', sa.column('id', sa.BigInteger), sa.column('node_id', sa.BigInteger),
                     sa.column('server_id', sa.BigInteger))
    for sched_id, node_id in bind.execute(sa.select(sched.c.id, sched.c.node_id).where(
            sched.c.node_id.isnot(None), sched.c.server_id.is_(None))).fetchall():
        if node_server.get(node_id):
            bind.execute(sched.update().where(sched.c.id == sched_id).values(server_id=node_server[node_id]))
            stats["schedules"] += 1
    run = sa.table('task_instance', sa.column('id', sa.BigInteger), sa.column('node_id', sa.BigInteger),
                   sa.column('server_id', sa.BigInteger), sa.column('status', sa.String))
    by_server: Dict[int, List[int]] = {}
    for nid, sid in node_server.items():
        by_server.setdefault(sid, []).append(nid)
    for sid, nids in by_server.items():
        res = bind.execute(run.update().where(
            run.c.node_id.in_(nids), run.c.server_id.is_(None), run.c.status.in_(TERMINAL_STATUSES)
        ).values(server_id=sid))
        stats["runs"] += res.rowcount or 0
    return stats


def downgrade() -> None:
    with op.batch_alter_table('task_instance', schema=None) as batch_op:
        batch_op.drop_column('server_name')
        batch_op.drop_column('target')

    with op.batch_alter_table('schedule', schema=None) as batch_op:
        batch_op.drop_constraint('fk_schedule_server_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_schedule_server_id'))
        batch_op.drop_column('server_id')
        batch_op.drop_column('target')

    with op.batch_alter_table('server_job', schema=None) as batch_op:
        batch_op.drop_index('ix_server_job_server_created')
    op.drop_table('server_job')
