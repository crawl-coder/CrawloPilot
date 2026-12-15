"""项目 CRUD、爬虫创建与列表的冒烟用例。"""
from conftest import API, auth


# ---------------------------- 项目 ----------------------------

def test_project_crud(client, admin_token, seed):
    h = auth(admin_token)

    created = client.post(
        f"{API}/projects",
        json={"name": "demo", "team_id": seed["team_a"], "description": "d"},
        headers=h,
    )
    assert created.status_code == 201
    project = created.json()
    assert project["id"] >= 1                      # BigInteger 主键在 SQLite 下能自增
    assert project["name"] == "demo"
    assert project["team_id"] == seed["team_a"]
    assert project["status"] == "active"

    got = client.get(f"{API}/projects/{project['id']}", headers=h)
    assert got.status_code == 200
    assert got.json()["description"] == "d"

    updated = client.put(f"{API}/projects/{project['id']}", json={"name": "demo2"}, headers=h)
    assert updated.status_code == 200
    assert updated.json()["name"] == "demo2"
    assert updated.json()["description"] == "d"    # 未传的字段不变

    listed = client.get(f"{API}/projects", headers=h).json()
    assert listed["total"] == 1
    assert [p["name"] for p in listed["items"]] == ["demo2"]

    deleted = client.delete(f"{API}/projects/{project['id']}", headers=h)
    assert deleted.status_code == 200

    # 软删除：列表里不再出现
    assert client.get(f"{API}/projects", headers=h).json()["total"] == 0


def test_project_ids_autoincrement(make_project):
    ids = [make_project()["id"] for _ in range(3)]
    assert ids == sorted(ids) and len(set(ids)) == 3


def test_project_not_found(client, admin_token):
    h = auth(admin_token)
    assert client.get(f"{API}/projects/99999", headers=h).status_code == 404
    assert client.put(f"{API}/projects/99999", json={"name": "x"}, headers=h).status_code == 404
    assert client.delete(f"{API}/projects/99999", headers=h).status_code == 404


def test_project_create_validation(client, admin_token):
    resp = client.post(f"{API}/projects", json={"description": "缺 name 和 team_id"}, headers=auth(admin_token))
    assert resp.status_code == 422


def test_project_create_writes_audit_log(make_project, db_session):
    """审计走 SessionLocal（不经过 get_db），也应落在测试库里。"""
    from app.models import AuditLog
    project = make_project(name="audited")
    rows = db_session.query(AuditLog).filter(AuditLog.resource_type == "project").all()
    assert [r.resource_id for r in rows] == [str(project["id"])]


def test_each_test_starts_with_clean_db(client, admin_token):
    """用例之间互不影响：前面的用例建过项目，这里应该看不到。"""
    assert client.get(f"{API}/projects", headers=auth(admin_token)).json()["total"] == 0


# ---------------------------- 爬虫 ----------------------------

def test_spider_create_and_list(client, admin_token, make_project):
    h = auth(admin_token)
    project = make_project()

    created = client.post(
        f"{API}/spiders",
        json={"name": "news", "project_id": project["id"], "spider_name": "news_spider"},
        headers=h,
    )
    assert created.status_code == 201
    spider = created.json()
    assert spider["id"] >= 1
    assert spider["project_id"] == project["id"]
    assert spider["status"] == "active"
    assert spider["spider_type"] == "crawlo"

    listed = client.get(f"{API}/spiders", headers=h).json()
    assert listed["total"] == 1
    assert listed["items"][0]["name"] == "news"

    got = client.get(f"{API}/spiders/{spider['id']}", headers=h)
    assert got.status_code == 200
    assert got.json()["spider_name"] == "news_spider"
    assert got.json()["deploy_nodes"] == []


def test_spider_list_filter_by_project(client, admin_token, make_project, make_spider):
    p1, p2 = make_project(), make_project()
    make_spider(project_id=p1["id"], name="a")
    make_spider(project_id=p1["id"], name="b")
    make_spider(project_id=p2["id"], name="c")

    h = auth(admin_token)
    assert client.get(f"{API}/spiders", headers=h).json()["total"] == 3
    only_p1 = client.get(f"{API}/spiders", params={"project_id": p1["id"]}, headers=h).json()
    assert sorted(s["name"] for s in only_p1["items"]) == ["a", "b"]


