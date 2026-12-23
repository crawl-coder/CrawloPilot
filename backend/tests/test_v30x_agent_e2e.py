"""3.0.x 端到端：真实 Agent 进程 + 真实后端，心跳间隔保持 15 秒（默认值），停止请求到进程组结束 < 3 秒
（指令随 claim 长轮询下发；只靠心跳时最长约 15 秒）。

需要 Crawlo 1.8 venv（CRAWLO_TEST_PYTHON / CRAWLO_DEMO_SERVER，同 test_agent_v1_client.py），未设置时跳过。
"""
import threading
import time

import pytest

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app as fastapi_app
from app.models import TaskStatus

from test_agent_v1_client import (  # noqa: F401
    SLEEPER, _free_port, _pg_alive, _wait, _wait_port, _wait_running, _wait_status, e2e, needs_crawlo,
)

S = TaskStatus


@pytest.fixture(scope="module")
def live_backend():
    """与 test_agent_v1_client 的 live_backend 相同，但心跳 15 s、长轮询 25 s、重查间隔 10 s：
    停止若在 3 s 内生效，只能是被进程内唤醒的 claim 长轮询带下去的"""
    import uvicorn
    keys = ("AGENT_HEARTBEAT_INTERVAL_SECONDS", "AGENT_CLAIM_MAX_WAIT_SECONDS", "AGENT_CLAIM_POLL_INTERVAL_SECONDS",
            "RUN_STOP_GRACE_SECONDS")
    saved = {k: getattr(settings, k) for k in keys}
    settings.AGENT_HEARTBEAT_INTERVAL_SECONDS = 15
    settings.AGENT_CLAIM_MAX_WAIT_SECONDS = 25
    settings.AGENT_CLAIM_POLL_INTERVAL_SECONDS = 10
    settings.RUN_STOP_GRACE_SECONDS = 4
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


@needs_crawlo
def test_e2e_stop_latency_via_claim(e2e):
    sp, rev = e2e.spider(SLEEPER, entry_file="job.py")
    rid = e2e.run(sp, rev)
    proc = e2e.start_agent()
    pid = _wait_running(e2e, rid)
    time.sleep(1.0)  # 让 Agent 进入"槽位已满、只收指令"的长轮询
    db = SessionLocal()
    try:
        from app.services import run_state
        assert run_state.transition(db, rid, {S.RUNNING}, S.STOPPING)
    finally:
        db.close()
    t0 = time.time()
    _wait(lambda: not _pg_alive(pid), 3, step=0.05, msg="进程组在 3 s 内结束（心跳间隔 15 s）")
    stopped_in = time.time() - t0
    run = _wait_status(rid, {S.CANCELLED}, 20)
    e2e.wait_agent(proc)
    assert run.status == S.CANCELLED
    assert stopped_in < 3
    print(f"\n[v30x e2e] 停止请求到进程组结束 {stopped_in:.2f}s（心跳间隔 15s）")
