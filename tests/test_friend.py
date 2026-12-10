"""The call's companion memory, its greeting, and the continuous-listening mode on Ctrl+Windows."""
import asyncio
from datetime import datetime, timedelta

from jarvis import friend, livecall
from jarvis.friend import Friend


def test_remember_keeps_short_clean_facts_and_skips_repeats(tmp_path):
    c = Friend(tmp_path / "companion.json")
    assert c.remember("  Is learning\nguitar  ")
    assert c.facts() == ["Is learning guitar"]
    assert not c.remember("is learning GUITAR")            # already known, whatever the case
    assert not c.remember("ok") and not c.remember("")     # too small to be a fact
    for i in range(60):
        c.remember(f"Fact number {i} about the user")
    facts = c.facts()
    assert len(facts) == friend.FACTS_MAX and facts[-1] == "Fact number 59 about the user"
    assert c.remember("x" * 500) and len(c.facts()[-1]) == friend.FACT_MAX


def test_a_conversation_is_folded_in_and_an_empty_call_changes_nothing(tmp_path):
    c = Friend(tmp_path / "companion.json")
    c.end_call([])                                         # nobody said anything
    assert c.context_lines() == [] and not (tmp_path / "companion.json").exists()
    at = datetime(2026, 12, 8, 20, 0)
    c.end_call([("you", "I have an interview on Friday"), ("voice", "Good luck, you'll do great")], now=at)
    lines = c.context_lines(now=at + timedelta(days=2))
    assert any("2 days ago" in x for x in lines)
    assert any("they: I have an interview on Friday" in x for x in lines)
    assert any("you: Good luck" in x for x in lines)
    assert c._load()["calls"] == 1


def test_the_greeting_is_a_friends_and_uses_the_clock_and_the_memory(tmp_path):
    c = Friend(tmp_path / "companion.json")
    evening = datetime(2026, 12, 10, 19, 30)               # a Thursday
    first = c.greeting(now=evening)
    assert "evening on Thursday" in first and "first time" in first and "how their day is going" in first
    assert "assistant" in first                            # told not to sound like one
    c.remember("Has an interview on Friday")
    c.end_call([("you", "nervous about Friday")], now=evening - timedelta(hours=26))
    again = c.greeting(now=evening)
    assert "yesterday" in again and "ask about that" in again
    assert "Has an interview" not in again                 # the facts go in the instructions, not the greeting


def test_the_memory_never_breaks_on_a_bad_file(tmp_path):
    f = tmp_path / "companion.json"
    f.write_text("not json at all", encoding="utf-8")
    c = Friend(f)
    assert c.facts() == [] and c.context_lines() == []
    f.write_text('{"facts": [1, "Likes tea", null], "recent": "x", "calls": "many"}', encoding="utf-8")
    assert c.facts() == ["Likes tea"] and c._load()["calls"] == 0
    c.forget()
    assert c.facts() == []


def test_the_voice_is_told_to_be_a_friend_and_to_remember(monkeypatch):
    monkeypatch.setattr(livecall, "FRIEND", True)
    monkeypatch.setattr(livecall, "MEMORY_LINES", ["What you remember about the user:", "- Is learning guitar"])
    setup = livecall.live_setup()
    rules = setup["systemInstruction"]["parts"][0]["text"]
    assert "Companion manner" in rules and "- Is learning guitar" in rules and "`remember` tool" in rules
    names = [d["name"] for d in setup["tools"][0]["functionDeclarations"]]
    assert names == ["delegate", "remember"]
    monkeypatch.setattr(livecall, "FRIEND", False)       # switched off: the old assistant, no memory tool
    off = livecall.live_setup()
    assert "Companion manner" not in off["systemInstruction"]["parts"][0]["text"]
    assert [d["name"] for d in off["tools"][0]["functionDeclarations"]] == ["delegate"]


def test_continuous_listening_is_a_separate_latch_from_the_talk_key(monkeypatch):
    monkeypatch.setattr(livecall, "TALK_HOLD", True)

    async def go():
        got = []
        call = livecall.LiveCall(lambda t: asyncio.sleep(0, result=""), lambda: None)
        call.on_remember = got.append
        assert call.muted and not call.open and call.state() == "idle"
        call.set_open(True)                                 # Ctrl+Windows: hands-free
        assert call.open and call.state() == "listening" and call.queue[-1] == {"type": "open", "on": True}
        call.set_muted(False)                               # Ctrl+Q held: unchanged, still works on top of it
        call.set_muted(True)                                # let go: the call stays open, so no "thinking" wait is faked
        assert call.state() == "listening" and call.released_at == 0.0
        call.set_open(False)
        assert call.state() == "idle" and call.queue[-1] == {"type": "open", "on": False}
        call.receive([{"type": "remember", "fact": "Likes tea"}, {"type": "remember", "fact": "  "}])
        assert got == ["Likes tea"]                         # blank ones never reach the memory
        call.receive([{"type": "heard", "text": "hello there"}, {"type": "spoke", "say": "hey, good to hear you"}])
        assert call.lines == [("you", "hello there"), ("voice", "hey, good to hear you")]
        call.close()
    asyncio.run(go())
