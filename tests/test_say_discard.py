"""Failed speech and scene history through the player's HTTP actions."""

import asyncio
from unittest.mock import patch
from uuid import UUID, uuid5

import pytest
from pydantic_ai.messages import UserPromptPart

from ming import audience
from tests.test_court import replaying
from tests.test_desk import player as player
from tests.test_web import state_updates


@pytest.mark.parametrize("rephrase", [False, True])
def test_discard_failed_say(player, steps, rephrase):
    steps["scene"] = replaying([RuntimeError("offline"), "臣在。"])
    assert player.act("open") == 204
    night = player.state["night"]
    assert player.act("say", words="宣诸臣") == 204
    failure = player.state["failure"]
    assert failure["action"] == "say"
    blocked = player.client.post("/actions", json={"action": "say", "words": "宣王承恩"})
    assert (blocked.status_code, blocked.text) == (409, "请重试未完成的动作")

    stale = player.client.post("/actions", json={"action": "discard", "turn_id": "stale"})
    assert (stale.status_code, stale.text) == (409, "当前失败发言已变更，请刷新后再试")
    assert player.state["failure"] == failure

    events = asyncio.Queue()
    player.client.app.state.web.listeners.add(events)
    payload = {"turn_id": failure["payload"]["turn_id"]} if rephrase else {}
    assert player.act("discard", **payload) == 204
    state = state_updates(events)[-1]["game"]
    assert state["failure"] is state["pending"] is state["reported"] is None
    assert not state["running"]
    assert state["night"] == night
    assert player.state["pending"] is None
    assert player.act("discard") == 409
    if rephrase:
        with patch.object(audience, "invoke", wraps=audience.invoke) as invoke:
            assert player.act("say", words="宣王承恩") == 204
        assert UUID(invoke.call_args.kwargs["conversation_id"]) == uuid5(UUID(night["id"]), "discard:1")
        current = player.state["night"]
        assert current["id"] == night["id"]
        assert [turn["emperor_words"] for turn in current["turns"]] == ["宣王承恩"]
    assert player.act("dismiss") == 204
    assert player.settle()["reported"] is None


def test_scene_frames_current_and_previous_speech_only_for_model(player, steps):
    received = []
    steps["scene"] = replaying(["臣在。", "臣遵旨。"], received)
    assert player.act("open") == 204
    words = ["宣王承恩", "赐座"]
    for index, text in enumerate(words, 1):
        received.clear()
        assert player.act("say", words=text) == 204
        prompts = [p.content for m in received for p in m.parts if isinstance(p, UserPromptPart)]
        assert prompts == ["皇帝口谕：「宣王承恩」", "皇帝口谕：「赐座」"][:index]
    assert [turn["emperor_words"] for turn in player.state["night"]["turns"]] == words
