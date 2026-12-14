"""统一运行命令（C1 / C2 / C9）与 Agent 内联副本的一致性"""

import pytest

from app.services import crawlo_command as cc
from agent_loader import load_agent


CASES = [
    # (entry_file, args)
    (None, None),
    ("", ""),
    ("run.py", None),
    ("proj/run.py", "-s CONCURRENCY=4"),
    ("  run.py  ", ["--mode", "standalone"]),
    ("main.py", "-a key=value"),
    ("scripts/start.sh", "x y"),
    ("crawl.py", None),
]


@pytest.mark.parametrize("entry_file,args", CASES)
def test_build_run_command_matches_agent(entry_file, args):
    agent = load_agent()
    assert cc.build_run_command("/py", "news", entry_file, args) == \
        agent.build_run_command("/py", "news", entry_file, args)


def test_crawlo_cli_used_for_empty_and_run_py():
    assert cc.build_run_command("/py", "news") == ["/py", "-m", "crawlo.cli", "run", "news"]
    assert cc.build_run_command("/py", "news", "run.py", "--mode standalone") == \
        ["/py", "-m", "crawlo.cli", "run", "news", "--mode", "standalone"]
    assert cc.build_run_command("/py", "news", "sub/run.py") == ["/py", "-m", "crawlo.cli", "run", "news"]


def test_custom_entry_kept_for_compat():
    assert cc.build_run_command("/py", "news", "main.py", "-a k=v") == ["/py", "main.py", "-a", "k=v"]
    assert cc.build_run_command("/py", "news", "start.sh") == ["bash", "start.sh"]


def test_crawlo_cli_requires_spider_name():
    with pytest.raises(ValueError):
        cc.build_run_command("/py", "", None)


def _layouts(tmp_path):
    root_cfg = tmp_path / "root_cfg"
    (root_cfg / "proj").mkdir(parents=True)
    (root_cfg / "crawlo.cfg").write_text("[settings]\n")
    (root_cfg / "proj" / "crawlo.cfg").write_text("[settings]\n")  # 根目录优先

    nested = tmp_path / "nested"
    (nested / "proj").mkdir(parents=True)
    (nested / "docs").mkdir()
    (nested / "proj" / "crawlo.cfg").write_text("[settings]\n")

    ambiguous = tmp_path / "ambiguous"
    for name in ("a", "b"):
        (ambiguous / name).mkdir(parents=True)
        (ambiguous / name / "crawlo.cfg").write_text("[settings]\n")

    none = tmp_path / "none"
    none.mkdir()

    hidden = tmp_path / "hidden"
    (hidden / ".git").mkdir(parents=True)
    (hidden / ".git" / "crawlo.cfg").write_text("")
    return {
        "root_cfg": (root_cfg, root_cfg),
        "nested": (nested, nested / "proj"),
        "ambiguous": (ambiguous, ambiguous),
        "none": (none, none),
        "hidden": (hidden, hidden),
    }


def test_find_project_root_and_agent_parity(tmp_path):
    agent = load_agent()
    for name, (code_dir, expected) in _layouts(tmp_path).items():
        assert cc.find_project_root(code_dir) == expected, name
        assert agent.find_project_root(code_dir) == expected, name


def test_plan_run_cwd(tmp_path):
    layouts = _layouts(tmp_path)
    nested, proj = layouts["nested"]
    agent = load_agent()

    cmd, cwd = cc.plan_run(nested, "/py", "news", "run.py")
    assert cwd == proj and cmd[1:4] == ["-m", "crawlo.cli", "run"]
    assert (cmd, cwd) == agent.plan_run(nested, "/py", "news", "run.py")
    assert cc.project_subdir(nested, None) == "proj"

    # 自定义脚本：工作目录仍是代码目录（entry_file 相对代码目录）
    cmd, cwd = cc.plan_run(nested, "/py", "news", "main.py")
    assert cwd == nested and cmd == ["/py", "main.py"]
    assert cc.project_subdir(nested, "main.py") == ""
