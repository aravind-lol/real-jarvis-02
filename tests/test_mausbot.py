"""The brain is a MausBot bot: the Bot API adapter (fake network only, httpx.MockTransport) and what Spidey hands it."""
import asyncio
import json

import httpx

from conftest import FakeBrain
from jarvis.conversation import SAY_BRAIN, Conversation
from jarvis.mausbot import MausBot, Reply, spoken_note
from jarvis.tools import Reminders, ToolBox

URL = "http://127.0.0.1:8800/hooks/api/bots/bot-1/messages"


def bot(handler) -> tuple[MausBot, list]:
    seen = []

    def record(request: httpx.Request):
        seen.append(request)
        return handler(request)
    return MausBot(URL, "bak_secret", httpx.AsyncClient(transport=httpx.MockTransport(record))), seen


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- the adapter
def test_ask_sends_the_message_with_the_key_and_reads_the_reply():
    m, seen = bot(lambda r: httpx.Response(200, json={"reply": "Hello, sir.", "thread": "t-9"}))
    reply = run(m.ask("hello", thread="t-9"))
    assert reply == Reply(text="Hello, sir.", state="done", thread="t-9")
    body = json.loads(seen[0].content)
    assert seen[0].method == "POST" and str(seen[0].url) == URL
    assert seen[0].headers["authorization"] == "Bearer bak_secret"
    assert body == {"message": "hello", "thread": "t-9", "wait": 50}


def test_spoken_requests_say_where_the_answer_goes():
    m, seen = bot(lambda r: httpx.Response(200, json={"reply": "Ok.", "thread": "t"}))
    run(m.ask("tell me a joke", spoken=True))
    assert json.loads(seen[0].content)["message"] == f"{spoken_note()}\ntell me a joke"


def test_working_and_approval_states_and_following_up():
    m, seen = bot(lambda r: httpx.Response(202, json={"thread": "t-1", "status": "working"}) if r.method == "POST"
                  else httpx.Response(200, json={"thread": "t-1", "status": "needs_approval"}))
    assert run(m.ask("research laptops")) == Reply(state="working", thread="t-1")
    assert run(m.follow("t-1")) == Reply(state="needs_approval", thread="t-1")
    assert seen[1].method == "GET" and seen[1].url.params["thread"] == "t-1"


def test_failures_are_named_not_raised():
    m, _ = bot(lambda r: httpx.Response(401, json={"error": "bad key"}))
    assert run(m.ask("hi")).state == "refused"
    m, _ = bot(lambda r: httpx.Response(500, text="oops"))
    assert run(m.ask("hi")).state == "error"

    def down(request):
        raise httpx.ConnectError("refused", request=request)
    m, _ = bot(down)
    assert run(m.ask("hi")).state == "offline" and m.status()["state"] == "offline"


def test_not_set_up_sends_nothing():
    seen = []
    m = MausBot("", "", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(r))))
    assert not m.configured and run(m.ask("hi")).state == "not_set_up" and seen == []
    assert not MausBot("ftp://x", "k").configured


def test_a_bad_thread_id_is_never_sent():
    m, seen = bot(lambda r: httpx.Response(200, json={"reply": "ok", "thread": "t"}))
    run(m.ask("hi", thread="../../etc"))
    assert "thread" not in json.loads(seen[0].content)
    assert run(m.follow("a b")).state == "error"


# ---------------------------------------------------------------- what Spidey hands the brain
def _conv(settings, brain, channel="local"):
    tools = ToolBox(settings, Reminders(settings.path.parent / "r.json"), launcher=lambda argv: None,
                    browser=lambda url: None)
    return Conversation(settings, brain, tools if channel == "local" else None, channel)


def say(conv, text):
    return run(_collect(conv, text))


async def _collect(conv, text):
    return " ".join([s async for s in conv.reply(text)])


