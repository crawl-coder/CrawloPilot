"""迁移 p3_code 的存量项目拆分 / 合并、版本迁移与幂等（独立临时 SQLite 库）。"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

BACKEND_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("crawlopilot_migrate_p3", BACKEND_DIR / "scripts" / "migrate.py")
migrate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = migrate
_spec.loader.exec_module(migrate)


def _upgrade(engine, rev):
    with engine.begin() as conn:
        command.upgrade(migrate.alembic_config(conn), rev)


def _p3_module():
    spec = importlib.util.spec_from_file_location("p3_code_mod", BACKEND_DIR / "alembic" / "versions" / "p3_code.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_files(root: Path, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def _git_commit_dir(path: Path) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["git", "init", "-q", "-b", "main"],
                 ["git", "config", "user.name", "t"],
                 ["git", "config", "user.email", "t@example.com"],
                 ["git", "add", "-A"],
                 ["git", "commit", "-q", "-m", "legacy"]):
        subprocess.run(args, cwd=str(path), check=True, capture_output=True, env=env)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(path), check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture
def legacy_db(tmp_path, upload_dir):
    """在 p2_merge 结构上造存量项目 / 爬虫 / 代码目录 / P1 按爬虫版本。"""
    from app.services import code_revision as revisions

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'p3.sqlite'}")
    _upgrade(engine, "p2_merge")
    now = "2026-01-01 00:00:00"
    with engine.begin() as conn:
        x = lambda sql, **p: conn.execute(sa.text(sql), p)  # noqa: E731
        x("INSERT INTO team (id, name, slug, created_at) VALUES (1, 't', 't', :n)", n=now)
        x("INSERT INTO project (id, name, team_id) VALUES (1, 'old', 1), (2, 'single', 1)")
        spiders = [
            # id, project, name, git_url, git_branch
            (1, 1, "a", "https://git.example/repoA.git", "main"),
            (2, 1, "b", "https://git.example/repoA.git", "main"),
            (3, 1, "c", "https://git.example/repoB.git", "dev"),
            (4, 1, "d", None, None),
            (5, 2, "e", "https://git.example/repoA.git", "main"),
        ]
        for sid, pid, name, url, branch in spiders:
            x("INSERT INTO spider (id, name, project_id, git_url, git_branch, status) "
              "VALUES (:i, :n, :p, :u, :b, 'ACTIVE')",
              i=sid, n=name, p=pid, u=url, b=branch)
        x("INSERT INTO schedule (id, name, project_id, spider_id, spider_name, schedule_type, enabled) "
          "VALUES (1, 'sa', 1, 1, 'a', 'CRON', 1), (2, 'sc', 1, 3, 'c', 'CRON', 1)")
        x("INSERT INTO task_instance (id, project_id, spider_id, spider_name, status, trigger, attempt, desired_state, created_at) "
          "VALUES (1, 1, 3, 'c', 'SUCCESS', 'manual', 1, 'run', :n), "
          "(2, 1, 2, 'b', 'SUCCESS', 'manual', 1, 'run', :n)", n=now)
        # 旧 P1 按爬虫版本（spider_id + seq）
        revs = [
            (1, 1, 3, 1, "aaaa" + "0" * 60, "artifacts/a.tar.gz", "snapshot", now),
            (2, 1, 1, 1, "bbbb" + "0" * 60, "artifacts/b.tar.gz", "snapshot", now),
            (3, 1, 2, 1, "bbbb" + "0" * 60, "artifacts/b.tar.gz", "snapshot", now),
            (4, 1, 2, 2, "cccc" + "0" * 60, "artifacts/c.tar.gz", "snapshot", now),
        ]
        for rid, pid, sid, seq, digest, key, source, created in revs:
            x("INSERT INTO code_revision (id, project_id, spider_id, seq, digest, artifact_key, size, source, status, created_at) "
              "VALUES (:i, :p, :s, :q, :d, :k, 100, :src, 'ready', :c)",
              i=rid, p=pid, s=sid, q=seq, d=digest, k=key, src=source, c=created)
        x("UPDATE task_instance SET revision_id = 1 WHERE id = 1")
        x("UPDATE task_instance SET revision_id = 3 WHERE id = 2")  # 指向将被去重的 rev 3

    # 代码目录（旧布局 project_{旧项目id}/spider_{spider_id}）
    d1 = upload_dir / "project_1" / "spider_1"
    _write_files(d1, {
        "crawlo.cfg": "[settings]\ndefault = hello.settings\n",
        "hello/__init__.py": "",
        "hello/settings.py": "SPIDER_MODULES = ['hello.spiders']\n",
        "hello/spiders/a.py": "from crawlo import Spider\nclass ASpider(Spider):\n    name = 'a'\n",
    })
    commit_sha = _git_commit_dir(d1)
    d2 = upload_dir / "project_1" / "spider_2"
    _write_files(d2, {
        "crawlo.cfg": "[settings]\ndefault = hello.settings\n",
        "hello/__init__.py": "",
        "hello/settings.py": "SPIDER_MODULES = ['hello.spiders']\n",
        "hello/spiders/b.py": "from crawlo import Spider\nclass BSpider(Spider):\n    name = 'b'\n",
        "extra.txt": "only in spider 2\n",
    })
    d3 = upload_dir / "project_1" / "spider_3"
    _write_files(d3, {
        "crawlo.cfg": "[settings]\ndefault = other.settings\n",
        "other/__init__.py": "",
        "other/settings.py": "SPIDER_MODULES = ['other.spiders']\n",
        "other/spiders/c.py": "from crawlo import Spider\nclass CSpider(Spider):\n    name = 'c'\n",
    })
    d4 = upload_dir / "project_1" / "spider_4"
    _write_files(d4, {"crawlo.cfg": "[settings]\n", "script.py": "print(1)\n"})
    d5 = upload_dir / "project_2" / "spider_5"
    _write_files(d5, {
        "crawlo.cfg": "[settings]\ndefault = solo.settings\n",
        "solo/__init__.py": "",
        "solo/settings.py": "SPIDER_MODULES = ['solo.spiders']\n",
        "solo/spiders/e.py": "from crawlo import Spider\nclass ESpider(Spider):\n    name = 'e'\n",
    })
    yield engine, {"commit_sha": commit_sha, "pack_d1": revisions.pack_directory(str(d1), upload_dir / "artifacts" / ".tmp").digest}
    engine.dispose()


def test_p3_migration_splits_merges_and_idempotent(legacy_db):
    from app.services import code_revision as revisions
    from app.services import legacy_project_migration  # 同一函数也导出在服务模块

    engine, meta = legacy_db
    _upgrade(engine, "p3_code")

    proj = sa.Table("project", sa.MetaData(), autoload_with=engine)
    sp = sa.Table("spider", sa.MetaData(), autoload_with=engine)
    sched = sa.Table("schedule", sa.MetaData(), autoload_with=engine)
    task = sa.Table("task_instance", sa.MetaData(), autoload_with=engine)
    rev = sa.Table("code_revision", sa.MetaData(), autoload_with=engine)
    with engine.connect() as conn:
        projects = {r.id: r for r in conn.execute(sa.select(proj).order_by(proj.c.id))}
        spiders = {r.id: r for r in conn.execute(sa.select(sp).order_by(sp.c.id))}
        schedules = {r.id: r for r in conn.execute(sa.select(sched).order_by(sched.c.id))}
        tasks = {r.id: r for r in conn.execute(sa.select(task).order_by(task.c.id))}
        revs = {r.id: r for r in conn.execute(sa.select(rev).order_by(rev.c.id))}

    # 合并 / 拆分：原项目 1 保留给 repoA/main（a+b），repoB/dev → old/c，上传 → old/d，单爬虫项目不变
    assert projects[1].name == "old" and projects[1].source_type == "git"
    assert projects[1].git_url == "https://git.example/repoA.git" and projects[1].git_ref == "main"
    names = {r.name: r for r in projects.values()}
    assert {"old", "old/c", "old/d", "single"} == set(names)
    pc, pd = names["old/c"], names["old/d"]
    assert pc.source_type == "git" and pc.git_url == "https://git.example/repoB.git" and pc.git_ref == "dev"
    assert pd.source_type == "upload"
    assert projects[2].source_type == "git" and projects[2].git_url == "https://git.example/repoA.git"
    # 爬虫行原地保留，project_id 跟随；团队不变
    assert (spiders[1].project_id, spiders[2].project_id) == (1, 1)
    assert spiders[3].project_id == pc.id and spiders[4].project_id == pd.id and spiders[5].project_id == 2
    assert spiders[1].module == "hello.spiders.a" and spiders[3].module == "other.spiders.c"
    assert spiders[1].missing is False and spiders[1].enabled is True
    # 调度 / 历史任务的 project_id 跟随新项目
    assert schedules[1].project_id == 1 and schedules[2].project_id == pc.id
    assert tasks[1].project_id == pc.id and tasks[2].project_id == 1

    # 旧按爬虫版本：rev1 挂到 old/c；rev3 与 rev2 同 digest 去重，任务 2 改指 rev2；merged 项目 seq 重新编号
    assert revs[1].project_id == pc.id and revs[1].spider_id == 3
    assert 3 not in revs
    assert tasks[2].revision_id == revs[2].id
    legacy_merged = sorted([r for r in revs.values() if r.project_id == 1 and r.digest in (
        "bbbb" + "0" * 60, "cccc" + "0" * 60)], key=lambda r: r.seq)
    assert [r.seq for r in legacy_merged] == [1, 2]

    # 每个项目当前版本 = 代码目录当前内容打包（source=migrated）
    merged_current = revs[projects[1].current_revision_id]
    assert merged_current.source == "migrated" and merged_current.seq == 3
    assert merged_current.digest == meta["pack_d1"]
    assert merged_current.git_commit == meta["commit_sha"]
    assert merged_current.spiders[0]["name"] == "a"
    # a+b 两个爬虫目录内容不同：两个都已打包为版本
    digs = {r.digest for r in revs.values() if r.project_id == 1}
    assert len(digs) >= 4 and meta["pack_d1"] in digs
    current_c = revs[pc.current_revision_id]
    assert current_c.source == "migrated" and current_c.seq == 2 and current_c.git_commit is None
    assert current_c.spiders[0]["name"] == "c"
    current_d = revs[pd.current_revision_id]
    assert current_d.source == "migrated" and current_d.spiders == []
    current_e = revs[projects[2].current_revision_id]
    assert current_e.source == "migrated" and current_e.spiders[0]["name"] == "e"
    assert revisions.artifact_path(merged_current).exists()

    # 幂等：再执行一次 migrate_legacy_projects 不产生任何变化
    with engine.connect() as conn:
        before = (conn.execute(sa.text("SELECT COUNT(*) FROM project")).scalar(),
                  conn.execute(sa.text("SELECT COUNT(*) FROM code_revision")).scalar(),
                  conn.execute(sa.text("SELECT current_revision_id FROM project WHERE id=1")).scalar())
    with engine.begin() as conn:
        stats = _p3_module().migrate_legacy_projects(conn)
    assert stats["projects_created"] == 0 and stats["revisions_created"] == 0
    with engine.connect() as conn:
        after = (conn.execute(sa.text("SELECT COUNT(*) FROM project")).scalar(),
                 conn.execute(sa.text("SELECT COUNT(*) FROM code_revision")).scalar(),
                 conn.execute(sa.text("SELECT current_revision_id FROM project WHERE id=1")).scalar())
    assert before == after
    assert legacy_project_migration.migrate_legacy_projects.__name__ == "migrate_legacy_projects"
