"""调度（间隔锚点、立即执行的失败回报、清空节点、超时下发）与告警（事件名对齐、按爬虫冷却）"""
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import API, auth
from app.core.time_utils import cn_now, utc_to_cn_naive
from app.services import schedule_engine
from app.models import (
    AlertRecord, AlertRule, Node, NodeStatus, Schedule, ScheduleType,
    Spider, TaskInstance, TaskStatus,
)
from app.services.scheduler_service import SchedulerService, DEFAULT_TZ

# 本模块测旧执行器 / 旧节点路径：3.0 起 LEGACY_EXECUTORS 默认关闭，这里显式开启
pytestmark = pytest.mark.usefixtures("legacy_executors")



@pytest.fixture
def schedule_factory(db_session, make_spider, seed):
    def _make(**fields):
        spider_id = fields.pop("spider_id", None) or make_spider(max_concurrent=0)["id"]
        spider = db_session.query(Spider).get(spider_id)
        values = dict(
            project_id=spider.project_id, spider_id=spider.id, spider_name=spider.name,
            schedule_type=ScheduleType.INTERVAL, interval_seconds=60, max_concurrency=1,
            timeout_seconds=3600, enabled=True, created_by=seed["admin"],
        )
        values.update(fields)
        sched = Schedule(**values)
        db_session.add(sched)
        db_session.commit()
        return sched
    return _make


@pytest.fixture
def agent_node(db_session):
    node = Node(name="agent-sched", host="10.0.0.9", connect_type="agent", status=NodeStatus.ONLINE)
    db_session.add(node)
    db_session.commit()
    return node


# ---------------------------- 调度 ----------------------------

def test_interval_trigger_is_anchored_to_created_at(schedule_factory):
    created = (cn_now() - timedelta(seconds=95)).replace(microsecond=0)
    sched = schedule_factory(created_at=created, interval_seconds=60)
    tz = ZoneInfo(DEFAULT_TZ)
    now = cn_now().replace(tzinfo=tz)

    # 引擎按锚点（anchor_at → created_at）计算下一次触发（UTC naive）
    nxt = schedule_engine.compute_next_fire(sched, now)
    assert utc_to_cn_naive(nxt) == created + timedelta(seconds=120)
    # 重算（模拟重启 / 编辑后重新计算）相位不变
    assert schedule_engine.compute_next_fire(sched, now) == nxt


def test_run_now_blocked_by_concurrency_returns_409(client, admin_token, db_session, schedule_factory):
    sched = schedule_factory()
    db_session.add(TaskInstance(spider_id=sched.spider_id, spider_name="x", schedule_id=sched.id,
                                status=TaskStatus.RUNNING))
    db_session.commit()
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 409
    assert "并发守卫" in resp.json()["detail"]


def test_run_now_failure_reason_is_returned(client, admin_token, schedule_factory, seed):
    # 调度创建人不是管理员 → 本地执行被拒绝，返回明确原因
    sched = schedule_factory(created_by=seed["alice"])
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 400
    assert "立即执行失败" in resp.json()["detail"]