def test_chat_goes_to_the_brain_in_one_thread(settings):
    brain = FakeBrain(["Doing well, thanks.", "It was Tuesday."])
    conv = _conv(settings, brain)
    assert say(conv, "how are you doing today") == "Doing well, thanks."
    assert say(conv, "and what day was it yesterday then") == "It was Tuesday."
    assert brain.calls == ["how are you doing today", "and what day was it yesterday then"]
    assert brain.threads == [None, "thread-1"]          # the second request continues the bot's thread
    assert conv.reply_kind == "chat"


def test_spidey_commands_never_reach_the_brain(settings):
    brain = FakeBrain()
    conv = _conv(settings, brain)
    assert say(conv, "what time is it")
    assert brain.calls == []


def test_brain_features_get_the_persons_own_words(settings):
    brain = FakeBrain(["On it."] * 4)
    conv = _conv(settings, brain)
    for text in ("research the best budget laptops", "think harder about my exam plan", "remember that my exam is on Friday",
                 "look up the iPhone 17 price"):
        say(conv, text)
    assert brain.calls == ["research the best budget laptops", "think harder about my exam plan",
                           "remember that my exam is on Friday", "look up the iPhone 17 price"]


def test_a_long_job_is_followed_and_said_when_done(settings):
    said = []

    class Slow(FakeBrain):
        async def follow(self, thread):
            return Reply(text="Here are the three best laptops.", thread=thread)

    async def go():
        conv = _conv(settings, Slow([Reply(state="working", thread="t-2")]))
        conv.say_later = said.append
        first = " ".join([s async for s in conv.reply("research the best budget laptops")])
        await asyncio.gather(*conv._learning)
        return first
    first = run(go())
    assert "come back to you" in first or "as soon as I have it" in first
    assert "MausBot" not in first
    assert said == ["Here are the three best laptops."]          # quick: just the answer


def _stuck(settings, follow_states=()):
    """A conversation whose MausBot thread t-1 is waiting for an OK (the 'hermes agent' case)."""
    states = list(follow_states)

    class Brain(FakeBrain):
        async def follow(self, thread):
            return states.pop(0) if states else Reply(state="needs_approval", thread=thread)
    brain = Brain([Reply(state="needs_approval", thread="t-1")])
    conv = _conv(settings, brain)
    return conv, brain


def test_a_thread_waiting_for_approval_never_blocks_the_next_request(settings):
    async def go():
        conv, brain = _stuck(settings)
        first = await _collect(conv, "can you tell me about hermes agent")
        brain.replies = [Reply(text="Hello, sir.", thread="t-2")]
        second = await _collect(conv, "how are you doing today")
        for t in list(conv._learning):
            t.cancel()
        return first, second, brain.threads, conv.thread
    first, second, threads, now = run(go())
    assert "your OK" in first and "“hermes agent”" in first
    assert second.startswith("Hello, sir.") and "still waiting for your OK" in second
    assert threads[1] is None and now == "t-2"            # the new request went to a fresh thread


def test_what_are_you_working_on_gets_the_truth(settings):
    async def go():
        conv, brain = _stuck(settings)
        await _collect(conv, "can you tell me about hermes agent")
        answer = await _collect(conv, "on what it is working")
        for t in list(conv._learning):
            t.cancel()
        return answer, brain.calls
    answer, calls = run(go())
    assert "“hermes agent”" in answer and "waiting for your OK" in answer
    assert calls == ["can you tell me about hermes agent"]   # answered here, not sent to MausBot


def test_ok_to_a_waiting_approval_brings_up_the_mausbot_window(settings):
    shown = []

    async def go():
        conv, brain = _stuck(settings)
        conv.show_brain = lambda: shown.append(1)
        await _collect(conv, "can you tell me about hermes agent")
        answer = await _collect(conv, "ok")
        for t in list(conv._learning):
            t.cancel()
        return answer, brain.calls
    answer, calls = run(go())
    assert shown == [1] and "Approve “hermes agent” there" in answer and calls == ["can you tell me about hermes agent"]


