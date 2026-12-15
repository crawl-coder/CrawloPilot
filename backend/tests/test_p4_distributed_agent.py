"""Agent v1 客户端分布式扩展：argv（--mode distributed）、cluster 指令执行、worker 目录/上报/日志。"""
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_loader import load_agent_v1
from app.services import crawlo_command

agentmod = load_agent_v1()
REDIS_URL = "redis://:s3cret@10.0.0.5:6380/2"


def _agent(tmp_path, *extra):
    args = agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(tmp_path), *extra])
    agent = agentmod.Agent(args)
    agent.setup_dirs()
    return agent


def _distributed_spec(run_id=1, attempt=1, worker_id="w0", worker_index=0):
    return {
        "run_id": run_id, "attempt": attempt, "worker_id": worker_id, "worker_index": worker_index,
        "mode": "distributed", "spider": "news",
        "command": {
            "kind": "crawlo", "spider": "news", "fresh": True, "mode": "distributed",
            "settings": {"PROJECT_NAME": "proj", "REDIS_URL": REDIS_URL, "CRON_ENABLED": "False",
                         "STATS_RECORD_DIR": "${RUN_DIR}/stats"},
            "spider_args": {}, "args": [],
        },
        "cwd_rel": "",
        "env": {"FOO": "bar"},
        "cluster": {"project_name": "proj", "spider": "news", "redis_url": REDIS_URL},
        "limits": {"timeout_s": 60, "stop_grace_s": 10, "log_max_bytes": 1 << 20},
    }


def _run(agent, spec=None, state="running", worker_id=None, tmp_path=None):
    spec = spec or _distributed_spec()
    wid = worker_id or spec.get("worker_id") or "w0"
    run_dir = agent.runs_dir / f"{spec['run_id']}-{spec['attempt']}-{wid}"
    run_dir.mkdir(parents=True, exist_ok=True)
    meta = {"run_id": spec["run_id"], "attempt": spec["attempt"], "worker_id": wid,
            "worker_index": spec.get("worker_index", 0), "spec": spec, "state": state,
            "created_at": 0, "event_seq": 0, "events_acked": 0, "log_offset": 0, "handled_cmds": [],
            "python": "/venv/bin/python"}
    run = agentmod.Run(agent, run_dir, meta)
    run.save()
    return run


def test_argv_mode_matches_backend():
    cmd = crawlo_command.build_command_spec(
        "news", None, settings={"PROJECT_NAME": "proj", "REDIS_URL": REDIS_URL},
        forced_settings={"STATS_RECORD_DIR": "${RUN_DIR}/stats", "CRON_ENABLED": False},
        mode="distributed")
    assert cmd["mode"] == "distributed"
    a = agentmod.argv_from_command(cmd, "/venv/bin/python", "/r")
    b = crawlo_command.argv_from_command(cmd, "/venv/bin/python", "/r")
    assert a == b
    assert a[:7] == ["/venv/bin/python", "-m", "crawlo.cli", "run", "news", "--mode", "distributed"]
    assert "--fresh" in a and f"REDIS_URL={REDIS_URL}" in a
    idx = a.index(f"REDIS_URL={REDIS_URL}")
    assert a[idx - 1] == "-s"
    # 非法 mode 不会出现在 standalone
    assert "mode" not in crawlo_command.build_command_spec("news", None)


