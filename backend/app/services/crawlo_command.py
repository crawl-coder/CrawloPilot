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


# ==================== Agent 协议 v1：结构化命令（docs/designs/agent-protocol-v1.md 第 7 节） ====================
#
# 控制面只下发结构化字段，不下发 shell 字符串；Agent 按 argv_from_command() 的规则拼出 argv（不经 shell）。
# 新版 Agent 内联同样的规则，tests/test_agent_protocol_v1.py 用这里的实现固定行为。

RUN_DIR_PLACEHOLDER = "${RUN_DIR}"  # settings 值里出现时由 Agent 替换为本次运行目录的绝对路径
AGENT_DATA_DIR_PLACEHOLDER = "${AGENT_DATA_DIR}"  # settings 值里出现时由 Agent 替换为节点 data_dir（检查点目录）


def setting_value(value) -> str:
    """-s KEY=VALUE / -a k=v 的值：bool → True/False，None → None，dict / list → 紧凑 JSON，其余 str()"""
    import json
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return str(value)


def split_legacy_args(args: Union[None, str, Sequence[str]]) -> List[str]:
    """整串旧参数（task_instance.legacy_args）→ argv 片段；shlex 解析失败（引号不配对）时按空白切分"""
    try:
        return _split_args(args)
    except ValueError:
        return str(args).split()


def build_command_spec(
    spider_name: str,
    entry_file: Optional[str] = None,
    *,
    settings: Optional[dict] = None,
    spider_args: Optional[dict] = None,
    legacy_args: Union[None, str, Sequence[str]] = None,
    fresh: bool = True,
    forced_settings: Optional[dict] = None,
    mode: Optional[str] = None,
) -> dict:
    """生成 run spec 的 command 字段。

    - crawlo：``{"kind": "crawlo", "spider", "fresh", "settings", "spider_args", "args"}``；
      settings = 用户 settings 叠加 forced_settings（平台强制项覆盖同名用户项），值统一转成字符串；
    - script（旧项目的自定义入口，非 run.py）：``{"kind": "script", "interpreter": "python"|"bash", "file", "args"}``，
      不带 settings / --fresh（脚本不一定是 crawlo 命令行）。
    """
    args = split_legacy_args(legacy_args)
    if not uses_crawlo_cli(entry_file):
        entry = str(entry_file).strip()
        return {
            "kind": "script",
            "interpreter": "bash" if entry.endswith(".sh") else "python",
            "file": entry,
            "args": args,
        }
    if not spider_name:
        raise ValueError("缺少爬虫名，无法生成 crawlo run 命令")
    merged = {str(k): setting_value(v) for k, v in (settings or {}).items()}
    merged.update({str(k): setting_value(v) for k, v in (forced_settings or {}).items()})
    command = {
        "kind": "crawlo",
        "spider": spider_name,
        "fresh": bool(fresh),
        "settings": dict(sorted(merged.items())),
        "spider_args": {str(k): setting_value(v) for k, v in sorted((spider_args or {}).items())},
        "args": args,
    }
    # V3 P4 可选增量字段：分布式运行 mode=distributed → argv 加 `--mode distributed`
    if mode and mode != "standalone":
        command["mode"] = str(mode)
    return command


def argv_from_command(command: dict, python: str, run_dir: str, data_dir: Optional[str] = None) -> List[str]:
    """参考实现：Agent 由 command 拼 argv 的规则（顺序固定，不经 shell）。

    crawlo：[python, -m, crawlo.cli, run, <spider>, (--fresh), (-s K=V)*（按 K 排序）, (-a k=v)*（按 k 排序）, *args]
    script：[python|bash, <file>, *args]
    settings 值里的 ``${RUN_DIR}`` 替换为 run_dir；``${AGENT_DATA_DIR}`` 替换为 data_dir（未给出时保留原样）。
    """
    kind = command.get("kind")
    if kind == "script":
        head = ["bash"] if command.get("interpreter") == "bash" else [python]
        return [*head, command["file"], *command.get("args", [])]
    if kind != "crawlo":
        raise ValueError(f"未知的命令类型: {kind}")
    argv = [python, "-m", "crawlo.cli", "run", command["spider"]]
    if command.get("mode"):
        argv += ["--mode", str(command["mode"])]
    if command.get("fresh"):
        argv.append("--fresh")
    for key in sorted(command.get("settings") or {}):
        value = str(command["settings"][key]).replace(RUN_DIR_PLACEHOLDER, run_dir)
        if data_dir is not None:
            value = value.replace(AGENT_DATA_DIR_PLACEHOLDER, data_dir)
        argv += ["-s", f"{key}={value}"]
    for key in sorted(command.get("spider_args") or {}):
        argv += ["-a", f"{key}={command['spider_args'][key]}"]
    argv += list(command.get("args") or [])
    return argv


def project_subdir_from_names(names: Sequence[str], root: str = "code") -> str:
    """代码包成员名 → 工作目录相对解包根目录 ``<root>/`` 的路径，规则同 find_project_root：
    ``<root>/crawlo.cfg`` 存在 → ''；否则唯一一个 ``<root>/<x>/crawlo.cfg`` → '<x>'；其余 → ''。"""
    norm = [n[2:] if n.startswith("./") else n for n in names]
    if f"{root}/{CRAWLO_CFG}" in norm:
        return ""
    candidates = sorted({
        parts[1] for parts in (n.split("/") for n in norm)
        if len(parts) == 3 and parts[0] == root and parts[2] == CRAWLO_CFG
        and parts[1] and not parts[1].startswith(".")
    })
    return candidates[0] if len(candidates) == 1 else ""
