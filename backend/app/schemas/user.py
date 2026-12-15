from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List
from datetime import datetime

from app.core.permissions import TeamRole


class TeamBrief(BaseModel):
    """用户所在团队（列表与详情里展示用）"""
    id: int
    name: str
    role: Optional[str] = None


class TeamAssignment(BaseModel):
    """管理员编辑用户时指定的团队归属"""
    team_id: int
    role: TeamRole = TeamRole.DEVELOPER


class UserBase(BaseModel):
    username: str
    email: Optional[EmailStr] = None  # 邮箱可选（V2 告警通知再启用消费）
    full_name: Optional[str] = None


class UserCreate(UserBase):
    password: str
    is_superuser: bool = False
    must_change_password: bool = False
    teams: Optional[List[TeamAssignment]] = None


class RegisterRequest(UserBase):
    password: str


class UserUpdate(BaseModel):
    email: Optional[EmailStr] = None
    full_name: Optional[str] = None
    status: Optional[str] = None          # active / disabled（pending 只能通过审批改变）
    is_active: Optional[bool] = None      # 兼容旧前端：等价于 status=active/disabled
    is_superuser: Optional[bool] = None
    teams: Optional[List[TeamAssignment]] = None   # 给出时整体替换该用户的团队归属


class UserOut(UserBase):
    """用户的公开信息（不含密码哈希、个人凭据密文）"""
    id: int
    status: str
    is_active: bool
    is_superuser: bool = False
    must_change_password: bool = False
    last_login_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    teams: List[TeamBrief] = []

    @classmethod
    def from_user(cls, user, teams: Optional[list] = None) -> "UserOut":
        status = getattr(user.status, "value", user.status) or "active"
        if teams is None:
            teams = [
                TeamBrief(id=m.team.id, name=m.team.name, role=getattr(m.role, "value", m.role))
                for m in (user.teams or []) if m.team is not None and m.team.archived_at is None
            ]
        return cls(
            id=user.id, username=user.username, email=user.email, full_name=user.full_name,
            status=status, is_active=status == "active", is_superuser=bool(user.is_superuser),
            must_change_password=bool(user.must_change_password), last_login_at=user.last_login_at,
            created_at=user.created_at, updated_at=user.updated_at, teams=teams,
        )


# 兼容名
UserInDB = UserOut


class ProfileUpdate(BaseModel):
    """PATCH /auth/me：本人可改的资料"""
    email: Optional[EmailStr] = None
    full_name: Optional[str] = Field(default=None, max_length=128)


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class ApproveRequest(BaseModel):
    """审批注册：可同时加入一个团队"""
    team_id: Optional[int] = None
    role: TeamRole = TeamRole.VIEWER


class UserLogin(BaseModel):
    username: str
    password: str


class Token(BaseModel):
    access_token: str
    token_type: str
    must_change_password: bool = False


class TokenData(BaseModel):
    user_id: Optional[int] = None


# ==================== API Token ====================

class ApiTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    team_id: Optional[int] = None
    scopes: List[str] = []
    expires_in_days: Optional[int] = Field(default=None, ge=1, le=3650)


class ApiTokenOut(BaseModel):
    id: int
    user_id: int
    username: Optional[str] = None
    team_id: Optional[int] = None
    name: str
    prefix: str
    scopes: List[str] = []
    expires_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    last_used_ip: Optional[str] = None
    revoked_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row) -> "ApiTokenOut":
        return cls(
            id=row.id, user_id=row.user_id, username=getattr(row.user, "username", None),
            team_id=row.team_id, name=row.name, prefix=row.prefix, scopes=list(row.scopes or []),
            expires_at=row.expires_at, last_used_at=row.last_used_at, last_used_ip=row.last_used_ip,
            revoked_at=row.revoked_at, created_at=row.created_at,
        )


class ApiTokenCreated(ApiTokenOut):
    token: str   # 明文，只在创建时返回一次


# ==================== 个人 Git 凭据 ====================

class GitCredentialPayload(BaseModel):
    """保存个人 Git 凭据（秘密字段留空表示保留原值）"""
    auth_type: str = "password"  # password 或 ssh
    username: Optional[str] = None
    password: Optional[str] = None      # 留空=保留原值
    ssh_key: Optional[str] = None       # 留空=保留原值
    passphrase: Optional[str] = None    # 留空=保留原值
    default_branch: Optional[str] = None
    host: Optional[str] = None          # 允许使用的主机（V3 P3）


class GitCredentialInfo(BaseModel):
    """个人 Git 凭据的脱敏信息"""
    configured: bool = False
    auth_type: Optional[str] = None
    username: Optional[str] = None
    default_branch: Optional[str] = None
    host: Optional[str] = None
    has_password: bool = False
    has_ssh_key: bool = False
    has_passphrase: bool = False