def test_cluster_argv_and_execution_redacts_password(tmp_path, monkeypatch):
    agent = _agent(tmp_path)
    run = _run(agent)
    argv = agent.cluster_argv(run, "pause", python="/venv/bin/python")
    assert argv == ["/venv/bin/python", "-m", "crawlo.cli", "cluster", "pause", "proj", "news",
                    "--redis-url", REDIS_URL]
    assert agent.cluster_argv(run, "state", python="/venv/bin/python")[4] == "state"
    assert agentmod.mask_redis_url(REDIS_URL) == "redis://:***@10.0.0.5:6380/2"
    assert "s3cret" not in agentmod.redact_redis_text(f"connect {REDIS_URL} failed")

    calls = []

    class Result:
        returncode = 0
        stdout = f"ok {REDIS_URL}\n"
        stderr = "done"

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        return Result()

    monkeypatch.setattr(agentmod.subprocess, "run", fake_run)
    assert agent.run_cluster_cli(run, "resume") is True
    assert len(calls) == 1
    assert calls[0][0][4:8] == ["resume", "proj", "news", "--redis-url"]
    assert calls[0][0][8] == REDIS_URL and calls[0][1]["timeout"] == 30.0
    log_text = run.log_path.read_text(encoding="utf-8")
    assert "s3cret" not in log_text and "***" in log_text
    assert "resume" in log_text

    class Fail:
        returncode = 1
        stdout = ""
        stderr = f"boom {REDIS_URL}"

    monkeypatch.setattr(agentmod.subprocess, "run", lambda *a, **k: Fail())
    assert agent.run_cluster_cli(run, "shutdown") is False
    assert "s3cret" not in run.log_path.read_text(encoding="utf-8")


def test_handle_command_cluster_maps_to_control_and_worker_key(tmp_path):
    agent = _agent(tmp_path)
    run = _run(agent, worker_id="w1", spec=_distributed_spec(worker_id="w1", worker_index=1))
    agent.runs[run.key] = run
    # 旧式无 worker_id 的指令找不到（当前是 w1）
    agent.handle_command({"id": "stop:1:1:100", "type": "stop", "run_id": 1, "attempt": 1})
    assert not run.controls and not agent.pending_acks
    # 新指令：cluster pause 指向 w1
    cmd = {"id": "cluster_pause:1:1:100:w1", "type": "cluster", "action": "pause",
           "run_id": 1, "attempt": 1, "worker_id": "w1"}
    agent.handle_command(cmd)
    assert cmd["id"] in agent.pending_acks
    assert run.controls and run.controls[-1][0] == "pause"
    # 重复同一 id：幂等不重复入队
    agent.handle_command(cmd)
    assert len([c for c in run.controls if c[0] == "pause"]) == 1
    # shutdown -> stop（分布式下会执行 cluster shutdown + SIGTERM）；state -> cluster_state
    agent.handle_command({"id": "cluster_shutdown:1:1:101:w1", "type": "cluster", "action": "shutdown",
                          "run_id": 1, "attempt": 1, "worker_id": "w1"})
    assert run.controls[-1][0] == "stop" and run.meta.get("stop_requested") is True
    agent.handle_command({"id": "cluster_state:1:1:102:w1", "type": "cluster", "action": "state",
                          "run_id": 1, "attempt": 1, "worker_id": "w1"})
    assert run.controls[-1][0] == "cluster_state"
    # 不认识的指令 / action 不确认
    before = len(agent.pending_acks)
    agent.handle_command({"id": "x", "type": "bogus", "run_id": 1})
    agent.handle_command({"id": "y", "type": "cluster", "action": "bogus", "run_id": 1})
    assert len(agent.pending_acks) == before