def test_an_approved_job_is_followed_to_its_answer(settings, monkeypatch):
    said = []

    async def no_wait(_):
        return None
    monkeypatch.setattr("jarvis.conversation.asyncio.sleep", no_wait)

    async def go():
        conv, _ = _stuck(settings, [Reply(state="needs_approval", thread="t-1"), Reply(state="working", thread="t-1"),
                                    Reply(text="Hermes is an agent framework.", thread="t-1")])
        conv.say_later = said.append
        await _collect(conv, "can you tell me about hermes agent")
        await asyncio.gather(*conv._learning)
        return conv.jobs
    assert run(go()) == {}
    assert said == ["Hermes is an agent framework."]          # approval was already said once


def test_voice_mode_fills_a_slow_answer_with_a_short_line(settings, monkeypatch):
    monkeypatch.setattr("jarvis.conversation.QUICK_S", 0.01)
    settings.update({"io_mode": "voice"})

    class Slow(FakeBrain):
        async def ask(self, text, thread=None, spoken=False):
            await asyncio.sleep(0.05)
            return await super().ask(text, thread, spoken)
    out = run(_collect(_conv(settings, Slow(["Fine, thanks."])), "how are you doing today"))
    first, rest = out.split(" ", 1)[0], out
    assert rest.endswith("Fine, thanks.") and not rest.startswith("Fine")


def test_why_there_is_no_answer_is_said(settings):
    for state in ("offline", "not_set_up", "needs_approval", "refused"):
        conv = _conv(settings, FakeBrain([Reply(state=state)]))
        assert say(conv, "how are you doing today") == SAY_BRAIN[state]


def test_voice_replies_stay_short_and_chat_mode_shows_all(settings):
    long = "One. Two. Three. Four. Five."
    settings.update({"io_mode": "voice"})
    assert say(_conv(settings, FakeBrain([long])), "how are you doing today") == "One. Two. Three."
    settings.update({"io_mode": "chat"})
    assert say(_conv(settings, FakeBrain([long])), "how are you doing today") == long


def test_a_new_conversation_starts_a_new_thread(settings):
    brain = FakeBrain(["Hi.", "Okay, fresh start. What do you need?", "Hello again."])
    conv = _conv(settings, brain)
    say(conv, "hello there friend")
    say(conv, "start a new conversation")
    say(conv, "hello there friend")
    assert brain.threads[-1] is None


def test_phone_callers_who_arent_the_owner_never_reach_the_brain(settings):
    conv = Conversation(settings, None, None, "phone")
    assert say(conv, "how are you doing today") == SAY_BRAIN["no_brain"]


# ---------------------------------------------------------------- a long-lived thread, kept warm
def test_the_thread_is_remembered_and_a_lost_one_is_replaced(settings):
    saved = []

    class Lost(FakeBrain):
        async def ask(self, text, thread=None, spoken=False):
            if thread == "gone":
                self.calls.append(text)
                return Reply(state="error")            # MausBot no longer has that thread
            return await super().ask(text, thread, spoken)
    brain = Lost(["Hello again."])
    conv = _conv(settings, brain)
    conv.on_thread = saved.append
    conv.thread = "gone"
    assert say(conv, "how are you doing today") == "Hello again."
    assert conv.thread == "thread-1" and saved[0] is None and saved[-1] == "thread-1"   # dropped the dead thread, kept the new one
    say(conv, "start a new conversation")
    assert conv.thread is None and saved[-1] is None


def test_a_call_wakes_an_idle_thread_before_the_first_request(settings):
    async def go():
        brain = FakeBrain(["ready", "Doing well."])
        conv = _conv(settings, brain)
        conv.warm_soon()                                 # no thread yet: wake one
        first = " ".join([s async for s in conv.reply("how are you doing today")])   # waits for the warm-up, same thread
        return brain, conv, first
    brain, conv, first = run(go())
    assert "ready" in brain.calls[0] and brain.calls[1] == "how are you doing today"
    assert brain.threads == [None, "thread-1"] and first == "Doing well."


def test_a_recently_used_thread_is_not_woken_again(settings):
    brain = FakeBrain(["Hi."])
    conv = _conv(settings, brain)
    say(conv, "how are you doing today")

    async def go():
        conv.warm_soon()
        await asyncio.sleep(0.05)
    run(go())
    assert len(brain.calls) == 1


