"""Agent integrations: FastMCP server, unified hooks dispatcher, and per-agent setup."""

from cognoia.agents.claude_hooks import (
    handle_pre_tool_use,
    handle_prompt_submit,
    handle_session_start,
)
from cognoia.agents.mcp_server import CognoiaToolService, create_mcp_server
from cognoia.agents.setup import SUPPORTED_AGENTS, setup_agent

__all__ = [
    "SUPPORTED_AGENTS",
    "CognoiaToolService",
    "create_mcp_server",
    "handle_pre_tool_use",
    "handle_prompt_submit",
    "handle_session_start",
    "setup_agent",
]
