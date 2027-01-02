"""Failed speech and scene history through the player's HTTP actions."""

import asyncio
import json
from unittest.mock import patch
from uuid import UUID, uuid5

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, UserPromptPart
from starlette.testclient import TestClient

from ming import audience
from ming.web import create_app
from tests.test_channels import install_process, open_game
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


def install_sessionless_process(monkeypatch):
    """A host that holds no session of this night until it opens one."""
    calls = install_process(monkeypatch)
    spawn = asyncio.create_subprocess_exec

    async def missing_session(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        if "--resume" in args:
            proc.stdout = asyncio.StreamReader()
            error = {"type": "error", "message": f"No session found with ID: {args[args.index('--resume') + 1]}"}
            proc.stdout.feed_data(json.dumps(error).encode() + b"\n")
            proc.stdout.feed_eof()
            proc.wait.return_value = 1
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing_session)
    return calls


@pytest.mark.parametrize("backend", ["grok", "pi"])
def test_a_host_taking_over_mid_night_is_told_what_was_said_but_not_what_was_withdrawn(game_db, monkeypatch, backend):
    with TestClient(create_app(game_db.parent)) as client:
        open_game(client, {"backend": "codex", "model": "scripted"}, game_db)

        def act(action, **payload):
            client.post("/actions", json={"action": action, **payload}).raise_for_status()
            return client.get("/state").json()["game"]

        act("open")
        with audience.scene.override(model=replaying([
            ModelResponse(parts=[TextPart("容臣先看名单。"), ToolCallPart("get_hall", {})]), "臣在。",
        ])):
            act("say", words="殿上有谁？")
        act("settings", settings={"backend": backend})
        calls = install_sessionless_process(monkeypatch)
        state = act("say", words="赐座")
    assert state["failure"] is None
    assert [turn["emperor_words"] for turn in state["night"]["turns"]] == ["殿上有谁？", "赐座"]
    args = calls[-1][0]
    opening = args[args.index("--system-prompt-override" if backend == "grok" else "--system-prompt") + 1]
    assert opening.endswith("\n皇帝口谕：「殿上有谁？」\n臣在。")
    assert "容臣先看名单。" not in opening


@pytest.mark.parametrize("backend", ["grok", "pi"])
def test_discard_seeds_fresh_cli_session(game_db, monkeypatch, backend):
    with TestClient(create_app(game_db.parent)) as client:
        open_game(client, {"backend": backend}, game_db)

        def act(action, **payload):
            client.post("/actions", json={"action": action, **payload}).raise_for_status()
            return client.get("/state").json()["game"]

        act("open")
        install_process(monkeypatch)
        night = act("say", words="宣王承恩入殿")["night"]
        failed = install_process(monkeypatch, mode="exit")
        assert act("say", words="杖责二十")["failure"]["action"] == "say"
        resume = failed[0][0]
        if backend == "grok":
            assert "--resume" in resume and "--system-prompt-override" not in resume
        else:
            assert "宣王承恩入殿" not in resume[resume.index("--system-prompt") + 1]
        act("discard")
        rotated = str(uuid5(UUID(night["id"]), "discard:1"))
        if backend == "pi":
            assert act("say", words="赐座")["failure"]["action"] == "say"
        calls = install_sessionless_process(monkeypatch)
        if backend == "pi":
            assert act("retry")["failure"] is None
        else:
            assert act("say", words="赐座")["failure"] is None
        args = calls[-1][0]
        assert args[args.index("--session-id") + 1] == rotated
        flag = "--system-prompt-override" if backend == "grok" else "--system-prompt"
        prompt = args[args.index(flag) + 1]
        assert "皇帝口谕：「宣王承恩入殿」" in prompt
        assert night["turns"][0]["scene"] in prompt
        assert "杖责二十" not in prompt and "皇帝口谕：「赐座」" not in prompt
        if backend == "pi":
            assert act("say", words="奉茶")["failure"] is None
            args = calls[-1][0]
            assert "宣王承恩入殿" not in args[args.index(flag) + 1]
