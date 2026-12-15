"""Agent 协议 v1（/api/agent/v1）。协议定稿：docs/designs/agent-protocol-v1.md"""
from app.api.agent_v1.routes import PREFIX, router

__all__ = ["PREFIX", "router"]
