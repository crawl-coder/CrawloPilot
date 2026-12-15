"""V3 P2 进程拆分：PROCESS_ROLE、调度进程按 DB 增量同步调度定义、/livez /readyz、调度进程心跳文件。"""
import asyncio
import json
import time
from datetime import timedelta

import pytest

from conftest import API, auth
from app.core.config import settings
from app.models import Schedule


# ---------------------------------------------------------------------------
# lifespan 与进程角色
# ---------------------------------------------------------------------------
@pytest.fixture
def lifespan_probe(monkeypatch):
    """打开 BACKGROUND_TASKS_ENABLED，把真正的后台任务换成记录器，返回调用记录"""
    import app.worker as worker

    calls = {"init": 0, "start": 0, "stop": 0}

    class _FakeBg:
        async def stop(self):
            calls["stop"] += 1

    def _init():
        calls["init"] += 1

    def _start():
        calls["start"] += 1
        return _FakeBg()

    monkeypatch.setattr(settings, "BACKGROUND_TASKS_ENABLED", True)
    monkeypatch.setattr(worker, "init_process_services", _init)
    monkeypatch.setattr(worker, "start_background_tasks", _start)
    return calls


def _run_lifespan():
    from app.main import app, lifespan

    async def _go():
        async with lifespan(app):
            pass
    asyncio.run(_go())


def test_api_role_does_not_start_background_tasks(monkeypatch, lifespan_probe):
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    _run_lifespan()
    assert lifespan_probe == {"init": 1, "start": 0, "stop": 0}


@pytest.mark.parametrize("role", ["all", "ALL", " all "])
def test_all_role_starts_background_tasks(monkeypatch, lifespan_probe, role):
    monkeypatch.setattr(settings, "PROCESS_ROLE", role)
    _run_lifespan()
    assert lifespan_probe == {"init": 1, "start": 1, "stop": 1}


def test_invalid_role_refuses_to_start(monkeypatch, lifespan_probe):
    monkeypatch.setattr(settings, "PROCESS_ROLE", "worker")
    with pytest.raises(SystemExit):
        _run_lifespan()
    assert lifespan_probe["start"] == 0


def test_runs_background_tasks_matrix(monkeypatch):
    from app.worker import runs_background_tasks
    monkeypatch.setattr(settings, "BACKGROUND_TASKS_ENABLED", True)
    assert runs_background_tasks("all") and runs_background_tasks("scheduler")
    assert not runs_background_tasks("api")
    monkeypatch.setattr(settings, "BACKGROUND_TASKS_ENABLED", False)
    assert not runs_background_tasks("all")


def test_worker_main_refuses_api_role(monkeypatch):
    from app import worker
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    assert worker.main([]) == 2


def test_alert_engine_registered_in_every_role():
    """告警引擎是进程内事件订阅：api 进程（Agent 上报终态）与 scheduler 进程（reaper）都要注册，
    且必须在 reaper 启动之前"""
    import inspect
    from app import main, worker
    assert "init_alert_engine()" in inspect.getsource(worker.init_process_services)
    life = inspect.getsource(main.lifespan)
    assert life.index("init_process_services()") < life.index("start_background_tasks()")
    run = inspect.getsource(worker.run_worker)
    assert run.index("init_process_services()") < run.index("start_background_tasks()")


# ---------------------------------------------------------------------------
# 调度进程：DB 驱动的 next_fire_at（V3 P4 改为无内存 job）
# ---------------------------------------------------------------------------
@pytest.fixture
def sched_proc():
    """模拟调度进程里的 SchedulerService（不再有 APScheduler 内存 job）"""
    from app.services.scheduler_service import SchedulerService
    svc = SchedulerService()
    yield svc
    svc.shutdown()


def _create_schedule(client, token, spider_id, **body):
    payload = {"spider_id": spider_id, "schedule_type": "interval", "interval_seconds": 600, **body}
    resp = client.post(f"{API}/schedules", json=payload, headers=auth(token))
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


def test_api_role_sync_schedule_only_writes_db(client, admin_token, make_spider, monkeypatch):
    """api 进程创建调度：只写库 next_fire_at / next_run_time，不注册任何内存 job"""
    from app.services.scheduler_service import get_scheduler_service
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    spider = make_spider()
    data = _create_schedule(client, admin_token, spider["id"], schedule_type="cron", cron_expr="0 3 * * *")
    svc = get_scheduler_service()
    assert not svc.is_leader and not hasattr(svc, "scheduler")
    assert data["next_fire_at"] and data["next_run_time"]


