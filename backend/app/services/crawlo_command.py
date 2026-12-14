"""
统一的爬虫运行命令（C1 / C2 / C9）

四个执行面（本地、SSH、Docker、Agent）都从这里生成运行命令与工作目录，
避免各自维护一份"猜入口"的逻辑。

规则：
- ``entry_file`` 为空，或文件名是 ``run.py``：
  ``[python, '-m', 'crawlo.cli', 'run', <spider_name>, *args]``。
  Crawlo 1.8 的模板 run.py 不带爬虫名时只列出爬虫并以 0 退出，
  所以不能再执行 ``python run.py``。
- ``entry_file`` 是其他脚本：保持 ``python <entry_file> *args``（``.sh`` 用 bash），兼容旧项目。
- 工作目录：Crawlo 1.8 只从当前目录向上找 ``crawlo.cfg``。在代码目录内找它：
  根目录优先，否则取唯一一个含 ``crawlo.cfg`` 的一层子目录；都没有则用代码目录本身。
  自定义脚本仍以代码目录为工作目录（entry_file 是相对代码目录的路径）。

注意：``agent/crawlo_agent.py`` 是纯标准库脚本、不能 import 后端，里面内联了一份
同样的逻辑（``build_run_command`` / ``find_project_root``）。改这里时同步改那里，
``tests/test_crawlo_command.py`` 会断言两边结果一致。
"""
import os
import shlex
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

CRAWLO_CFG = "crawlo.cfg"


def _split_args(args: Union[None, str, Sequence[str]]) -> List[str]:
    if not args:
        return []
    if isinstance(args, str):
        return shlex.split(args)
    return [str(a) for a in args]


def uses_crawlo_cli(entry_file: Optional[str]) -> bool:
    """entry_file 为空或为 run.py（任意目录下）时走 crawlo.cli run"""
    if not entry_file or not str(entry_file).strip():
        return True
    return os.path.basename(str(entry_file).strip().replace("\\", "/")) == "run.py"


def build_run_command(
    python: str,
    spider_name: str,
    entry_file: Optional[str] = None,
    args: Union[None, str, Sequence[str]] = None,
) -> List[str]:
    """生成运行命令（argv 列表）"""
    extra = _split_args(args)
    if uses_crawlo_cli(entry_file):
        if not spider_name:
            raise ValueError("缺少爬虫名，无法生成 crawlo run 命令")
        return [python, "-m", "crawlo.cli", "run", spider_name, *extra]
    entry = str(entry_file).strip()
    if entry.endswith(".sh"):
        return ["bash", entry, *extra]
    return [python, entry, *extra]


def find_project_root(code_dir: Union[str, Path]) -> Path:
    """定位 Crawlo 项目根（含 crawlo.cfg 的目录）。

    根目录优先；否则取唯一的一层子目录；找不到或有多个候选时返回代码目录本身。
    """
    base = Path(code_dir)
    if (base / CRAWLO_CFG).is_file():
        return base
    try:
        candidates = sorted(
            child for child in base.iterdir()
            if child.is_dir() and not child.name.startswith(".")
            and (child / CRAWLO_CFG).is_file()
        )
    except OSError:
        return base
    if len(candidates) == 1:
        return candidates[0]
    return base


def plan_run(
    code_dir: Union[str, Path],
    python: str,
    spider_name: str,
    entry_file: Optional[str] = None,
    args: Union[None, str, Sequence[str]] = None,
) -> Tuple[List[str], Path]:
    """返回 (命令, 工作目录)。crawlo.cli 走项目根；自定义脚本走代码目录。"""
    cmd = build_run_command(python, spider_name, entry_file, args)
    cwd = find_project_root(code_dir) if uses_crawlo_cli(entry_file) else Path(code_dir)
    return cmd, cwd


def project_subdir(code_dir: Union[str, Path], entry_file: Optional[str] = None) -> str:
    """工作目录相对代码目录的路径（'' 表示代码目录本身），供远程执行面拼接远端路径"""
    if not uses_crawlo_cli(entry_file):
        return ""
    root = find_project_root(code_dir)
    rel = os.path.relpath(str(root), str(code_dir))
    return "" if rel == "." else rel.replace(os.sep, "/")
