"""SSH / Docker 执行器使用统一运行命令（C1 / C2 / C9），超时不再写死 3600（R9）"""
import shlex

import pytest

from app.services import docker_executor as dx
from app.services.ssh_executor import SshSpiderProcess, SshTaskConfig


@pytest.fixture
def nested_code(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "crawlo.cfg").write_text("[settings]\n")
    return tmp_path


def _ssh_cmd(code_dir, **kw):
    proc = SshSpiderProcess("1", ssh_conn=None)
    proc.workspace = "/opt/crawlopilot/workspace/1"
    proc._python_path = "/usr/bin/python3"
    proc._venv_python = "/opt/crawlopilot/workspace/1/.venv/bin/python"
    cfg = SshTaskConfig(task_id="1", spider_id="1", spider_name="news", ssh_host="h",
                        code_dir=str(code_dir), spider_name_to_run="news", **kw)
    return proc._build_start_command(cfg)


def test_ssh_command_uses_crawlo_cli_in_project_root(nested_code):
    cmd = _ssh_cmd(nested_code, args="-s CONCURRENCY=2")
    assert cmd.startswith("cd /opt/crawlopilot/workspace/1/proj && ")
    argv = shlex.split(cmd.split(" && ", 1)[1])
    assert argv == ["/opt/crawlopilot/workspace/1/.venv/bin/python", "-m", "crawlo.cli", "run", "news",
                    "-s", "CONCURRENCY=2"]
    assert "crawlo.crawler" not in cmd


def test_ssh_command_custom_entry(nested_code):
    cmd = _ssh_cmd(nested_code, entry_file="main.py")
    assert cmd == "cd /opt/crawlopilot/workspace/1 && /opt/crawlopilot/workspace/1/.venv/bin/python main.py"


def test_ssh_and_docker_timeout_default_is_none():
    assert SshTaskConfig.__dataclass_fields__["timeout"].default is None
    assert dx.DockerTaskConfig.__dataclass_fields__["timeout"].default is None


class _FakeDocker:
    last_kwargs = None

    def __init__(self, docker_host=None):
        pass

    def ping(self):
        return True

    def create_container(self, **kwargs):
        _FakeDocker.last_kwargs = kwargs
        return {"id": "c" * 64}


@pytest.fixture
def fake_docker(monkeypatch):
    monkeypatch.setattr(dx, "DockerService", _FakeDocker)
    monkeypatch.setattr(dx, "_ensure_base_image", lambda docker: "crawlopilot/base:test")
    monkeypatch.setattr(dx, "_image_exists", lambda docker, tag: True)
    monkeypatch.setattr(dx.DockerExecutor, "_update_task_started", lambda self, *a: None)
    monkeypatch.setattr(dx.DockerExecutor, "_monitor_process", lambda self, *a: None)
    _FakeDocker.last_kwargs = None
    return _FakeDocker


def _docker_run(code_dir, **kw):
    cfg = dx.DockerTaskConfig(task_id="1", spider_id="1", spider_name="news", code_dir=str(code_dir),
                              spider_name_to_run="news", node_host="h", **kw)
    dx.DockerExecutor()._execute_sync(cfg)
    return _FakeDocker.last_kwargs


def test_docker_builtin_template_uses_crawlo_cli(nested_code, fake_docker):
    kwargs = _docker_run(nested_code, args="--mode standalone")
    assert kwargs["entrypoint"] == ["python", "-m", "crawlo.cli", "run", "news", "--mode", "standalone"]
    assert kwargs["command"] == []
    assert kwargs["working_dir"] == "/app/proj"


def test_docker_custom_entry(nested_code, fake_docker):
    kwargs = _docker_run(nested_code, entry_file="main.py")
    assert kwargs["entrypoint"] == ["python", "main.py"]
    assert kwargs["working_dir"] == "/app"


def test_docker_project_dockerfile_without_entry_keeps_cmd(nested_code, fake_docker):
    (nested_code / "Dockerfile").write_text("FROM python:3.12\nCMD [\"python\", \"x.py\"]\n")
    kwargs = _docker_run(nested_code, args="-a k=v")
    assert "entrypoint" not in kwargs and "working_dir" not in kwargs
    assert kwargs["command"] == ["-a", "k=v"]
