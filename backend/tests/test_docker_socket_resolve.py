"""Docker socket 解析：Docker Desktop 的用户级 socket 取当前用户主目录，不写死某个开发者的路径（回归）"""
import os

from app.services import docker_service


def test_user_docker_desktop_socket_under_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    sock = home / ".docker" / "run" / "docker.sock"
    sock.parent.mkdir(parents=True)
    sock.write_text("")
    monkeypatch.setenv("HOME", str(home))
    real_exists = os.path.exists
    # 让 /var/run/docker.sock 视为不存在，确保走到用户级 socket
    monkeypatch.setattr(docker_service.os.path, "exists",
                        lambda p: False if p == "/var/run/docker.sock" else real_exists(p))
    assert docker_service._resolve_docker_socket("unix:///nonexistent/docker.sock") == str(sock)


def test_falls_back_to_configured_host(monkeypatch):
    monkeypatch.setattr(docker_service.os.path, "exists", lambda p: False)
    assert docker_service._resolve_docker_socket("unix:///custom/docker.sock") == "/custom/docker.sock"
