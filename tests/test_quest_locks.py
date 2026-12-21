"""Runners of one `exclusive` group never run at once on this machine (ADR-084)."""

from __future__ import annotations

import threading
import time

from cognoia.config import CognoiaConfig, QuestAgent
from cognoia.quests.locks import machine_slot, slot_holder
from cognoia.quests.runner import exclusive_group


def test_second_runner_waits_for_the_first() -> None:
    order: list[str] = []
    first_in = threading.Event()
    messages: list[str] = []

    def first() -> None:
        with machine_slot("gpu", holder="local in proj"):
            order.append("first start")
            first_in.set()
            time.sleep(0.4)
            order.append("first end")

    def second() -> None:
        first_in.wait()
        with machine_slot("gpu", holder="local-qwen4 in other", echo=messages.append, poll=0.05):
            order.append("second start")

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert order == ["first start", "first end", "second start"]
    assert messages and "local in proj" in messages[0]  # says what it waits for


def test_other_groups_and_no_group_do_not_wait() -> None:
    with machine_slot("gpu", holder="a"):
        assert slot_holder("gpu")["holder"] == "a"
        done = threading.Event()

        def other() -> None:
            with machine_slot("cpu", holder="b"), machine_slot("", holder="c"):
                done.set()

        t = threading.Thread(target=other)
        t.start()
        t.join(2)
        assert done.is_set()
    assert slot_holder("gpu") is None  # freed on exit


def test_exclusive_group_follows_the_runner_entry() -> None:
    cfg = CognoiaConfig(
        quest_agent_cmd="qwen -m small {prompt}",
        quest_exclusive="gpu",
        quest_agents={
            "local-qwen4": QuestAgent(cmd="qwen -m big {prompt}", exclusive="gpu"),
            "ms-qwen4": QuestAgent(cmd="qwen -m remote {prompt}"),
        },
    )
    assert exclusive_group(cfg, "local", "local", None) == "gpu"
    assert exclusive_group(cfg, "local-qwen4", "local", None) == "gpu"
    assert exclusive_group(cfg, "ms-qwen4", "ms-qwen4", None) == ""
    # an ad-hoc --agent command is not known to use the GPU
    assert exclusive_group(cfg, "local", "local", "aider --model x") == ""
    assert exclusive_group(cfg, "local", "local", "qwen -m small {prompt}") == "gpu"
