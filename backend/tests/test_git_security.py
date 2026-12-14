"""S4 Git URL 白名单 / `--` / 协议限制 / 凭据脱敏；S5 git 不执行仓库里的 hooks 与 fsmonitor；
A.2 共享凭据只能由管理员引用；爬虫响应脱敏。"""
import os
import subprocess
from types import SimpleNamespace

import pytest

from app.services.git_service import (
    GitOperationError, GitService, _run_git, git_base_cmd, git_env,
    redact_git_output, validate_branch_name, validate_git_url,
)
from conftest import API, auth


# ---------------------------- URL 校验 ----------------------------

@pytest.mark.parametrize("url", [
    "https://github.com/org/repo.git",
    "https://user:token@gitlab.example.com:8443/group/sub/repo.git",
    "ssh://git@github.com/org/repo.git",
    "ssh://git@host.example.com:2222/org/repo",
    "git@github.com:org/repo.git",
    "deploy_bot@10.0.0.5:repos/app.git",
    "  https://github.com/org/repo.git  ",
])
def test_valid_git_urls(url):
    assert validate_git_url(url) == url.strip()


@pytest.mark.parametrize("url", [
    "",
    "-uhttps://x",
    "--upload-pack=touch /tmp/pwned",
    "file:///etc",
    "FILE:///etc",
    "/var/lib/repos/other.git",
    "./repo",
    "../other_spider/.git",
    "ext::sh -c touch% /tmp/pwned",
    "ext::sh",
    "git://github.com/org/repo.git",
    "http://github.com/org/repo.git",
    "ftp://host/repo.git",
    "https://",
    "https:///path",
    "https://-oProxyCommand=x/repo",
    "ssh://-oProxyCommand=touch%20/tmp/pwned/repo",
    "-oProxyCommand=x@host:path",
    "git@-host:path",
    "git@host:-path",
    "git@host://path",
    "git@host:path with space",
    "https://github.com/org/repo.git\n--upload-pack=x",
    "C:\\repos\\x",
    "host:path",
])
def test_invalid_git_urls(url):
    with pytest.raises(ValueError):
        validate_git_url(url)


@pytest.mark.parametrize("branch", ["-f", "--orphan", "a..b", "a b", "a~1", "x:y", ""])
def test_invalid_branch_names(branch):
    with pytest.raises(ValueError):
        validate_branch_name(branch)


def test_redact_git_output():
    text = ("fatal: unable to access 'https://bot:s3cr%2Ft@git.example.com/r.git/': 403\n"
            "remote: invalid token s3cr/t")
    out = redact_git_output(text, ["s3cr/t"])
    assert "s3cr" not in out and "bot:" not in out
    assert "https://***@git.example.com/r.git/" in out


def test_git_env_restricts_protocols():
    env = git_env({"X": "1"})
    assert env["GIT_ALLOW_PROTOCOL"] == "https:ssh"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["X"] == "1"
    cmd = git_base_cmd()
    assert cmd[:5] == ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


# ---------------------------- 真实 git：hooks / fsmonitor / file 协议 ----------------------------

def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"})