def test_a_thread_still_busy_from_before_is_gone_round(settings):
    """After a restart Spidey may reuse a thread that's still waiting for an OK: MausBot says 'busy' at once."""
    async def go():
        brain = FakeBrain([Reply(state="needs_approval", thread="old"), Reply(text="Hello, sir.", thread="new")])
        conv = _conv(settings, brain)
        conv.thread = "old"
        out = await _collect(conv, "hi there")
        for t in list(conv._learning):
            t.cancel()
        return out, brain.threads, conv.thread, set(conv.jobs)
    out, threads, now, jobs = run(go())
    assert out == "Hello, sir." and threads == ["old", None] and now == "new" and jobs == {"old"}


# ---------------------------------------------------------------- Spidey coordinating the other bots
def test_team_comes_from_env_and_names_from_mausbots_list(tmp_path):
    from jarvis.mausbot import bot_names, team_from_env
    team = team_from_env({"MAUSBOT_TEAM": "Coach=http://127.0.0.1:8800/a|bak_k1;bad name!=x|y;Relay=http://h/b|bak_k2"})
    assert list(team) == ["Coach", "Relay"] and team["Relay"].url == "http://h/b" and team["Coach"].key == "bak_k1"
    f = tmp_path / "bots.json"
    f.write_text(json.dumps([{"name": "Coach"}, {"name": "Jarvis"}, {"id": 3}, {"name": "<script>"}]), encoding="utf-8")
    assert bot_names(f) == ["Coach", "Jarvis"] and bot_names(tmp_path / "missing.json") == []


def _team_conv(settings, members, names=("Coach", "Relay", "Jarvis")):
    conv = _conv(settings, FakeBrain(["Jarvis here."]))
    conv.team, conv.team_names = members, list(names)
    events = []
    conv.notify = events.append
    return conv, events


def test_ask_a_bot_by_name_goes_to_that_bot(settings):
    coach = FakeBrain(["Acme brief is ready: three likely questions."])
    conv, _ = _team_conv(settings, {"Coach": coach})
    assert say(conv, "ask Coach to prep me for the Acme interview") == "Coach says: Acme brief is ready: three likely questions."
    assert coach.calls == ["prep me for the Acme interview"] and conv.brain.calls == []
    assert say(conv, "Coach, what about Globex?") .startswith("Coach says:") and coach.calls[-1] == "what about Globex?"


def test_a_bot_not_connected_yet_is_handled_by_jarvis_and_said_so(settings):
    conv, _ = _team_conv(settings, {})
    out = say(conv, "tell Relay to check new replies")
    assert out.startswith("Relay isn't connected to me yet, sir, so I took it myself.") and "Jarvis here." in out
    assert "check new replies" in conv.brain.calls[0] and "Relay" in conv.brain.calls[0]


def test_team_status_and_live_job_updates(settings, monkeypatch):
    said = []

    async def no_wait(_):
        return None
    monkeypatch.setattr("jarvis.conversation.asyncio.sleep", no_wait)

    gate = asyncio.Event()

    class Slow(FakeBrain):
        async def follow(self, thread):
            await gate.wait()                         # still working until the test has looked at the status
            return Reply(text="Two new replies, one needs an answer.", thread=thread)

    async def go():
        relay = Slow([Reply(state="working", thread="r-1")])
        conv, events = _team_conv(settings, {"Relay": relay})
        conv.say_later = said.append
        first = await _collect(conv, "ask Relay to check new replies")
        status = conv._jobs_status()
        gate.set()
        await asyncio.gather(*conv._learning)
        idle = await _collect(conv, "what's the team working on")
        return first, status, idle, events
    first, status, idle, events = run(go())
    assert first == "I've handed that to Relay, sir. I'll tell you when it's done."
    assert status.startswith("Relay is on “new replies”") and "still in progress" in status
    assert said == ["Relay is done with “new replies”, sir. Two new replies, one needs an answer."]
    assert idle.startswith("Nothing's running right now, sir.") and "Jarvis, Relay" in idle
    assert events[0]["jobs"] == [{"bot": "Relay", "topic": "new replies", "state": "working", "seconds": 0}]
    assert events[-1]["jobs"] == []


