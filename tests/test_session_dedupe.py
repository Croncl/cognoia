"""ADR-037: what reached a session is not sent again; system text gets no recall."""

from __future__ import annotations

import json
from pathlib import Path

from test_live_refresh import _repo, _service

from cognoia.agents.claude_hooks import (
    dispatch_hook_stdin,
    handle_prompt_submit,
    handle_session_start,
    is_user_message,
    recall_score,
)
from cognoia.memory_engine.retriever import SearchHit

HANDOFF = "Last session handoff"


def _with_handoff(tmp_path: Path) -> None:
    _repo(tmp_path)
    _service(tmp_path).session_summary(goal="Finish the ingestion refactor", next_steps=["wire ingerir"])


def test_handoff_once_per_session_and_again_after_compact(tmp_path: Path) -> None:
    _with_handoff(tmp_path)
    assert HANDOFF in handle_session_start(tmp_path, "startup", "s1")["text"]
    resumed = handle_session_start(tmp_path, "resume", "s1")
    assert "handoff" not in resumed["text"] and "handoff" not in resumed["notice"]
    assert "query_brain" not in resumed["text"]  # how-to line already in the transcript
    assert HANDOFF not in handle_session_start(tmp_path, "startup", "s1")["text"]  # re-fired
    compacted = handle_session_start(tmp_path, "compact", "s1")  # the client's summary covers it
    assert "Finish the ingestion" not in compacted["text"] and "handoff" not in compacted["notice"]
    assert "query_brain" in compacted["text"]
    assert HANDOFF in handle_session_start(tmp_path, "clear", "s1")["text"]
    assert HANDOFF in handle_session_start(tmp_path, "startup", "s2")["text"]  # new session
    # clients without a session id keep the old behaviour: every startup gets it
    assert HANDOFF in handle_session_start(tmp_path, "startup")["text"]
    assert HANDOFF in handle_session_start(tmp_path, "startup")["text"]


def test_recall_not_repeated_in_the_same_session(tmp_path: Path) -> None:
    _repo(tmp_path)
    handle_session_start(tmp_path, "startup", "s1")
    first = handle_prompt_submit(tmp_path, "ingerir chama carregar?", session_id="s1")
    assert first["inject"] and "ingerir" in first["text"]
    again = handle_prompt_submit(tmp_path, "e o ingerir com carregar?", session_id="s1")
    assert not again["inject"] and again.get("deduped")
    assert handle_prompt_submit(tmp_path, "ingerir chama carregar?", session_id="s2")["inject"]
    handle_session_start(tmp_path, "compact", "s1")  # context emptied: may be sent again
    assert handle_prompt_submit(tmp_path, "ingerir chama carregar?", session_id="s1")["inject"]


def test_session_id_comes_from_the_hook_payload(tmp_path: Path) -> None:
    _repo(tmp_path)
    payload = '{"session_id": "abc", "prompt": "ingerir chama carregar?"}'
    assert "ingerir" in dispatch_hook_stdin(tmp_path, "prompt-submit", payload)
    assert dispatch_hook_stdin(tmp_path, "prompt-submit", payload) == "{}"


def test_system_text_is_not_a_user_message(tmp_path: Path) -> None:
    note = (
        "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n"
        "<summary>ingerir carregar finished</summary>\n</task-notification>"
    )
    assert not is_user_message(note)
    assert not is_user_message("<system-reminder>ingerir</system-reminder>")
    assert not is_user_message("<task-notification><summary>cut off")  # unterminated
    assert not is_user_message("[SYSTEM NOTIFICATION - NOT USER INPUT] ingerir")
    assert is_user_message("ingerir chama carregar?")
    assert is_user_message("<system-reminder>x</system-reminder>\ncomo funciona ingerir?")
    assert is_user_message("/cg como funciona ingerir?")

    _repo(tmp_path)
    res = handle_prompt_submit(tmp_path, note, session_id="s1")
    assert res["system"] and not res["inject"]


def _hit(title: str, summary: str, reason: str = "fts5") -> SearchHit:
    return SearchHit("code", f"main:a.py::{title}", title, summary, 0.1, reason, "a.py", 1, 2)


def test_recall_score_needs_more_overlap_for_long_prompts() -> None:
    hit = _hit("charge_invoice", "Charge the invoice amount and round the total")
    assert recall_score(_hit("x", "", "named"), ["anything"]) == 1.0
    assert recall_score(hit, ["invoice", "round"]) == 1.0  # 2 of 2
    assert recall_score(hit, ["invoice", "deploy"]) == 0.0  # one word is not a topic
    long_prompt = ["invoice", "round", "deploy", "branch", "viewer", "config"]
    assert recall_score(hit, long_prompt) < 0.6  # 2 of 6: below the default minimum
    assert recall_score(hit, [*long_prompt, "total"]) >= 0.6  # 3 matches


def _transcript(tmp_path: Path, *entries: dict) -> str:
    path = tmp_path / "transcript.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return str(path)


def _turn(tokens: int, **extra: object) -> dict:
    usage = {"input_tokens": 2, "cache_read_input_tokens": tokens - 2}
    return {"type": "assistant", "message": {"usage": usage}, **extra}


def test_long_context_warns_once_per_step(tmp_path: Path) -> None:
    _repo(tmp_path)
    handle_session_start(tmp_path, "startup", "s1")

    def send(*entries: dict) -> str:
        payload = {"session_id": "s1", "prompt": "ok", "transcript_path": _transcript(tmp_path, *entries)}
        return dispatch_hook_stdin(tmp_path, "prompt-submit", json.dumps(payload))

    assert send(_turn(90_000)) == "{}"
    # a subagent's context is not this conversation's
    assert send(_turn(90_000), _turn(500_000, isSidechain=True)) == "{}"
    out = json.loads(send(_turn(130_000)))
    assert "130k" in out["systemMessage"]
    assert "session_summary" in out["hookSpecificOutput"]["additionalContext"]
    assert send(_turn(150_000)) == "{}"  # already told
    assert "190k" in send(_turn(190_000))  # much larger: told again
    assert send(_turn(190_000), {"type": "system", "subtype": "compact_boundary"}) == "{}"
    handle_session_start(tmp_path, "compact", "s1")
    assert "125k" in send(_turn(125_000))


def test_long_context_warning_can_be_turned_off(tmp_path: Path) -> None:
    _repo(tmp_path)
    (tmp_path / ".cognoia").mkdir(exist_ok=True)
    (tmp_path / ".cognoia" / "config.toml").write_text("context_warn_tokens = 0\n", encoding="utf-8")
    payload = {"prompt": "ok", "transcript_path": _transcript(tmp_path, _turn(500_000))}
    assert dispatch_hook_stdin(tmp_path, "prompt-submit", json.dumps(payload)) == "{}"
