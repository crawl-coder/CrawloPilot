"""Agent v1（agent/crawlo_agent_v1.py）的单元测试与端到端测试。

单元：命令拼接与后端参考实现一致、解包安全、代码包摘要、子进程环境白名单、日志 offset 上传（重叠 / 空洞 / 413 / 截断）。

端到端：uvicorn 在空闲高位端口起真实后端（本进程内线程、测试库 SQLite），库里直接建服务器 + 注册令牌 +
一个 server_id 指向它的运行，以子进程启动真实 Agent（--once），断言：
- Crawlo 1.8 项目（本地 mock 站）运行成功、items > 0、日志按 offset 完整上传、统计入库、事件序列正确；
- 停止指令（无输出也能在心跳间隔 + 2 s 内停止）、本地超时（SIGTERM 被忽略时宽限后 SIGKILL）；
- Agent 在任务运行中被 SIGKILL 后重启：进程仍在 → 接管至正常结束；进程在 Agent 不在时结束 → 按 exit.json 补发；
  进程也没了且无退出记录 → FAILED(agent_lost)；
- 代码包摘要不符被拒（env_error）、依赖安装失败（env_error，真实 venv + pip）。

需要 Crawlo 1.8 的 venv（CRAWLO_PY），没有时端到端用例跳过。
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agent_loader import AGENT_V1_PATH, load_agent_v1
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app as fastapi_app
from app.models import DeployMode, RunEvent, RunWorker, Server, Spider, TaskInstance, TaskStatus
from app.services import agent_v1 as svc
from app.services import code_revision as revisions
from app.services import crawlo_command
from app.core.time_utils import cn_now

S = TaskStatus
# 端到端用例需要一个装好 Crawlo 1.8 的解释器与 Crawlo 仓库里的 demo_server.py，
# 通过环境变量指定（例如 CRAWLO_TEST_PYTHON=<Crawlo 仓库>/.venv/bin/python、
# CRAWLO_DEMO_SERVER=<Crawlo 仓库>/examples/simple_quickstart/demo_server.py）；未设置时跳过。
CRAWLO_PY = os.environ.get("CRAWLO_TEST_PYTHON", "")
DEMO_SERVER = os.environ.get("CRAWLO_DEMO_SERVER", "")
AGENT_INTERPRETER = os.environ.get("CRAWLO_AGENT_TEST_INTERPRETER", sys.executable)  # 跑 Agent 的解释器
HAVE_CRAWLO = bool(CRAWLO_PY and DEMO_SERVER) and os.path.exists(CRAWLO_PY) and os.path.exists(DEMO_SERVER)
needs_crawlo = pytest.mark.skipif(not HAVE_CRAWLO, reason="需要设置 CRAWLO_TEST_PYTHON 与 CRAWLO_DEMO_SERVER（Crawlo 1.8 venv 与 demo_server.py）")

agentmod = load_agent_v1()


# ===========================================================================
# 单元测试
# ===========================================================================
@pytest.mark.parametrize("command", [
    {"kind": "crawlo", "spider": "news", "fresh": True,
     "settings": {"STATS_RECORD_DIR": "${RUN_DIR}/stats", "CRON_ENABLED": "False", "A": "x y;z", "B": '{"k":1}'},
     "spider_args": {"z": "1", "a": "has space"}, "args": ["-s", "LOG_LEVEL=INFO", "--mode", "standalone"]},
    {"kind": "crawlo", "spider": "s", "fresh": False, "settings": {}, "spider_args": {}, "args": []},
    {"kind": "script", "interpreter": "python", "file": "job.py", "args": ["--x", "1 2"]},
    {"kind": "script", "interpreter": "bash", "file": "run.sh", "args": []},
])
def test_argv_matches_backend(command):
    run_dir = "/data/runs/7-1"
    assert agentmod.argv_from_command(command, "/venv/bin/python", run_dir) == \
        crawlo_command.argv_from_command(command, "/venv/bin/python", run_dir)


def test_argv_from_backend_command_spec():
    """后端 build_command_spec 生成的 command（含平台强制项）→ 两边 argv 一致，且 ${RUN_DIR} 已替换"""
    cmd = crawlo_command.build_command_spec(
        "news", None, settings={"CONCURRENCY": 4, "X": None, "D": {"b": 1}}, spider_args={"p": True},
        legacy_args="-s LOG_LEVEL=INFO --mode standalone",
        forced_settings={"STATS_RECORD_DIR": "${RUN_DIR}/stats", "CRON_ENABLED": False})
    a = agentmod.argv_from_command(cmd, "py", "/r")
    assert a == crawlo_command.argv_from_command(cmd, "py", "/r")
    assert "STATS_RECORD_DIR=/r/stats" in a and "--fresh" in a
    with pytest.raises(ValueError):
        agentmod.argv_from_command({"kind": "shell"}, "py", "/r")


def _tar(path, members):
    """members: [(TarInfo 字段 dict, bytes|None)]"""
    with tarfile.open(path, "w:gz") as tar:
        for fields, data in members:
            info = tarfile.TarInfo(fields.pop("name"))
            for k, v in fields.items():
                setattr(info, k, v)
            if data is not None:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.addfile(info)
    return path


@pytest.mark.parametrize("bad", [
    {"name": "/etc/passwd"},
    {"name": "code/../evil.txt"},
    {"name": "../evil.txt"},
    {"name": "other/file.txt"},
    {"name": "code/link", "type": tarfile.SYMTYPE, "linkname": "/etc/passwd"},
    {"name": "code/hard", "type": tarfile.LNKTYPE, "linkname": "code/ok.txt"},
    {"name": "code/dev", "type": tarfile.CHRTYPE, "devmajor": 1, "devminor": 3},
    {"name": "code/fifo", "type": tarfile.FIFOTYPE},
])
def test_safe_extract_rejects(tmp_path, bad):
    data = b"x" if bad.get("type") in (None, tarfile.REGTYPE) else None
    arc = _tar(tmp_path / "a.tar.gz", [({"name": "code/ok.txt"}, b"ok"), (dict(bad), data)])
    with pytest.raises(agentmod.UnsafeArchive):
        agentmod.safe_extract(arc, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_safe_extract_size_limit_and_ok(tmp_path):
    arc = _tar(tmp_path / "a.tar.gz", [({"name": "code", "type": tarfile.DIRTYPE, "mode": 0o755}, None),
                                       ({"name": "code/p/run.sh", "mode": 0o755}, b"echo hi\n"),
                                       ({"name": "code/p/data.txt", "mode": 0o644}, b"a" * 100)])
    with pytest.raises(agentmod.UnsafeArchive):
        agentmod.safe_extract(arc, tmp_path / "small", max_bytes=50)
    root = agentmod.safe_extract(arc, tmp_path / "out")
    assert (root / "p" / "data.txt").read_bytes() == b"a" * 100
    assert os.access(root / "p" / "run.sh", os.X_OK)
    assert not os.access(root / "p" / "data.txt", os.W_OK)  # 代码只读
    assert agentmod.resolve_cwd(root, "p") == Path(os.path.realpath(root / "p"))
    for bad in ("../x", "/etc", "p/../../x", "missing"):
        with pytest.raises(ValueError):
            agentmod.resolve_cwd(root, bad)


def test_tar_stream_sha256(tmp_path):
    arc = _tar(tmp_path / "a.tar.gz", [({"name": "code/a.txt"}, b"hello")])
    expect = hashlib.sha256(gzip.decompress(arc.read_bytes())).hexdigest()
    assert agentmod.tar_stream_sha256(arc) == expect
    assert expect != hashlib.sha256(arc.read_bytes()).hexdigest()
    (tmp_path / "bad.tar.gz").write_bytes(b"not gzip")
    assert agentmod.tar_stream_sha256(tmp_path / "bad.tar.gz") is None


def test_child_env_whitelist(tmp_path):
    base = {"PATH": "/usr/bin", "HOME": "/home/a", "LANG": "C.UTF-8", "LC_CTYPE": "UTF-8", "TZ": "UTC",
            "TMPDIR": "/tmp", "JWT_SECRET_KEY": "s", "CRAWLO_AGENT_TOKEN": "cpn_x_y", "AWS_SECRET": "k",
            "PYTHONPATH": "/evil"}
    env = agentmod.build_child_env({"FOO": "bar", "CRAWLOPILOT_RUN_ID": "3"}, tmp_path / "venv", base_env=base)
    assert set(env) == {"PATH", "HOME", "LANG", "LC_CTYPE", "TZ", "TMPDIR", "VIRTUAL_ENV", "PYTHONUNBUFFERED",
                        "FOO", "CRAWLOPILOT_RUN_ID"}
    assert env["PATH"].startswith(str(tmp_path / "venv" / "bin"))


class _FakeResp:
    def __init__(self, body):
        self._b = json.dumps(body).encode()

    def read(self):
        return self._b

    def close(self):
        pass


class _FakeLogServer:
    """按服务端 append_logs 的规则模拟日志接收（协议 8.4）"""

    def __init__(self, received=b"", max_chunk=1 << 20, limit=1 << 30):
        self.data = bytearray(received)
        self.max_chunk = max_chunk
        self.limit = limit
        self.calls = []

    def open(self, method, path, data=None, headers=None, **kw):
        offset = int(path.rsplit("offset=", 1)[1])
        self.calls.append((offset, len(data)))
        if len(data) > self.max_chunk:
            raise agentmod.ApiError(413, {"code": "log_chunk_too_large", "max_bytes": self.max_chunk})
        cur = len(self.data)
        if offset > cur:
            raise agentmod.ApiError(409, {"code": "log_offset_mismatch", "expected_offset": cur})
        skip = cur - offset
        self.data += data[skip:]
        return _FakeResp({"next_offset": max(len(self.data), offset + len(data)),
                          "truncated": len(self.data) > self.limit})


def _log_run(tmp_path, content, offset=0):
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path)]))
    run_dir = tmp_path / "runs" / "1-1"
    run_dir.mkdir(parents=True)
    (run_dir / "output.log").write_bytes(content)
    run = agentmod.Run(agent, run_dir, {"run_id": 1, "attempt": 1, "spec": {}, "state": "running",
                                         "log_offset": offset, "event_seq": 0, "events_acked": 0})
    run.chunk_limit = 1024
    return agent, run


def _drain(agent, run):
    for _ in range(100):
        if not agent.upload_logs(run):
            break


CONTENT = bytes(range(256)) * 40  # 10240 字节


def test_log_upload_normal_chunks(tmp_path):
    agent, run = _log_run(tmp_path, CONTENT)
    agent.http = srv = _FakeLogServer()
    _drain(agent, run)
    assert bytes(srv.data) == CONTENT and run.meta["log_offset"] == len(CONTENT)
    assert all(n <= 1024 for _, n in srv.calls)
    assert json.loads((run.dir / "run.json").read_text())["log_offset"] == len(CONTENT)  # 已确认 offset 落盘


def test_log_upload_overlap(tmp_path):
    """服务端已收的比本地记录的多（上次响应丢失）：重叠部分被跳过，下一块从 next_offset 继续"""
    agent, run = _log_run(tmp_path, CONTENT, offset=1000)
    agent.http = srv = _FakeLogServer(received=CONTENT[:3500])
    _drain(agent, run)
    assert bytes(srv.data) == CONTENT
    assert srv.calls[0][0] == 1000 and srv.calls[1][0] == 3500  # 第一块后直接跳到服务端的位置


def test_log_upload_hole(tmp_path):
    """本地 offset 超过服务端已收（空洞）：409 expected_offset → 回退重传，不留空洞"""
    agent, run = _log_run(tmp_path, CONTENT, offset=6000)
    agent.http = srv = _FakeLogServer(received=CONTENT[:2000])
    _drain(agent, run)
    assert bytes(srv.data) == CONTENT
    assert srv.calls[0][0] == 6000 and srv.calls[1][0] == 2000


def test_log_upload_413_and_truncated(tmp_path):
    agent, run = _log_run(tmp_path, CONTENT)
    run.chunk_limit = 4096
    agent.http = srv = _FakeLogServer(max_chunk=1500, limit=5000)
    _drain(agent, run)
    assert run.chunk_limit == 1500
    assert run.meta.get("log_done") is True  # 截断后停止上传
    assert len(srv.data) < len(CONTENT)


def test_gc_retention_and_lru(tmp_path):
    """终态运行目录保留期满才删；代码包 / venv 缓存超上限时按最近使用回收，正在用的不删"""
    agent = agentmod.Agent(agentmod.parse_args([
        "--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path), "--cache-max-bytes", "250",
        "--retain-hours", "24", "--min-free-percent", "0"]))
    agent.setup_dirs()
    now = time.time()
    for name, done_at in (("1-1", now - 25 * 3600), ("2-1", now - 3600)):
        d = agent.runs_dir / name
        d.mkdir()
        agentmod.write_json(d / "run.json", {"run_id": int(name[0]), "attempt": 1, "state": "done", "done_at": done_at})
    shas = [c * 64 for c in "abc"]
    for i, sha in enumerate(shas):
        p = agent.art_dir / f"{sha}.tar.gz"
        p.write_bytes(b"x" * 100)
        os.utime(p, (now - 1000 + i, now - 1000 + i))  # a 最旧
    # 正在用 a 的运行
    busy_dir = agent.runs_dir / "3-1"
    busy_dir.mkdir()
    busy = agentmod.Run(agent, busy_dir, {"run_id": 3, "attempt": 1, "state": "running",
                                           "spec": {"artifact": {"sha256": shas[0]}}})
    agent.runs[busy.key] = busy
    agent.gc()
    assert not (agent.runs_dir / "1-1").exists() and (agent.runs_dir / "2-1").exists()
    left = sorted(p.name[:1] for p in agent.art_dir.glob("*.tar.gz"))
    assert left == ["a", "c"]  # b 最久未用且没人用 → 回收；a 在用保留


def test_accept_run_reused_id_after_done(tmp_path, monkeypatch):
    """本机已结束的运行：同一运行重复下发（claimed_at 相同）忽略；
    另一条运行复用了同一 ID（SQLite 删除最新运行后自增 ID 复用，claimed_at 不同）必须重新领取（E2E 发现）"""
    agent = agentmod.Agent(agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path)]))
    agent.setup_dirs()
    started = []
    monkeypatch.setattr(agent, "start_worker", lambda run: started.append(run))
    monkeypatch.setattr(agentmod.Run, "add_event", lambda self, *a, **k: None)
    old = agent.runs_dir / "7-1"
    old.mkdir()
    agentmod.write_json(old / "run.json", {"run_id": 7, "attempt": 1, "state": "done",
                                            "spec": {"run_id": 7, "attempt": 1, "claimed_at": "2026-12-15T10:00:00"}})
    agent.accept_run({"run_id": 7, "attempt": 1, "claimed_at": "2026-12-15T10:00:00"}, redelivered=True)
    assert started == [] and (7, 1, "w0") not in agent.runs
    agent.accept_run({"run_id": 7, "attempt": 1, "claimed_at": "2026-12-15T11:00:00"}, redelivered=False)
    assert len(started) == 1 and (7, 1, "w0") in agent.runs
    meta = json.loads((old / "run.json").read_text())
    assert meta["state"] == "preparing" and meta["spec"]["claimed_at"] == "2026-12-15T11:00:00"


def test_server_url_policy():
    assert agentmod.check_server_url("http://127.0.0.1:8000/", False) == "http://127.0.0.1:8000"
    assert agentmod.check_server_url("http://localhost:1", False)
    assert agentmod.check_server_url("https://pilot.example.com", False)
    with pytest.raises(ValueError):
        agentmod.check_server_url("http://10.0.0.5:8080", False)
    assert agentmod.check_server_url("http://10.0.0.5:8080", True)


def test_release_endpoint_serves_v1_agent(client, db_session):
    """发布包 / latest_agent_version 来自 v1 Agent（不是旧协议的 crawlo_agent.py）"""
    assert svc.AGENT_SCRIPT == AGENT_V1_PATH
    assert svc.latest_agent_version() == agentmod.AGENT_VERSION
    assert not svc.version_lt(svc.latest_agent_version(), settings.AGENT_MIN_VERSION)


# ===========================================================================
# 端到端
# ===========================================================================
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_port(port, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"端口 {port} 没有起来")


@pytest.fixture(scope="module")
def live_backend():
    """uvicorn 在空闲高位端口跑真实后端（本进程线程，共用测试库）；心跳 1 s、长轮询 2 s 以缩短用例时间"""
    import uvicorn
    saved = {k: getattr(settings, k) for k in (
        "AGENT_HEARTBEAT_INTERVAL_SECONDS", "AGENT_CLAIM_MAX_WAIT_SECONDS", "AGENT_CLAIM_POLL_INTERVAL_SECONDS",
        "RUN_STOP_GRACE_SECONDS")}
    settings.AGENT_HEARTBEAT_INTERVAL_SECONDS = 1
    settings.AGENT_CLAIM_MAX_WAIT_SECONDS = 2
    settings.AGENT_CLAIM_POLL_INTERVAL_SECONDS = 0.2
    settings.RUN_STOP_GRACE_SECONDS = 4  # stop 指令的 grace_s = max(5, 4 // 2) = 5
    port = _free_port()
    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning", lifespan="off", ws="none",
                            access_log=False)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    _wait_port(port)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(10)
    for k, v in saved.items():
        setattr(settings, k, v)


@pytest.fixture(scope="module")
def mock_site():
    if not HAVE_CRAWLO:
        pytest.skip("需要 Crawlo 1.8 venv")
    port = _free_port()
    logf = open(Path(tempfile.gettempdir()) / f"agent-v1-mock-{port}.log", "w")
    proc = subprocess.Popen([CRAWLO_PY, DEMO_SERVER, "--port", str(port)], stdout=logf, stderr=subprocess.STDOUT)
    try:
        _wait_port(port, 30)
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(5)
        logf.close()


def _get(model, pk):
    db = SessionLocal()
    try:
        obj = db.get(model, pk)
        if obj is not None:
            db.expunge(obj)
        return obj
    finally:
        db.close()


def _events(rid):
    db = SessionLocal()
    try:
        return [(e.seq, e.type, e.outcome, e.payload) for e in
                db.query(RunEvent).filter(RunEvent.run_id == rid).order_by(RunEvent.seq)]
    finally:
        db.close()


def _wait(pred, timeout, step=0.1, msg="条件"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError(f"等待超时（{timeout}s）：{msg}")


def _wait_status(rid, statuses, timeout=60):
    return _wait(lambda: (lambda r: r if r.status in statuses else None)(_get(TaskInstance, rid)), timeout,
                 msg=f"run {rid} 进入 {statuses}（当前 {_get(TaskInstance, rid).status}）")


CRAWLO_PROJECT = {
    "demo/crawlo.cfg": "[settings]\ndefault = demo.settings\n",
    "demo/demo/__init__.py": "",
    "demo/demo/settings.py": (
        "SPIDER_MODULES = ['demo.spiders']\nLOG_LEVEL = 'INFO'\nCONCURRENCY = 4\nDOWNLOAD_DELAY = 0\n"),
    "demo/demo/spiders/__init__.py": "",
    "demo/demo/spiders/news.py": (
        "import os\n\nfrom crawlo import Item, Request, Spider\n\n\n"
        "class NewsSpider(Spider):\n"
        "    name = 'news'\n\n"
        "    def __init__(self, *args, **kwargs):\n"
        "        super().__init__(*args, **kwargs)\n"
        "        self.start_urls = [os.environ['MOCK_BASE'] + '/CATList-2800-8100-ee-1.html']\n\n"
        "    def parse(self, response):\n"
        "        for href in response.xpath('//div[@class=\"model_right model_right2\"]/h3/a/@href').getall():\n"
        "            yield Request(response.urljoin(href), self.parse_detail)\n\n"
        "    def parse_detail(self, response):\n"
        "        yield Item(title=response.xpath('//h1/text()').get(''), url=response.url)\n"),
}


@pytest.fixture
def e2e(live_backend, make_spider, upload_dir, db_session, seed, tmp_path):
    """端到端工具：建服务器与注册令牌、建带代码的爬虫与运行、启动 / 杀掉 Agent 进程"""
    procs = []
    data_dir = Path(tempfile.mkdtemp(prefix="agent-v1-", dir="/tmp")).resolve()

    class E2E:
        url = live_backend
        data = data_dir

        def __init__(self):
            server = Server(name="e2e-srv", host="127.0.0.1")
            db_session.add(server)
            db_session.commit()
            self.server_id = server.id
            self.enroll_token, _ = svc.issue_enroll_token(db_session, server)
            db_session.commit()

        def spider(self, files, entry_file=None, name=None):
            sp = make_spider(max_concurrent=0, **({"name": name} if name else {}))
            if entry_file:
                # V3 的 API 只接受空或 run.py 的入口；脚本入口按存量数据直接写库（存量爬虫仍可运行）
                obj = db_session.get(Spider, sp["id"])
                obj.entry_file = entry_file
                db_session.commit()
                sp["entry_file"] = entry_file
            code = upload_dir / f"project_{sp['project_id']}" / f"spider_{sp['id']}"
            for rel, text in files.items():
                p = code / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text)
            rev = revisions.snapshot_spider(db_session, db_session.get(Spider, sp["id"]))
            return sp, rev

        def run(self, sp, rev, **fields):
            now = cn_now()
            values = dict(team_id=seed["team_a"], project_id=sp["project_id"], spider_id=sp["id"],
                          spider_name=sp.get("spider_name") or sp["name"], revision_id=rev.id, status=S.PENDING,
                          desired_state="run", deploy_mode=DeployMode.AGENT, queued_at=now, created_at=now,
                          attempt=1, timeout_seconds=0, server_id=self.server_id)
            values.update(fields)
            run = TaskInstance(**values)
            db_session.add(run)
            db_session.commit()
            db_session.add(RunWorker(run_id=run.id, worker_id="w0", status="pending"))
            db_session.commit()
            return run.id

        def start_agent(self, *extra, enroll=True, python=CRAWLO_PY):
            argv = [AGENT_INTERPRETER, str(AGENT_V1_PATH), "--server", self.url, "--data-dir", str(self.data),
                    "--slots", "1", "--once", "--gc-interval", "3600", *extra]
            if enroll:
                argv += ["--enroll-token", self.enroll_token]
            if python:
                argv += ["--python", python]
            env = dict(os.environ)
            env["CRAWLO_AGENT_TEST_MARKER"] = "should-not-leak"
            logf = open(self.data / f"agent-{len(procs)}.log", "ab")
            proc = subprocess.Popen(argv, stdout=logf, stderr=subprocess.STDOUT, env=env, start_new_session=True)
            logf.close()
            procs.append(proc)
            return proc

        def agent_log(self):
            return "".join(p.read_text(errors="replace") for p in sorted(self.data.glob("agent-*.log")))

        def wait_agent(self, proc, timeout=90):
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                raise AssertionError(f"Agent 没有退出\n{self.agent_log()[-4000:]}")

        def token(self):
            return (self.data / "token").read_text().strip()

        def run_dir(self, rid):
            return self.data / "runs" / f"{rid}-1"

    env = E2E()
    yield env
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait(5)
    # 兜底：杀掉残留的任务进程组
    for rj in data_dir.glob("runs/*/run.json"):
        try:
            pid = json.loads(rj.read_text()).get("pid")
            if pid:
                os.killpg(pid, signal.SIGKILL)
        except (OSError, ValueError):
            pass
    shutil.rmtree(data_dir, ignore_errors=True)


def _log_bytes(rid: int) -> bytes:
    """服务端保存的日志（LogStore 新路径；旧路径只读兼容）"""
    from app.services.log_store import get_log_store
    return get_log_store().read(rid, "w0", 0, 1 << 30)


def _assert_log_complete(e2e, rid):
    """服务端日志文件 = 本地 output.log（按 offset 完整上传、无重复无空洞）"""
    local = (e2e.run_dir(rid) / "output.log").read_bytes()
    remote = _log_bytes(rid)
    assert remote == local, (len(remote), len(local))
    w = SessionLocal()
    try:
        assert w.query(RunWorker).filter(RunWorker.run_id == rid).first().log_bytes == len(local)
    finally:
        w.close()
    meta = json.loads((e2e.run_dir(rid) / "run.json").read_text())
    assert meta["log_offset"] == len(local) and meta["state"] == "done"
    return local.decode("utf-8", errors="replace")


@needs_crawlo
def test_e2e_crawlo_run_success(e2e, mock_site):
    t0 = time.time()
    sp, rev = e2e.spider(CRAWLO_PROJECT, name="news")
    rid = e2e.run(sp, rev, spider_name="news", env={"MOCK_BASE": mock_site}, timeout_seconds=300)
    proc = e2e.start_agent()
    e2e.wait_agent(proc, 120)
    assert proc.returncode == 0, e2e.agent_log()[-3000:]
    run = _get(TaskInstance, rid)
    assert run.status == S.SUCCESS, (run.status, run.error_message, e2e.agent_log()[-3000:])
    assert run.items > 0 and run.items_scraped == run.items and run.responses > 0
    assert run.finish_reason == "finished" and run.exit_code == 0
    assert isinstance(run.stats, dict) and run.stats.get("item_successful_count") == run.items
    text = _assert_log_complete(e2e, rid)
    assert "crawlo.cli" in text
    assert e2e.token() not in text and "should-not-leak" not in text
    types = [(seq, t, o) for seq, t, o, _ in _events(rid)]
    assert [t for _, t, _ in types] == ["accepted", "preparing", "preparing", "preparing", "started", "finished"]
    assert [s for s, _, _ in types] == list(range(1, 7)) and all(o == "applied" for _, _, o in types)
    stages = [p["stage"] for _, t, _, p in _events(rid) if t == "preparing"]
    assert stages == ["download", "extract", "env"]
    finished = _events(rid)[-1][3]
    assert finished["exit_code"] == 0 and finished["stats"]["spider"] == "news"
    srv = _get(Server, e2e.server_id)
    caps = srv.capabilities
    assert caps["isolation"] == "single_user" and "venv" in caps["runtimes"] and caps["pythons"]
    assert srv.agent_state == "online" and srv.slots_reported == 1 and srv.resources.get("cpu_count")
    # 令牌文件 0600，只在文件里
    assert (e2e.data / "token").stat().st_mode & 0o777 == 0o600
    print(f"\n[e2e] crawlo run: items={run.items} log={len(text)}B 用时 {time.time() - t0:.1f}s")


SLEEPER = {"job.py": "import time\ntime.sleep(120)\n"}
IGNORE_TERM = {"job.py": "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                         "print('ignoring SIGTERM', flush=True)\ntime.sleep(120)\n"}
TICKER = {"job.py": (
    "import os, sys, time\n"
    "print('ENV', sorted(os.environ), flush=True)\n"
    "n = int(sys.argv[1]) if len(sys.argv) > 1 else 12\n"
    "for i in range(n):\n"
    "    print('tick', i, flush=True)\n"
    "    time.sleep(0.5)\n"
    "print('done', flush=True)\n")}


def _wait_running(e2e, rid, timeout=60):
    run = _wait_status(rid, {S.RUNNING}, timeout)
    assert run.process_id
    return run.process_id


def _pg_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@needs_crawlo
def test_e2e_stop_without_output(e2e):
    sp, rev = e2e.spider(SLEEPER, entry_file="job.py")
    rid = e2e.run(sp, rev)
    proc = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    time.sleep(0.5)
    db = SessionLocal()
    try:
        from app.services import run_state
        assert run_state.transition(db, rid, {S.RUNNING}, S.STOPPING)
    finally:
        db.close()
    t0 = time.time()
    _wait(lambda: not _pg_alive(pid), 1 + 2.5, step=0.05, msg="进程组在心跳间隔 + 2 s 内结束")
    stopped_in = time.time() - t0
    run = _wait_status(rid, {S.CANCELLED}, 15)
    e2e.wait_agent(proc)
    assert run.status == S.CANCELLED
    fin = _events(rid)[-1][3]
    assert fin["stopped"] is True and fin["exit_code"] == -signal.SIGTERM
    _assert_log_complete(e2e, rid)
    assert stopped_in < 3.5
    print(f"\n[e2e] stop: 指令下达到进程组结束 {stopped_in:.2f}s（心跳间隔 1s）")


@needs_crawlo
def test_e2e_timeout_escalates_to_sigkill(e2e):
    sp, rev = e2e.spider(IGNORE_TERM, entry_file="job.py")
    rid = e2e.run(sp, rev, timeout_seconds=2)
    proc = e2e.start_agent()
    _wait_running(e2e, rid)
    t0 = time.time()
    run = _wait_status(rid, {S.TIMEOUT}, 30)
    e2e.wait_agent(proc)
    fin = _events(rid)[-1][3]
    assert fin["timed_out"] is True and fin["failure_class"] == "timeout"
    assert fin["exit_code"] == -signal.SIGKILL  # 忽略 SIGTERM → 宽限期后 SIGKILL
    assert run.failure_class == "timeout"
    text = _assert_log_complete(e2e, rid)
    assert "ignoring SIGTERM" in text and "SIGKILL" in text
    print(f"\n[e2e] timeout: 2s 超时 + 5s 宽限，判定用时 {time.time() - t0:.1f}s")


def _kill_agent(proc):
    proc.send_signal(signal.SIGKILL)
    proc.wait(5)


@needs_crawlo
def test_e2e_agent_restart_takes_over_running_process(e2e):
    sp, rev = e2e.spider(TICKER, entry_file="job.py")
    rid = e2e.run(sp, rev, legacy_args="12")
    a1 = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    _wait(lambda: b"tick 2" in (e2e.run_dir(rid) / "output.log").read_bytes(), 10, msg="输出 tick 2")
    _kill_agent(a1)
    assert _pg_alive(pid)  # Agent 死了，任务进程组还在
    time.sleep(1.0)
    a2 = e2e.start_agent(enroll=False)
    run = _wait_status(rid, {S.SUCCESS, S.FAILED, S.LOST}, 60)
    e2e.wait_agent(a2)
    assert run.status == S.SUCCESS, (run.status, run.error_message, e2e.agent_log()[-3000:])
    assert run.process_id == pid  # 没有重启进程
    text = _assert_log_complete(e2e, rid)
    for i in range(12):
        assert text.count(f"tick {i}\n") == 1
    assert "done" in text
    env_line = next(line for line in text.splitlines() if line.startswith("ENV "))
    assert "CRAWLO_AGENT_TEST_MARKER" not in env_line and "JWT_SECRET_KEY" not in env_line
    assert e2e.token() not in text
    types = [t for _, t, _, _ in _events(rid)]
    assert types.count("started") == 1 and types[-1] == "finished" and types.count("finished") == 1
    assert "接管：进程" in e2e.agent_log()


@needs_crawlo
def test_e2e_agent_restart_after_process_exited(e2e):
    """Agent 不在时任务结束：重启后按 exit.json 补发 finished"""
    sp, rev = e2e.spider(TICKER, entry_file="job.py")
    rid = e2e.run(sp, rev, legacy_args="4")
    a1 = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    _kill_agent(a1)
    _wait(lambda: (e2e.run_dir(rid) / "exit.json").exists(), 15, msg="包装进程写 exit.json")
    assert not _pg_alive(pid) or _wait(lambda: not _pg_alive(pid), 5)
    a2 = e2e.start_agent(enroll=False)
    run = _wait_status(rid, {S.SUCCESS, S.FAILED, S.LOST}, 60)
    e2e.wait_agent(a2)
    assert run.status == S.SUCCESS and run.exit_code == 0, (run.status, run.error_message)
    text = _assert_log_complete(e2e, rid)
    assert "tick 3" in text and "done" in text
    assert "有 exit.json" in e2e.agent_log()


@needs_crawlo
def test_e2e_agent_restart_process_lost(e2e):
    """Agent 与任务都被杀、没有退出记录：重启后回报 FAILED(agent_lost)，已有日志仍上传"""
    sp, rev = e2e.spider(TICKER, entry_file="job.py")
    rid = e2e.run(sp, rev, legacy_args="60")
    a1 = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    _wait(lambda: b"tick 1" in (e2e.run_dir(rid) / "output.log").read_bytes(), 10, msg="输出 tick 1")
    _kill_agent(a1)
    os.killpg(pid, signal.SIGKILL)
    _wait(lambda: not _pg_alive(pid), 5, msg="任务进程组结束")
    a2 = e2e.start_agent(enroll=False)
    run = _wait_status(rid, {S.SUCCESS, S.FAILED, S.LOST}, 60)
    e2e.wait_agent(a2)
    assert run.status == S.FAILED and run.failure_class == "agent_lost", (run.status, run.failure_class)
    text = _assert_log_complete(e2e, rid)
    assert "tick 1" in text


@needs_crawlo
def test_e2e_artifact_digest_mismatch(e2e):
    sp, rev = e2e.spider(SLEEPER, entry_file="job.py")
    rid = e2e.run(sp, rev)
    # 把服务端的代码包换成另一份内容（文件名 / 摘要不变）
    path = revisions.ensure_available(rev)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("code/job.py")
        data = b"print('tampered')\n"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    path.write_bytes(buf.getvalue())
    proc = e2e.start_agent()
    run = _wait_status(rid, {S.FAILED, S.SUCCESS}, 60)
    e2e.wait_agent(proc)
    assert run.status == S.FAILED and run.failure_class == "env_error"
    assert "sha256" in (run.error_message or "")
    assert not (e2e.data / "cache" / "artifacts" / f"{rev.digest}.tar.gz").exists()  # 不合格的包不进缓存
    assert [t for _, t, _, _ in _events(rid)] == ["accepted", "preparing", "finished"]
    text = _assert_log_complete(e2e, rid)
    assert "校验失败（第 2 次）" in text  # 删除后重下了一次


@needs_crawlo
def test_e2e_env_error_pip_failure(e2e):
    """真实 venv 构建 + pip 安装失败 → env_error，pip 输出进运行日志；失败的环境不进缓存"""
    files = dict(SLEEPER)
    files["requirements.txt"] = "definitely-not-a-real-package-xyz==9.9.9\n"
    sp, rev = e2e.spider(files, entry_file="job.py")
    rid = e2e.run(sp, rev)
    dead = _free_port()  # 无人监听的端口：pip 立即连接失败，不联网
    os.environ["PIP_RETRIES"] = "0"
    os.environ["PIP_DEFAULT_TIMEOUT"] = "2"
    try:
        proc = e2e.start_agent("--base-python", CRAWLO_PY, "--pip-index-url", f"http://127.0.0.1:{dead}/simple",
                               python=None)
    finally:
        os.environ.pop("PIP_RETRIES")
        os.environ.pop("PIP_DEFAULT_TIMEOUT")
    run = _wait_status(rid, {S.FAILED, S.SUCCESS}, 180)
    e2e.wait_agent(proc)
    assert run.status == S.FAILED and run.failure_class == "env_error", (run.status, run.error_message)
    assert "依赖安装失败" in (run.error_message or "")
    text = _assert_log_complete(e2e, rid)
    assert "-m pip install" in text and "constraints" not in text
    venvs = [p for p in (e2e.data / "cache" / "venvs").iterdir() if p.is_dir()]
    assert venvs == []  # 构建失败的临时目录已删除，没有半成品


def _set(rid, **values):
    db = SessionLocal()
    try:
        db.query(TaskInstance).filter(TaskInstance.id == rid).update(values, synchronize_session=False)
        db.commit()
    finally:
        db.close()


@needs_crawlo
def test_e2e_pause_resume_sigstop(e2e):
    """单机 pause / resume：进程组 SIGSTOP / SIGCONT（协议"待定"第 4 条未定，按 SIGSTOP 实现）"""
    sp, rev = e2e.spider(TICKER, entry_file="job.py")
    rid = e2e.run(sp, rev, legacy_args="8")
    proc = e2e.start_agent()
    _wait_running(e2e, rid)
    log_path = e2e.run_dir(rid) / "output.log"
    _wait(lambda: b"tick 1" in log_path.read_bytes(), 10, msg="输出 tick 1")
    _set(rid, desired_state="pause", desired_state_at=cn_now())
    _wait_status(rid, {S.PAUSED}, 10)
    time.sleep(0.5)
    size = log_path.stat().st_size
    time.sleep(1.5)
    assert log_path.stat().st_size == size  # 暂停期间没有输出
    _set(rid, desired_state="run", desired_state_at=cn_now())
    run = _wait_status(rid, {S.SUCCESS, S.FAILED}, 30)
    e2e.wait_agent(proc)
    assert run.status == S.SUCCESS
    types = [t for _, t, _, _ in _events(rid)]
    assert types[-3:] == ["paused", "resumed", "finished"]
    text = _assert_log_complete(e2e, rid)
    assert "SIGSTOP" in text and "SIGCONT" in text


@needs_crawlo
def test_e2e_kill_runs_when_control_plane_cancelled(e2e):
    """控制面已判终态（如用户取消）而 Agent 仍上报运行 → kill_runs：SIGKILL、补传日志、不再发事件、删除运行目录"""
    sp, rev = e2e.spider(TICKER, entry_file="job.py")
    rid = e2e.run(sp, rev, legacy_args="60")
    proc = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    _wait(lambda: b"tick 1" in (e2e.run_dir(rid) / "output.log").read_bytes(), 10, msg="输出 tick 1")
    n_events = len(_events(rid))
    db = SessionLocal()
    try:
        from app.services import run_state
        assert run_state.finish_run(db, rid, {S.RUNNING}, S.CANCELLED, error_message="用户取消")
    finally:
        db.close()
    _wait(lambda: not _pg_alive(pid), 5, step=0.05, msg="进程组被杀")
    e2e.wait_agent(proc)
    assert len(_events(rid)) == n_events  # 不再发事件
    assert not e2e.run_dir(rid).exists()
    assert b"tick 1" in _log_bytes(rid)
    assert _get(TaskInstance, rid).status == S.CANCELLED
