"""
日常维护：任务记录保留清理 + Docker 任务镜像 GC

- TASK_RETENTION_DAYS：终态任务记录保留天数（默认 90，0 关闭）
- DOCKER_IMAGE_KEEP：每个项目保留的任务镜像数量（默认 5，0 关闭）

Docker 镜像 GC 只作用于旧执行器的 Docker 节点（按节点配置的 docker_host / 端口连接）：
LEGACY_EXECUTORS=false 时直接返回 0、不连接任何旧节点（worker 层也会跳过，这里是双保险）。
Agent v1 的镜像由 Agent 自己按 --docker-image-keep 回收。
"""
import logging
from datetime import timedelta

from app.core.config import settings
from app.core.time_utils import cn_now
from app.models import TaskInstance, Node, NodeStatus

logger = logging.getLogger(__name__)

TASK_IMAGE_PREFIX = "crawlo-project-"


def cleanup_task_records() -> int:
    """删除超过保留期的终态任务记录（日志文件由 _task_log_cleanup_loop 单独清理）"""
    days = settings.TASK_RETENTION_DAYS
    if days <= 0:
        return 0

    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        from app.models import RunWorker
        from app.services.run_state import TERMINAL_STATUSES
        cutoff = cn_now() - timedelta(days=days)
        old = db.query(TaskInstance.id).filter(
            TaskInstance.status.in_(list(TERMINAL_STATUSES)),
            TaskInstance.finished_at < cutoff,
        )
        # run_worker 先删（MySQL 上外键 ON DELETE CASCADE 也会处理；SQLite 默认不检查外键）
        db.query(RunWorker).filter(RunWorker.run_id.in_(old.scalar_subquery())).delete(synchronize_session=False)
        deleted = db.query(TaskInstance).filter(
            TaskInstance.status.in_(list(TERMINAL_STATUSES)),
            TaskInstance.finished_at < cutoff,
        ).delete(synchronize_session=False)
        db.commit()
        if deleted:
            logger.info(f"任务记录清理: 删除 {deleted} 条超过 {days} 天的终态任务")
        return deleted
    finally:
        db.close()


def cleanup_docker_images() -> int:
    """清理各在线旧 Docker 节点上超出保留数量的任务镜像（旧执行器关闭时不做任何事）"""
    if not settings.LEGACY_EXECUTORS:
        return 0
    keep = settings.DOCKER_IMAGE_KEEP
    if keep <= 0:
        return 0

    from app.core.database import SessionLocal
    from app.services.docker_service import DockerService

    db = SessionLocal()
    removed_total = 0
    try:
        nodes = db.query(Node).filter(
            Node.connect_type == "docker",
            Node.status == NodeStatus.ONLINE,
        ).all()
        for node in nodes:
            try:
                docker_host = legacy_docker_host(node)
                docker = DockerService(docker_host=docker_host)
                images = docker.list_images()
                # 按项目分组：crawlo-project-{project_id}-{hash}
                groups = {}
                for img in images:
                    for tag in img.get("tags") or []:
                        name = tag.split(":")[0]
                        if name.startswith(TASK_IMAGE_PREFIX):
                            groups.setdefault(name, []).append(tag)

                for name, tags in groups.items():
                    if len(tags) <= keep:
                        continue
                    ordered = sorted(
                        tags,
                        key=lambda t: _image_created(t, images),
                    )
                    for old in ordered[:-keep]:
                        try:
                            docker.remove_image(old, force=True)
                            removed_total += 1
                        except Exception as e:
                            logger.warning(f"删除镜像 {old} 失败: {e}")
            except Exception as e:
                logger.warning(f"Docker 节点 {node.name} 镜像清理失败: {e}")

        if removed_total:
            logger.info(f"Docker 镜像清理: 删除 {removed_total} 个旧任务镜像（每项目保留 {keep} 个）")
        return removed_total
    finally:
        db.close()


def legacy_docker_host(node: Node) -> str:
    """旧 Docker 节点的连接地址：优先节点配置的 docker_host，否则 tcp://<host>:<节点端口>
    （端口为空时才退回 Docker 默认 2375）"""
    if node.docker_host:
        return node.docker_host
    return f"tcp://{node.host}:{int(node.port) if node.port else 2375}"


def _image_created(tag: str, images) -> str:
    for img in images:
        if tag in (img.get("tags") or []):
            return img.get("created") or ""
    return ""
