"""
监控数据 API 路由
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from app.core.time_utils import cn_now

from app.core.audit import no_audit
from app.core.database import get_db
from app.core.dependencies import get_current_user, get_principal, require
from app.core.permissions import Perm, Principal, authorize, mark_denied, requires, AUTHENTICATED
from app.models import User
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/monitoring", tags=["监控"])


@router.get("/health")
@requires(AUTHENTICATED)
async def get_health_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """获取系统健康状态"""
    from app.core.database import engine
    from sqlalchemy import text
    
    # 检查数据库连接
    db_healthy = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_healthy = False
    
    return {
        "status": "healthy" if db_healthy else "degraded",
        "timestamp": cn_now().isoformat(),
        "components": {
            "database": {
                "status": "healthy" if db_healthy else "unhealthy"
            }
        }
    }


@router.get("/health/detail")
@requires(Perm.PLATFORM_SYSTEM)
async def get_health_detail(
    db: Session = Depends(get_db),
    current_user: User = Depends(require(Perm.PLATFORM_SYSTEM))
):
    """详细健康信息（仅管理员）：数据库异常文本、Redis 详情、密钥配置告警。
    这些内容原先由公开的 /health 返回，P0 起移到这里。"""
    from sqlalchemy import text
    from app.core.config import settings
    from app.core.redis import redis_health

    database = {"status": "connected"}
    try:
        db.execute(text("SELECT 1"))
    except Exception as e:
        database = {"status": "error", "error": str(e)[:500]}
    return {
        "status": "healthy" if database["status"] == "connected" else "degraded",
        "version": settings.APP_VERSION,
        "services": {"database": database, "redis": redis_health()},
        "warnings": settings.secret_warnings(),
    }


@router.get("/dashboard")
@requires(Perm.TASK_READ, note="各板块再按 node:read / schedule:read / alert:read 取团队范围")
@no_audit("只读：仪表盘汇总")
async def get_dashboard_data(
    team_id: Optional[int] = Query(None, description="只统计该团队；不传 = 调用者可见的全部团队"),
    range_key: str = Query("24h", alias="range", pattern="^(24h|7d|30d)$",
                           description="时间范围：24h 按小时分桶，7d / 30d 按天分桶"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_principal),
):
    """仪表盘（V3 P5）：运行汇总与趋势、失败最多的爬虫、长时间未成功的爬虫、服务器 / 调度 / 告警概况、最近运行。

    只统计调用者可见团队的数据（各板块按各自的读权限：task / node / schedule / alert:read）；
    平台管理员可看全部或按 team_id 过滤。指定的团队看不见时返回 404（与不存在不可区分）。
    字段说明见 app/services/dashboard_service.py。"""
    from app.services.dashboard_service import build_dashboard

    authorize(principal, Perm.TASK_READ)
    if team_id is not None and not principal.has(Perm.TASK_READ, team_id):
        mark_denied(principal, Perm.TASK_READ, team_id)
        raise HTTPException(status_code=404, detail="团队不存在")
    return build_dashboard(db, principal, team_id=team_id, range_key=range_key)
