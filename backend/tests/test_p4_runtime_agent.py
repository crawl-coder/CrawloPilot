"""Agent v1 运行环境与断点续爬：venv extras / env_key、Docker 运行时（fake docker 脚本）。

不依赖真实 Docker：fake docker 记录 argv、模拟镜像/容器状态、inspect/logs/stop/kill/pause/unpause/ps/rmi。
"""
import io
import json
import os
import stat
import sys
import tarfile
import time
from pathlib import Path

import pytest

from agent_loader import load_agent_v1

agentmod = load_agent_v1()
REDIS_URL = "redis://:s3cret@10.0.0.5:6379/0"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

STATE = Path(__STATE__)
LOG = Path(__LOG__)

def record():
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
    except OSError:
        pass

def safe(tag):
    return tag.replace("/", "_").replace(":", "_")

def images_dir():
    d = STATE / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d

def containers_dir():
    d = STATE / "containers"
    d.mkdir(parents=True, exist_ok=True)
    return d

def find_container(target):
    target = str(target)
    d = containers_dir()
    for c in d.iterdir():
        if not c.is_dir():
            continue
        if c.name == target:
            return c
        try:
            if (c / "name").read_text().strip() == target:
                return c
        except OSError:
            pass
    return None

def read_state(c):
    try:
        return json.loads((c / "state.json").read_text())
    except Exception:
        return {"running": False, "paused": False, "exit_code": 1}

def write_state(c, st):
    tmp = c / "state.json.tmp"
    tmp.write_text(json.dumps(st))
    os.replace(tmp, c / "state.json")

def flag(argv, name):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None

