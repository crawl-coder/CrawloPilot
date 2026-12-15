"""
进程内测试的公共设施。

设计要点：

1. 环境变量必须在导入 app 之前设置。app.core.config 在导入时就读取配置并做密钥校验，
   app.core.database 在导入时就创建 engine，所以这里先写 os.environ，再 import app。
2. 让应用自己的 engine 指向临时 SQLite 文件，而不是只覆盖 get_db。
   后端有几十处直接用 SessionLocal()（审计、调度、执行器、/health），只覆盖
   get_db 的话这些地方仍会连到开发者 .env 里配置的 MySQL。get_db 仍然显式覆盖一次，
   保证接口拿到的会话一定来自测试 engine。
3. CRAWLOPILOT_ENV_FILE 指向一个空文件：config.py 用 load_dotenv(override=True)
   加载仓库根目录的 .env，会覆盖这里设置的环境变量；指向空文件后就读不到开发者的 .env。
4. 每个用例前建表、用例后删表，互不影响。建表用 Base.metadata.create_all 而不是
   `alembic upgrade head`：每个用例都要重建，走 alembic 会明显变慢；两者等价由
   tests/test_migrations.py 保证（upgrade head 后与模型对比无差异，否则测试失败）。
"""
import os
import shutil
import tempfile
from pathlib import Path

# ---------------------------------------------------------------------------
# 1) 测试环境：在导入 app 之前完成
# ---------------------------------------------------------------------------
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="crawlopilot-tests-")).resolve()
_DB_PATH = _TMP_ROOT / "test.db"
_UPLOAD_DIR = _TMP_ROOT / "uploads"
_UPLOAD_DIR.mkdir()
_EMPTY_ENV = _TMP_ROOT / "empty.env"
_EMPTY_ENV.write_text("")

TEST_JWT_SECRET = "test-jwt-secret-" + "j" * 32
TEST_CREDENTIAL_KEY = "test-credential-key-" + "c" * 32
TEST_TOKEN_EXPIRE_MINUTES = 30

os.environ.update({
    "CRAWLOPILOT_ENV_FILE": str(_EMPTY_ENV),
    "DEBUG": "false",                      # 走生产模式的密钥校验
    "DATABASE_TYPE": "sqlite",
    "SQLITE_PATH": str(_DB_PATH),
    "JWT_SECRET_KEY": TEST_JWT_SECRET,
    "CREDENTIAL_ENCRYPTION_KEY": TEST_CREDENTIAL_KEY,
    "ALGORITHM": "HS256",
    "ACCESS_TOKEN_EXPIRE_MINUTES": str(TEST_TOKEN_EXPIRE_MINUTES),
    "ALLOW_OPEN_REGISTER": "false",
    "BACKGROUND_TASKS_ENABLED": "false",   # 不起调度器 / 健康检查 / reaper / 告警引擎
    "UPLOAD_DIR": str(_UPLOAD_DIR),
    "LOCAL_EXECUTOR_ENABLED": "true",      # 本地执行默认关闭；测试里开启（开启后仍仅管理员可用）
})
# 不能让外部环境里的这些值漏进来
for _name in ("REDIS_URL", "ALERT_WEBHOOK_URL", "SECRET_KEY", "API_PREFIX"):
    os.environ.pop(_name, None)

import bcrypt  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import BigInteger  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402


# ---------------------------------------------------------------------------
# 2) SQLite 兼容：BigInteger 主键自增
# ---------------------------------------------------------------------------
@compiles(BigInteger, "sqlite")
def _bigint_as_integer_on_sqlite(type_, compiler, **kw):
    """SQLite 只有 `INTEGER PRIMARY KEY` 才是 rowid 别名、才会自增；
    模型里的主键都是 BigInteger，编译成 BIGINT 后插入时 id 为 NULL。
    只在测试进程里把它编译成 INTEGER（SQLite 的 INTEGER 本身就是 64 位）。"""
    return "INTEGER"


from app.core.config import settings  # noqa: E402
from app.core.database import Base, SessionLocal, engine, get_db  # noqa: E402
import app.models as models  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402