# ---------------------------------------------------------------- straight to MausBot, like its own app
def test_brain_direct_sends_everything_to_mausbot(settings):
    settings.update({"brain_direct": True, "io_mode": "chat"})
    brain = FakeBrain(["It's 3 pm, sir.", "Opening it now, sir."])
    conv = _conv(settings, brain)
    assert say(conv, "what time is it") == "It's 3 pm, sir."
    assert say(conv, "open notepad") == "Opening it now, sir."
    assert brain.calls == ["what time is it", "open notepad"]      # Spidey's own rules no longer answer first


def test_brain_direct_still_starts_and_ends_calls_here(settings):
    settings.update({"brain_direct": True, "io_mode": "chat"})
    calls = []

    async def live(on):
        calls.append(on)
        return "Calling." if on else "Okay, call ended."
    brain = FakeBrain()
    conv = _conv(settings, brain)
    conv.live_call = live
    assert say(conv, "start a call") == "Calling." and say(conv, "hang up") == "Okay, call ended."
    assert calls == [True, False] and brain.calls == []


def test_spidey_voice_call_is_the_default():
    from jarvis import config
    d = config.SHIPPED_DEFAULTS
    assert d["live_via"] == "spidey" and d["voice_live"] is True and d["brain_direct"] is True
    assert d["call_keys"] is True and d["listen_hotkey"] == "ctrl+alt+j"


def _keys():
    from jarvis.hotkey import CallKeys
    seen = []
    k = CallKeys(lambda down: seen.append(("talk", down)), lambda: seen.append(("toggle",)), held=None)
    k._fire = lambda fn, *a: fn(*a)                       # run at once instead of on a thread
    return k, seen


DOWN, UP = 0x0100, 0x0101


def test_ctrl_q_held_is_push_to_talk():
    k, seen = _keys()
    eaten = [k._on_key(m, v) for m, v in [(DOWN, 0xA2), (DOWN, 0x51), (DOWN, 0x51), (DOWN, 0x51), (UP, 0x51), (UP, 0xA2)]]
    assert seen == [("talk", True), ("talk", False)]       # auto-repeat of Q doesn't fire again
    assert eaten == [False, True, True, True, True, False]  # Ctrl passes; the call's Q never reaches the app (Ctrl+Q quits many)
    k, seen = _keys()
    for msg, vk in [(DOWN, 0xA2), (DOWN, 0x51), (UP, 0xA2), (UP, 0x51)]:
        k._on_key(msg, vk)                                # letting go of Ctrl first also ends it, once
    assert seen == [("talk", True), ("talk", False)]
    k, seen = _keys()
    assert [k._on_key(m, v) for m, v in [(DOWN, 0x51), (UP, 0x51)]] == [False, False]
    assert seen == []                                     # plain Q is just typing


def test_ctrl_then_windows_toggles_and_start_never_sees_it():
    k, seen = _keys()
    eaten = [k._on_key(m, v) for m, v in [(DOWN, 0xA2), (DOWN, 0x5B), (DOWN, 0x5B), (UP, 0x5B), (UP, 0xA2)]]
    assert seen == [("toggle",)]
    assert eaten == [False, True, True, True, False]       # Ctrl passes; the Windows key never reaches Windows
    k, seen = _keys()
    eaten = [k._on_key(m, v) for m, v in [(DOWN, 0x5B), (DOWN, 0xA2), (UP, 0xA2), (UP, 0x5B)]]
    assert seen == [] and eaten == [False] * 4              # Windows first: left to Windows
    k, seen = _keys()
    eaten = [k._on_key(m, v) for m, v in [(DOWN, 0xA2), (DOWN, 0x5B), (DOWN, 0x44), (UP, 0x44), (UP, 0x5B), (UP, 0xA2)]]
    assert seen == []                                       # Ctrl+Windows+D: not the toggle, and D isn't typed as Ctrl+D
    assert eaten == [False, True, True, True, True, False]
    k, seen = _keys()
    assert [k._on_key(m, v) for m, v in [(DOWN, 0x5B), (UP, 0x5B)]] == [False, False]   # plain Windows key: untouched