def main():
    argv = sys.argv[1:]
    record()
    if not argv:
        return 1
    cmd = argv[0]
    if cmd == "version":
        print("26.1.4")
        return 0
    if cmd == "image" and len(argv) > 1 and argv[1] == "inspect":
        tag = argv[-1]
        return 0 if (images_dir() / (safe(tag) + ".tag")).exists() else 1
    if cmd == "build":
        if (STATE / "build_fail").exists():
            msg = (STATE / "build_fail").read_text() or "build failed " + "redis://:s3cret@10.0.0.5:6379/0"
            print("ERROR: " + msg)
            return 42
        tag = flag(argv, "-t") or "unknown"
        df = flag(argv, "-f")
        ctx = Path(argv[-1])
        bdir = STATE / "builds"
        bdir.mkdir(parents=True, exist_ok=True)
        if df and Path(df).exists():
            (bdir / (safe(tag) + ".Dockerfile")).write_text(Path(df).read_text())
        for name in ("requirements.txt", "constraints.txt"):
            src = ctx / name
            if src.exists():
                (bdir / (safe(tag) + "." + name)).write_bytes(src.read_bytes())
        (images_dir() / (safe(tag) + ".tag")).write_text(tag)
        print("Successfully built " + safe(tag))
        return 0
    if cmd == "images":
        for f in sorted(images_dir().glob("*.tag")):
            print(f.read_text().strip())
        return 0
    if cmd == "rmi":
        tag = argv[-1]
        try:
            (images_dir() / (safe(tag) + ".tag")).unlink()
        except OSError:
            pass
        print("Untagged: " + tag)
        return 0
    if cmd == "run":
        if (STATE / "run_fail").exists():
            sys.stderr.write("run failed redis://:s3cret@10.0.0.5:6379/0\n")
            return 43
        i = 1
        labels, mounts = {}, []
        name = env_file = workdir = user = image = None
        flags_with_value = {"--name", "--label", "--pids-limit", "--memory", "--cpus",
                            "--shm-size", "--user", "--env-file", "-v", "-w",
                            "--cap-drop", "--security-opt"}
        command = []
        while i < len(argv):
            a = argv[i]
            if a in ("-d", "--init"):
                i += 1
                continue
            if a in flags_with_value:
                val = argv[i + 1] if i + 1 < len(argv) else ""
                if a == "--name":
                    name = val
                elif a == "--label" and "=" in val:
                    k, v = val.split("=", 1)
                    labels[k] = v
                elif a == "--env-file":
                    env_file = val
                elif a == "-v":
                    mounts.append(val)
                elif a == "-w":
                    workdir = val
                elif a == "--user":
                    user = val
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            image = a
            command = argv[i + 1:]
            break
        cd = containers_dir()
        counter = STATE / "counter"
        n = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(n))
        cid = f"cid{n:04d}"
        c = cd / cid
        c.mkdir(parents=True)
        (c / "name").write_text(name or cid)
        (c / "labels.json").write_text(json.dumps(labels))
        (c / "image").write_text(str(image))
        (c / "mounts.json").write_text(json.dumps(mounts))
        (c / "workdir").write_text(str(workdir))
        (c / "command.json").write_text(json.dumps(command))
        if env_file and Path(env_file).exists():
            (c / "envfile").write_bytes(Path(env_file).read_bytes())
        src = STATE / "log_lines"
        if src.exists():
            lines = src.read_text().splitlines()
        else:
            lines = ["container started", "connect " + "redis://:s3cret@10.0.0.5:6379/0" + " ok"]
        (c / "logs.txt").write_text("\n".join(lines) + ("\n" if lines else ""))
        write_state(c, {"running": True, "paused": False, "exit_code": 0})
        print(cid)
        return 0
    if cmd == "inspect":
        fmt = flag(argv, "--format") or ""
        target = argv[-1]
        c = find_container(target)
        if c is None:
            return 1
        if "Labels" in fmt:
            print((c / "labels.json").read_text())
            return 0
        st = read_state(c)
        if "State.Running" in fmt:
            print(("true" if st.get("running") else "false") + " " + str(st.get("exit_code", 0)))
            return 0
        print(json.dumps(st))
        return 0
    if cmd == "logs":
        target = argv[-1]
        c = find_container(target)
        if c is None:
            return 1
        since = flag(argv, "--since")
        lines = (c / "logs.txt").read_text().splitlines()
        for idx, line in enumerate(lines):
            ts = "2026-12-15T00:00:%02d.000000000Z" % (idx + 1)
            if since and ts <= since:
                continue
            print(ts + " " + line)
        return 0
    if cmd == "kill":
        sig = "KILL"
        if "-s" in argv:
            sig = argv[argv.index("-s") + 1]
        target = argv[-1]
        c = find_container(target)
        if c is None:
            return 1
        st = read_state(c)
        st["running"] = False
        st["paused"] = False
        st["exit_code"] = 130 if sig == "INT" else 137
        write_state(c, st)
        if sig == "INT":
            touch = STATE / "checkpoint_touch"
            if touch.exists():
                rel = touch.read_text().strip()
                for m in json.loads((c / "mounts.json").read_text()):
                    parts = m.split(":", 1)
                    if len(parts) == 2:
                        host, cont = parts[0], parts[1].split(":")[0]
                        if cont.rstrip("/").endswith("/agent-data/checkpoints"):
                            p = Path(host) / rel
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text('{"saved": true}')
        return 0
    if cmd == "stop":
        target = argv[-1]
        c = find_container(target)
        if c is None:
            return 1
        st = read_state(c)
        st["running"] = False
        st["paused"] = False
        st["exit_code"] = 143
        write_state(c, st)
        return 0
    if cmd in ("pause", "unpause"):
        c = find_container(argv[-1])
        if c is None:
            return 1
        st = read_state(c)
        st["paused"] = (cmd == "pause")
        write_state(c, st)
        return 0
    if cmd == "rm":
        target = argv[-1]
        c = find_container(target)
        if c is not None:
            import shutil
            shutil.rmtree(c)
        return 0
    if cmd == "ps":
        for c in sorted(containers_dir().iterdir()):
            if c.is_dir() and read_state(c).get("running"):
                print(c.name)
        return 0
    if cmd == "wait":
        c = find_container(argv[-1])
        if c is None:
            return 1
        print(read_state(c).get("exit_code", 0))
        return 0
    return 1

if __name__ == "__main__":
    sys.exit(main())