def test_distributed_pause_resume_stop_use_cluster_cli(tmp_path, monkeypatch):
    agent = _agent(tmp_path)
    run = _run(agent, state="running")
    agent.runs[run.key] = run
    calls = []
    monkeypatch.setattr(agent, "run_cluster_cli", lambda r, action, timeout=30.0: calls.append(action) or True)
    monkeypatch.setattr(agentmod, "killpg", lambda pgid, sig: calls.append(("sig", int(sig))) or True)
    run.meta["pid"] = 12345
    now = 1000.0

    agent.apply_run_control(run, "pause", {}, now, 5)
    assert calls[-1] == "pause"
    assert run.state == "paused"
    events = run.pending_events()
    assert events[-1]["type"] == "paused"

    agent.apply_run_control(run, "resume", {}, now + 1, 5)
    assert calls[-1] == "resume"
    assert run.state == "running"
    assert run.pending_events()[-1]["type"] == "resumed"

    agent.apply_run_control(run, "stop", {"grace_s": 7}, now + 2, 5)
    assert calls[-2] == "shutdown" and calls[-1] == ("sig", 15)
    assert run.meta.get("stopped") is True and run.state == "stopping"
    assert run.meta["kill_deadline"] == now + 2 + 7

    # 单机运行保持 SIGSTOP/SIGCONT（不执行 cluster）
    single_spec = dict(_distributed_spec(), mode="standalone", worker_id="w0")
    single_spec.pop("cluster", None)
    run2 = _run(agent, spec=single_spec, state="running")
    calls.clear()
    agent.apply_run_control(run2, "pause", {}, now, 5)
    assert calls == [("sig", int(agentmod.signal.SIGSTOP))]
    assert run2.pending_events()[-1]["type"] == "paused"


def test_accept_distributed_dir_key_and_report(tmp_path, monkeypatch):
    agent = _agent(tmp_path)
    started = []
    monkeypatch.setattr(agent, "start_worker", lambda r: started.append(r))
    spec = _distributed_spec(run_id=7, worker_id="w1", worker_index=1)
    agent.accept_run(spec, False)
    key = (7, 1, "w1")
    assert key in agent.runs and started and started[0] is agent.runs[key]
    run = agent.runs[key]
    assert run.dir.name == "7-1-w1" and run.worker_id == "w1" and run.worker_index == 1
    assert run.distributed is True
    assert json.loads((run.dir / "run.json").read_text())["worker_id"] == "w1"
    rep = run.report()
    assert rep["worker_id"] == "w1" and rep["state"] == "preparing"
    # 重发同 worker 本地去重
    agent.accept_run(spec, True)
    assert len(started) == 1
    # 单机运行目录名保持 <run_id>-<attempt>
    single = dict(_distributed_spec(run_id=8, worker_id="w0"), mode="standalone")
    single.pop("cluster", None)
    agent.accept_run(single, False)
    assert (agent.runs_dir / "8-1").is_dir() and (8, 1, "w0") in agent.runs


class _Recorder:
    def __init__(self):
        self.calls = []

    def json(self, method, path, body=None, **kw):
        self.calls.append((method, path, body))
        return {"results": [{"seq": e["seq"], "result": "applied"} for e in body["events"]],
                "run_status": "preparing", "desired_state": "run"}

    def open(self, method, path, data=None, headers=None, **kw):
        self.calls.append((method, path, data))
        return SimpleNamespace(read=lambda: b'{"next_offset": 5, "truncated": false}', close=lambda: None)


def test_distributed_events_and_logs_include_worker_id(tmp_path):
    agent = _agent(tmp_path)
    run = _run(agent, worker_id="w1", spec=_distributed_spec(worker_id="w1", worker_index=1))
    run.add_event("accepted", {})
    rec = _Recorder()
    agent.http = rec
    agent.flush_events(run)
    method, path, body = rec.calls[-1]
    assert method == "POST" and path.endswith("/runs/1/events")
    assert body["worker_id"] == "w1" and body["events"][-1]["type"] == "accepted"
    (run.dir / "output.log").write_bytes(b"hello")
    agent.upload_logs(run)
    method, path, data = rec.calls[-1]
    assert method == "PUT" and "worker_id=w1" in path and path.endswith("offset=0")
    # 单机（w0 standalone）不额外带 worker_id，保持旧协议形态
    single = dict(_distributed_spec(run_id=2, worker_id="w0"), mode="standalone")
    single.pop("cluster", None)
    run2 = _run(agent, spec=single)
    run2.add_event("accepted", {})
    agent.flush_events(run2)
    _, _, body2 = rec.calls[-1]
    assert "worker_id" not in body2
    # 单机事件 / 报告保持旧字段
    assert "worker_id" not in run2.report()