def test_call_keys_drive_mausbots_mute(monkeypatch):
    import asyncio
    from jarvis import server
    pressed, events = [], []
    monkeypatch.setattr(server, "_mausbot_call_script",
                        lambda action, bot="": pressed.append(action) or {"on_call": True, "muted": action == "mute"})
    monkeypatch.setattr(server.S, "engine", type("E", (), {"emit": lambda self, e: events.append(e)})(), raising=False)
    monkeypatch.setattr(server.S, "mb_call_on", True, raising=False)

    async def go():
        server.S.loop = asyncio.get_running_loop()
        server._on_call_talk(True)
        await asyncio.sleep(0.2)
        server._on_call_talk(False)
        await asyncio.sleep(0.2)
        server._on_call_toggle()
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert pressed == ["unmute", "mute", "mutetoggle"]
    assert [e.get("muted") for e in events] == [False, True, False]


def test_call_feed_reads_mausbots_call(tmp_path):
    import json, sqlite3
    from jarvis.mausbot_feed import CallFeed, classify
    T = "thread-j"
    rows = [
        (T, "user", "text", "what's the weather", json.dumps({"via": "call", "callId": "c1"})),
        ("other", "bot", "text", "not this chat", "{}"),
        (T, "bot", "activity", "", json.dumps({"tool": {"spoken": "checking the weather"}})),
        (T, "bot", "text", "Sunny, sir, 24 degrees.", "{}"),
        (T, "bot", "call", "Call with Jarvis 0:30", json.dumps({"call": {"callId": "c1"}})),
        (T, "bot", "text", "a later chat reply, after the call", "{}"),
    ]
    got = [(e.kind, e.text) for e in classify(rows, T, on_call=False)]
    assert got == [("heard", "what's the weather"), ("step", "checking the weather"),
                   ("reply", "Sunny, sir, 24 degrees."), ("ended", "Call with Jarvis 0:30")]
    assert classify([(T, "bot", "text", "plain chat", "{}")], T, on_call=False) == []   # no call: no captions

    db = tmp_path / "messages.db"
    con = sqlite3.connect(db)
    con.execute("create table messages (thread_id, id, at, role, kind, text, json, search_text)")
    con.execute("insert into messages values (?,?,?,?,?,?,?,?)", (T, "old", 0, "user", "text", "old call", json.dumps({"via": "call"}), ""))
    con.commit()
    (tmp_path / "bots.json").write_text(json.dumps([{"name": "Jarvis", "threadId": T}]), encoding="utf-8")
    feed = CallFeed("Jarvis", db, tmp_path / "bots.json")
    assert feed.poll(False) == []                       # starts from now: the old call isn't replayed
    con.execute("insert into messages values (?,?,?,?,?,?,?,?)", (T, "new", 1, "user", "text", "hello", json.dumps({"via": "call"}), ""))
    con.commit()
    assert [(e.kind, e.text) for e in feed.poll(False)] == [("heard", "hello")]
    feed.close(); con.close()


def test_call_keys_only_during_a_call_and_never_eat_the_kill_chord():
    from jarvis.hotkey import CallKeys
    seen, on = [], [False]
    k = CallKeys(lambda d: seen.append(("talk", d)), lambda: seen.append(("toggle",)), lambda: on[0], held=None)
    k._fire = lambda fn, *a: fn(*a)
    ev = [(DOWN, 0xA2), (DOWN, 0x51), (UP, 0x51), (DOWN, 0x5B), (UP, 0x5B), (UP, 0xA2)]
    assert [k._on_key(m, v) for m, v in ev] == [False] * 6 and seen == []   # no call: every key is left alone
    on[0] = True
    eaten = [k._on_key(m, v) for m, v in [(DOWN, 0xA2), (DOWN, 0x5B), (DOWN, 0xA4), (DOWN, 0x08), (UP, 0x08),
                                          (UP, 0xA4), (UP, 0x5B), (UP, 0xA2)]]
    assert eaten[2:6] == [False] * 4                       # Alt and Backspace (the kill chord) always pass


