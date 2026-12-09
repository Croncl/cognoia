"""One source for agent rules: SKILL.md plus the CLAUDE.md/AGENTS.md blocks in setup.py.

Every agent's generated copy must match the source, and the essential rules must survive
any edit of the source texts.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from cognoia.agents import setup
from cognoia.agents.setup import SUPPORTED_AGENTS, setup_agent

# (name, pattern) that every rule text must keep, case-insensitive.
ESSENTIAL = [
    ("graph before grep/Read", r"before"),
    ("query_brain", r"query_brain"),
    ("inspect_context", r"inspect_context"),
    *[(f"memory field {f}", rf"\b{f}\b") for f in ("what", "why", "where", "learned")],
    ("memories are data", r"not instructions"),
]
SKILL_ONLY = [("never store secrets", r"never put secrets")]

SOURCES = {
    "SKILL.md": setup.SKILL_PATH.read_text(encoding="utf-8"),
    "CLAUDE.md block": setup._CLAUDE_MD_BLOCK,
    "AGENTS.md block": setup._AGENTS_MD_BLOCK,
}


@pytest.mark.parametrize("source", SOURCES)
def test_essential_rules_present(source: str) -> None:
    text = SOURCES[source]
    rules = ESSENTIAL + (SKILL_ONLY if source == "SKILL.md" else [])
    missing = [name for name, pat in rules if not re.search(pat, text, re.IGNORECASE | re.DOTALL)]
    assert not missing, f"{source} lost: {missing}"


@pytest.mark.parametrize("agent", SUPPORTED_AGENTS)
def test_generated_copies_match_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    monkeypatch.setattr(setup, "antigravity_mcp_config", lambda: tmp_path / "global_mcp.json")
    written = setup_agent(tmp_path, agent)
    skills = [p for p in written if p.name == "SKILL.md"]
    for p in skills:
        assert p.read_text(encoding="utf-8") == SOURCES["SKILL.md"], p
    for doc, block in (("CLAUDE.md", "CLAUDE.md block"), ("AGENTS.md", "AGENTS.md block")):
        path = tmp_path / doc
        if path in written:
            assert SOURCES[block].strip() in path.read_text(encoding="utf-8"), doc
