"""
数据库初始化脚本（scripts/migrate.py 迁移后幂等运行）

- 默认团队；
- 平台管理员 admin（is_superuser），并作为默认团队的 owner。

V3 P1 起权限码与角色预设写在代码里（app/core/permissions.py），不再写 role / permission 表。
"""
import os
import secrets

from sqlalchemy.orm import Session
from app.core.database import SessionLocal
from app.core.permissions import TeamRole
from app.core.security import get_password_hash, password_policy_error
from app.models import Team, TeamMember, User, UserStatus
from app.core.time_utils import cn_now


def initial_admin_password() -> tuple[str, bool]:
    """初始管理员口令：优先读环境变量 INITIAL_ADMIN_PASSWORD；未设置时随机生成。

    返回 (口令, 是否随机生成)。不再使用固定的 admin123。"""
    env_value = os.environ.get("INITIAL_ADMIN_PASSWORD")
    if env_value:
        err = password_policy_error(env_value)
        if err:
            raise ValueError(f"INITIAL_ADMIN_PASSWORD 不合格：{err}")
        return env_value, False
    return secrets.token_urlsafe(18), True


def init_admin_user(db: Session):
    """创建默认管理员账号（已存在则跳过）"""
    existing_user = db.query(User).filter(User.username == "admin").first()
    if existing_user:
        print("  ⚠️  管理员账号已存在，跳过创建")
        return existing_user

    password, generated = initial_admin_password()

    admin_user = User(
        username="admin",
        email="admin@crawlopilot.com",
        password_hash=get_password_hash(password),
        password_changed_at=cn_now(),
        full_name="系统管理员",
        status=UserStatus.ACTIVE,
        is_superuser=True,
        # 随机口令只打印一次，首次登录后强制改密
        must_change_password=generated,
        created_at=cn_now(),
    )
    db.add(admin_user)
    db.commit()
    db.refresh(admin_user)

    if generated:
        # 随机口令只在创建时打印这一次，之后无法再找回（忘记时由其他管理员重置）
        print("  ✓ 创建管理员账号: admin")
        print(f"    初始密码（随机生成，只显示这一次，首次登录后必须修改）: {password}")
    else:
        print("  ✓ 创建管理员账号: admin（密码取自环境变量 INITIAL_ADMIN_PASSWORD）")
    return admin_user


def init_default_team(db: Session):
    """创建默认团队（已存在则跳过）"""
    existing_team = db.query(Team).filter(Team.name == "默认团队").first()
    if existing_team:
        print("  ⚠️  默认团队已存在，跳过创建")
        return existing_team

    slug = "default"
    if db.query(Team.id).filter(Team.slug == slug).first():
        slug = None  # 由模型默认值生成
    team = Team(name="默认团队", description="系统默认团队", created_at=cn_now(),
                **({"slug": slug} if slug else {}))
    db.add(team)
    db.commit()
    db.refresh(team)
    print("  ✓ 创建默认团队")
    return team


def ensure_owner(db: Session, team: Team, user: User):
    """管理员加入默认团队并为 owner（已是成员则跳过）"""
    if db.query(TeamMember.id).filter(TeamMember.team_id == team.id, TeamMember.user_id == user.id).first():
        return
    db.add(TeamMember(team_id=team.id, user_id=user.id, role=TeamRole.OWNER, joined_at=cn_now()))
    db.commit()
    print(f"  ✓ {user.username} 加入 {team.name}（owner）")


def init_database():
    """初始化数据库"""
    print("\n" + "=" * 50)
    print("  CrawloPilot 数据库初始化")
    print("=" * 50 + "\n")

    db = SessionLocal()
    try:
        print("[1/3] 初始化默认团队...")
        team = init_default_team(db)

        print("\n[2/3] 创建管理员账号...")
        admin_user = init_admin_user(db)

        print("\n[3/3] 管理员加入默认团队...")
        if admin_user and admin_user.is_superuser:
            ensure_owner(db, team, admin_user)

        print("\n" + "=" * 50)
        print("  ✓ 数据库初始化完成！")
        print("=" * 50)
        print("\n默认管理员账号: admin（初始密码见上方输出或 INITIAL_ADMIN_PASSWORD）")
        print("\n")
    except Exception as e:
        print(f"\n✗ 初始化失败: {e}")
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    init_database()
