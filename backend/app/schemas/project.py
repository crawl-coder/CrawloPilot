from pydantic import BaseModel
from typing import Any, Dict, Optional
from datetime import datetime
from enum import Enum


class ProjectStatusEnum(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class ProjectBase(BaseModel):
    name: str
    description: Optional[str] = None
    git_url: Optional[str] = None
    # V3 P3：项目级默认运行参数（四层合并第一层；PATCH 全量替换）
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None


class ProjectCreate(ProjectBase):
    team_id: int
    # V3 P3：项目 = 一个代码源
    source_type: Optional[str] = None       # git | upload；未给时按 git_url 推断
    git_ref: Optional[str] = None           # 分支 / tag / commit，默认 main
    git_credential_id: Optional[int] = None
    subdir: Optional[str] = None            # crawlo.cfg 所在子目录
    auto_sync: bool = False
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    git_url: Optional[str] = None
    source_type: Optional[str] = None
    git_ref: Optional[str] = None
    git_credential_id: Optional[int] = None
    subdir: Optional[str] = None
    auto_sync: Optional[bool] = None
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None
    status: Optional[ProjectStatusEnum] = None


class ProjectInDB(ProjectBase):
    id: int
    team_id: int
    source_type: Optional[str] = None
    git_ref: Optional[str] = None
    git_credential_id: Optional[int] = None
    subdir: Optional[str] = None
    auto_sync: Optional[bool] = None
    current_revision_id: Optional[int] = None
    default_settings: Optional[Dict[str, Any]] = None
    default_env: Optional[Dict[str, Any]] = None
    runtime: Optional[Dict[str, Any]] = None
    status: ProjectStatusEnum
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