# 保险：engine 必须是上面那个临时 SQLite 文件，否则立刻中止，绝不碰真实数据库
if engine.url.get_backend_name() != "sqlite" or Path(engine.url.database).resolve() != _DB_PATH:
    pytest.exit(f"测试 engine 没有指向临时 SQLite（实际：{engine.url!r}），中止", returncode=3)

API = settings.API_PREFIX


def _get_test_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


fastapi_app.dependency_overrides[get_db] = _get_test_db


def pytest_sessionfinish(session, exitstatus):
    engine.dispose()
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3) 种子数据
# ---------------------------------------------------------------------------
ADMIN = {"username": "admin", "password": "admin-pass-123"}   # 平台管理员（is_superuser）
USER_A = {"username": "alice", "password": "alice-pass-123"}   # 团队 A 的 maintainer
USER_B = {"username": "bob", "password": "bob-pass-123"}       # 团队 B 的 maintainer

# bcrypt 默认 12 轮，每次约 0.2s；测试用 4 轮并在整个会话里只算一次
_HASHES = {
    u["username"]: bcrypt.hashpw(u["password"].encode(), bcrypt.gensalt(rounds=4)).decode()
    for u in (ADMIN, USER_A, USER_B)
}
FAST_HASH_CACHE = {}


def fast_hash(password: str) -> str:
    """测试里建用户用的 4 轮 bcrypt 哈希（同一口令只算一次）"""
    if password not in FAST_HASH_CACHE:
        FAST_HASH_CACHE[password] = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode()
    return FAST_HASH_CACHE[password]


def _seed(db):
    """两个团队；平台管理员 admin（团队 A 的 owner）；alice、bob 分别是团队 A、B 的 maintainer。"""
    from app.core.permissions import TeamRole
    team_a = models.Team(name="团队A", slug="team-a")
    team_b = models.Team(name="团队B", slug="team-b")
    db.add_all([team_a, team_b])
    db.flush()

    plan = [
        (ADMIN, True, team_a, TeamRole.OWNER),
        (USER_A, False, team_a, TeamRole.MAINTAINER),
        (USER_B, False, team_b, TeamRole.MAINTAINER),
    ]
    ids = {"team_a": team_a.id, "team_b": team_b.id}
    for spec, superuser, team, team_role in plan:
        user = models.User(
            username=spec["username"],
            email=f"{spec['username']}@example.com",
            password_hash=_HASHES[spec["username"]],
            full_name=spec["username"].title(),
            is_superuser=superuser,
        )
        db.add(user)
        db.flush()
        db.add(models.TeamMember(user_id=user.id, team_id=team.id, role=team_role))
        ids[spec["username"]] = user.id
    # 团队 B 也需要一个 owner（bob 是 maintainer）
    db.add(models.TeamMember(user_id=ids["admin"], team_id=team_b.id, role=TeamRole.OWNER))
    db.commit()
    return ids