@pytest.fixture
def evil_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.com")
    (repo / "a.py").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    marker = tmp_path / "pwned"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    hooks = repo / ".git" / "hooks"
    for name in ("pre-commit", "commit-msg", "post-commit", "post-checkout", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\ntouch {marker}\n")
        (hooks / name).chmod(0o755)
    _git(repo, "config", "core.fsmonitor", str(script))
    return repo, marker


def test_git_service_ignores_repo_hooks_and_fsmonitor(evil_repo):
    repo, marker = evil_repo
    spider = SimpleNamespace(git_url="https://example.com/r.git", git_auth_type="password",
                             git_username=None, git_password=None, git_ssh_key=None, git_passphrase=None)
    git = GitService(spider, str(repo))
    (repo / "b.py").write_text("b\n")
    assert git.status()["changed_count"] == 1
    git.commit("second", author_name="u", author_email="u@example.com")
    git.checkout("feature", create=True)
    assert not marker.exists(), "仓库里的 hooks / fsmonitor 被执行了"


def test_file_protocol_blocked_even_without_validation(evil_repo, tmp_path):
    repo, _ = evil_repo
    rc, _, err = _run_git(git_base_cmd() + ["clone", "--", f"file://{repo}", str(tmp_path / "c")],
                          cwd=str(tmp_path), env=git_env())
    assert rc != 0
    rc, _, _ = _run_git(git_base_cmd() + ["clone", "--", str(repo), str(tmp_path / "d")],
                        cwd=str(tmp_path), env=git_env())
    assert rc != 0


@pytest.mark.parametrize("bad_url", ["file:///etc", "/tmp/other", "--upload-pack=touch /tmp/x"])
def test_push_pull_reject_bad_stored_url(evil_repo, bad_url):
    repo, marker = evil_repo
    spider = SimpleNamespace(git_url=bad_url, git_auth_type="password",
                             git_username=None, git_password=None, git_ssh_key=None, git_passphrase=None)
    git = GitService(spider, str(repo))
    with pytest.raises(GitOperationError):
        git.push()
    with pytest.raises(GitOperationError):
        git.pull()
    assert not marker.exists()


def test_checkout_rejects_option_like_branch(evil_repo):
    repo, _ = evil_repo
    spider = SimpleNamespace(git_url="https://example.com/r.git", git_auth_type="password",
                             git_username=None, git_password=None, git_ssh_key=None, git_passphrase=None)
    with pytest.raises(GitOperationError):
        GitService(spider, str(repo)).checkout("--orphan", create=False)


# ---------------------------- 接口层 ----------------------------

@pytest.mark.parametrize("url", ["file:///etc", "--upload-pack=x", "ext::sh -c x", "git://h/r.git", "/srv/repo"])
def test_spider_create_rejects_bad_git_url(client, admin_token, make_project, url):
    project = make_project()
    resp = client.post(f"{API}/spiders", json={"name": "s", "project_id": project["id"], "git_url": url},
                       headers=auth(admin_token))
    assert resp.status_code == 400


def test_spider_create_rejects_bad_branch(client, admin_token, make_project):
    project = make_project()
    resp = client.post(f"{API}/spiders", json={"name": "s", "project_id": project["id"],
                                                "git_url": "https://h/r.git", "git_branch": "--orphan"},
                       headers=auth(admin_token))
    assert resp.status_code == 400


@pytest.mark.parametrize("url", ["file:///etc", "-x"])
def test_project_create_update_reject_bad_git_url(client, admin_token, make_project, seed, url):
    h = auth(admin_token)
    resp = client.post(f"{API}/projects", json={"name": "p", "team_id": seed["team_a"], "git_url": url}, headers=h)
    assert resp.status_code == 400
    project = make_project()
    assert client.put(f"{API}/projects/{project['id']}", json={"git_url": url}, headers=h).status_code == 400


def test_clone_rejects_legacy_bad_url(client, admin_token, make_spider, db_session, upload_dir):
    """升级前已入库的非法地址：clone 时同样拒绝"""
    from app.models import Spider
    spider = make_spider()
    db_session.query(Spider).filter(Spider.id == spider["id"]).update({"git_url": "file:///etc"})
    db_session.commit()
    resp = client.post(f"{API}/spiders/{spider['id']}/git/clone", headers=auth(admin_token))
    assert resp.status_code == 400


# ---------------------------- A.2 共享凭据 ----------------------------

@pytest.fixture
def shared_cred(db_session, seed):
    from app.models import GitCredential
    cred = GitCredential(name="bot", auth_type="password", username="bot", password="x", created_by=seed["admin"])
    db_session.add(cred)
    db_session.commit()
    return cred.id


def test_non_admin_cannot_reference_shared_credential(client, user_token, make_project, make_spider, shared_cred,
                                                      seed):
    project = make_project(team_id=seed["team_a"])
    h = auth(user_token)
    resp = client.post(f"{API}/spiders", json={"name": "s", "project_id": project["id"],
                                                "git_url": "https://attacker.example/r.git",
                                                "git_credential_id": shared_cred}, headers=h)
    assert resp.status_code == 403

    spider = make_spider(project_id=project["id"], token=user_token)
    resp = client.put(f"{API}/spiders/{spider['id']}", json={"git_credential_id": shared_cred}, headers=h)
    assert resp.status_code == 403


def test_admin_can_reference_shared_credential(client, admin_token, make_project, shared_cred):
    project = make_project()
    resp = client.post(f"{API}/spiders", json={"name": "s", "project_id": project["id"],
                                                "git_url": "https://git.example/r.git",
                                                "git_credential_id": shared_cred}, headers=auth(admin_token))
    assert resp.status_code == 201
    assert resp.json()["git_credential_id"] == shared_cred


def test_non_admin_can_keep_existing_reference_when_editing(client, admin_token, user_token, make_project,
                                                            shared_cred, seed):
    """管理员已设置的共享凭据引用，普通用户编辑其他字段（表单原样回传 id）时不报错"""
    project = make_project(team_id=seed["team_a"])
    created = client.post(f"{API}/spiders", json={"name": "s", "project_id": project["id"],
                                                   "git_url": "https://git.example/r.git",
                                                   "git_credential_id": shared_cred}, headers=auth(admin_token)).json()
    resp = client.put(f"{API}/spiders/{created['id']}",
                      json={"description": "d", "git_credential_id": shared_cred}, headers=auth(user_token))
    assert resp.status_code == 200


# ---------------------------- 爬虫响应脱敏 ----------------------------

SECRET_FIELDS = ("git_password", "git_ssh_key", "git_passphrase")


def test_spider_responses_have_no_secrets(client, admin_token, make_project):
    project = make_project()
    h = auth(admin_token)
    created = client.post(f"{API}/spiders", json={
        "name": "s", "project_id": project["id"], "git_url": "git@h.example:r.git", "git_auth_type": "ssh",
        "git_ssh_key": "-----BEGIN KEY-----", "git_passphrase": "pp-secret", "git_password": "pw-secret",
    }, headers=h)
    assert created.status_code == 201
    sid = created.json()["id"]
    responses = [
        created.json(),
        client.get(f"{API}/spiders/{sid}", headers=h).json(),
        client.put(f"{API}/spiders/{sid}", json={"description": "d"}, headers=h).json(),
        *client.get(f"{API}/spiders", headers=h).json()["items"],
    ]
    for body in responses:
        for field in SECRET_FIELDS:
            assert field not in body, (field, body)
        assert body["has_git_ssh_key"] is True
        assert body["has_git_passphrase"] is True
        assert body["has_git_password"] is True
        assert "pp-secret" not in str(body) and "BEGIN KEY" not in str(body)
