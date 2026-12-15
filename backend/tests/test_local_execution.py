"""本地执行链路：S1 环境白名单与开关、R1 日志不阻塞、超时、成败判定、停止兜底、日志过滤"""
import time
from pathlib import Path

import pytest

from conftest import API, auth
from app.core.database import SessionLocal
from app.models import TaskInstance, TaskStatus, DeployMode, Node, NodeStatus

# 本模块测旧执行器 / 旧节点路径：3.0 起 LEGACY_EXECUTORS 默认关闭，这里显式开启
pytestmark = pytest.mark.usefixtures("legacy_executors")


FIXTURES = Path(__file__).parent / "fixtures"
TERMINAL = {"success", "failed", "cancelled", "timeout"}


@pytest.fixture
def executor():
    """每个用例一个干净的本地执行器（任务 ID 每个用例都从 1 开始，避免串到上个用例的进程）"""
    import app.services.local_executor as le
    le._local_executor = None
    ex = le.get_local_executor()
    yield ex
    for proc in list(ex.active_tasks.values()):
        if proc.is_running:
            proc.terminate(grace=2)
    le._local_executor = None


def _set_entry_file(spider_id, entry):
    from app.core.database import SessionLocal
    from app.models import Spider
    db = SessionLocal()
    try:
        db.get(Spider, spider_id).entry_file = entry
        db.commit()
    finally:
        db.close()


@pytest.fixture
def code_spider(make_spider, upload_dir):
    """make(script, entry='main.py', **spider_fields) -> spider dict（代码写进 UPLOAD_DIR）"""
    def _make(script, entry="main.py", **fields):
        fields.setdefault("max_concurrent", 0)
        spider = make_spider(**fields)
        # 存量脚本入口爬虫（API 已不允许新建，直接写库模拟存量数据；存量仍可运行）
        _set_entry_file(spider["id"], entry)
        spider["entry_file"] = entry
        code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
        code.mkdir(parents=True, exist_ok=True)
        (code / entry).write_text(script, encoding="utf-8")
        return spider
    return _make


def run_task(client, token, spider_id, **body):
    return client.post(f"{API}/execution/tasks", json={"spider_id": str(spider_id), **body},
                       headers=auth(token))


def get_task(task_id):
    db = SessionLocal()
    try:
        return db.query(TaskInstance).get(task_id)
    finally:
        db.close()


