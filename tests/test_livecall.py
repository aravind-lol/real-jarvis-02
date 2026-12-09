"""Live calls after MausBot's: the call controller (requests read from the heard words, the brain's answer spoken in short
pieces, hang-up only on a whole request) and the server's call routes. No network, no microphone."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from conftest import EnergyVAD, FakeBrain, FakeSTT, FakeTTS
from jarvis import livecall, server
from jarvis.conversation import route_all
from jarvis.testing import ScriptedMic, SilentSpeaker


@pytest.mark.parametrize("text, hang", [("hang up", True), ("Okay, thanks, please end the call now.", True),
                                        ("bye, hang up, spidey", True), ("don't hang up", False),
                                        ("how do I end the call?", False), ("hang up the poster", False)])
def test_hang_up_only_on_a_whole_request(text, hang):
    assert livecall.spoken_hang_up(text) is hang


def test_the_voice_gets_only_the_delegate_tool_and_the_policy():
    setup = livecall.live_setup()
    assert [f["name"] for f in setup["tools"][0]["functionDeclarations"]] == ["delegate"]
    rules = setup["systemInstruction"]["parts"][0]["text"]
    assert "Delegate to the backend when:" in rules and "[Spidey]" in rules and "Do not end the call yourself" in rules
    assert livecall.field_mask(setup).startswith("model,generationConfig.responseModalities")


def test_long_replies_are_cut_to_three_short_pieces():
    chunks = livecall.spoken_chunks(" ".join(f"Sentence {i} is about the plan for today." for i in range(80)))
    assert len(chunks) == 3 and chunks[-1].endswith(livecall.MORE_TO_SAY) and all(len(c.encode()) <= 560 for c in chunks)
    assert livecall.spoken_chunks("**Done**, sir.") == ["Done, sir."]


def run_call(script, handle_reply="It is sunny.", slow=0.0):
    """Runs a call: script(call) feeds it events; returns (commands, requests the brain got, ended)."""
    asked, ended = [], []

    async def handle(text):
        asked.append(text)
        await asyncio.sleep(slow)
        return handle_reply

    async def go():
        call = livecall.LiveCall(handle, lambda: ended.append(True))
        await script(call)
        commands = (await call.poll(False))["commands"]
        call.close()
        return commands
    return asyncio.run(go()), asked, ended


def test_a_request_is_read_from_the_heard_words_and_answered_in_turn(monkeypatch):
    monkeypatch.setattr(livecall, "DELEGATION_SETTLE_S", 0.01)

    async def script(call):
        call.receive([{"type": "connected"}, {"type": "heard", "text": "what's the weather", "startMs": 100, "endMs": 900},
                      {"type": "delegate", "id": "c1", "atMs": 950},
                      {"type": "heard", "text": "and open notepad", "startMs": 9000, "endMs": 9800}], 0)
        call.receive([{"type": "heard", "text": "what's the weather"}, {"type": "delegate", "id": "c1"}], 1)  # a retry
        await asyncio.sleep(0.2)
    commands, asked, _ = run_call(script)
    assert asked == ["what's the weather"]                        # only its own words, and only once
    assert [(c["kind"], c["delegationId"]) for c in commands] == [("thinking", "c1"), ("commentary", "c1")]
    assert commands[1]["content"] == "It is sunny."


def test_no_words_asks_again_and_a_hang_up_says_goodbye_then_ends(monkeypatch):
    monkeypatch.setattr(livecall, "DELEGATION_SETTLE_S", 0.01)
    monkeypatch.setattr(livecall, "GOODBYE_S", 0.05)

    async def script(call):
        call.receive([{"type": "delegate", "id": "c1", "atMs": 10}], 0)
        await asyncio.sleep(0.1)
        call.receive([{"type": "spoke", "startMs": 2000, "endMs": 4000}, {"type": "heard", "text": "hang up", "startMs": 2500,
                      "endMs": 3000}, {"type": "delegate", "id": "c2", "atMs": 3100}], 1)       # its own echo: not a hang-up
        await asyncio.sleep(0.1)
        call.receive([{"type": "heard", "text": "Okay, hang up now.", "startMs": 8000, "endMs": 8600},
                      {"type": "delegate", "id": "c3", "atMs": 8700}], 4)
        await asyncio.sleep(0.2)
    commands, asked, ended = run_call(script)
    said = [c["content"] for c in commands]
    assert said[0] == livecall.LIVE_COPY["notHeard"] and livecall.LIVE_COPY["goodbye"] in said
    assert asked == ["hang up"] and ended == [True]               # the echo went to the brain as words; the real one ended it


def test_long_work_gets_quiet_status_notes(monkeypatch):
    monkeypatch.setattr(livecall, "DELEGATION_SETTLE_S", 0.01)
    monkeypatch.setattr(livecall, "STATUS_EVERY_S", 0.5)

    async def script(call):
        call.receive([{"type": "heard", "text": "research laptops", "startMs": 1, "endMs": 2},
                      {"type": "delegate", "id": "c1", "atMs": 3}], 0)
        await asyncio.sleep(2.6)
    commands, _, _ = run_call(script, slow=2.2)
    kinds = [(c["kind"], c["content"][:11]) for c in commands]
    assert kinds[0] == ("thinking", "You are wor") and ("thinking", "Status note") in kinds and kinds[-1][0] == "commentary"


# ---------------------------------------------------------------- starting and ending, and the routes
@pytest.mark.parametrize("text, on", [("start a call", True), ("Spidey, start a live call", True), ("call me", True),
                                      ("end the call", False), ("hang up", False)])
def test_call_phrases(settings, text, on):
    assert route_all(text, settings) == [("live_call", {"on": on})]


@pytest.mark.parametrize("text", ["don't hang up", "call mom", "what's a live call"])
def test_not_call_phrases(settings, text):
    assert (route_all(text, settings) or [("", {})])[0][0] != "live_call"


@pytest.fixture
def client(settings, monkeypatch):
    ScriptedMic.script = []
    server.S.no_hotkey = True
    monkeypatch.setattr(server, "_open_call_window", lambda: None)
    monkeypatch.setattr(server, "_close_call_window", lambda after=0.0: None)
    server.build(settings, mic_factory=ScriptedMic, speaker_factory=SilentSpeaker, brain=FakeBrain(), stt=FakeSTT(),
                 tts=FakeTTS(), vad_factory=EnergyVAD)
    with TestClient(server.app) as c:
        yield c
    server.S.engine = None


def test_no_key_no_call(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    r = client.post("/api/live/start").json()
    assert r["on"] is False and "Gemini key" in r["say"]
    assert client.post("/api/live/token").status_code == 409


def test_a_call_starts_relays_and_ends(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    assert client.post("/api/live/start").json()["on"] is True
    assert client.get("/api/overlay").json()["live"] is True
    session = server.S.live.id
    assert client.post("/api/live/relay", json={"session": "nope"}).json() == {"commands": [{"type": "close"}], "closed": True}
    assert client.post("/api/live/relay", json={"session": session}).json()["closed"] is False
    assert client.get("/call").status_code == 200 and "Hang up" in client.get("/call").text
    client.post("/api/live/end")
    assert server.S.live is None and client.get("/api/overlay").json()["live"] is False