# ---------------------------------------------------------------------------
# 4) Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def seed():
    """每个用例一套干净的库 + 种子数据。返回 {'team_a','team_b','admin','alice','bob'} 的 id。"""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        ids = _seed(db)
    finally:
        db.close()
    yield ids
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def db_session(seed):
    """直接操作数据库的会话（造数据、断言落库结果）。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def upload_dir():
    """临时 UPLOAD_DIR（会话级目录，每个用例前后清空）。

    目录本身不能按用例更换：多个模块在导入时就用 settings.UPLOAD_DIR 算好了常量
    （如各执行器的 LOGS_DIR）。"""
    assert Path(settings.UPLOAD_DIR) == _UPLOAD_DIR

    def _clear():
        for child in _UPLOAD_DIR.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    _clear()
    yield _UPLOAD_DIR
    _clear()


@pytest.fixture
def client(seed):
    """FastAPI TestClient。进入上下文会执行 lifespan（迁移版本检查 + 密钥校验，后台任务已关闭）。"""
    from fastapi.testclient import TestClient

    with TestClient(fastapi_app) as c:
        yield c


@pytest.fixture
def login(client):
    """login(username, password) -> Response，走真实的登录接口。"""
    def _login(username, password):
        return client.post(f"{API}/auth/login", data={"username": username, "password": password})
    return _login


def _token(login, spec):
    resp = login(spec["username"], spec["password"])
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


@pytest.fixture
def admin_token(login):
    return _token(login, ADMIN)


@pytest.fixture
def user_token(login):
    """普通用户 alice（团队 A）。"""
    return _token(login, USER_A)


@pytest.fixture
def user2_token(login):
    """普通用户 bob（团队 B），用于跨团队访问的用例。"""
    return _token(login, USER_B)


def auth(token):
    """Authorization 请求头。"""
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def make_member(db_session, login):
    """make_member(team_id, role, username=None, password='member-pass-123') -> (user_id, token)

    在团队里建一个指定角色的成员并登录。role 为 None 时不加入任何团队。"""
    counter = {"n": 0}

    def _make(team_id, role, username=None, password="member-pass-123"):
        counter["n"] += 1
        username = username or f"{getattr(role, 'value', role) or 'nobody'}{counter['n']}"
        user = models.User(username=username, password_hash=fast_hash(password))
        db_session.add(user)
        db_session.flush()
        if role is not None:
            db_session.add(models.TeamMember(user_id=user.id, team_id=team_id, role=role))
        db_session.commit()
        resp = login(username, password)
        assert resp.status_code == 200, resp.text
        return user.id, resp.json()["access_token"]
    return _make


@pytest.fixture
def make_project(client, seed, admin_token):
    """建项目的工厂：make_project(name=None, token=None, team_id=None, **fields) -> dict"""
    counter = {"n": 0}

    def _make(name=None, token=None, team_id=None, **fields):
        counter["n"] += 1
        payload = {
            "name": name or f"project-{counter['n']}",
            "team_id": team_id or seed["team_a"],
            **fields,
        }
        resp = client.post(f"{API}/projects", json=payload, headers=auth(token or admin_token))
        assert resp.status_code == 201, resp.text
        return resp.json()
    return _make


@pytest.fixture
def make_spider(client, admin_token, make_project):
    """建爬虫的工厂：make_spider(project_id=None, name=None, token=None, **fields) -> dict
    不传 project_id 时先建一个项目。"""
    counter = {"n": 0}

    def _make(project_id=None, name=None, token=None, **fields):
        counter["n"] += 1
        if project_id is None:
            project_id = make_project(token=token)["id"]
        payload = {"name": name or f"spider-{counter['n']}", "project_id": project_id, **fields}
        resp = client.post(f"{API}/spiders", json=payload, headers=auth(token or admin_token))
        assert resp.status_code == 201, resp.text
        return resp.json()
    return _make


@pytest.fixture
def legacy_executors(monkeypatch):
    """开启旧执行器（3.0 默认关闭，LEGACY_EXECUTORS=false）。测旧节点 / 旧执行器路径的用例显式使用。"""
    monkeypatch.setattr(settings, "LEGACY_EXECUTORS", True)
    return True


def iter_api_routes(app=None):
    """展开应用的全部 APIRoute，返回 [(完整路径, route)]。

    FastAPI 0.16x 起 include_router 不再把子路由复制到 app.routes，而是挂一个惰性的
    _IncludedRouter；直接遍历 app.routes 只能看到 app 上直接声明的几个路由（/health 等）。
    权限 / 审计覆盖测试必须用这个函数枚举，否则会"空转通过"。"""
    from fastapi.routing import APIRoute

    try:
        from fastapi.routing import _IncludedRouter
    except ImportError:  # 旧版本 FastAPI：子路由已复制到 app.routes
        _IncludedRouter = None

    def _walk(routes, ctx):
        for r in routes:
            if _IncludedRouter is not None and isinstance(r, _IncludedRouter):
                child = r.include_context if ctx is None else ctx.combine(r.include_context)
                yield from _walk(r.original_router.routes, child)
            elif isinstance(r, APIRoute):
                yield (ctx.path_for(r) if ctx is not None else r.path), r

    return list(_walk((app or fastapi_app).routes, None))
