"""Agent 端（纯标准库脚本）的 P0 修复：N1 轮询休眠、N2 无输出也能停、N12 依赖失败即失败、
增量日志上报、本地超时、命令与成败判定（真实子进程，不连服务端）"""
import io
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from agent_loader import load_agent

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def agent():
    return load_agent()


@pytest.fixture
def client(agent):
    c = agent.AgentClient("http://agent-test.invalid", "token", poll_interval=5)
    c.node_id = 1
    c.uploads = []
    c.reports = []
    c.stop_after = None  # 时间戳：到点后 _task_status 返回 True

    def upload(task_id, text):
        c.uploads.append(text)
        return True
    c._upload_logs = upload
    c._task_status = lambda task_id: c.stop_after is not None and time.time() >= c.stop_after
    c._report = lambda task_id, status, pages, items, errors, logs, error_message=None: \
        c.reports.append({"status": status, "pages": pages, "items": items, "errors": errors,
                          "logs": logs, "error": error_message})
    return c


def _spawn(tmp_path, code):
    log_path = tmp_path / "task.log"
    f = open(log_path, "wb")
    try:
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=f, stderr=subprocess.STDOUT,
                                start_new_session=True)
    finally:
        f.close()
    return proc, log_path


def test_stop_without_output_takes_effect_within_2s(client, tmp_path):
    proc, log_path = _spawn(tmp_path, "import time; time.sleep(60)")
    client.stop_after = time.time() + 0.3
    t0 = time.monotonic()
    outcome = client._watch_process("1", proc, log_path, None)
    assert outcome == "cancelled"
    assert time.monotonic() - t0 < 0.3 + 2.0
    assert proc.poll() is not None


def test_timeout_terminates_and_reports_timeout(client, tmp_path):
    proc, log_path = _spawn(tmp_path, "import time; print('x', flush=True); time.sleep(60)")
    t0 = time.monotonic()
    assert client._watch_process("1", proc, log_path, 1) == "timeout"
    assert time.monotonic() - t0 < 4
    assert proc.poll() is not None


def test_logs_uploaded_incrementally_without_duplicates(client, tmp_path):
    code = "import time\nfor i in range(14):\n    print(f'line {i}', flush=True)\n    time.sleep(0.4)\n"
    proc, log_path = _spawn(tmp_path, code)
    calls = {"n": 0}

    def flaky_upload(task_id, text):
        calls["n"] += 1
        if calls["n"] == 1:
            return False  # 第一次失败：偏移不推进，下次重发
        client.uploads.append(text)
        return True
    client._upload_logs = flaky_upload
    assert client._watch_process("1", proc, log_path, None) == "exited"
    assert len(client.uploads) >= 2
    assert "".join(client.uploads) == log_path.read_text()
    assert "".join(client.uploads).count("line 0") == 1


def test_poll_sleeps_when_no_task(agent, monkeypatch):
    c = agent.AgentClient("http://agent-test.invalid", "token", poll_interval=7)
    c.register = lambda: True
    c._heartbeat_loop = lambda: None
    paths = []
    c._request = lambda method, path, body=None, timeout=30: paths.append(path) or {"task": None}
    sleeps = []

    class Stop(Exception):
        pass

    def fake_sleep(secs):
        sleeps.append(secs)
        raise Stop()
    monkeypatch.setattr(agent.time, "sleep", fake_sleep)
    with pytest.raises(Stop):
        c.run()
    assert sleeps == [7]
    assert paths and "long_poll" not in paths[0]


# ---------------------------- execute_task 全流程（假下载 / 假 venv） ----------------------------

def _make_code_tar(tmp_path, files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(f"code/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    path = tmp_path / "code.tar.gz"
    path.write_bytes(buf.getvalue())
    return path


def _prepare(client, tmp_path, files, python=sys.executable):
    tar_path = _make_code_tar(tmp_path, files)
    client._download = lambda path, dest: Path(dest).write_bytes(tar_path.read_bytes())
    client._create_venv = lambda workspace: python
    client._ensure_crawlo = lambda py: None


def test_requirements_failure_fails_task(client, tmp_path):
    fake_python = tmp_path / "fake-python"
    fake_python.write_text("#!/bin/sh\necho 'pip boom' >&2\nexit 3\n")
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IEXEC)
    _prepare(client, tmp_path, {"requirements.txt": "nothing\n", "main.py": "print('ran')\n"},
             python=str(fake_python))
    client.execute_task({"task_id": 11, "spider_name": "s", "entry_file": "main.py"})
    assert len(client.reports) == 1
    rep = client.reports[0]
    assert rep["status"] == "failed"
    assert "依赖安装失败" in rep["error"] and "3" in rep["error"]


def test_execute_success_and_reason_error(client, tmp_path):
    ok_log = str(FIXTURES / "crawlo18_success.log")
    _prepare(client, tmp_path, {
        "main.py": f"import sys; sys.stdout.write(open({ok_log!r}, encoding='utf-8').read())\n",
    })
    client.execute_task({"task_id": 12, "spider_name": "news", "entry_file": "main.py"})
    rep = client.reports[-1]
    assert rep["status"] == "success" and (rep["pages"], rep["items"], rep["errors"]) == (4, 3, 0)

    err_log = str(FIXTURES / "crawlo18_start_requests_error.log")
    _prepare(client, tmp_path, {
        "main.py": f"import sys; sys.stdout.write(open({err_log!r}, encoding='utf-8').read())\n",
    })
    client.execute_task({"task_id": 13, "spider_name": "broken", "entry_file": "main.py"})
    rep = client.reports[-1]
    assert rep["status"] == "failed" and "error" in rep["error"] and rep["errors"] == 1


def test_execute_timeout_from_task_env(client, tmp_path):
    _prepare(client, tmp_path, {
        "main.py": "import os, time\nprint('env', 'CRAWLOPILOT_TASK_TIMEOUT' in os.environ, flush=True)\n"
                   "time.sleep(60)\n",
    })
    t0 = time.monotonic()
    client.execute_task({"task_id": 14, "spider_name": "s", "entry_file": "main.py",
                         "env": {"CRAWLOPILOT_TASK_TIMEOUT": "1"}})
    rep = client.reports[-1]
    assert rep["status"] == "timeout"
    assert time.monotonic() - t0 < 6
    assert "env False" in rep["logs"]  # 超时变量不传给爬虫进程


def test_execute_uses_crawlo_cli_in_project_root(client, tmp_path, agent):
    """entry_file 为空 → python -m crawlo.cli run <spider>，cwd 为含 crawlo.cfg 的子目录。
    用一个假的 crawlo 包验证命令与工作目录（不依赖真实 crawlo）。"""
    _prepare(client, tmp_path, {
        "proj/crawlo.cfg": "[settings]\n",
        "proj/crawlo/__init__.py": "",
        "proj/crawlo/cli.py": "import os, sys\nprint('ARGV', sys.argv[1:], 'CWD', os.path.basename(os.getcwd()))\n",
    })
    client.execute_task({"task_id": 15, "spider_name": "news", "entry_file": None, "args": "--mode standalone"})
    rep = client.reports[-1]
    assert rep["status"] == "success", rep
    assert "ARGV ['run', 'news', '--mode', 'standalone'] CWD proj" in rep["logs"]
