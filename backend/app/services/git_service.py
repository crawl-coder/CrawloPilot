"""
Git 操作服务

在爬虫代码目录（保留 .git 的完整仓库）上执行版本控制操作：
status / branches / commit / push / pull / checkout

安全约束:
- 凭据不持久化: 密码/Token 仅在单次 push/pull 时拼入 URL，SSH 私钥写临时文件用完即删
- 所有命令有超时控制，超时杀整个进程组
- 所有 git 调用禁用 hooks 与 fsmonitor（-c core.hooksPath=/dev/null -c core.fsmonitor=false），
  只允许 https / ssh 传输（GIT_ALLOW_PROTOCOL），禁止交互式口令提示
- 远程地址统一经 validate_git_url 校验，命令行中 URL 前一律加 `--`
- 回显给前端的错误信息做凭据脱敏（redact_git_output）
"""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import logging
from typing import Optional, Tuple, Dict, Any, List
from urllib.parse import urlparse, urlunparse, quote

logger = logging.getLogger(__name__)


class GitOperationError(Exception):
    """Git 操作失败（message 可直接返回给前端）"""
    pass


# 每次 git 调用都带上的安全配置：仓库内 .git/config 不能借 hooks / fsmonitor 执行命令；
# credential.helper 置空（清掉继承的 helper 列表）；core.sshCommand 固定为 ssh
# （需要私钥时由 GIT_SSH_COMMAND 环境变量覆盖，环境变量优先级高于配置）
GIT_SAFE_CONFIG = [
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "credential.helper=",
    "-c", "core.sshCommand=ssh",
]


def git_base_cmd() -> List[str]:
    """带安全配置的 git 命令前缀"""
    return ["git", *GIT_SAFE_CONFIG]


def git_env(extra: dict = None) -> dict:
    """git 子进程环境：只允许 https/ssh 传输，禁止终端口令提示"""
    env = dict(os.environ)
    env["GIT_ALLOW_PROTOCOL"] = "https:ssh"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("GIT_SSH", None)  # 防止外部环境指定的 ssh 包装程序
    if extra:
        env.update(extra)
    return env


# ==================== URL 校验与脱敏 ====================

# 严格的 scp 风格：user@host:path（user / host 只允许常见字符，且不得以 - 开头）
_SCP_RE = re.compile(r"^(?P<user>[A-Za-z0-9_][A-Za-z0-9._~-]*)@(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):(?P<path>[^\s]+)$")
_HOST_RE = re.compile(r"^[A-Za-z0-9\[][A-Za-z0-9.:\[\]-]*$")


def validate_git_url(url: str) -> str:
    """校验 Git 远程地址，合法时返回去掉首尾空白的地址，否则抛 ValueError。

    只允许：
    - https://host/path
    - ssh://[user@]host[:port]/path
    - 严格的 scp 风格 user@host:path
    拒绝：前导 -、file://、ext::、git://、http://、本地路径及其他任何形式。
    """
    if url is None:
        raise ValueError("Git 地址不能为空")
    url = str(url).strip()
    if not url:
        raise ValueError("Git 地址不能为空")
    if len(url) > 512:
        raise ValueError("Git 地址过长")
    if url.startswith("-"):
        raise ValueError("Git 地址不能以 - 开头")
    if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7f for c in url):
        raise ValueError("Git 地址不能包含空白或控制字符")

    if "://" in url:
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("https", "ssh"):
            raise ValueError("不支持的 Git 地址协议，仅支持 https://、ssh:// 与 user@host:path")
        host = parsed.hostname or ""
        if not host or host.startswith("-") or not _HOST_RE.match(host):
            raise ValueError("Git 地址缺少合法的主机名")
        try:
            parsed.port  # 端口非法时抛 ValueError
        except ValueError:
            raise ValueError("Git 地址端口非法")
        if not parsed.path or parsed.path == "/":
            raise ValueError("Git 地址缺少仓库路径")
        return url

    m = _SCP_RE.match(url)
    if not m:
        raise ValueError("不支持的 Git 地址格式，仅支持 https://、ssh:// 与 user@host:path")
    path = m.group("path")
    if path.startswith("-") or path.startswith("//"):
        raise ValueError("Git 地址的仓库路径非法")
    return url


