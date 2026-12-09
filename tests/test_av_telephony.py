"""Regression tests from end-to-end QA of phone calls (noise hallucinations, reply failure, barge-in memory), and
callers who aren't the owner never reaching the brain."""
import asyncio

from conftest import EnergyVAD, FakeBrain, FakeSTT, FakeTTS, tone
from jarvis.telephony.base import CallState
from jarvis.telephony.manager import TelephonyManager


def _mgr(settings, brain, stt):
    events = []
    return TelephonyManager(settings, brain, stt, FakeTTS(), EnergyVAD, events.append), events


async def _answered(mgr):
    call = mgr.simulate_incoming("Tester")
    for _ in range(40):
        await asyncio.sleep(0.05)
        rt = mgr.calls.get(call["id"])
        if rt and rt.call.state == CallState.ACTIVE and rt.call.transcript:
            return call["id"], rt
    raise AssertionError("call was not answered")


def test_line_noise_hallucination_is_not_answered(settings):
    async def go():
        mgr, _ = _mgr(settings, FakeBrain(["You're welcome!"]), FakeSTT(["Thank you.", "Vavi, " * 10]))
        await mgr.start()
        cid, rt = await _answered(mgr)
        mgr.simulate_audio(cid, tone(0.5))
        await asyncio.sleep(0.3)
        mgr.simulate_audio(cid, tone(0.5))
        await asyncio.sleep(0.3)
        roles = [t["role"] for t in rt.call.transcript]
        await mgr.stop()
        return roles

    assert asyncio.run(go()) == ["jarvis"]  # only the greeting


def test_reply_failure_on_call_speaks_an_apology(settings):
    async def broken(text):
        raise ConnectionError("MausBot is not running")
        yield  # pragma: no cover

    async def go():
        mgr, events = _mgr(settings, FakeBrain(), FakeSTT())
        await mgr.start()
        cid, rt = await _answered(mgr)
        rt.conversation.reply = broken
        await mgr.caller_said(cid, "are you there?")
        await asyncio.sleep(0.3)
        said = [t["text"] for t in rt.call.transcript if t["role"] == "jarvis"]
        await mgr.stop()
        return said, events

    said, events = asyncio.run(go())
    assert "trouble" in said[-1]
    assert any(e.get("type") == "error" and "Call reply failed" in e["message"] for e in events)


def test_call_barge_in_remembers_only_what_the_caller_heard(settings):
    long_reply = " ".join(f"Sentence number {i}." for i in range(6))

    async def go():
        mgr, _ = _mgr(settings, FakeBrain(), FakeSTT(["stop for a second"]))
        await mgr.start()
        cid, rt = await _answered(mgr)
        rt.conversation.brain = FakeBrain([long_reply, "Okay."])   # as on an owner's call
        rt.conversation.settings.update({"io_mode": "chat"})        # all six sentences, not the voice cap
        await asyncio.sleep(0.6)  # greeting done
        await mgr.caller_said(cid, "tell me a long story")
        await asyncio.sleep(0.15)          # ~2 of 6 sentences (0.1 s each) have started playing
        mgr.simulate_audio(cid, tone(0.4))  # caller talks over JARVIS
        await asyncio.sleep(0.3)
        hist = [m["content"] for m in rt.conversation.history if m["role"] == "assistant"]
        await mgr.stop()
        return hist

    hist = asyncio.run(go())
    cut = [h for h in hist if h.endswith("—")]
    assert cut, hist
    assert cut[0].startswith("Sentence number 0.") and "Sentence number 5." not in cut[0]


def test_a_caller_who_isnt_the_owner_never_reaches_the_brain(settings):
    from jarvis.conversation import SAY_BRAIN

    async def go():
        brain = FakeBrain()
        mgr, _ = _mgr(settings, brain, FakeSTT())
        await mgr.start()
        cid, rt = await _answered(mgr)
        await mgr.caller_said(cid, "what's open on the laptop right now?")
        await asyncio.sleep(0.3)
        said = [t["text"] for t in rt.call.transcript if t["role"] == "jarvis"]
        await mgr.stop()
        return said, brain.calls

    said, calls = asyncio.run(go())
    assert said[-1] == SAY_BRAIN["no_brain"] and calls == []


def test_inbound_call_during_emergency_lock_is_rejected_with_reason(settings):
    async def go():
        mgr, events = _mgr(settings, FakeBrain(), FakeSTT())
        await mgr.start()
        await mgr.emergency_stop()
        mgr.simulate_incoming("Tester")
        await asyncio.sleep(0.2)
        recent = mgr.status()["recent_calls"]
        await mgr.stop()
        return mgr.calls, recent

    calls, recent = asyncio.run(go())
    assert not calls
    assert recent[-1]["state"] == "ended" and "emergency stop" in recent[-1]["error"]
