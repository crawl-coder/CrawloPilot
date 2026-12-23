"""3.0.x 从模板创建项目 POST /api/v1/projects/from-template：
生成的代码包含 crawlo.cfg、能被静态发现出示例爬虫、自动发布同步爬虫表、参数校验、权限；
与 Crawlo 1.8 `crawlo startproject <name> minimal` 的文件结构一致（有 Crawlo venv 时对照）。"""
import os
import py_compile
import subprocess
import tarfile
import tempfile
from pathlib import Path

import pytest

from conftest import API, auth
from app.core.database import SessionLocal
from app.models import CodeRevision, Project, Spider
from app.services import code_revision as revisions
from app.services import project_template

CRAWLO_PY = os.environ.get("CRAWLO_TEST_PYTHON", "")


def _create(client, token, team_id, **kw):
    body = {"team_id": team_id, "name": kw.pop("name", "模板项目"), "package": "shop_demo",
            "spider_name": "products", "start_url": "http://127.0.0.1:8765/list.html", **kw}
    return client.post(f"{API}/projects/from-template", json=body, headers=auth(token))


def _members(rev_id):
    with SessionLocal() as db:
        rev = db.get(CodeRevision, rev_id)
        path = revisions.ensure_available(rev)
    with tarfile.open(path, "r:gz") as tar:
        return {m.name: (tar.extractfile(m).read().decode() if m.isfile() else None) for m in tar.getmembers()}


def test_create_from_template_publishes_and_discovers(client, admin_token, seed):
    r = _create(client, admin_token, seed["team_a"])
    assert r.status_code == 201, r.text
    body = r.json()
    pid = body["project"]["id"]
    assert body["published"] is True and body["spiders"] == ["products"] and body["template"] == "minimal"
    rev = body["revision"]
    assert rev["source"] == "template" and rev["status"] == "ready" and rev["seq"] == 1
    with SessionLocal() as db:
        project = db.get(Project, pid)
        assert project.current_revision_id == rev["id"] and project.source_type == "upload"
        sp = db.query(Spider).filter(Spider.project_id == pid).all()
        assert [s.name for s in sp] == ["products"] and sp[0].class_name == "ProductsSpider"
    files = _members(rev["id"])
    names = {n.split("/", 1)[1] for n in files if "/" in n and files[n] is not None}
    assert names == {
        "crawlo.cfg", "run.py", "shop_demo/__init__.py", "shop_demo/items.py", "shop_demo/middlewares.py",
        "shop_demo/pipelines.py", "shop_demo/settings.py", "shop_demo/spiders/__init__.py",
        "shop_demo/spiders/products.py",
    }
    text = {n.split("/", 1)[1]: v for n, v in files.items() if v is not None and "/" in n}
    assert "default = shop_demo.settings" in text["crawlo.cfg"]
    assert "SPIDER_MODULES = ['shop_demo.spiders']" in text["shop_demo/settings.py"]
    spider = text["shop_demo/spiders/products.py"]
    assert "name = 'products'" in spider and "start_urls = ['http://127.0.0.1:8765/list.html']" in spider
    assert "allowed_domains = ['127.0.0.1']" in spider and "class ProductsSpider(Spider)" in spider
    assert "from ..items import ShopDemoItem" in spider
    assert "{{" not in "".join(text.values())  # 占位符全部渲染
    # 生成的 Python 文件语法正确（只编译，不执行）
    with tempfile.TemporaryDirectory() as d:
        for name, content in text.items():
            if name.endswith(".py"):
                p = Path(d) / name.replace("/", "_")
                p.write_text(content)
                py_compile.compile(str(p), doraise=True)


def test_create_from_template_without_publish(client, admin_token, seed):
    r = _create(client, admin_token, seed["team_a"], publish=False, package="news_site", spider_name="news")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["published"] is False and body["spiders"] == ["news"]
    with SessionLocal() as db:
        assert db.get(Project, body["project"]["id"]).current_revision_id is None
    # 之后可在版本页发布
    pub = client.post(f"{API}/projects/{body['project']['id']}/revisions/{body['revision']['id']}/publish",
                      headers=auth(admin_token))
    assert pub.status_code == 200, pub.text


@pytest.mark.parametrize("field,value", [
    ("package", "Bad-Name"), ("package", "class"), ("package", "demo1"), ("package", "1abc"),
    ("spider_name", "Bad Name"), ("start_url", "ftp://x"), ("start_url", "http://a'b"), ("start_url", "notaurl"),
])
def test_create_from_template_validation(client, admin_token, seed, field, value):
    before = None
    with SessionLocal() as db:
        before = db.query(Project).count()
    r = _create(client, admin_token, seed["team_a"], **{field: value})
    assert r.status_code == 422, r.text
    with SessionLocal() as db:
        assert db.query(Project).count() == before  # 校验失败不建项目


def test_create_from_template_permission(client, user_token, user2_token, seed):
    # 其他团队的成员不能在 team_a 下建项目（团队对其不可见：404 / 403）
    assert _create(client, user2_token, seed["team_a"]).status_code in (403, 404)


def test_template_render_unit(tmp_path):
    ctx = project_template.template_context("my_proj", "quotes", "https://quotes.example.com:8443/page/1/")
    assert ctx["domain"] == "quotes.example.com" and ctx["spider_class"] == "QuotesSpider"
    assert ctx["package_class"] == "MyProj"
    root = project_template.render_project(tmp_path / "my_proj", ctx)
    assert (root / "crawlo.cfg").is_file() and (root / "my_proj" / "spiders" / "quotes.py").is_file()


@pytest.mark.skipif(not (CRAWLO_PY and os.path.exists(CRAWLO_PY)), reason="需要 CRAWLO_TEST_PYTHON（Crawlo 1.8 venv）")
def test_template_matches_crawlo_startproject_minimal(tmp_path):
    """与 crawlo startproject <name> minimal + genspider 的文件集合一致（只运行 Crawlo CLI 生成参照，不改 Crawlo）"""
    ref = tmp_path / "ref"
    ref.mkdir()
    subprocess.run([CRAWLO_PY, "-m", "crawlo.cli", "startproject", "my_proj", "minimal"], cwd=ref, check=True,
                   capture_output=True, timeout=60)
    subprocess.run([CRAWLO_PY, "-m", "crawlo.cli", "genspider", "quotes", "example.com"], cwd=ref / "my_proj",
                   check=True, capture_output=True, timeout=60)
    ctx = project_template.template_context("my_proj", "quotes", "https://example.com/")
    ours = project_template.render_project(tmp_path / "ours" / "my_proj", ctx)

    def files(root):
        return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

    assert files(ours) == files(ref / "my_proj")
    # 结构性内容一致：配置入口、包内模块与 Crawlo 生成的一致
    for rel in ("crawlo.cfg", "run.py", "my_proj/__init__.py", "my_proj/spiders/__init__.py",
                "my_proj/middlewares.py", "my_proj/pipelines.py"):
        assert (ours / rel).read_text() == (ref / "my_proj" / rel).read_text(), rel
