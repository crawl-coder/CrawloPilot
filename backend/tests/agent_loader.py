"""按文件路径加载 agent/crawlo_agent.py（它是独立脚本，不在后端包里）"""
import importlib.util
from pathlib import Path

AGENT_PATH = Path(__file__).resolve().parents[2] / "agent" / "crawlo_agent.py"


def load_agent():
    spec = importlib.util.spec_from_file_location("crawlo_agent_under_test", AGENT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
