"""Agent integrations: FastMCP server, unified hooks dispatcher, and per-agent setup."""

from syngraph.agents.claude_hooks import (
    handle_pre_tool_use,
    handle_prompt_submit,
    handle_session_start,
)
from syngraph.agents.mcp_server import SynGraphToolService, create_mcp_server
from syngraph.agents.setup import SUPPORTED_AGENTS, setup_agent

__all__ = [
    "SUPPORTED_AGENTS",
    "SynGraphToolService",
    "create_mcp_server",
    "handle_pre_tool_use",
    "handle_prompt_submit",
    "handle_session_start",
    "setup_agent",
]