def validate_branch_name(branch: str) -> str:
    """分支名基本校验：不能为空、不能以 - 开头、不能含空白/控制字符或 .."""
    branch = (branch or "").strip()
    if not branch:
        raise ValueError("分支名不能为空")
    if branch.startswith("-") or ".." in branch or len(branch) > 200:
        raise ValueError("分支名非法")
    if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7f or c in "~^:?*[\\" for c in branch):
        raise ValueError("分支名非法")
    return branch


_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")


def redact_git_output(text: str, secrets: Optional[List[str]] = None) -> str:
    """回显前脱敏：URL 中的 user:password@ 与已知的凭据原文、URL 编码值一律替换为 ***"""
    if not text:
        return text
    text = _URL_USERINFO_RE.sub(r"\1***@", text)
    for secret in secrets or []:
        if not secret:
            continue
        for variant in {secret, quote(secret, safe="")}:
            if len(variant) >= 3:
                text = text.replace(variant, "***")
    return text


def _run_git(cmd: List[str], cwd: str, env: dict = None, timeout: int = 120) -> Tuple[int, str, str]:
    """运行 git 命令，返回 (returncode, stdout, stderr)；超时杀进程组"""
    if env is None:
        env = git_env()
    proc = subprocess.Popen(
        cmd, cwd=cwd,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        raise GitOperationError(f"Git 操作超时（{timeout} 秒）")
    return proc.returncode, (stdout or "").strip(), (stderr or "").strip()


class GitService:
    """单个爬虫代码仓库的 Git 操作封装"""

    def __init__(self, spider, code_dir: str):
        self.spider = spider
        self.code_dir = code_dir

    # ==================== 基础 ====================

    def is_repo(self) -> bool:
        return os.path.isdir(os.path.join(self.code_dir, ".git"))

    def _git(self, args: List[str], timeout: int = 120, env_extra: dict = None) -> Tuple[int, str, str]:
        return _run_git(git_base_cmd() + args, cwd=self.code_dir, env=git_env(env_extra), timeout=timeout)

    def _secrets(self) -> List[str]:
        return [
            getattr(self.spider, "git_password", None),
            getattr(self.spider, "git_passphrase", None),
            getattr(self.spider, "git_username", None) if getattr(self.spider, "git_password", None) else None,
        ]

    def _redact(self, text: str) -> str:
        return redact_git_output(text, self._secrets())

    def _require_repo(self):
        if not self.is_repo():
            raise GitOperationError("该爬虫代码目录不是 Git 仓库（早期克隆未保留 .git），请在详情页重新克隆")

    def _current_branch(self) -> str:
        rc, branch, err = self._git(["rev-parse", "--abbrev-ref", "HEAD"])
        if rc != 0 or not branch:
            raise GitOperationError(f"无法读取当前分支: {err}")
        return branch

    def _ensure_identity(self):
        """确保仓库有提交身份（merge/pull 产生提交时需要）"""
        rc, name, _ = self._git(["config", "user.name"])
        if rc != 0 or not name:
            self._git(["config", "user.name", "CrawloPilot"])
        rc, email, _ = self._git(["config", "user.email"])
        if rc != 0 or not email:
            self._git(["config", "user.email", "bot@crawlo.local"])

    # ==================== 认证 ====================

    def _auth_context(self) -> Tuple[str, dict, Optional[Any]]:
        """
        生成带认证信息的上下文: (remote_url, env_extra, cleanup_fn)
        - 密码/Token: 拼入 URL（仅用于单次命令，不写回 config）
        - SSH: 私钥写临时文件 + GIT_SSH_COMMAND，返回清理函数
        """
        spider = self.spider
        try:
            clean_url = validate_git_url(spider.git_url or "")
        except ValueError as e:
            raise GitOperationError(str(e))

        if spider.git_auth_type == "password" and (spider.git_username or spider.git_password):
            parsed = urlparse(clean_url)
            if parsed.scheme in ("http", "https"):
                username = quote(spider.git_username or "x-access-token", safe="")
                password = quote(spider.git_password or "", safe="")
                netloc = f"{username}:{password}@{parsed.netloc}"
                cred_url = urlunparse(
                    (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
                )
                return cred_url, {}, None

        if spider.git_auth_type == "ssh" and spider.git_ssh_key:
            # 将 https/http URL 自动转为 scp 风格 SSH URL（git@host:path），
            # 否则 git 对 https URL 不会使用 GIT_SSH_COMMAND，仍走匿名 https
            parsed = urlparse(clean_url)
            if parsed.scheme in ("http", "https") and parsed.hostname:
                ssh_path = parsed.path.lstrip("/")
                clean_url = f"git@{parsed.hostname}:{ssh_path}"
                if not clean_url.endswith(".git"):
                    clean_url += ".git"
            fd, key_path = tempfile.mkstemp(prefix="crawlo_git_key_")
            os.close(fd)
            askpass_path = None
            try:
                with open(key_path, "w", encoding="utf-8") as f:
                    f.write(spider.git_ssh_key)
                os.chmod(key_path, 0o600)
            except OSError as e:
                try:
                    os.unlink(key_path)
                except OSError:
                    pass
                raise GitOperationError(f"SSH 私钥写入失败: {e}")

            env_extra = {
                "GIT_SSH_COMMAND": (
                    f"ssh -i {key_path} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"
                )
            }

            # 私钥密码：通过 SSH_ASKPASS 提供（密码放环境变量，脚本只 echo，不落明文）
            passphrase = getattr(spider, "git_passphrase", None)
            if passphrase:
                ask_fd, askpass_path = tempfile.mkstemp(prefix="crawlo_git_askpass_", text=True)
                with os.fdopen(ask_fd, "w", encoding="utf-8") as f:
                    f.write('#!/bin/sh\nprintf "%s" "$CRAWLO_GIT_PASS"\n')
                os.chmod(askpass_path, 0o700)
                env_extra["SSH_ASKPASS"] = askpass_path
                env_extra["SSH_ASKPASS_REQUIRE"] = "force"  # OpenSSH 8.4+
                env_extra["CRAWLO_GIT_PASS"] = passphrase

            def cleanup():
                for p in (key_path, askpass_path):
                    if p:
                        try:
                            os.unlink(p)
                        except OSError:
                            pass

            return clean_url, env_extra, cleanup

        return clean_url, {}, None

    # ==================== 查询 ====================

    def status(self) -> Dict[str, Any]:
        """仓库状态: 当前分支/改动文件/领先落后"""
        self._require_repo()
        branch = self._current_branch()

        rc, porcelain, err = self._git(["status", "--porcelain"])
        if rc != 0:
            raise GitOperationError(f"读取状态失败: {err}")
        changed = [line for line in porcelain.splitlines() if line.strip()]

        ahead = behind = 0
        rc, track, _ = self._git(["rev-list", "--left-right", "--count", "HEAD...@{upstream}"])
        if rc == 0 and track:
            parts = track.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                ahead, behind = int(parts[0]), int(parts[1])

        return {
            "branch": branch,
            "clean": len(changed) == 0,
            "changed_count": len(changed),
            "changed_files": changed[:100],
            "ahead": ahead,
            "behind": behind,
        }

    def branches(self) -> Dict[str, Any]:
        """分支列表: 当前/本地/远程"""
        self._require_repo()
        current = self._current_branch()

        rc, local_out, err = self._git(["branch", "--format=%(refname:short)"])
        if rc != 0:
            raise GitOperationError(f"读取分支失败: {err}")
        local = [b.strip() for b in local_out.splitlines() if b.strip()]

        rc, remote_out, _ = self._git(["branch", "-r", "--format=%(refname:short)"])
        remote = []
        if rc == 0:
            for line in remote_out.splitlines():
                name = line.strip()
                # 跳过符号引用（origin/HEAD 短名为裸 "origin"，不含 /）
                if name and "->" not in name and "/" in name:
                    remote.append(name)

        return {"current": current, "local": local, "remote": remote}

    # ==================== 写操作 ====================

    def commit(self, message: str, author_name: str = None, author_email: str = None) -> Dict[str, Any]:
        """暂存全部改动并提交"""
        self._require_repo()
        if not message or not message.strip():
            raise GitOperationError("提交信息不能为空")

        rc, _, err = self._git(["add", "-A"])
        if rc != 0:
            raise GitOperationError(f"暂存失败: {err}")

        rc, staged, _ = self._git(["diff", "--cached", "--name-only"])
        if rc != 0:
            raise GitOperationError("读取暂存区失败")
        if not staged.strip():
            raise GitOperationError("没有需要提交的改动")

        args = []
        if author_name:
            args += ["-c", f"user.name={author_name}"]
        if author_email:
            args += ["-c", f"user.email={author_email}"]
        args += ["commit", "-m", message.strip()]

        rc, out, err = self._git(args)
        if rc != 0:
            raise GitOperationError(err or "提交失败")

        files_count = len([l for l in staged.splitlines() if l.strip()])
        return {"message": "提交成功", "files_count": files_count, "output": out}

    def push(self) -> Dict[str, Any]:
        """推送当前分支到远程"""
        self._require_repo()
        branch = self._current_branch()
        url, env_extra, cleanup = self._auth_context()
        try:
            rc, out, err = self._git(
                ["push", "-u", "--", url, f"HEAD:{branch}"],
                timeout=180, env_extra=env_extra,
            )
        finally:
            if cleanup:
                cleanup()

        if rc != 0:
            raise GitOperationError(self._redact(err) or "推送失败")
        return {"message": f"已推送到远程分支 {branch}", "branch": branch, "output": self._redact(out or err)}

    def pull(self) -> Dict[str, Any]:
        """从远程拉取当前分支"""
        self._require_repo()
        branch = self._current_branch()

        # 有未提交改动时禁止 pull，避免合并冲突覆盖本地修改
        status = self.status()
        if not status["clean"]:
            raise GitOperationError(f"有 {status['changed_count']} 个未提交的改动，请先提交或放弃后再拉取")

        self._ensure_identity()
        url, env_extra, cleanup = self._auth_context()
        try:
            rc, out, err = self._git(
                ["pull", "--no-rebase", "--", url, branch],
                timeout=180, env_extra=env_extra,
            )
        finally:
            if cleanup:
                cleanup()

        if rc != 0:
            detail = self._redact(err or out) or "拉取失败"
            if "CONFLICT" in detail or "conflict" in detail.lower():
                raise GitOperationError("拉取产生冲突，请在服务器上手动处理后再试")
            raise GitOperationError(detail)
        return {"message": "拉取完成", "branch": branch, "output": self._redact(out)}

    def checkout(self, branch: str, create: bool = False) -> Dict[str, Any]:
        """切换分支; create=True 时基于当前分支新建"""
        self._require_repo()
        try:
            branch = validate_branch_name(branch)
        except ValueError as e:
            raise GitOperationError(str(e))

        # 有未提交改动时禁止切换，避免工作区被覆盖
        status = self.status()
        if not status["clean"]:
            raise GitOperationError(f"有 {status['changed_count']} 个未提交的改动，请先提交或放弃后再切换分支")

        info = self.branches()
        if create:
            if branch in info["local"]:
                raise GitOperationError(f"分支 {branch} 已存在")
            rc, out, err = self._git(["checkout", "-b", branch, "--"])
        else:
            if branch in info["local"]:
                rc, out, err = self._git(["checkout", branch, "--"])
            elif f"origin/{branch}" in info["remote"]:
                # 远程分支: 建立本地跟踪分支
                rc, out, err = self._git(["checkout", "-b", branch, "--track", f"origin/{branch}", "--"])
            else:
                raise GitOperationError(f"分支 {branch} 不存在（本地和远程都没有）")

        if rc != 0:
            raise GitOperationError(err or "切换分支失败")
        return {"message": f"已切换到分支 {branch}", "branch": branch, "output": out}


# ==================== 克隆辅助（供 spiders.py 复用） ====================

def sanitize_remote_url(code_dir: str, clean_url: str):
    """克隆后重置 remote URL 为无凭据版本，避免凭据落盘到 .git/config"""
    if not clean_url:
        return
    clean_url = validate_git_url(clean_url)
    _run_git(git_base_cmd() + ["remote", "set-url", "--", "origin", clean_url], cwd=code_dir, timeout=30)


def set_repo_identity(code_dir: str, name: str, email: str):
    """克隆后写入仓库级提交身份"""
    _run_git(git_base_cmd() + ["config", "user.name", name or "CrawloPilot"], cwd=code_dir, timeout=30)
    _run_git(git_base_cmd() + ["config", "user.email", email or "bot@crawlo.local"], cwd=code_dir, timeout=30)
