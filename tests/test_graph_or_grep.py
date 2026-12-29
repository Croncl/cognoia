"""The graph where it wins, grep where grep is enough (ADR-097)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.agents import mcp_server, setup
from cognoia.agents.claude_hooks import handle_pre_tool_use, is_exact_value_search

EXACT = [
    'grep -rn "overlap_tokens=100" app',
    "grep -rnE 'overlap_tokens: int = 100|Form\\(100' app",
    "cd app && rg 'timeout = 30'",
    "git grep -n 'No /Root object'",
    "grep -rn 'HTTP 429' src | head -20",
]
GRAPH = [
    "rg consultar_normas",
    "grep -rn abrir_pdfplumber app",
    "grep -rnE 'quota|cota|pausa' app",
    'grep -n "^def " src/a.py',
    "grep -rn 'class Foo' src",
    "grep -rn parse_v2 src",
    "find . -name '*.py'",
    "sed -n 10,90p src/a.py",
    # one exact search does not excuse the exploration next to it
    "grep -rn 'x = 100' app; cat app/a.py",
]


@pytest.mark.parametrize("cmd", EXACT)
def test_exact_value_search_goes_straight_to_grep(tmp_path: Path, cmd: str) -> None:
    assert is_exact_value_search("Bash", {"command": cmd})
    assert handle_pre_tool_use(tmp_path, "Bash", {"command": cmd})["decision"] == "allow"


@pytest.mark.parametrize("cmd", GRAPH)
def test_symbol_and_topic_searches_are_still_advised(tmp_path: Path, cmd: str) -> None:
    assert not is_exact_value_search("Bash", {"command": cmd})
    assert handle_pre_tool_use(tmp_path, "Bash", {"command": cmd})["decision"] == "advise"


def test_grep_tool_follows_the_same_rule(tmp_path: Path) -> None:
    assert handle_pre_tool_use(tmp_path, "Grep", {"pattern": "overlap_tokens=100"})["decision"] == "allow"
    assert handle_pre_tool_use(tmp_path, "Grep", {"pattern": "abrir_pdfplumber"})["decision"] == "advise"


@pytest.mark.parametrize("text", [
    setup.SKILL_PATH.read_text(encoding="utf-8"), setup._CLAUDE_MD_BLOCK, setup._AGENTS_MD_BLOCK,
    mcp_server.SERVER_INSTRUCTIONS,
], ids=["SKILL.md", "CLAUDE.md", "AGENTS.md", "MCP instructions"])
def test_every_rule_text_says_when_grep_is_enough(text: str) -> None:
    assert "exact" in text and "grep" in text.lower()