def wait_terminal(task_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = get_task(task_id)
        if task and task.status.value in TERMINAL:
            return task
        time.sleep(0.1)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内未结束: {get_task(task_id).status}")


def wait_logs(client, token, task_id, needle, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        logs = client.get(f"{API}/execution/tasks/{task_id}/logs", headers=auth(token)).json()["logs"]
        if needle in logs:
            return logs
        time.sleep(0.1)
    raise AssertionError(f"日志里没有等到 {needle!r}")


SLEEPER = "import time\nprint('started', flush=True)\ntime.sleep({secs})\nprint('finished', flush=True)\n"


# ---------------------------- R1：日志不阻塞 + 停止 ----------------------------

def test_logs_of_running_task_return_fast_and_stop(client, admin_token, code_spider, executor):
    spider = code_spider(SLEEPER.format(secs=5))
    resp = run_task(client, admin_token, spider["id"])
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["id"]

    wait_logs(client, admin_token, task_id, "started")
    t0 = time.monotonic()
    resp = client.get(f"{API}/execution/tasks/{task_id}/logs", headers=auth(admin_token))
    elapsed = time.monotonic() - t0
    assert resp.status_code == 200
    assert "started" in resp.json()["logs"] and "finished" not in resp.json()["logs"]
    assert elapsed < 1.0, f"读运行中任务的日志耗时 {elapsed:.2f}s"

    resp = client.post(f"{API}/execution/tasks/{task_id}/stop", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert wait_terminal(task_id).status == TaskStatus.CANCELLED


def test_paused_task_can_be_stopped(client, admin_token, code_spider, executor):
    spider = code_spider(SLEEPER.format(secs=30))
    task_id = run_task(client, admin_token, spider["id"]).json()["id"]
    wait_logs(client, admin_token, task_id, "started")

    assert client.post(f"{API}/execution/tasks/{task_id}/pause", headers=auth(admin_token)).status_code == 200
    assert get_task(task_id).status == TaskStatus.PAUSED
    t0 = time.monotonic()
    resp = client.post(f"{API}/execution/tasks/{task_id}/stop", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert time.monotonic() - t0 < 5
    assert wait_terminal(task_id).status == TaskStatus.CANCELLED
    assert not executor.active_tasks[str(task_id)].is_running


def test_stop_without_handle_keeps_status(client, admin_token, db_session, make_spider, executor):
    spider = make_spider()
    task = TaskInstance(spider_id=spider["id"], spider_name="x", status=TaskStatus.RUNNING,
                        deploy_mode=DeployMode.LOCAL, process_id=999999)
    db_session.add(task)
    db_session.commit()

    resp = client.post(f"{API}/execution/tasks/{task.id}/stop", headers=auth(admin_token))
    assert resp.status_code == 409
    assert "不在本实例管理中" in resp.json()["detail"]
    assert get_task(task.id).status == TaskStatus.RUNNING


def test_agent_stop_pending_cancels_running_marks(client, admin_token, db_session, make_spider):
    spider = make_spider()
    node = Node(name="agent-node", host="10.0.0.1", connect_type="agent", status=NodeStatus.ONLINE)
    db_session.add(node)
    db_session.commit()
    pending = TaskInstance(spider_id=spider["id"], spider_name="x", status=TaskStatus.PENDING,
                           deploy_mode=DeployMode.AGENT, node_id=node.id)
    running = TaskInstance(spider_id=spider["id"], spider_name="x", status=TaskStatus.RUNNING,
                           deploy_mode=DeployMode.AGENT, node_id=node.id)
    db_session.add_all([pending, running])
    db_session.commit()

    resp = client.post(f"{API}/execution/tasks/{pending.id}/stop", headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    assert get_task(pending.id).status == TaskStatus.CANCELLED

    resp = client.post(f"{API}/execution/tasks/{running.id}/stop", headers=auth(admin_token))
    assert resp.status_code == 200 and resp.json()["status"] == "stopping"
    t = get_task(running.id)
    assert t.status == TaskStatus.STOPPING and t.desired_state == "stop"  # V3 P1：取代 stats.stop_requested


# ---------------------------- S1：环境白名单与开关 ----------------------------

def test_child_env_is_whitelisted(client, admin_token, code_spider, executor, monkeypatch):
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("SOME_PROXY_FOR_TASK", "http://proxy")
    monkeypatch.setenv("LOCAL_EXECUTOR_ENV_PASSTHROUGH", "SOME_PROXY_FOR_TASK")
    script = (
        "import os\n"
        "for k in ('JWT_SECRET_KEY', 'CREDENTIAL_ENCRYPTION_KEY', 'SQLITE_PATH', 'LC_ALL',\n"
        "          'SOME_PROXY_FOR_TASK', 'TASK_ID', 'PATH'):\n"
        "    print(k, '=', 'SET' if k in os.environ else 'MISSING', flush=True)\n"
    )
    spider = code_spider(script)
    task_id = run_task(client, admin_token, spider["id"]).json()["id"]
    assert wait_terminal(task_id).status == TaskStatus.SUCCESS
    logs = client.get(f"{API}/execution/tasks/{task_id}/logs", headers=auth(admin_token)).json()["logs"]
    for leaked in ("JWT_SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY", "SQLITE_PATH"):
        assert f"{leaked} = MISSING" in logs
    for kept in ("LC_ALL", "SOME_PROXY_FOR_TASK", "TASK_ID", "PATH"):
        assert f"{kept} = SET" in logs


def test_build_child_env_unit():
    from app.services.local_executor import build_child_env
    env = build_child_env("7", "news", {"A": "1", "B": None},
                          parent_env={"PATH": "/bin", "LC_CTYPE": "x", "DATABASE_PASSWORD": "p", "HOME": "/h"})
    assert env["PATH"] == "/bin" and env["LC_CTYPE"] == "x" and env["HOME"] == "/h"
    assert "DATABASE_PASSWORD" not in env and "B" not in env
    assert env["A"] == "1" and env["TASK_ID"] == "7" and env["PYTHONUNBUFFERED"] == "1"


def test_local_execution_disabled(client, admin_token, code_spider, executor, monkeypatch):
    monkeypatch.setenv("LOCAL_EXECUTOR_ENABLED", "false")
    spider = code_spider("print(1)\n")
    resp = run_task(client, admin_token, spider["id"])
    assert resp.status_code == 400
    assert "本地执行已关闭" in resp.json()["detail"] and "LOCAL_EXECUTOR_ENABLED" in resp.json()["detail"]
    db = SessionLocal()
    try:
        assert db.query(TaskInstance).count() == 0
    finally:
        db.close()


def test_local_execution_admin_only(client, user_token, code_spider, executor):
    spider = code_spider("print(1)\n")
    resp = run_task(client, user_token, spider["id"])
    assert resp.status_code == 400
    assert "仅管理员" in resp.json()["detail"]


def test_create_and_run_task_without_actor_refuses_local(db_session, code_spider, executor):
    from app.services.task_service import create_and_run_task
    spider = code_spider("print(1)\n")
    with pytest.raises(ValueError, match="仅管理员"):
        create_and_run_task(db_session, spider_id=spider["id"])


# ---------------------------- 成败判定与指标 ----------------------------

def _echo_fixture_script(name, exit_code=0):
    return (
        "import sys\n"
        f"sys.stdout.write(open({str(FIXTURES / name)!r}, encoding='utf-8').read())\n"
        f"sys.exit({exit_code})\n"
    )


def test_exit_zero_with_reason_error_is_failed(client, admin_token, code_spider, executor):
    spider = code_spider(_echo_fixture_script("crawlo18_start_requests_error.log"))
    task_id = run_task(client, admin_token, spider["id"]).json()["id"]
    task = wait_terminal(task_id)
    assert task.status == TaskStatus.FAILED
    assert task.errors_count == 1 and task.items_scraped == 0
    assert "关闭原因为 error" in task.error_message


def test_success_metrics(client, admin_token, code_spider, executor):
    spider = code_spider(_echo_fixture_script("crawlo18_success.log"))
    task_id = run_task(client, admin_token, spider["id"]).json()["id"]
    task = wait_terminal(task_id)
    assert task.status == TaskStatus.SUCCESS
    assert (task.pages_crawled, task.items_scraped, task.errors_count) == (4, 3, 0)


# ---------------------------- 超时 ----------------------------

def test_timeout_from_spider_config(client, admin_token, code_spider, executor):
    spider = code_spider(SLEEPER.format(secs=30), config={"timeout_seconds": 1})
    t0 = time.monotonic()
    resp = run_task(client, admin_token, spider["id"])
    task = wait_terminal(resp.json()["id"], timeout=15)
    assert task.status == TaskStatus.TIMEOUT
    assert "超时" in task.error_message
    assert time.monotonic() - t0 < 10


def test_explicit_timeout_overrides_spider_config(client, admin_token, code_spider, executor):
    spider = code_spider(SLEEPER.format(secs=30), config={"timeout_seconds": 600})
    resp = run_task(client, admin_token, spider["id"], timeout=1)
    assert wait_terminal(resp.json()["id"], timeout=15).status == TaskStatus.TIMEOUT
    assert get_task(resp.json()["id"]).timeout_seconds == 1


def test_resolve_timeout(monkeypatch):
    from types import SimpleNamespace
    from app.services.task_service import resolve_timeout
    monkeypatch.delenv("DEFAULT_TASK_TIMEOUT_SECONDS", raising=False)
    assert resolve_timeout() == 3600
    assert resolve_timeout(0) is None
    assert resolve_timeout(120) == 120
    sp = SimpleNamespace(config={"timeout_seconds": 300})
    assert resolve_timeout(None, sp) == 300
    assert resolve_timeout(60, sp) == 60
    assert resolve_timeout(None, SimpleNamespace(config={"timeout_seconds": 0})) is None
    assert resolve_timeout(None, SimpleNamespace(config={"timeout": "90"})) == 90
    monkeypatch.setenv("DEFAULT_TASK_TIMEOUT_SECONDS", "0")
    assert resolve_timeout(None, SimpleNamespace(config=None)) is None
    monkeypatch.setenv("DEFAULT_TASK_TIMEOUT_SECONDS", "7200")
    assert resolve_timeout() == 7200


def test_agent_dispatch_carries_timeout(client, admin_token, db_session, code_spider):
    spider = code_spider("print(1)\n", config={"timeout_seconds": 900})
    node = Node(name="agent-1", host="10.0.0.2", connect_type="agent", status=NodeStatus.ONLINE)
    db_session.add(node)
    db_session.commit()
    resp = run_task(client, admin_token, spider["id"], node_id=str(node.id))
    assert resp.status_code == 200, resp.text
    task = get_task(resp.json()["id"])
    assert task.status == TaskStatus.PENDING
    assert task.timeout_seconds == 900
    from app.services.task_service import agent_task_env
    assert agent_task_env(task)["CRAWLOPILOT_TASK_TIMEOUT"] == "900"


def test_retry_keeps_args_env_timeout(client, admin_token, db_session, make_spider, monkeypatch):
    import app.services.task_service as ts
    spider = make_spider()
    old = TaskInstance(spider_id=spider["id"], spider_name="x", status=TaskStatus.FAILED,
                       stats={"args": "-a k=v", "env": {"A": "1", "CRAWLOPILOT_TASK_TIMEOUT": "0"},
                              "timeout_seconds": None})
    db_session.add(old)
    db_session.commit()
    captured = {}

    def fake(db, **kwargs):
        captured.update(kwargs)
        return {"task_id": 99}
    monkeypatch.setattr(ts, "create_and_run_task", fake)
    resp = client.post(f"{API}/execution/tasks/{old.id}/retry", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert captured["task_args"] == "-a k=v"
    assert captured["task_env"] == {"A": "1"}
    assert captured["timeout_seconds"] == 0  # 原任务不限时，重试也不限
    assert captured["actor"].username == "admin"


# ---------------------------- 分布式：501 ----------------------------

def test_distributed_returns_501(client, admin_token, make_spider):
    spider = make_spider()
    resp = run_task(client, admin_token, spider["id"], distribution_mode="multi_node_distributed")
    assert resp.status_code == 501
    assert "V3" in resp.json()["detail"]
    resp = client.post(f"{API}/execution/tasks/distributed", params={"spider_id": spider["id"]},
                       json={"node_ids": [1]}, headers=auth(admin_token))
    assert resp.status_code == 501, resp.text


# ---------------------------- 日志：先过滤再取末尾 N 行，倒读不整读 ----------------------------

def test_read_tail_lines_matches_naive(tmp_path):
    from app.services.task_logs import read_tail_lines
    lines = [f"2026-01-01 00:00:00,000 - [x] - {'ERROR' if i % 37 == 0 else 'INFO'}: 行 {i} " + "汉" * (i % 13)
             for i in range(3000)]
    path = tmp_path / "t.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for block in (7, 64, 4096):
        assert read_tail_lines(path, 10, block_size=block) == lines[-10:]
        errors = [ln for ln in lines if "ERROR" in ln]
        assert read_tail_lines(path, 5, lambda ln: "ERROR" in ln, block_size=block) == errors[-5:]
    assert read_tail_lines(path, 10**6) == lines
    path.write_text("no newline at end", encoding="utf-8")
    assert read_tail_lines(path, 3) == ["no newline at end"]


def test_logs_api_filters_before_tail(client, admin_token, db_session, make_spider, upload_dir):
    from app.services.task_logs import task_log_path
    spider = make_spider()
    task = TaskInstance(spider_id=spider["id"], spider_name="x", status=TaskStatus.SUCCESS,
                        deploy_mode=DeployMode.LOCAL)
    db_session.add(task)
    db_session.commit()
    lines = []
    for i in range(1000):
        level = "ERROR" if i % 100 == 0 else "INFO"
        lines.append(f"2026-01-01 00:00:00,000 - [x] - {level}: line {i}")
    path = task_log_path(task.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    data = client.get(f"{API}/execution/tasks/{task.id}/logs", params={"tail": 5, "level": "ERROR"},
                      headers=auth(admin_token)).json()
    assert data["total_lines"] == 5
    assert data["logs"].split("\n") == [f"2026-01-01 00:00:00,000 - [x] - ERROR: line {i}"
                                        for i in (500, 600, 700, 800, 900)]
    # since：2026-01-01 的行早于最近 1 小时，全部过滤掉
    data = client.get(f"{API}/execution/tasks/{task.id}/logs", params={"tail": 5, "since": "1h"},
                      headers=auth(admin_token)).json()
    assert data["total_lines"] == 0


def test_get_logs_never_reads_stdout_pipe():
    """回归 R1：LocalSpiderProcess 不再有会 stdout.read() 到 EOF 的路径"""
    import inspect
    from app.services import local_executor
    src = inspect.getsource(local_executor)
    assert "stdout.read()" not in src


def test_spider_run_endpoint_passes_actor_and_timeout(client, admin_token, user_token, code_spider, executor):
    """/spiders/{id}/run 是前端唯一的运行入口：必须带上操作人（本地执行仅管理员）并下发超时"""
    spider = code_spider(SLEEPER.format(secs=30))
    resp = client.post(f"{API}/spiders/{spider['id']}/run", json={"timeout_seconds": 1},
                       headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    task_id = resp.json().get("id") or resp.json().get("task_id")
    task = wait_terminal(task_id, timeout=15)
    assert task.status == TaskStatus.TIMEOUT
    assert get_task(task_id).timeout_seconds == 1
    # 普通用户走同一入口：本地执行被拒绝（不论其是否属于该团队，都不能在控制面执行代码）
    denied = client.post(f"{API}/spiders/{spider['id']}/run", json={}, headers=auth(user_token))
    assert denied.status_code in (400, 403, 404), denied.text
