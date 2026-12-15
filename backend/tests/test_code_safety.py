"""S3 安全解压 + S5 文件路径校验。"""
import io
import os
import tarfile
import zipfile

import pytest

from conftest import API, auth


# ---------------------------- 工具 ----------------------------

def _tar_bytes(members, mode="w:gz"):
    """members: [(TarInfo, data_bytes_or_None)]"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for info, data in members:
            if data is not None:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            else:
                tf.addfile(info)
    return buf.getvalue()


def _file(name, data=b"x"):
    return tarfile.TarInfo(name), data


def _upload(client, token, spider_id, filename, content):
    return client.post(
        f"{API}/spiders/{spider_id}/upload",
        files={"file": (filename, content, "application/octet-stream")},
        headers=auth(token),
    )


def _code_dir(upload_dir, spider):
    return upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"


# ---------------------------- S3：恶意压缩包 ----------------------------

def _symlink(name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    return info, None


def _hardlink(name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE
    info.linkname = target
    return info, None


def _special(name, typ):
    info = tarfile.TarInfo(name)
    info.type = typ
    return info, None


@pytest.mark.parametrize("members", [
    [_symlink("evil", "/etc")],
    [_symlink("pkg/link.py", "../../../../etc/passwd")],
    [_file("run.py"), _hardlink("hard", "/etc/passwd")],
    [_special("dev", tarfile.CHRTYPE)],
    [_special("blk", tarfile.BLKTYPE)],
    [_special("fifo", tarfile.FIFOTYPE)],
    [_file("/etc/cron.d/evil")],
    [_file("../escape.py")],
    [_file("pkg/../../escape.py")],
], ids=["symlink-abs", "symlink-rel", "hardlink", "chardev", "blockdev", "fifo", "abs-path",
        "dotdot", "nested-dotdot"])
def test_upload_rejects_malicious_tar(client, admin_token, make_spider, upload_dir, members):
    spider = make_spider()
    resp = _upload(client, admin_token, spider["id"], "code.tar.gz", _tar_bytes(members))
    assert resp.status_code == 400, resp.text
    # 整包拒绝，不留半成品
    code_dir = _code_dir(upload_dir, spider)
    assert not code_dir.exists() or list(code_dir.iterdir()) == []


def test_upload_rejects_zip_symlink(client, admin_token, make_spider, upload_dir):
    spider = make_spider()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    resp = _upload(client, admin_token, spider["id"], "code.zip", buf.getvalue())
    assert resp.status_code == 400
    assert "链接" in resp.json()["detail"]


@pytest.mark.parametrize("name", ["../evil.py", "/abs/evil.py", "a/../../evil.py"])
def test_upload_rejects_zip_slip(client, admin_token, make_spider, upload_dir, name):
    spider = make_spider()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, "x")
    assert _upload(client, admin_token, spider["id"], "code.zip", buf.getvalue()).status_code == 400
    assert not (upload_dir / "evil.py").exists()


def test_upload_skips_git_dir(client, admin_token, make_spider, upload_dir):
    """上传包里的 .git（含 hooks / config）整体跳过；V3 P3 上传在项目上生成版本"""
    spider = make_spider()
    data = _tar_bytes([
        _file("crawlo.cfg", b"[settings]\ndefault = pkg.settings\n"),
        _file("run.py", b"print(1)\n"),
        _file(".git/config", b"[core]\n\tfsmonitor = touch /tmp/pwned\n"),
        _file(".git/hooks/pre-commit", b"#!/bin/sh\n"),
        _file("__MACOSX/._run.py", b"junk"),
    ])
    resp = _upload(client, admin_token, spider["id"], "code.tgz", data)
    assert resp.status_code == 200, resp.text
    tree = resp.json()["files"]
    names = {c["name"] for c in tree["children"]}
    assert "run.py" in names and "crawlo.cfg" in names
    assert ".git" not in names and "__MACOSX" not in names


def test_upload_extract_size_and_count_limits(client, admin_token, make_spider, upload_dir, monkeypatch):
    from app.services import safe_archive
    spider = make_spider()

    monkeypatch.setattr(safe_archive, "MAX_EXTRACT_FILES", 3)
    data = _tar_bytes([_file(f"f{i}.py") for i in range(5)], mode="w")
    resp = _upload(client, admin_token, spider["id"], "code.tar", data)
    assert resp.status_code == 400 and "文件数" in resp.json()["detail"]

    monkeypatch.setattr(safe_archive, "MAX_EXTRACT_FILES", 10000)
    monkeypatch.setattr(safe_archive, "MAX_EXTRACT_BYTES", 1000)
    data = _tar_bytes([_file("big.bin", b"\0" * 5000)])
    resp = _upload(client, admin_token, spider["id"], "code.tar.gz", data)
    assert resp.status_code == 400 and "大小" in resp.json()["detail"]


def test_upload_zip_bomb_lying_about_size(client, admin_token, make_spider, upload_dir, monkeypatch):
    """按实际写出的字节计数，不信任包内声明的大小"""
    from app.services import safe_archive
    monkeypatch.setattr(safe_archive, "MAX_EXTRACT_BYTES", 1000)
    spider = make_spider()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"\0" * 100000)
    resp = _upload(client, admin_token, spider["id"], "code.zip", buf.getvalue())
    assert resp.status_code == 400


def test_upload_streaming_size_limit(client, admin_token, make_spider, upload_dir, monkeypatch):
    from app.services import safe_archive
    monkeypatch.setattr(safe_archive, "MAX_UPLOAD_BYTES", 10)
    spider = make_spider()
    resp = _upload(client, admin_token, spider["id"], "code.zip", b"PK" + b"\0" * 100)
    assert resp.status_code == 413


@pytest.mark.parametrize("filename,mode", [
    ("code.tar", "w"), ("code.tar.gz", "w:gz"), ("code.tgz", "w:gz"), ("code.tar.bz2", "w:bz2"),
])
def test_upload_accepts_frontend_extensions(client, admin_token, make_spider, upload_dir, filename, mode):
    spider = make_spider()
    data = _tar_bytes([
        _file("pkg/crawlo.cfg", b"[settings]\ndefault = pkg.settings\n"),
        _file("pkg/run.py", b"ok\n"),
    ], mode=mode)
    resp = _upload(client, admin_token, spider["id"], filename, data)
    assert resp.status_code == 200, resp.text
    rev_id = resp.json()["revision"]["id"]
    got = client.get(f"{API}/projects/{spider['project_id']}/revisions/{rev_id}/content",
                     params={"path": "run.py"}, headers=auth(admin_token))
    assert got.status_code == 200 and got.json()["content"] == "ok\n"   # 单顶层目录被拍平


def test_upload_keeps_exec_bit_only(client, admin_token, make_spider, upload_dir, db_session):
    import gzip
    import tarfile
    from app.models import CodeRevision
    from app.services import code_revision as revisions

    spider = make_spider()
    info, data = _file("run.sh", b"#!/bin/sh\n")
    info.mode = 0o4777  # setuid + 全员可写
    cfg, cfg_data = _file("crawlo.cfg", b"[settings]\n")
    resp = _upload(client, admin_token, spider["id"], "code.tar",
                   _tar_bytes([(cfg, cfg_data), (info, data)], mode="w"))
    assert resp.status_code == 200, resp.text
    rev = db_session.get(CodeRevision, resp.json()["revision"]["id"])
    with tarfile.open(revisions.artifact_path(rev), "r:gz") as tar:
        mode = tar.getmember("code/run.sh").mode & 0o7777
    assert mode & 0o4000 == 0 and mode & 0o022 == 0 and mode & 0o100


# ---------------------------- S5：文件路径 ----------------------------

@pytest.fixture
def code_env(client, admin_token, make_spider, upload_dir):
    """两个爬虫：spider_1 与 spider_10，用于验证字符串前缀比较的漏洞"""
    s1 = make_spider(name="s1")
    s2 = make_spider(project_id=s1["project_id"], name="s2")
    d1 = _code_dir(upload_dir, s1)
    d1.mkdir(parents=True)
    (d1 / "run.py").write_text("one\n")
    (d1 / ".git").mkdir()
    (d1 / ".git" / "config").write_text("[core]\n")
    d2 = _code_dir(upload_dir, s2)
    d2.mkdir(parents=True)
    (d2 / "secret.py").write_text("neighbour\n")
    return {"s1": s1, "s2": s2, "d1": d1, "d2": d2, "h": auth(admin_token)}


@pytest.mark.parametrize("path", [
    "../spider_{s2}/secret.py",
    "../../project_{p}/spider_{s2}/secret.py",
    "/etc/passwd",
    "pkg/../../spider_{s2}/secret.py",
    ".git/config",
    ".GIT/config",
    "sub/.git/config",
    "a\\..\\..\\spider_{s2}\\secret.py",
])
def test_read_rejects_traversal(client, code_env, path):
    path = path.format(s2=code_env["s2"]["id"], p=code_env["s1"]["project_id"])
    resp = client.get(f"{API}/spiders/{code_env['s1']['id']}/files/content", params={"path": path},
                      headers=code_env["h"])
    assert resp.status_code == 400, f"{path} -> {resp.status_code} {resp.text}"
    assert "neighbour" not in resp.text


@pytest.mark.parametrize("path", [".git/hooks/pre-commit", ".git/config", "../x.py", "", "/tmp/x.py"])
def test_write_rejects_bad_paths(client, code_env, path):
    """V3 P3：在线编辑写接口已下线（404 / 405），不会修改任何文件"""
    resp = client.post(f"{API}/spiders/{code_env['s1']['id']}/files/content",
                       json={"path": path or " ", "content": "#!/bin/sh\ntouch /tmp/pwned\n"}, headers=code_env["h"])
    assert resp.status_code in (404, 405), resp.text
    assert not (code_env["d1"] / ".git" / "hooks").exists()
    assert (code_env["d1"] / ".git" / "config").read_text() == "[core]\n"


@pytest.mark.parametrize("path", ["", ".", "./", "sub/..", ".git", "../spider_{s2}"])
def test_delete_rejects_root_and_escape(client, code_env, path):
    path = path.format(s2=code_env["s2"]["id"])
    resp = client.delete(f"{API}/spiders/{code_env['s1']['id']}/files", params={"path": path},
                         headers=code_env["h"])
    assert resp.status_code in (404, 405)
    assert (code_env["d1"] / "run.py").exists()
    assert (code_env["d2"] / "secret.py").exists()


def test_create_rejects_git_dir(client, code_env):
    resp = client.post(f"{API}/spiders/{code_env['s1']['id']}/files/create",
                       params={"path": ".git/hooks/post-checkout"}, headers=code_env["h"])
    assert resp.status_code in (404, 405)


def test_symlinks_are_not_followed(client, code_env, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("outside\n")
    os.symlink(outside, code_env["d1"] / "link.py")
    os.symlink(tmp_path, code_env["d1"] / "linkdir")
    sid = code_env["s1"]["id"]
    h = code_env["h"]

    assert client.get(f"{API}/spiders/{sid}/files/content", params={"path": "link.py"}, headers=h).status_code == 400
    assert client.get(f"{API}/spiders/{sid}/files/content", params={"path": "linkdir/outside.py"},
                      headers=h).status_code == 400
    resp = client.post(f"{API}/spiders/{sid}/files/content", json={"path": "link.py", "content": "pwned"}, headers=h)
    assert resp.status_code in (404, 405)
    assert outside.read_text() == "outside\n"

    tree = client.get(f"{API}/spiders/{sid}/files/tree", headers=h).json()
    names = {c["name"] for c in tree["children"]}
    assert "link.py" not in names and "linkdir" not in names


def test_online_edit_endpoints_are_removed(client, code_env):
    """V3 P3 下线在线编辑与 Git 写操作：只保留只读浏览与同步 / 上传 / 发布"""
    sid = code_env["s1"]["id"]
    h = code_env["h"]
    assert client.post(f"{API}/spiders/{sid}/files/create", params={"path": "pkg/new.py"},
                       headers=h).status_code in (404, 405)
    assert client.post(f"{API}/spiders/{sid}/files/content", json={"path": "pkg/new.py", "content": "hi\n"},
                       headers=h).status_code in (404, 405)
    assert client.delete(f"{API}/spiders/{sid}/files", params={"path": "pkg"},
                         headers=h).status_code in (404, 405)
    for path, body in (
        (f"/spiders/{sid}/git/commit", {"message": "x"}),
        (f"/spiders/{sid}/git/push", None),
        (f"/spiders/{sid}/git/pull", None),
        (f"/spiders/{sid}/git/checkout", {"branch": "main"}),
    ):
        resp = client.post(f"{API}{path}", json=body, headers=h) if body is not None else client.post(f"{API}{path}", headers=h)
        assert resp.status_code in (404, 405), (path, resp.status_code)
    # 只读浏览仍可用
    got = client.get(f"{API}/spiders/{sid}/files/content", params={"path": "./run.py"}, headers=h).json()
    assert got["content"] == "one\n"
    assert not (code_env["d1"] / "pkg").exists()


def test_missing_spider_dir_does_not_fall_back_to_neighbour(client, admin_token, make_spider, upload_dir, code_env):
    """爬虫自己的代码目录不存在时不再回退到项目下的其他目录（B.3）"""
    s3 = make_spider(project_id=code_env["s1"]["project_id"], name="s3")
    resp = client.get(f"{API}/spiders/{s3['id']}/files/content", params={"path": "secret.py"},
                      headers=auth(admin_token))
    assert resp.status_code == 400
    assert "neighbour" not in resp.text


def test_rename_validates_new_name(code_env):
    from app.services.file_service import FileService
    fs = FileService(str(code_env["d1"]))
    for bad in ("../../evil.py", "a/b.py", ".git", "..", ""):
        assert fs.rename_file("run.py", bad)["success"] is False, bad
    assert (code_env["d1"] / "run.py").exists()
    assert fs.rename_file("run.py", "main.py")["success"] is True
    assert (code_env["d1"] / "main.py").exists()
