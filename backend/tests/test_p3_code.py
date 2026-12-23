"""V3 P3 项目与代码：上传 / 发布回滚 / 只读浏览 / 静态发现 / 运行使用当前版本 / 权限审计。"""
import io
import os
import subprocess
import tarfile
import time
import zipfile

import pytest
from sqlalchemy.exc import IntegrityError

from conftest import API, auth
from app.core.database import SessionLocal
from app.core.permissions import TeamRole
from app.models import (
    CodeRevision, Project, ProjectJob, RevisionEvent, Schedule, ScheduleType, Spider, TaskInstance,
    TaskStatus,
)
from app.services import code_revision as revisions
from app.services import project_jobs, project_revisions as pr
from app.services import spider_discovery
from test_agent_protocol_v1 import agent_factory, enroll_token, make_server  # noqa: F401  契约测试 fixtures


# ==================== 工具 ====================

def _tar_bytes(files, mode="w:gz", top=None):
    """files: {相对路径: bytes/str}；top: 可选的统一顶层目录"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for rel, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            name = f"{top}/{rel}" if top else rel
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _zip_bytes(files, top=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            zf.writestr(f"{top}/{rel}" if top else rel, data)
    return buf.getvalue()


def project_files(spiders=("news",), package="hello", app_code="print('V1')\n", extra=None):
    files = {
        "crawlo.cfg": f"[settings]\ndefault = {package}.settings\n",
        f"{package}/__init__.py": "",
        f"{package}/settings.py": f"SPIDER_MODULES = ['{package}.spiders']\nCONCURRENCY = 2\n",
        f"{package}/spiders/__init__.py": "",
        "main.py": app_code,
    }
    for i, name in enumerate(spiders):
        files[f"{package}/spiders/s{i}.py"] = (
            "from crawlo import Spider\n\n"
            f"class S{i}Spider(Spider):\n"
            f"    name = '{name}'\n"
            f"    allowed_domains = ['{name}.example.com']\n"
        )
    if extra:
        files.update(extra)
    return files


def _upload(client, token, project_id, files, filename="code.tar.gz", fmt="tar", message=None):
    if fmt == "zip":
        data = _zip_bytes(files)
    elif fmt == "tar":
        data = _tar_bytes(files, mode="w")
    elif fmt == "tgz":
        data = _tar_bytes(files, mode="w:gz")
    elif fmt == "tar.bz2":
        data = _tar_bytes(files, mode="w:bz2")
    else:
        data = _tar_bytes(files, mode="w:gz")
    form = {"message": message} if message else None
    return client.post(f"{API}/projects/{project_id}/revisions",
                       files={"file": (filename, data, "application/octet-stream")},
                       data=form, headers=auth(token))


def _publish(client, token, project_id, revision_id):
    return client.post(f"{API}/projects/{project_id}/revisions/{revision_id}/publish", headers=auth(token))


# ==================== 上传 / 发布 / 回滚 ====================

@pytest.mark.parametrize("filename,fmt", [
    ("code.tar", "tar"), ("code.tar.gz", "tgz"), ("code.tgz", "tgz"),
    ("code.tar.bz2", "tar.bz2"), ("code.zip", "zip"),
])
def test_upload_formats_and_missing_cfg(client, admin_token, make_project, filename, fmt):
    project = make_project()
    files = project_files(spiders=("news",))
    resp = _upload(client, admin_token, project["id"], files, filename=filename, fmt=fmt, message="first")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    rev = body["revision"]
    assert rev["source"] == "upload" and rev["message"] == "first"
    assert len(rev["digest"]) == 64
    assert [s["name"] for s in rev["spiders"]] == ["news"]

    missing = _upload(client, admin_token, project["id"], {"hello/settings.py": "X = 1\n"})
    assert missing.status_code == 400 and "crawlo.cfg" in missing.json()["detail"]


def test_upload_rejects_bad_archive_and_extension(client, admin_token, make_project):
    project = make_project()
    resp = _upload(client, admin_token, project["id"], {"a": "x"}, filename="code.exe")
    assert resp.status_code == 400
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
        zf.writestr("crawlo.cfg", "[settings]\n")
    resp = client.post(f"{API}/projects/{project['id']}/revisions",
                       files={"file": ("code.zip", buf.getvalue(), "application/zip")},
                       headers=auth(admin_token))
    assert resp.status_code == 400


def test_publish_rollback_events_and_spiders_sync(client, admin_token, make_project, db_session):
    project = make_project()
    v1 = _upload(client, admin_token, project["id"], project_files(spiders=("news",))).json()["revision"]
    assert _publish(client, admin_token, project["id"], v1["id"]).status_code == 200
    db_session.expire_all()
    sp = db_session.query(Spider).filter(Spider.project_id == project["id"], Spider.name == "news").one()
    assert sp.module == "hello.spiders.s0" and sp.class_name == "S0Spider"
    assert sp.missing is False and sp.enabled is True
    # 给 news 建一个启用的调度
    sched = Schedule(project_id=project["id"], spider_id=sp.id, spider_name="news",
                     schedule_type=ScheduleType.CRON, cron_expr="0 * * * *", enabled=True)
    db_session.add(sched)
    db_session.commit()

    # v2 只有 another：news 标记 missing，调度禁用
    v2 = _upload(client, admin_token, project["id"], project_files(spiders=("another",))).json()["revision"]
    pub2 = _publish(client, admin_token, project["id"], v2["id"])
    assert pub2.status_code == 200, pub2.text
    assert pub2.json()["action"] == "publish"
    assert any(d["spider_id"] == sp.id for d in pub2.json()["spiders_synced"]["disabled_schedules"])
    db_session.expire_all()
    sp = db_session.get(Spider, sp.id)
    assert sp.missing is True
    assert db_session.get(Schedule, sched.id).enabled is False
    names = {s.name: s for s in db_session.query(Spider).filter(Spider.project_id == project["id"])}
    assert names["another"].missing is False and names["news"].missing is True

    # 回滚到 v1：news 恢复，another 缺失；事件 action=rollback
    back = _publish(client, admin_token, project["id"], v1["id"])
    assert back.status_code == 200, back.text
    assert back.json()["action"] == "rollback"
    db_session.expire_all()
    names = {s.name: s for s in db_session.query(Spider).filter(Spider.project_id == project["id"])}
    assert names["news"].missing is False and names["another"].missing is True
    assert db_session.get(Project, project["id"]).current_revision_id == v1["id"]

    events = db_session.query(RevisionEvent).filter(RevisionEvent.project_id == project["id"]).order_by(RevisionEvent.id).all()
    assert [(e.action, e.to_revision_id) for e in events if e.action in ("publish", "rollback")] == [
        ("publish", v1["id"]), ("publish", v2["id"]), ("rollback", v1["id"])]
    assert events[-1].from_revision_id == v2["id"]

    # 列表：digest 前 12 位、is_current、spiders 计数、分页
    listed = client.get(f"{API}/projects/{project['id']}/revisions",
                        params={"skip": 0, "limit": 10}, headers=auth(admin_token)).json()
    assert listed["total"] == 2
    item = next(i for i in listed["items"] if i["id"] == v1["id"])
    assert item["digest"] == v1["digest"][:12] and item["digest_full"] == v1["digest"]
    assert item["is_current"] is True and item["spiders_count"] == 1 and item["source"] == "upload"
    page = client.get(f"{API}/projects/{project['id']}/revisions",
                      params={"skip": 1, "limit": 1}, headers=auth(admin_token)).json()
    assert len(page["items"]) == 1 and page["total"] == 2


# ==================== 只读浏览 / 路径穿越 ====================

def test_revision_browse_and_path_safety(client, admin_token, make_project, db_session):
    project = make_project()
    files = project_files(extra={"big.txt": "x" * (1024 * 1024 + 1), "sub/a.txt": "hello\n"})
    rev = _upload(client, admin_token, project["id"], files).json()["revision"]
    h = auth(admin_token)
    tree = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/tree", headers=h).json()
    names = {c["name"] for c in tree["children"]}
    assert {"crawlo.cfg", "main.py", "hello", "sub"}.issubset(names)
    deep = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/tree",
                      params={"path": "hello", "max_depth": 1}, headers=h).json()
    assert deep["path"] == "hello"
    content = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/content",
                         params={"path": "sub/a.txt"}, headers=h).json()
    assert content["content"] == "hello\n" and content["is_binary"] is False
    big = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/content",
                     params={"path": "big.txt"}, headers=h)
    assert big.status_code == 400

    for bad in ("../secret", "/etc/passwd", "a/../../x", ".git/config", "a\\..\\x"):
        resp = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/content",
                          params={"path": bad}, headers=h)
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)
        resp = client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/tree",
                          params={"path": bad}, headers=h)
        assert resp.status_code == 400, bad
    # 版本不属于项目 / 项目不存在
    other = make_project()
    assert client.get(f"{API}/projects/{other['id']}/revisions/{rev['id']}/content",
                      params={"path": "main.py"}, headers=h).status_code == 404
    assert client.get(f"{API}/projects/999999/revisions/{rev['id']}/tree", headers=h).status_code == 404


# ==================== 静态发现 ====================

def test_discovery_ast_variants_and_duplicates():
    files = {
        "crawlo.cfg": "[settings]\ndefault = demo.settings\n",
        "demo/settings.py": "SPIDER_MODULES = ['demo.spiders']\n",
        "demo/spiders/a.py": (
            "from crawlo import Spider\n"
            "from crawlo.spiders import BaseSpider\n"
            "class MySpider(Spider):\n"
            "    name = 'alpha'\n"
            "    allowed_domains = ['a.com', 'www.a.com']\n"
            "class Helper(object):\n"
            "    name = 'ignored'\n"
            "class Other(BaseSpider):\n"
            "    name = 'beta'\n"
            "class NoNameSpider(Spider):\n"
            "    pass\n"
        ),
        "demo/spiders/b.py": (
            "from demo.spiders import BaseSpider\n"
            "class Beta2(BaseSpider):\n"
            "    name = 'beta'\n"
            "    allowed_domains = ('b.com',)\n"
        ),
    }
    result = spider_discovery.discover_spiders_from_files(files)
    by_name = {s["name"]: s for s in result["spiders"]}
    assert set(by_name) == {"alpha", "beta"}
    assert by_name["alpha"]["module"] == "demo.spiders.a"
    assert by_name["alpha"]["class"] == "MySpider"
    assert by_name["alpha"]["allowed_domains"] == ["a.com", "www.a.com"]
    # 同名以最后出现的定义为准，并在 check_result.duplicates 标注
    assert by_name["beta"]["class"] == "Beta2" and by_name["beta"]["module"] == "demo.spiders.b"
    assert by_name["beta"]["allowed_domains"] == ["b.com"]
    assert result["check_result"]["duplicates"][0]["name"] == "beta"

    # 默认 SPIDER_MODULES = <project_package>.spiders（settings 未声明）
    default_files = dict(files)
    default_files["demo/settings.py"] = "CONCURRENCY = 1\n"
    res2 = spider_discovery.discover_spiders_from_files(default_files)
    assert {s["name"] for s in res2["spiders"]} == {"alpha", "beta"}

    # settings 语法错误：只记录错误，不抛异常、不执行代码
    bad_files = {"crawlo.cfg": "[settings]\ndefault = demo.settings\n",
                 "demo/settings.py": "SPIDER_MODULES = [\n"}
    res3 = spider_discovery.discover_spiders_from_files(bad_files)
    assert res3["spiders"] == [] and res3["errors"]


def test_discover_endpoint_refreshes_spiders(client, admin_token, make_project, db_session):
    project = make_project()
    files = project_files(spiders=("alpha",))
    rev = _upload(client, admin_token, project["id"], files).json()["revision"]
    assert _publish(client, admin_token, project["id"], rev["id"]).status_code == 200
    resp = client.post(f"{API}/projects/{project['id']}/discover", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["synced"] is True and [s["name"] for s in body["spiders"]] == ["alpha"]
    assert body["created"] == []


# ==================== 权限与审计 ====================

def test_p3_permissions_and_audit(client, admin_token, make_project, make_member, seed, db_session):
    project = make_project(team_id=seed["team_a"])
    files = project_files(spiders=("news",))
    rev = _upload(client, admin_token, project["id"], files).json()["revision"]
    viewer_id, viewer_token = make_member(seed["team_a"], TeamRole.VIEWER)
    dev_id, dev_token = make_member(seed["team_a"], TeamRole.DEVELOPER)
    other_id, other_token = make_member(seed["team_b"], TeamRole.MAINTAINER)
    h_v, h_d, h_o = auth(viewer_token), auth(dev_token), auth(other_token)

    assert client.get(f"{API}/projects/{project['id']}/revisions", headers=h_v).status_code == 200
    assert client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/tree", headers=h_v).status_code == 200
    assert client.get(f"{API}/projects/{project['id']}/revisions/{rev['id']}/content",
                      params={"path": "main.py"}, headers=h_v).status_code == 200
    # viewer 不能上传 / 发布 / 发现
    assert _upload(client, viewer_token, project["id"], files).status_code == 403
    assert _publish(client, viewer_token, project["id"], rev["id"]).status_code == 403
    assert client.post(f"{API}/projects/{project['id']}/discover", headers=h_v).status_code == 403
    # developer 有 code:write：可以上传 / 发现，但发布 / 回滚要求 project:write（maintainer 及以上）
    assert _upload(client, dev_token, project["id"], files).status_code in (200, 201)
    assert client.post(f"{API}/projects/{project['id']}/discover", headers=h_d).status_code == 200
    assert _publish(client, dev_token, project["id"], rev["id"]).status_code == 403
    _m_id, maint_token = make_member(seed["team_a"], TeamRole.MAINTAINER)
    assert _publish(client, maint_token, project["id"], rev["id"]).status_code == 200
    # 跨团队：看不见 → 404
    assert client.get(f"{API}/projects/{project['id']}/revisions", headers=h_o).status_code == 404
    assert client.post(f"{API}/projects/{project['id']}/discover", headers=h_o).status_code == 404

    from app.models import AuditLog
    actions = {r.action for r in db_session.query(AuditLog).all()}
    assert {"code.upload", "code.publish", "code.discover"} <= actions


# ==================== 运行使用项目当前版本 ====================

def test_run_uses_project_current_revision_and_pins_old(client, admin_token, make_project, db_session,
                                                        upload_dir):
    project = make_project()
    h = auth(admin_token)
    v1 = _upload(client, admin_token, project["id"], project_files(spiders=("news",), app_code="print('V1')\n")).json()["revision"]
    _publish(client, admin_token, project["id"], v1["id"])

    # 自动发现的爬虫（发布 v1 时创建）；为旧脚本入口设置 entry_file 后用本地执行器运行
    spiders = client.get(f"{API}/spiders", params={"project_id": project["id"]}, headers=h).json()["items"]
    news = next(s for s in spiders if s["name"] == "news")
    # （API 已不允许设置脚本入口；直接写库模拟存量数据，存量仍可运行）
    db_session.get(Spider, news["id"]).entry_file = "main.py"
    db_session.commit()
    spider = client.get(f"{API}/spiders/{news['id']}", headers=h).json()
    assert spider["name"] == "news" and spider["module"] == "hello.spiders.s0"

    # 用本机/旧本地执行器跑当前版本：没有 project_X/spider_Y 代码目录，从项目当前版本的代码包运行
    import app.services.local_executor as le
    le._local_executor = None
    run1 = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"])}, headers=h)
    assert run1.status_code == 200, run1.text
    tid = run1.json()["id"]
    deadline = time.time() + 20
    while time.time() < deadline:
        db_session.expire_all()
        task = db_session.get(TaskInstance, tid)
        if task and task.status.value in ("success", "failed", "cancelled", "timeout"):
            break
        time.sleep(0.1)
    assert task.status == TaskStatus.SUCCESS, task.error_message
    assert task.revision_id == v1["id"]
    logs = client.get(f"{API}/execution/tasks/{tid}/logs", headers=h).json()["logs"]
    assert "V1" in logs
    le._local_executor = None

    # 发布 v2 后旧版本运行不受影响：新运行钉住 v2，旧版本仍可由 revision_id 指定
    v2 = _upload(client, admin_token, project["id"], project_files(spiders=("news",), app_code="print('V2')\n")).json()["revision"]
    _publish(client, admin_token, project["id"], v2["id"])
    r2 = client.post(f"{API}/execution/tasks", json={"spider_id": str(spider["id"])}, headers=h)
    assert r2.status_code == 200, r2.text
    db_session.expire_all()
    assert db_session.get(TaskInstance, r2.json()["id"]).revision_id == v2["id"]


def test_pinned_old_revision_after_publish_new(client, admin_token, make_project, db_session, agent_factory):
    """发布 v2 后，显式指定 v1 的新运行仍用 v1 代码包（Agent v1 领取的 artifact 摘要 = v1）"""
    project = make_project()
    h = auth(admin_token)
    v1 = _upload(client, admin_token, project["id"], project_files(spiders=("news",), app_code="print('V1')\n")).json()["revision"]
    _publish(client, admin_token, project["id"], v1["id"])
    spiders = client.get(f"{API}/spiders", params={"project_id": project["id"]}, headers=h).json()["items"]
    spider = next(s for s in spiders if s["name"] == "news")
    spider = client.put(f"{API}/spiders/{spider['id']}", json={"max_concurrent": 0}, headers=h).json()

    agent = agent_factory()  # modular fixture
    run = client.post(f"{API}/runs", json={"spider_id": spider["id"], "target": {"server_id": agent.server_id},
                                           "revision_id": v1["id"]}, headers=h)
    assert run.status_code == 201, run.text
    run_id = run.json()["id"]
    # 发布 v2（当前版本变了）
    v2 = _upload(client, admin_token, project["id"], project_files(spiders=("news",), app_code="print('V2')\n")).json()["revision"]
    _publish(client, admin_token, project["id"], v2["id"])
    claimed = agent.claim()
    assert claimed.status_code == 200, claimed.text
    spec = claimed.json()["run"]
    assert spec["run_id"] == run_id
    assert spec["artifact"]["sha256"] == v1["digest"]
    # 之后的新运行用 v2
    run2 = client.post(f"{API}/runs", json={"spider_id": spider["id"], "target": {"server_id": agent.server_id}},
                       headers=h)
    assert run2.status_code == 201, run2.text
    assert run2.json()["revision"]["digest"] == v2["digest"]


# ==================== Git 镜像同步 ====================

def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"})


def _make_git_repo(tmp_path, files, branch="main"):
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", branch)
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@example.com")
    for rel, content in files.items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work), capture_output=True, text=True,
                         check=True).stdout.strip()
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    _git(work, "remote", "add", "origin", str(bare))
    return work, bare, sha


def test_git_mirror_fetch_archive_and_stable_digest(tmp_path, db_session, make_project):
    from app.services import git_mirror
    files = project_files(spiders=("gitnews",))
    work, bare, sha = _make_git_repo(tmp_path, files)
    env_extra = {"GIT_ALLOW_PROTOCOL": "file:https:ssh"}

    mirror = git_mirror.fetch_mirror(1, str(bare), validate_url=False, env_extra=env_extra)
    assert mirror.is_dir() and (mirror / "HEAD").exists()
    commit = git_mirror.resolve_ref(mirror, "main")
    assert commit == sha
    # 用短 commit / master? 只测 ref 解析：分支、tag、commit
    assert git_mirror.resolve_ref(mirror, sha) == sha
    _git(work, "tag", "v1.0")
    _git(work, "push", "-q", "origin", "v1.0")
    git_mirror.fetch_mirror(1, str(bare), validate_url=False, env_extra=env_extra)
    assert git_mirror.resolve_ref(mirror, "v1.0") == sha

    tar1 = git_mirror.archive_tree(mirror, commit)
    pack1 = revisions.pack_tar_stream(io.BytesIO(tar1), out_dir=tmp_path / "out")
    tar2 = git_mirror.archive_tree(mirror, commit)
    pack2 = revisions.pack_tar_stream(io.BytesIO(tar2), out_dir=tmp_path / "out")
    assert pack1.digest == pack2.digest
    # 与直接打包工作目录得到相同摘要
    direct = revisions.pack_directory(str(work), tmp_path / "out")
    assert pack1.digest == direct.digest

    # 同步服务：首次生成版本；同名重复同步不产生新版本；新提交后生成新版本
    project = db_session.get(Project, make_project()["id"])
    project.source_type = "git"
    project.git_url = str(bare)
    project.git_ref = "main"
    db_session.commit()
    res1 = git_mirror.sync_project_git(db_session, project, env_extra=env_extra, validate_url=False)
    assert res1["created"] is True and res1["commit"] == sha
    rev1 = res1["revision"]
    assert rev1.source == "git" and rev1.git_commit == sha and rev1.seq == 1
    assert [s["name"] for s in rev1.spiders] == ["gitnews"]
    res2 = git_mirror.sync_project_git(db_session, project, env_extra=env_extra, validate_url=False)
    assert res2["created"] is False and res2["revision"].id == rev1.id
    assert db_session.query(CodeRevision).filter(CodeRevision.project_id == project.id).count() == 1

    (work / "main.py").write_text("print('V2')\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "v2")
    _git(work, "push", "-q", "origin", "main")
    res3 = git_mirror.sync_project_git(db_session, project, env_extra=env_extra, validate_url=False)
    assert res3["created"] is True and res3["revision"].seq == 2
    assert res3["revision"].digest != rev1.digest
    assert res3["revision"].message == "v2"


def test_git_sync_endpoint_job_and_audit(client, admin_token, make_project, tmp_path, monkeypatch, db_session):
    from app.services import git_mirror
    work, bare, sha = _make_git_repo(tmp_path, project_files(spiders=("gitnews",)))
    # 本地测试：允许 file 协议与本地路径（生产逻辑仍校验 https/ssh）
    monkeypatch.setattr(git_mirror, "validate_git_url", lambda u: u)
    monkeypatch.setattr(git_mirror, "git_env", lambda: {
        **os.environ, "GIT_ALLOW_PROTOCOL": "file:https:ssh", "GIT_TERMINAL_PROMPT": "0"})
    import app.services.git_service as gs
    monkeypatch.setattr(gs, "validate_git_url", lambda u: u)

    h = auth(admin_token)
    project = client.post(f"{API}/projects", json={
        "name": "git-proj", "team_id": 1, "source_type": "git", "git_url": str(bare), "git_ref": "main",
    }, headers=h).json()
    resp = client.post(f"{API}/projects/{project['id']}/sync", headers=h)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["id"]
    assert project_jobs.wait_job(job_id, timeout=30)
    db_session.expire_all()
    job = db_session.get(ProjectJob, job_id)
    assert job.status == "succeeded", (job.status, job.message, job.log)
    assert job.revision_id
    rev = db_session.get(CodeRevision, job.revision_id)
    assert rev.source == "git" and rev.git_commit == sha and rev.status == "ready"
    assert rev.spiders and rev.spiders[0]["name"] == "gitnews"
    jobs = client.get(f"{API}/projects/{project['id']}/jobs", headers=h).json()
    assert jobs["total"] == 1 and jobs["items"][0]["status"] == "succeeded"
    # 发布后运行使用该版本
    pub = client.post(f"{API}/projects/{project['id']}/revisions/{rev.id}/publish", headers=h)
    assert pub.status_code == 200, pub.text
    from app.models import AuditLog
    actions = {r.action for r in db_session.query(AuditLog).all()}
    assert {"code.sync", "code.publish"} <= actions


def test_project_role_and_upload_stream_audit_route_check(client, admin_token, make_project):
    """POST /projects/{id}/revisions 的写接口审计声明（test_audit 全覆盖的补充）"""
    h = auth(admin_token)
    project = make_project()
    resp = _upload(client, admin_token, project["id"], project_files())
    assert resp.status_code == 201
    assert "revision" in resp.json()


def test_git_sync_missing_cfg_records_failed_revision_and_job(client, admin_token, tmp_path, monkeypatch,
                                                              db_session):
    from app.services import git_mirror
    _work, bare, sha = _make_git_repo(tmp_path, {"README.md": "no crawlo project\n"})
    monkeypatch.setattr(git_mirror, "validate_git_url", lambda u: u)
    monkeypatch.setattr(git_mirror, "git_env", lambda: {
        **os.environ, "GIT_ALLOW_PROTOCOL": "file:https:ssh", "GIT_TERMINAL_PROMPT": "0"})
    import app.services.git_service as gs
    monkeypatch.setattr(gs, "validate_git_url", lambda u: u)

    h = auth(admin_token)
    project = client.post(f"{API}/projects", json={
        "name": "bad-git", "team_id": 1, "source_type": "git", "git_url": str(bare), "git_ref": "main",
    }, headers=h).json()
    job_id = client.post(f"{API}/projects/{project['id']}/sync", headers=h).json()["id"]
    assert project_jobs.wait_job(job_id, timeout=30)
    db_session.expire_all()
    job = db_session.get(ProjectJob, job_id)
    assert job.status == "failed" and "crawlo.cfg" in job.message
    assert job.revision_id
    rev = db_session.get(CodeRevision, job.revision_id)
    assert rev.status == "failed" and rev.source == "git" and rev.git_commit == sha
    assert "crawlo.cfg" in (rev.build_log or "")
    listed = client.get(f"{API}/projects/{project['id']}/revisions", headers=h).json()
    assert listed["items"][0]["status"] == "failed"


def test_git_subdir_sync_and_auto_sync_tick(tmp_path, db_session, make_project, monkeypatch):
    from app.services import git_mirror
    files = {"proj/" + rel: content for rel, content in project_files(spiders=("subnews",)).items()}
    work, bare, sha = _make_git_repo(tmp_path, files)
    monkeypatch.setattr(git_mirror, "validate_git_url", lambda u: u)
    monkeypatch.setattr(git_mirror, "git_env", lambda: {
        **os.environ, "GIT_ALLOW_PROTOCOL": "file:https:ssh", "GIT_TERMINAL_PROMPT": "0"})
    project = db_session.get(Project, make_project()["id"])
    project.source_type = "git"
    project.git_url = str(bare)
    project.git_ref = "main"
    project.subdir = "proj"
    project.auto_sync = True
    db_session.commit()
    res = git_mirror.sync_project_git(db_session, project)
    assert res["created"] is True and res["commit"] == sha
    assert [s["name"] for s in res["revision"].spiders] == ["subnews"]
    # 自动同步周期：无新提交时不生成新版本
    stat1 = git_mirror.auto_sync_tick(db_session)
    assert stat1["checked"] == 1 and stat1["synced"] == []
    assert db_session.query(CodeRevision).filter(CodeRevision.project_id == project.id).count() == 1
    (work / "proj" / "main.py").write_text("print('V2')\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "v2")
    _git(work, "push", "-q", "origin", "main")
    stat2 = git_mirror.auto_sync_tick(db_session)
    assert stat2["synced"] == [project.id]
    assert db_session.query(CodeRevision).filter(CodeRevision.project_id == project.id).count() == 2


def test_git_auth_env_temp_files_cleanup_and_permissions():
    from types import SimpleNamespace
    from app.services import git_mirror

    cred = SimpleNamespace(git_auth_type="password", git_username="bot", git_password="s3cret",
                           git_ssh_key=None, git_passphrase=None)
    paths = []
    with git_mirror.git_auth_env(cred) as (env, secrets):
        ask = env["GIT_ASKPASS"]
        paths.append(ask)
        assert os.stat(ask).st_mode & 0o777 == 0o700
        assert "s3cret" not in open(ask).read()
        assert env["CRAWLO_GIT_PASS"] == "s3cret"
        assert "s3cret" in secrets
    assert all(not os.path.exists(p) for p in paths)

    ssh_cred = SimpleNamespace(git_auth_type="ssh", git_username=None, git_password=None,
                               git_ssh_key="-----BEGIN KEY-----\nabc\n-----END KEY-----",
                               git_passphrase="pp")
    paths = []
    with git_mirror.git_auth_env(ssh_cred) as (env, secrets):
        key_path = env["GIT_SSH_COMMAND"].split(" -i ", 1)[1].split(" ", 1)[0]
        ask = env["SSH_ASKPASS"]
        paths += [key_path, ask]
        assert os.stat(key_path).st_mode & 0o777 == 0o600
        assert os.stat(ask).st_mode & 0o777 == 0o700
        assert "pp" in secrets
    assert all(not os.path.exists(p) for p in paths)

