"""按文件路径加载 agent/crawlo_agent.py（它是独立脚本，不在后端包里）"""
import importlib.util
from pathlib import Path

AGENT_PATH = Path(__file__).resolve().parents[2] / "agent" / "crawlo_agent.py"


def load_agent():
    spec = importlib.util.spec_from_file_location("crawlo_agent_under_test", AGENT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AGENT_V1_PATH = Path(__file__).resolve().parents[2] / "agent" / "crawlo_agent_v1.py"


def load_agent_v1():
    """按文件路径加载 agent/crawlo_agent_v1.py（协议 v1 的 Agent，单文件纯标准库）"""
    spec = importlib.util.spec_from_file_location("crawlo_agent_v1_under_test", AGENT_V1_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