def test_run_now_success_passes_schedule_timeout(client, admin_token, db_session, schedule_factory,
                                                 agent_node, upload_dir):
    sched = schedule_factory(node_id=agent_node.id, timeout_seconds=120)
    code = upload_dir / f"project_{sched.project_id}" / f"spider_{sched.spider_id}"
    code.mkdir(parents=True)
    resp = client.post(f"{API}/schedules/{sched.id}/run-now", headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    task = db_session.query(TaskInstance).get(resp.json()["task_id"])
    assert task.schedule_id == sched.id
    assert task.timeout_seconds == 120 and task.trigger == "schedule"
    from app.services.task_service import agent_task_env
    assert agent_task_env(task)["CRAWLOPILOT_TASK_TIMEOUT"] == "120"


def test_scheduler_passes_zero_timeout_as_unlimited(schedule_factory, agent_node, upload_dir, db_session):
    sched = schedule_factory(node_id=agent_node.id, timeout_seconds=0)
    (upload_dir / f"project_{sched.project_id}" / f"spider_{sched.spider_id}").mkdir(parents=True)
    result = SchedulerService().run_now(sched.id)
    assert result["ok"], result
    task = db_session.query(TaskInstance).get(result["task_id"])
    assert task.timeout_seconds == 0  # 0 = 不限


def test_update_schedule_can_clear_node(client, admin_token, db_session, schedule_factory, agent_node):
    sched = schedule_factory(node_id=agent_node.id)
    resp = client.put(f"{API}/schedules/{sched.id}", json={"node_id": None}, headers=auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["node_id"] is None
    # 未传 node_id 时保持不变
    sched2 = schedule_factory(node_id=agent_node.id)
    resp = client.put(f"{API}/schedules/{sched2.id}", json={"description": "x"}, headers=auth(admin_token))
    assert resp.json()["node_id"] == agent_node.id


# ---------------------------- 告警 ----------------------------

@pytest.fixture
def alert_engine():
    from app.services.alert_engine import init_alert_engine
    init_alert_engine()
    init_alert_engine()  # 幂等
    return True


def _finish(db_session, spider_id, status):
    from app.services.task_updater import update_task_completion
    from app.core.time_utils import cn_now
    task = TaskInstance(spider_id=spider_id, spider_name="s", status=TaskStatus.RUNNING,
                        started_at=cn_now())
    db_session.add(task)
    db_session.commit()
    assert update_task_completion(task.id, status, cn_now(), error_message=None)
    return task


def _consume(db_session):
    from app.services.alert_engine import process_pending_events
    return process_pending_events(db_session)


def test_task_failed_and_timeout_rules_fire(alert_engine, db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    db_session.add_all([
        AlertRule(name="失败", rule_type="run_failed", team_id=seed["team_a"],
                  scope_type="spider", scope_ref={"spider_id": spider_id}, spider_id=spider_id,
                  cooldown_minutes=30),
        AlertRule(name="超时", rule_type="run_timeout", team_id=seed["team_a"],
                  scope_type="spider", scope_ref={"spider_id": spider_id}, spider_id=spider_id,
                  cooldown_minutes=30),
    ])
    db_session.commit()

    _finish(db_session, spider_id, TaskStatus.FAILED)
    _finish(db_session, spider_id, TaskStatus.TIMEOUT)
    _consume(db_session)
    records = db_session.query(AlertRecord).order_by(AlertRecord.id).all()
    assert [r.event_type for r in records] == ["run_failed", "run_timeout"]
    assert all(r.status == "firing" for r in records)


def test_task_rule_cooldown_is_per_spider(alert_engine, db_session, make_spider, seed):
    spider_a = make_spider()["id"]
    spider_b = make_spider()["id"]
    db_session.add(AlertRule(name="失败", rule_type="run_failed", team_id=seed["team_a"],
                             scope_type="team", cooldown_minutes=30))
    db_session.commit()

    _finish(db_session, spider_a, TaskStatus.FAILED)
    _finish(db_session, spider_a, TaskStatus.FAILED)  # 同一指纹 firing 期间：只累加命中次数
    _finish(db_session, spider_b, TaskStatus.FAILED)  # 另一个爬虫：独立指纹照常告警
    _consume(db_session)
    records = db_session.query(AlertRecord).order_by(AlertRecord.id).all()
    assert len(records) == 2
    rec_a = records[0]
    assert rec_a.target_id == spider_a and rec_a.occurrence_count == 2
    assert records[1].target_id == spider_b and records[1].occurrence_count == 1


def test_consecutive_failures_rule_evaluated_on_task_failed(alert_engine, db_session, make_spider, seed):
    spider_id = make_spider()["id"]
    db_session.add(AlertRule(name="连败", rule_type="consecutive_failures", team_id=seed["team_a"],
                             scope_type="spider", scope_ref={"spider_id": spider_id}, spider_id=spider_id,
                             threshold=2, window_minutes=60, cooldown_minutes=30, config={"count": 2}))
    db_session.commit()
    _finish(db_session, spider_id, TaskStatus.FAILED)
    _consume(db_session)
    assert db_session.query(AlertRecord).count() == 0
    _finish(db_session, spider_id, TaskStatus.FAILED)
    _consume(db_session)
    rec = db_session.query(AlertRecord).one()
    assert rec.event_type == "consecutive_failures"


def test_lifespan_registers_alert_engine_before_reaper():
    """V3 P2：后台任务挪到 app/worker.py；告警引擎（init_process_services）先于 reaper（start_background_tasks）"""
    import inspect
    from app import main, worker
    assert "init_alert_engine()" in inspect.getsource(worker.init_process_services)
    assert "_run_reaper_loop()" in inspect.getsource(worker.start_background_tasks)
    assert "_alert_engine_loop()" in inspect.getsource(worker.start_background_tasks)
    src = inspect.getsource(main.lifespan)
    assert src.index("init_process_services()") < src.index("start_background_tasks()")