def test_schedule_changes_update_next_fire_at(client, admin_token, make_spider, db_session, monkeypatch):
    """创建 / 修改 / 停用 / 启用 / 软删除 都由 DB 列 next_fire_at 表达，不依赖内存同步"""
    from app.services.scheduler_service import get_scheduler_service
    from app.core.time_utils import utc_now
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    spider = make_spider()
    data = _create_schedule(client, admin_token, spider["id"])
    sid = data["id"]
    row = db_session.get(Schedule, sid)
    assert row.next_fire_at is not None and row.next_fire_at > utc_now()
    # next_run_time 保持为 next_fire_at 的北京时间表示（兼容列）
    assert row.next_run_time == row.next_fire_at + timedelta(hours=8)

    resp = client.put(f"{API}/schedules/{sid}", json={"interval_seconds": 120}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    assert db_session.get(Schedule, sid).interval_seconds == 120
    assert resp.json()["next_fire_at"]

    resp = client.put(f"{API}/schedules/{sid}", json={"schedule_type": "cron", "cron_expr": "5 4 * * *"},
                      headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["schedule_type"] == "cron"

    # 停用清空 next_fire_at；启用重新计算
    disabled = client.post(f"{API}/schedules/{sid}/disable", headers=auth(admin_token))
    assert disabled.status_code == 200 and disabled.json()["next_fire_at"] is None
    assert disabled.json()["next_run_time"] is None
    enabled = client.post(f"{API}/schedules/{sid}/enable", headers=auth(admin_token))
    assert enabled.status_code == 200 and enabled.json()["next_fire_at"] is not None

    # 软删除清空 next_fire_at
    assert client.delete(f"{API}/schedules/{sid}", headers=auth(admin_token)).status_code == 200
    db_session.expire_all()
    row = db_session.get(Schedule, sid)
    assert row.deleted_at is not None and row.next_fire_at is None
    assert not get_scheduler_service().is_leader


def test_scheduler_fixture_has_no_memory_jobs(sched_proc):
    sched_proc.start()
    assert sched_proc.is_leader
    assert sched_proc.state()["jobs"] == 0
    assert not hasattr(sched_proc, "scheduler")


def test_scheduler_tick_writes_state_and_heartbeat(tmp_path, monkeypatch, sched_proc):
    from app import worker
    hb = tmp_path / "hb.json"
    monkeypatch.setattr(settings, "SCHEDULER_HEARTBEAT_FILE", str(hb))
    sched_proc.tick()
    assert sched_proc.is_leader and sched_proc.loop_alive()
    worker.write_heartbeat_file(settings.scheduler_heartbeat_path, sched_proc.state())
    state = json.loads(hb.read_text())
    assert state["leader"] is True
    assert worker.check_heartbeat_file()[0]
    assert worker.main(["--healthcheck"]) == 0

    hb.write_text(json.dumps({"ts": time.time() - 3600, "leader": True}))
    ok, msg = worker.check_heartbeat_file()
    assert not ok and "未更新" in msg
    assert worker.main(["--healthcheck"]) == 1
    hb.unlink()
    assert worker.main(["--healthcheck"]) == 1


def test_run_now_creates_run_in_api_process_without_scheduler(client, admin_token, db_session, make_spider,
                                                              monkeypatch, upload_dir):
    """"立即执行"在 api 进程直接创建运行，不需要调度器运行"""
    from app.services import task_service
    from app.services.scheduler_service import get_scheduler_service
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    monkeypatch.setattr(task_service, "_dispatch_local", lambda *a, **k: {"message": "ok", "mode": "local",
                                                                          "task_id": a[1].id})
    spider = make_spider(max_concurrent=0)
    code = upload_dir / f"project_{spider['project_id']}" / f"spider_{spider['id']}"
    code.mkdir(parents=True, exist_ok=True)
    (code / "main.py").write_text("print(1)\n")
    sid = _create_schedule(client, admin_token, spider["id"])["id"]
    assert not get_scheduler_service().is_leader
    resp = client.post(f"{API}/schedules/{sid}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# /livez /readyz
# ---------------------------------------------------------------------------
def test_livez(client):
    resp = client.get("/livez")
    assert resp.status_code == 200 and resp.json()["status"] == "alive"


def test_readyz_requires_migration_head(client):
    """测试库用 create_all 建表、没有 alembic_version：未就绪（503）"""
    resp = client.get("/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["migration"]["status"] == "outdated"


def test_readyz_ready_at_head(client, monkeypatch):
    from app.core import health
    monkeypatch.setattr(health, "current_revisions", lambda: [health.expected_head()])
    resp = client.get("/readyz")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "ready" and "scheduler" not in resp.json()["checks"]


def test_readyz_checks_scheduler_loop_when_running_scheduler(client, monkeypatch):
    from app.core import health
    from app.services.scheduler_service import get_scheduler_service
    monkeypatch.setattr(health, "current_revisions", lambda: [health.expected_head()])
    monkeypatch.setattr(settings, "BACKGROUND_TASKS_ENABLED", True)
    svc = get_scheduler_service()
    monkeypatch.setattr(svc, "_last_tick", time.time())
    body = client.get("/readyz").json()
    assert body["ready"] and body["checks"]["scheduler"]["status"] == "ok"
    assert "leader" in body["checks"]["scheduler"]
    # 同步循环停摆
    monkeypatch.setattr(svc, "_last_tick", time.time() - 3600)
    resp = client.get("/readyz")
    assert resp.status_code == 503 and resp.json()["checks"]["scheduler"]["status"] == "stalled"
    # api 角色不检查调度器
    monkeypatch.setattr(settings, "PROCESS_ROLE", "api")
    assert client.get("/readyz").status_code == 200


def test_health_kept_for_compat(client):
    assert client.get("/health").json()["services"]["database"] == "connected"