'''


def _make_fake_docker(tmp_path):
    state = tmp_path / "docker-state"
    state.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "docker-argv.jsonl"
    script = tmp_path / "fake-docker"
    script.write_text(FAKE_DOCKER.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1)
                      .replace("__STATE__", repr(str(state)))
                      .replace("__LOG__", repr(str(log))))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, state, log


def _records(log: Path):
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def _agent(tmp_path, docker_bin, *extra, data_dir=None):
    data = data_dir or (tmp_path / "data")
    args = agentmod.parse_args(["--server", "http://127.0.0.1:9", "--data-dir", str(data),
                                "--docker-bin", str(docker_bin), *extra])
    agent = agentmod.Agent(args)
    agent.setup_dirs()
    agent.pythons = {"3.11": sys.executable}
    return agent


def _tar(path, files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(f"code/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    path.write_bytes(buf.getvalue())
    return path


def _make_run(agent, spec, state="preparing", **meta):
    rid, att = spec["run_id"], spec.get("attempt", 1)
    wid = spec.get("worker_id", "w0")
    distributed = spec.get("mode") == "distributed"
    name = f"{rid}-{att}-{wid}" if distributed else f"{rid}-{att}"
    rd = agent.runs_dir / name
    rd.mkdir(parents=True, exist_ok=True)
    m = {"run_id": rid, "attempt": att, "worker_id": wid, "worker_index": spec.get("worker_index", 0),
         "spec": spec, "state": state, "created_at": time.time(), "event_seq": 0,
         "events_acked": 0, "log_offset": 0, "handled_cmds": []}
    m.update(meta)
    run = agentmod.Run(agent, rd, m)
    run.save()
    return run


def _runtime_spec(run_id=1, *, extras=None, crawlo="1.8.0", python="3.11", checkpoint=False,
                  timeout_s=0, memory="256m", cpus=1.5, settings=None, env=None, entry=None):
    cmd_settings = {"STATS_RECORD_DIR": "${RUN_DIR}/stats", "CRON_ENABLED": "False"}
    if checkpoint:
        cmd_settings.update({"CHECKPOINT_ENABLED": "True", "CHECKPOINT_SAVE_ON_SIGNAL": "True",
                             "CHECKPOINT_DIR": "${AGENT_DATA_DIR}/checkpoints/1/1"})
    if settings:
        cmd_settings.update(settings)
    spec = {
        "run_id": run_id, "attempt": 1, "worker_id": "w0", "worker_index": 0, "mode": "standalone",
        "spider": "news",
        "command": {"kind": "crawlo", "spider": "news", "fresh": True, "settings": cmd_settings,
                    "spider_args": {}, "args": []},
        "cwd_rel": "proj",
        "env": {"FOO": "bar", "REDIS_URL": REDIS_URL, **(env or {})},
        "runtime": {"kind": "docker", "python": python, "extras": list(extras or []),
                    "image": None, "crawlo_version": crawlo, "requirements_digest": None},
        "limits": {"timeout_s": timeout_s, "stop_grace_s": 2, "memory": memory, "cpus": cpus,
                   "pids_limit": 256, "log_max_bytes": 1 << 20},
        "artifact": {"sha256": "", "url": "/api/agent/v1/artifacts/x", "size": 0,
                     "format": "tar.gz", "root": "code"},
    }
    if checkpoint:
        spec["checkpoint"] = {"enabled": True, "dir": "checkpoints/1/1", "keep_runs": 5}
    return spec


def _events(run):
    events = []
    try:
        for line in (run.dir / "events.jsonl").read_text().splitlines():
            if line.strip():
                events.append(json.loads(line))
    except OSError:
        pass
    return events


def _wait(pred, timeout=5.0, step=0.05, msg="条件"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(step)
    raise AssertionError(f"等待超时：{msg}")


# ===========================================================================
# 纯函数 / venv extras
# ===========================================================================
def test_runner_image_selection_and_browser():
    base = {"kind": "docker", "crawlo_version": "1.8.0", "python": "3.11", "extras": []}
    assert agentmod.runner_image(base) == "crawlopilot/runner:1.8.0-py3.11"
    browser = dict(base, extras=["render"])
    assert agentmod.runner_image(browser) == "crawlopilot/runner:1.8.0-py3.11-browser"
    assert agentmod.runner_image(dict(base, extras=["stealth"])) == "crawlopilot/runner:1.8.0-py3.11-browser"
    assert agentmod.runner_image(dict(base, crawlo_version=None), prefix="reg/runner") == \
        "reg/runner:latest-py3.11"
    assert agentmod.docker_env_image("abc") == "crawlopilot/env:abc"
    assert agentmod.docker_logs_argv("cid", "2026-12-15T00:00:01Z") == \
        ["logs", "--follow", "--timestamps", "--since", "2026-12-15T00:00:01Z", "cid"]


def test_docker_run_argv_flags_mounts_limits_and_browser(tmp_path):
    args = agentmod.docker_run_argv(
        name="crawlopilot-7-1-w0", image="crawlopilot/env:k", run_id=7, attempt=1, worker_id="w0",
        env_file=tmp_path / "env", code_dir=tmp_path / "code", run_dir=tmp_path / "run",
        container_cwd="/app/proj", container_argv=["python", "-m", "crawlo.cli", "run", "news"],
        limits={"memory": "512m", "cpus": 1.5}, browser=True,
        checkpoint_root=tmp_path / "checkpoints", pids_limit=333, shm_size="1g", uid=1000, gid=1000)
    joined = " ".join(args)
    for token in ("--name", "crawlopilot-7-1-w0", "--label", "crawlopilot.run_id=7",
                  "--label", "crawlopilot.attempt=1", "--label", "crawlopilot.worker_id=w0",
                  "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                  "--pids-limit", "333", "--init", "--memory", "512m", "--cpus", "1.5",
                  "--shm-size", "1g", "--user", "1000:1000", "--env-file",
                  f"{tmp_path / 'code'}:/app:ro", f"{tmp_path / 'run'}:/work",
                  f"{tmp_path / 'checkpoints'}:/agent-data/checkpoints",
                  "-w /app/proj", "crawlopilot/env:k", "--", "crawlo.cli", "run", "news"):
        assert token in joined, token
    assert args[-5:] == ["python", "-m", "crawlo.cli", "run", "news"]
    no_browser = agentmod.docker_run_argv(
        name="n", image="i", run_id=1, attempt=1, worker_id="w0", env_file=tmp_path / "env",
        code_dir=tmp_path / "code", run_dir=tmp_path / "run", container_cwd="/app",
        container_argv=["bash", "job.sh"], limits={}, browser=False, checkpoint_root=None,
        pids_limit=100, shm_size="1g")
    assert "--shm-size" not in no_browser and "--memory" not in no_browser
    assert "--user" not in no_browser and ":/agent-data/checkpoints" not in " ".join(no_browser)


def test_docker_env_file_builder_and_whitelist(tmp_path, monkeypatch):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    run = _make_run(agent, _runtime_spec(env={"CRAWLOPILOT_RUN_ID": "1", "API_KEY": "hunter2"}))
    env = agentmod.build_docker_env(run.spec["env"],
                                    base_env={"PATH": "/host/bin", "HOME": "/host/home",
                                              "LANG": "C.UTF-8", "AWS_SECRET": "no"})
    assert env["PATH"].startswith("/opt/venv/bin") and env["VIRTUAL_ENV"] == "/opt/venv"
    assert env["HOME"] == "/work" and env["TMPDIR"] == "/work/tmp"
    assert env["LANG"] == "C.UTF-8" and "AWS_SECRET" not in env
    assert env["API_KEY"] == "hunter2" and env["CRAWLOPILOT_RUN_ID"] == "1"
    path = agent.write_container_env_file(run, env)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "API_KEY=hunter2" in path.read_text()
    # 换行值拒绝
    with pytest.raises(agentmod.PrepareError):
        agent.write_container_env_file(run, {"BAD": "a\nb"})


def test_venv_extras_requirement_and_env_key(tmp_path):
    assert agentmod.crawlo_requirement("1.8.0", [], "crawlo", False) == "crawlo==1.8.0"
    assert agentmod.crawlo_requirement("1.8.0", ["render", "stealth"], "crawlo", False) == \
        "crawlo[render,stealth]==1.8.0"
    assert agentmod.crawlo_requirement(None, ["render"], "crawlo", False) == "crawlo[render]"
    assert agentmod.crawlo_requirement(None, ["render"], "crawlo==1.8.0", False) == "crawlo[render]==1.8.0"
    assert agentmod.crawlo_requirement(None, [], "crawlo", True) is None
    assert agentmod.crawlo_requirement(None, ["render"], "crawlo", True) == "crawlo[render]"
    k1 = agentmod.compute_env_key({"platform": "p", "python": "3.11", "crawlo": "1.8.0",
                                   "extras": [], "requirements": "x"})
    k2 = agentmod.compute_env_key({"platform": "p", "python": "3.11", "crawlo": "1.8.0",
                                   "extras": ["render"], "requirements": "x"})
    assert k1 != k2 and len(k1) == 24

    # prepare_env：fake 命令记录 pip argv，验证 extras 进入安装规格与 env_key
    agent = _agent(tmp_path, "docker")
    calls = []

    def fake_prep(run, argv, timeout, env=None):
        calls.append(argv)
        if "venv" in argv:
            tmp = Path(argv[-1])
            (tmp / "bin").mkdir(parents=True)
            (tmp / "bin" / "python").write_text("")
        return 0

    agent.run_prep_cmd = fake_prep
    spec = _runtime_spec(run_id=11, extras=["render"], crawlo="1.8.0", python="3.11")
    spec["command"] = {"kind": "script", "interpreter": "python", "file": "job.py", "args": []}
    run = _make_run(agent, spec)
    code_dir = run.dir / "code" / "proj"
    code_dir.mkdir(parents=True)
    old_probe = agentmod.probe_python
    agentmod.probe_python = lambda exe: (exe, (3, 11, 0))
    try:
        python, venv = agent.prepare_env(run, code_dir, run.dir / "code")
    finally:
        agentmod.probe_python = old_probe
    assert python.endswith("bin/python") and venv is not None
    pip = [c for c in calls if "-m" in c and "pip" in c][0]
    assert "crawlo[render]==1.8.0" in pip
    assert "-c" in pip and pip[pip.index("-c") + 1].endswith("constraints.txt")
    key_with = run.meta["env_key"]
    # 无 extras 时 env_key 不同
    calls.clear()
    spec2 = _runtime_spec(run_id=12, extras=[], crawlo="1.8.0", python="3.11")
    spec2["command"] = {"kind": "script", "interpreter": "python", "file": "job.py", "args": []}
    run2 = _make_run(agent, spec2)
    code_dir2 = run2.dir / "code" / "proj"
    code_dir2.mkdir(parents=True)
    agentmod.probe_python = lambda exe: (exe, (3, 11, 0))
    try:
        agent.prepare_env(run2, code_dir2, run2.dir / "code")
    finally:
        agentmod.probe_python = old_probe
    assert run2.meta["env_key"] != key_with
    pip2 = [c for c in calls if "-m" in c and "pip" in c][0]
    assert "crawlo[render]" not in pip2 and "crawlo==1.8.0" in pip2


# ===========================================================================
# Docker 依赖层 / 容器 / 日志 / 控制 / 检查点 / 接管 / 回收
# ===========================================================================
def _prepare_full(agent, tmp_path, spec):
    """构造带代码包的 run，并走 prepare_and_launch（artifact 命中缓存、extract、build env、run）"""
    tar = _tar(tmp_path / f"code-{spec['run_id']}.tar.gz", {"proj/crawlo.cfg": "[settings]\n"})
    sha = agentmod.tar_stream_sha256(tar)
    target = agent.art_dir / f"{sha}.tar.gz"
    target.write_bytes(tar.read_bytes())
    spec["artifact"]["sha256"] = sha
    spec["artifact"]["url"] = f"/api/agent/v1/artifacts/{sha}"
    spec["artifact"]["size"] = tar.stat().st_size
    run = _make_run(agent, spec)
    agent.flush_logs_before_finish = lambda r: None
    agent.prepare_and_launch(run)
    return run


def test_docker_prepare_env_build_cache_and_failure(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    spec = _runtime_spec(run_id=21, extras=["render"], crawlo="1.8.0", python="3.11")
    spec["runtime"]["requirements_digest"] = "reqdigest"
    run = _make_run(agent, spec)
    code_dir = run.dir / "code" / "proj"
    code_dir.mkdir(parents=True)
    (code_dir / "requirements.txt").write_text("requests==2.32.0\n")
    image = agent.prepare_docker_env(run, code_dir, run.dir / "code")
    assert image.startswith("crawlopilot/env:")
    env_key = run.meta["env_key"]
    assert len(env_key) == 24 and run.meta["docker_runner_image"] == \
        "crawlopilot/runner:1.8.0-py3.11-browser"
    recs = _records(log)
    build = [r for r in recs if r and r[0] == "build"]
    assert len(build) == 1 and "-t" in build[0] and image in build[0]
    safe = image.replace("/", "_").replace(":", "_")
    df = (state / "builds" / f"{safe}.Dockerfile").read_text()
    assert "FROM crawlopilot/runner:1.8.0-py3.11-browser" in df
    assert "pip install" in df and "-r /tmp/requirements.txt -c /tmp/constraints.txt" in df
    assert "USER crawlo" in df
    assert (state / "builds" / f"{safe}.constraints.txt").read_text() == "crawlo==1.8.0\n"
    assert (state / "builds" / f"{safe}.requirements.txt").read_text() == "requests==2.32.0\n"
    build_log = run.log_path.read_text()
    assert "$ docker build" in build_log

    # 第二次命中缓存：不再 build，只 image inspect
    before = len([r for r in _records(log) if r and r[0] == "build"])
    image2 = agent.prepare_docker_env(run, code_dir, run.dir / "code")
    assert image2 == image
    assert len([r for r in _records(log) if r and r[0] == "build"]) == before
    assert "命中缓存" in run.log_path.read_text()

    # extras 变化 → env_key 不同（未命中）
    spec2 = _runtime_spec(run_id=22, extras=[], crawlo="1.8.0", python="3.11")
    spec2["runtime"]["requirements_digest"] = "reqdigest"
    run2 = _make_run(agent, spec2)
    code_dir2 = run2.dir / "code" / "proj"
    code_dir2.mkdir(parents=True)
    (code_dir2 / "requirements.txt").write_text("requests==2.32.0\n")
    image3 = agent.prepare_docker_env(run2, code_dir2, run2.dir / "code")
    assert image3 != image and run2.meta["env_key"] != env_key

    # 构建失败 → PrepareError，日志脱敏，不进缓存
    (state / "build_fail").write_text("pip failed for redis://:s3cret@10.0.0.5:6379/0 token=abc")
    spec3 = _runtime_spec(run_id=23, extras=["stealth"], crawlo="1.8.1", python="3.11")
    spec3["runtime"]["requirements_digest"] = "other"
    run3 = _make_run(agent, spec3)
    code_dir3 = run3.dir / "code" / "proj"
    code_dir3.mkdir(parents=True)
    with pytest.raises(agentmod.PrepareError) as exc:
        agent.prepare_docker_env(run3, code_dir3, run3.dir / "code")
    assert "构建失败" in str(exc.value)
    text = run3.log_path.read_text()
    assert "s3cret" not in text and "***" in text


def test_docker_prepare_and_launch_stop_normal_logs_redacted(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    spec = _runtime_spec(run_id=31, extras=[], crawlo="1.8.0", python="3.11", timeout_s=0)
    run = _prepare_full(agent, tmp_path, spec)
    assert run.state == "running"
    cid = run.meta["container_id"]
    assert cid and run.meta["runtime_kind"] == "docker"
    started = [e for e in _events(run) if e["type"] == "started"]
    assert started and started[0]["data"]["container_id"] == cid
    run_recs = [r for r in _records(log) if r and r[0] == "run"]
    assert len(run_recs) == 1
    argv = run_recs[0]
    joined = " ".join(argv)
    assert "--label crawlopilot.run_id=31" in joined
    assert "--cap-drop ALL" in joined and "--security-opt no-new-privileges" in joined
    assert "--pids-limit 256" in joined and "--init" in joined
    assert "--memory 256m" in joined and "--cpus 1.5" in joined
    assert f"{run.dir / 'code'}:/app:ro" in joined and f"{run.dir}:/work" in joined
    assert "-w /app/proj" in joined
    idx = argv.index("python")
    assert argv[idx:idx + 4] == ["python", "-m", "crawlo.cli", "run"]
    assert "--fresh" in argv
    assert "STATS_RECORD_DIR=/work/stats" in joined
    assert "REDIS_URL" not in joined and "s3cret" not in joined
    # env 文件 0600，密钥不在 argv / 镜像构建里；容器环境变量由 --env-file 注入
    env_file = run.dir / "container.env"
    assert env_file.stat().st_mode & 0o777 == 0o600
    env_text = env_file.read_text()
    assert "FOO=bar" in env_text and f"REDIS_URL={REDIS_URL}" in env_text
    assert "API_KEY" not in env_text
    # 容器日志采集到 output.log 且脱敏
    _wait(lambda: "container started" in run.log_path.read_text(), msg="容器日志")
    log_text = run.log_path.read_text()
    assert "s3cret" not in log_text and "***" in log_text

    # 正常停止：docker stop -t，容器退出 → finished(stopped=true, exit_code=143) → 容器删除
    run.update(log_done=True)
    agent.apply_run_control(run, "stop", {"grace_s": 2}, time.time(), 2)
    agent.supervise(run)
    fin = _events(run)[-1]
    assert fin["type"] == "finished" and fin["data"]["stopped"] is True
    assert fin["data"]["exit_code"] == 143
    recs = _records(log)
    assert any(r and r[0] == "stop" and "2" in r for r in recs)
    assert any(r and r[0] == "rm" and cid in r for r in recs)
    assert run.state == "exited"


def test_docker_browser_shm_checkpoint_mount_and_sigint_has_checkpoint(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    spec = _runtime_spec(run_id=41, extras=["render"], crawlo="1.8.0", python="3.11",
                         checkpoint=True)
    (state / "checkpoint_touch").write_text("1/1/news.json")
    run = _prepare_full(agent, tmp_path, spec)
    joined = " ".join([r for r in _records(log) if r and r[0] == "run"][0])
    assert "--shm-size 1g" in joined
    assert "--label crawlopilot.run_id=41" in joined
    assert f"{agent.data_dir / 'checkpoints'}:/agent-data/checkpoints" in joined
    assert "CHECKPOINT_ENABLED=True" in joined
    assert "CHECKPOINT_SAVE_ON_SIGNAL=True" in joined
    assert "CHECKPOINT_DIR=/agent-data/checkpoints/1/1" in joined
    assert "STATS_RECORD_DIR=/work/stats" in joined
    # 假容器写一份 stats（reason=shutdown）
    (run.dir / "stats").mkdir(exist_ok=True)
    (run.dir / "stats" / "s.json").write_text(json.dumps({
        "spider": "news", "timestamp": 1, "stats": {"reason": "shutdown"}}))
    run.update(log_done=True)
    t0 = time.time()
    agent.apply_run_control(run, "stop",
                            {"grace_s": 2, "checkpoint": True, "signal": "SIGINT"}, t0, 2)
    kill_recs = [r for r in _records(log) if r and r[0] == "kill"]
    assert any("-s" in r and "INT" in r for r in kill_recs)
    agent.supervise(run)
    fin = _events(run)[-1]
    assert fin["type"] == "finished"
    assert fin["data"]["stopped"] is True and fin["data"]["has_checkpoint"] is True
    assert fin["data"]["reason"] == "shutdown"
    assert fin["data"]["exit_code"] == 130
    assert any("has_checkpoint" in line for line in run.log_path.read_text().splitlines())

    # 无断点更新的普通停止：has_checkpoint=False
    docker2, state2, log2 = _make_fake_docker(tmp_path / "second")
    agent2 = _agent(tmp_path / "second", docker2, data_dir=tmp_path / "second" / "data")
    spec2 = _runtime_spec(run_id=42, extras=[], crawlo="1.8.0", python="3.11", checkpoint=True)
    run2 = _prepare_full(agent2, tmp_path / "second", spec2)
    run2.update(log_done=True)
    agent2.apply_run_control(run2, "stop", {"grace_s": 2, "checkpoint": True, "signal": "SIGINT"},
                             time.time(), 2)
    agent2.supervise(run2)
    fin2 = _events(run2)[-1]
    assert fin2["data"]["stopped"] is True and fin2["data"]["has_checkpoint"] is False


def test_venv_checkpoint_stop_sends_sigint(tmp_path, monkeypatch):
    agent = _agent(tmp_path, "docker")
    spec = _runtime_spec(run_id=51)
    spec["runtime"] = {"kind": "venv", "python": None, "extras": [], "crawlo_version": None}
    spec["checkpoint"] = {"enabled": True, "dir": "checkpoints/1/1", "keep_runs": 5}
    run = _make_run(agent, spec, state="running", pid=4321, launched_at=time.time(),
                    runtime_kind="venv")
    calls = []
    monkeypatch.setattr(agentmod, "killpg", lambda pgid, sig: calls.append((pgid, int(sig))) or True)
    agent.apply_run_control(run, "stop", {"grace_s": 7, "checkpoint": True, "signal": "SIGINT"},
                            time.time(), 5)
    assert calls == [(4321, int(agentmod.signal.SIGINT))]
    assert run.meta["checkpoint_requested"] is True and run.meta["stopped"] is True
    assert run.state == "stopping" and run.meta["kill_deadline"]
    # 普通 stop 仍 SIGTERM
    calls.clear()
    run2 = _make_run(agent, dict(spec, run_id=52), state="running", pid=8765, launched_at=time.time(),
                     runtime_kind="venv")
    agent.apply_run_control(run2, "stop", {"grace_s": 5}, time.time(), 5)
    assert calls == [(8765, int(agentmod.signal.SIGTERM))]


def test_docker_pause_resume_kill_and_timeout(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    spec = _runtime_spec(run_id=61)
    run = _prepare_full(agent, tmp_path, spec)
    run.update(log_done=True)
    agent.apply_run_control(run, "pause", {}, time.time(), 2)
    assert run.state == "paused" and _events(run)[-1]["type"] == "paused"
    agent.apply_run_control(run, "resume", {}, time.time(), 2)
    assert run.state == "running" and _events(run)[-1]["type"] == "resumed"
    recs = _records(log)
    assert any(r and r[0] == "pause" for r in recs)
    assert any(r and r[0] == "unpause" for r in recs)
    agent.apply_run_control(run, "kill", {}, time.time(), 2)
    agent.supervise(run)
    fin = _events(run)[-1]
    assert fin["type"] == "finished" and fin["data"]["stopped"] is True
    assert fin["data"]["exit_code"] == 137
    assert any(r and r[0] == "kill" and "-s" not in r for r in _records(log))

    # 超时：本地计时 → docker stop -t → finished(timed_out, failure_class=timeout)
    docker2, state2, log2 = _make_fake_docker(tmp_path / "timeout")
    agent2 = _agent(tmp_path / "timeout", docker2, data_dir=tmp_path / "timeout" / "data")
    spec2 = _runtime_spec(run_id=62, timeout_s=1)
    run2 = _prepare_full(agent2, tmp_path / "timeout", spec2)
    run2.update(log_done=True)
    t0 = time.time()
    agent2.supervise(run2)
    assert time.time() - t0 < 5
    fin2 = _events(run2)[-1]
    assert fin2["type"] == "finished"
    assert fin2["data"]["timed_out"] is True and fin2["data"]["failure_class"] == "timeout"
    assert fin2["data"]["exit_code"] == 143
    assert any(r and r[0] == "stop" and "-t" in r and "2" in r for r in _records(log2))
    assert "docker stop" in run2.log_path.read_text()


def test_docker_restart_takeover_discovers_container_and_emits_finished(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    data_dir = tmp_path / "data"
    agent1 = _agent(tmp_path, docker, data_dir=data_dir)
    spec = _runtime_spec(run_id=71)
    run = _prepare_full(agent1, tmp_path, spec)
    cid = run.meta["container_id"]
    assert cid
    # 模拟 Agent 意外退出：本地 run.json 没有记录 container_id（只能靠标签发现）
    meta = json.loads((run.dir / "run.json").read_text())
    meta.pop("container_id", None)
    meta.pop("docker_log_ts", None)
    meta["state"] = "running"
    (run.dir / "run.json").write_text(json.dumps(meta))
    # 假容器已退出，退出码 3（Agent 不在时结束，重启后按退出码补发 finished）
    cdir = state / "containers" / cid
    st = json.loads((cdir / "state.json").read_text())
    st.update({"running": False, "exit_code": 3})
    (cdir / "state.json").write_text(json.dumps(st))

    agent2 = _agent(tmp_path, docker, data_dir=data_dir)
    agent2.flush_logs_before_finish = lambda r: None
    started = []
    agent2.start_worker = lambda r: started.append(r)
    # 让容器暂时重新出现在 ps 中，验证按标签发现
    st["running"] = True
    (cdir / "state.json").write_text(json.dumps(st))
    agent2.scan_runs()
    assert len(started) == 1
    r2 = started[0]
    assert r2.meta["container_id"] == cid and r2.runtime_kind == "docker"
    # 重启后采集日志（游标续采）
    _wait(lambda: "container started" in r2.log_path.read_text(), msg="接管日志")
    # 容器退出 → 监督读到退出码 3 → finished
    st["running"] = False
    (cdir / "state.json").write_text(json.dumps(st))
    r2.meta["log_done"] = True
    agent2.supervise(r2)
    fin = _events(r2)[-1]
    assert fin["type"] == "finished" and fin["data"]["exit_code"] == 3
    assert any(r and r[0] == "ps" and "label=crawlopilot.run_id" in r for r in _records(log))


def test_docker_gc_images_lru(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker, "--docker-image-keep", "2")
    imgs = state / "images"
    imgs.mkdir(parents=True, exist_ok=True)
    tags = ["crawlopilot/env:old", "crawlopilot/env:mid", "crawlopilot/env:new"]
    for tag in tags:
        (imgs / (tag.replace("/", "_").replace(":", "_") + ".tag")).write_text(tag)
    used = agent.docker_env_dir
    used.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for i, tag in enumerate(tags):
        p = used / (tag.split(":")[1] + ".used")
        p.touch()
        os.utime(p, (now - 1000 + i, now - 1000 + i))
    # 正在使用的 mid 即使最旧也不回收；old 被回收
    active = _make_run(agent, _runtime_spec(run_id=81), state="running",
                       docker_image="crawlopilot/env:mid")
    agent.runs[active.key] = active
    agent.gc_docker_images()
    rmi = [r for r in _records(log) if r and r[0] == "rmi"]
    assert len(rmi) == 1 and "crawlopilot/env:old" in rmi[0]
    left = sorted(f.read_text() for f in imgs.glob("*.tag"))
    assert left == ["crawlopilot/env:mid", "crawlopilot/env:new"]


def test_agent_capabilities_reports_docker_with_fake_bin(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    caps = agent.capabilities()
    assert "docker" in caps["runtimes"] and caps["docker_version"] == "26.1.4"
    # 没有 docker 可执行文件时不声明
    agent.docker_bin = str(tmp_path / "no-such-docker")
    assert "docker" not in agent.capabilities()["runtimes"]


def test_docker_build_failure_marks_env_error(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    (state / "build_fail").write_text("pip run failed redis://:s3cret@10.0.0.5:6379/0")
    spec = _runtime_spec(run_id=91)
    run = _prepare_full(agent, tmp_path, spec)
    fin = _events(run)[-1]
    assert fin["type"] == "finished" and fin["data"]["failure_class"] == "env_error"
    text = run.log_path.read_text()
    assert "构建失败" in text and "s3cret" not in text
    assert not any(r and r[0] == "run" for r in _records(log))


def test_docker_run_failure_cleans_up_and_marks_env_error(tmp_path):
    docker, state, log = _make_fake_docker(tmp_path)
    agent = _agent(tmp_path, docker)
    (state / "run_fail").write_text("1")
    spec = _runtime_spec(run_id=95)
    run = _prepare_full(agent, tmp_path, spec)
    fin = _events(run)[-1]
    assert fin["type"] == "finished" and fin["data"]["failure_class"] == "env_error"
    recs = _records(log)
    assert any(r and r[0] == "rm" and "-f" in r and "crawlopilot-95-1-w0" in r for r in recs)
    text = run.log_path.read_text()
    assert "s3cret" not in text and "Docker 启动容器失败" in text
    assert list((state / "containers").iterdir()) == []