def test_lost_ctrl_key_up_is_recovered():
    from jarvis.hotkey import CallKeys
    seen, phys = [], {0x11: False, 0x5B: False, 0x5C: False, 0x10: False, 0x12: False}
    k = CallKeys(lambda d: seen.append(("talk", d)), lambda: seen.append(("toggle",)), held=lambda vk: phys.get(vk, False))
    k._fire = lambda fn, *a: fn(*a)
    k._on_key(DOWN, 0xA2)                                  # Ctrl down ... its key-up goes to the secure desktop
    assert k._on_key(DOWN, 0x5B) is False                  # a plain Windows press later isn't swallowed (Start opens)
    k._on_key(UP, 0x5B)
    k._on_key(DOWN, 0x51)
    assert seen == []                                      # and plain Q isn't push-to-talk


def test_mausbot_call_lifecycle(monkeypatch):
    import asyncio
    import threading
    from jarvis import server
    from jarvis.mausbot_feed import CallEvent

    class Eng:
        def __init__(self):
            self.events, self.say_hook = [], None
        def emit(self, e): self.events.append(e)
        def stop_listening(self): pass

    class Gate:
        killed = threading.Event()

    replies, pressed = [], []
    monkeypatch.setattr(server, "_mausbot_call_script", lambda a, bot="": pressed.append(a) or replies.pop(0))
    for k, v in {"engine": Eng(), "gate": Gate(), "live": None, "mb_call_on": False, "mb_muted": False,
                 "mb_call_pending": False, "mb_call_watch": None, "mausbot_app": None}.items():
        monkeypatch.setattr(server.S, k, v, raising=False)

    async def go():
        server.S.loop = asyncio.get_running_loop()
        # the helper itself failed: unknown, so counted as on (the next press hangs up)
        replies.append({"on_call": False, "error": "MausBot's window didn't answer in time"})
        await server._mausbot_call(True)
        assert server.S.mb_call_on is True
        server.S.mb_call_watch.cancel()
        # a failed check while on doesn't end it; MausBot really saying "no call" does, after the hang-up
        replies.append({"on_call": False, "running": True, "muted": False})
        assert await server._mausbot_call(False) == "Call ended, sir."
        assert server.S.mb_call_on is False
        # no call button: that one really is off
        replies.append({"on_call": False, "running": True, "error": "no 'Live call with Jarvis' button: open the Jarvis chat"})
        await server._mausbot_call(True)
        assert server.S.mb_call_on is False
        # MausBot running with no window to press anything in: not a call, and the call keys stay out of the way
        replies.append({"on_call": False, "running": True, "error": "MausBot isn't running"})
        await server._mausbot_call(True)
        assert server.S.mb_call_on is False and server._call_keys_active() is False
        # the button really was pressed but the call hadn't shown yet: counted as on, so the next press hangs up
        replies.append({"on_call": False, "running": True, "error": "pressed the call button but no call came up within 20 s"})
        await server._mausbot_call(True)
        assert server.S.mb_call_on is True
        server.S.mb_call_watch.cancel()
        replies.append({"on_call": False, "running": True})
        await server._mausbot_call(False)
        assert server.S.mb_call_on is False
        # kill switch: no new call, no key presses
        server.S.gate.killed.set()
        assert "kill switch" in await server._mausbot_call(True)
        server.S.mb_call_on = True
        assert server._call_keys_active() is False
        server.S.gate.killed.clear()
        # the call record ends it and the window goes back
        replies.append({"on_call": False, "running": True})
        server._on_call_event(CallEvent("ended"))
        await asyncio.sleep(0.1)
        assert server.S.mb_call_on is False and server.S.engine.say_hook is None
    asyncio.run(go())
    assert pressed == ["start", "end", "start", "start", "start", "end", "state"]