def test_spider_duplicate_name_in_project(client, admin_token, make_spider):
    spider = make_spider(name="dup")
    again = client.post(
        f"{API}/spiders",
        json={"name": "dup", "project_id": spider["project_id"]},
        headers=auth(admin_token),
    )
    assert again.status_code == 400


def test_spider_create_requires_existing_project(client, admin_token):
    resp = client.post(f"{API}/spiders", json={"name": "s", "project_id": 99999}, headers=auth(admin_token))
    assert resp.status_code == 404


def test_spider_inline_git_secret_is_encrypted_and_not_returned(client, admin_token, make_spider, db_session):
    from app.models import Spider
    # V3 P3：爬虫上的 git_* 字段忽略（代码源移到项目）；响应仍不含秘密字段
    spider = make_spider(git_url="https://example.com/r.git", git_username="u", git_password="plain-secret")

    stored = db_session.query(Spider).filter(Spider.id == spider["id"]).one()
    assert stored.git_password is None and stored.git_url is None

    detail = client.get(f"{API}/spiders/{spider['id']}", headers=auth(admin_token)).json()
    assert "git_password" not in detail
    assert detail["has_git_password"] is False


def test_spider_upload_zip_creates_project_revision(client, admin_token, make_spider, upload_dir, db_session):
    """旧 /spiders/{id}/upload 兼容转调：在项目上创建版本（含 crawlo.cfg），首个版本自动发布。"""
    import io
    import zipfile
    from app.models import CodeRevision, Project

    spider = make_spider()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("proj/crawlo.cfg", "[settings]\ndefault = hello.settings\n")
        zf.writestr("proj/hello/__init__.py", "")
        zf.writestr("proj/hello/settings.py", "SPIDER_MODULES = ['hello.spiders']\n")
        zf.writestr("proj/hello/spiders/__init__.py", "")
        zf.writestr("proj/hello/spiders/demo.py",
                    "from crawlo import Spider\nclass DemoSpider(Spider):\n    name = 'demo'\n")

    resp = client.post(
        f"{API}/spiders/{spider['id']}/upload",
        files={"file": ("code.zip", buf.getvalue(), "application/zip")},
        headers=auth(admin_token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    rev = db_session.get(CodeRevision, body["revision"]["id"])
    assert rev is not None and rev.source == "upload"
    project = db_session.get(Project, spider["project_id"])
    assert project.current_revision_id == rev.id
    assert "demo" in [s["name"] for s in (rev.spiders or [])]
    got = client.get(f"{API}/projects/{project.id}/revisions/{rev.id}/content",
                     params={"path": "crawlo.cfg"}, headers=auth(admin_token))
    assert got.status_code == 200 and "default = hello.settings" in got.json()["content"]


def test_spider_upload_rejects_unknown_extension(client, admin_token, make_spider, upload_dir):
    spider = make_spider()
    resp = client.post(
        f"{API}/spiders/{spider['id']}/upload",
        files={"file": ("code.exe", b"MZ", "application/octet-stream")},
        headers=auth(admin_token),
    )
    assert resp.status_code == 400
    assert list(upload_dir.iterdir()) == []


# ---------------------------- 其他 ----------------------------

def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["services"]["database"] == "connected"
    assert "warnings" not in body                  # 测试密钥满足校验，没有密钥告警


def test_upload_dir_is_temporary(upload_dir):
    from app.core.config import settings
    assert str(upload_dir) == settings.UPLOAD_DIR
    assert "crawlopilot-tests-" in str(upload_dir)
    assert list(upload_dir.iterdir()) == []


def test_two_users_in_different_teams(client, user_token, user2_token, db_session, seed):
    """user_token / user2_token 是两个分属不同团队的普通用户（供后续归属校验用例使用）。"""
    from app.models import TeamMember
    a = client.get(f"{API}/auth/me", headers=auth(user_token)).json()
    b = client.get(f"{API}/auth/me", headers=auth(user2_token)).json()
    assert (a["username"], b["username"]) == ("alice", "bob")

    team_of = {m.user_id: m.team_id for m in db_session.query(TeamMember).all()}
    assert team_of[a["id"]] == seed["team_a"]
    assert team_of[b["id"]] == seed["team_b"]
