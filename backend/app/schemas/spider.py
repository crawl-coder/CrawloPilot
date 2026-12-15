"""
爬虫管理 Pydantic Schemas
"""
from pydantic import BaseModel
from typing import Optional, Dict, Any, List
from datetime import datetime
from enum import Enum


class SpiderType(str, Enum):
    CRAWLO = "crawlo"              # Crawlo 框架(主打)
    SCRAPY = "scrapy"              # Scrapy 框架
    SELENIUM = "selenium"          # Selenium
    PLAYWRIGHT = "playwright"      # Playwright
    REQUESTS = "requests"          # Requests
    CUSTOM = "custom"              # 自定义


class SpiderStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    ERROR = "error"


class SpiderBase(BaseModel):
    """爬虫基础信息（V3 P3：爬虫由版本静态发现；手工创建 = 登记一个 spider name）"""
    name: Optional[str] = None
    project_id: int
    description: Optional[str] = None
    spider_type: SpiderType = SpiderType.CRAWLO
    entry_file: Optional[str] = None  # 入口文件 (如 run.py，兼容旧脚本入口)
    spider_name: Optional[str] = None  # 旧字段：兼容前端，未给 name 时作为 name
    module: Optional[str] = None
    class_name: Optional[str] = None
    enabled: Optional[bool] = None
    config: Optional[Dict[str, Any]] = None  # 运行配置 (超时/重试等)
    max_concurrent: int = 1  # 爬虫级并发上限（0=不限，默认 1）
    # V3 P3：爬虫级默认运行参数与超时
    default_args: Optional[Dict[str, Any]] = None
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    timeout_seconds: Optional[int] = None
    retry_policy: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None
    checkpoint_enabled: Optional[bool] = None
    checkpoint_keep_runs: Optional[int] = None

    # Git相关（V3 P3：代码源在项目上，这些字段忽略）
    git_url: Optional[str] = None
    git_auth_type: str = "password"
    git_username: Optional[str] = None
    git_password: Optional[str] = None
    git_ssh_key: Optional[str] = None
    git_passphrase: Optional[str] = None
    git_branch: str = "main"
    # 引用的共享 Git 凭据（团队机器人凭据）ID（V3 P3：忽略）
    git_credential_id: Optional[int] = None


class SpiderCreate(SpiderBase):
    """创建爬虫"""
    # True 时忽略内联 git 凭据字段，使用当前用户的个人 Git 凭据
    use_my_git_credential: bool = False


class SpiderUpdate(BaseModel):
    """更新爬虫"""
    name: Optional[str] = None
    description: Optional[str] = None
    spider_type: Optional[SpiderType] = None
    status: Optional[SpiderStatus] = None
    entry_file: Optional[str] = None
    spider_name: Optional[str] = None  # 运行名称 (用于 crawlo run)
    module: Optional[str] = None
    class_name: Optional[str] = None
    enabled: Optional[bool] = None
    config: Optional[Dict[str, Any]] = None
    max_concurrent: Optional[int] = None  # 爬虫级并发上限（不传=不修改）
    default_args: Optional[Dict[str, Any]] = None
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    timeout_seconds: Optional[int] = None
    retry_policy: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None
    checkpoint_enabled: Optional[bool] = None
    checkpoint_keep_runs: Optional[int] = None
    git_credential_id: Optional[int] = None  # 更新引用的共享凭据（不传=不修改；显式传 null=清除引用）


class SpiderInDB(SpiderBase):
    """数据库中的爬虫"""
    id: int
    status: SpiderStatus
    code_path: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    missing: bool = False
    enabled: bool = True

    # 统计
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    run_count: int = 0
    success_count: int = 0
    error_count: int = 0
    
    # 部署节点信息
    deploy_nodes: List[Dict[str, Any]] = []
    
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SpiderOut(BaseModel):
    """爬虫响应（脱敏）：不含 git_password / git_ssh_key / git_passphrase，改为 has_* 布尔"""
    id: int
    name: str
    project_id: int
    team_id: Optional[int] = None      # 所属团队（= 项目的团队；前端按它判断按钮权限）
    description: Optional[str] = None
    spider_type: Optional[SpiderType] = None
    status: Optional[SpiderStatus] = None
    entry_file: Optional[str] = None
    spider_name: Optional[str] = None
    module: Optional[str] = None
    class_name: Optional[str] = None
    missing: bool = False
    enabled: bool = True
    config: Optional[Dict[str, Any]] = None
    max_concurrent: Optional[int] = None
    default_args: Optional[Dict[str, Any]] = None
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    timeout_seconds: Optional[int] = None
    retry_policy: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None
    checkpoint_enabled: bool = False
    checkpoint_keep_runs: int = 5

    git_url: Optional[str] = None
    git_auth_type: Optional[str] = None
    git_username: Optional[str] = None
    git_branch: Optional[str] = None
    git_credential_id: Optional[int] = None
    has_git_password: bool = False
    has_git_ssh_key: bool = False
    has_git_passphrase: bool = False

    code_path: Optional[str] = None
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    run_count: int = 0
    success_count: int = 0
    error_count: int = 0
    deploy_nodes: List[Dict[str, Any]] = []
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @classmethod
    def from_spider(cls, spider, deploy_nodes: Optional[List[Dict[str, Any]]] = None,
                    counts: Optional[Dict[str, int]] = None) -> "SpiderOut":
        """counts：调用方批量聚合好的计数（run_counts.spider_counts）；不传时按会话批量聚合并缓存（无 N+1）。
        run_count / success_count / error_count 从运行表聚合，不再读累加列（字段名保持不变）。"""
        if counts is None:
            from app.services.run_counts import counts_for_object
            counts = counts_for_object(spider)
        return cls(
            id=spider.id,
            name=spider.name,
            project_id=spider.project_id,
            team_id=spider.project.team_id if getattr(spider, "project", None) is not None else spider.team_id,
            description=spider.description,
            spider_type=spider.spider_type,
            status=spider.status,
            entry_file=spider.entry_file,
            spider_name=spider.spider_name,
            module=getattr(spider, "module", None),
            class_name=getattr(spider, "class_name", None),
            missing=bool(getattr(spider, "missing", False)),
            enabled=bool(getattr(spider, "enabled", True)) if getattr(spider, "enabled", None) is not None else True,
            config=spider.config,
            max_concurrent=spider.max_concurrent,
            default_args=getattr(spider, "default_args", None),
            default_settings=getattr(spider, "default_settings", None),
            default_env=getattr(spider, "default_env", None),
            timeout_seconds=getattr(spider, "timeout_seconds", None),
            retry_policy=getattr(spider, "retry_policy", None),
            runtime=getattr(spider, "runtime", None),
            checkpoint_enabled=bool(getattr(spider, "checkpoint_enabled", False)),
            checkpoint_keep_runs=int(getattr(spider, "checkpoint_keep_runs", None) or 5),
            git_url=spider.git_url,
            git_auth_type=spider.git_auth_type,
            git_username=spider.git_username,
            git_branch=spider.git_branch,
            git_credential_id=spider.git_credential_id,
            has_git_password=bool(spider.git_password),
            has_git_ssh_key=bool(spider.git_ssh_key),
            has_git_passphrase=bool(spider.git_passphrase),
            code_path=spider.code_path,
            last_run_at=spider.last_run_at,
            last_run_status=spider.last_run_status,
            run_count=int(counts.get("run_count") or 0),
            success_count=int(counts.get("success_count") or 0),
            error_count=int(counts.get("error_count") or 0),
            deploy_nodes=deploy_nodes or [],
            created_at=spider.created_at,
            updated_at=spider.updated_at,
        )