def test_english_only_by_default_and_the_bot_follows_the_call():
    from jarvis import config, livecall, mausbot
    assert config.SHIPPED_DEFAULTS["english_only"] is True
    setup = livecall.live_setup()
    assert setup["generationConfig"]["speechConfig"]["languageCode"] == "en-US"
    assert "English only" in setup["systemInstruction"]["parts"][0]["text"]
    assert "English only" in mausbot.spoken_note()
    call = livecall.LiveCall.__new__(livecall.LiveCall)      # state() needs no running call
    call.closed, call.voice_speaking, call.jobs, call.muted = False, False, 0, False
    assert call.state() == "listening"
    call.jobs = 1
    assert call.state() == "thinking"
    call.voice_speaking = True
    assert call.state() == "speaking"
    call.voice_speaking, call.jobs, call.muted = False, 0, True
    assert call.state() == "idle"


def test_hold_to_talk_is_the_default_and_the_call_follows_the_key(monkeypatch):
    import asyncio
    from jarvis import config, livecall
    assert config.SHIPPED_DEFAULTS["call_talk"] == "hold"
    # hold: Gemini's own voice detection is off, so a turn is exactly "key down ... key up"
    monkeypatch.setattr(livecall, "TALK_HOLD", True)
    cfg = livecall.live_setup()["realtimeInputConfig"]["automaticActivityDetection"]
    assert cfg == {"disabled": True}
    assert "realtimeInputConfig.automaticActivityDetection" in livecall.field_mask(livecall.live_setup())
    async def go():
        call = livecall.LiveCall(lambda t: asyncio.sleep(0, result=""), lambda: None)
        assert call.muted is True and call.state() == "idle"          # the call opens listening to nobody
        call.set_muted(False)                                         # key down
        assert call.state() == "listening" and call.queue[-1] == {"type": "mute", "on": False}
        call.set_muted(True)                                          # key up: the answer is on its way
        assert call.state() == "thinking" and call.queue[-1] == {"type": "mute", "on": True}
        call.voice_speaking = True
        assert call.state() == "speaking"
        call.close()
    asyncio.run(go())
    monkeypatch.setattr(livecall, "TALK_HOLD", False)                  # open mic: the old hands-free call
    assert "realtimeInputConfig" not in livecall.live_setup()


def test_personality_presets_shape_the_voice_and_the_brain(monkeypatch):
    from jarvis import config, livecall, mausbot, persona
    d = config.SHIPPED_DEFAULTS
    assert d["persona"] == "butler" and d["live_voice"] == "Charon" and d["reply_length"] == "short"
    s = {"persona": "butler"}
    assert any("butler" in x for x in persona.voice_lines(s)) and any('"sir"' in x for x in persona.voice_lines(s))
    s = {"persona": "chief", "reply_length": "detailed", "address_as": "boss", "persona_notes": "Call my\nmum Maya.\x00"}
    lines = persona.voice_lines(s)
    assert any("chief of staff" in x for x in lines) and any('"boss"' in x for x in lines)
    assert any("fuller answers" in x for x in lines) and any("Call my mum Maya." in x for x in lines)
    assert "\n" not in "".join(l for l in lines if "own notes" in l).split("notes on how")[1]
    assert persona.address({"persona": "friend"}) == "" and persona.address({"address_as": "x1"}) == "sir"   # junk falls back
    assert persona.voice_name({"live_voice": "Nope"}) == "Charon" and persona.voice_name({"persona": "spark"}) == "Zephyr"
    # what the voice is told and which voice it uses
    monkeypatch.setattr(livecall, "PERSONA", persona.voice_lines(s))
    monkeypatch.setattr(livecall, "VOICE", "Puck")
    setup = livecall.live_setup()
    text = setup["systemInstruction"]["parts"][0]["text"]
    assert "chief of staff" in text and "Keep replies short" not in text
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"
    monkeypatch.setattr(mausbot, "STYLE", persona.brain_hint(s))
    assert "brisk and precise" in mausbot.spoken_note() and mausbot.spoken_note().endswith("]")
    assert set(persona.catalogue()) == {"personas", "voices", "lengths"}

