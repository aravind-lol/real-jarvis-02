"""The brain is a MausBot bot: the Bot API adapter (fake network only, httpx.MockTransport) and what Spidey hands it."""
import asyncio
import json

import httpx

from conftest import FakeBrain
from jarvis.conversation import SAY_BRAIN, Conversation
from jarvis.mausbot import SPOKEN, MausBot, Reply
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
    assert json.loads(seen[0].content)["message"] == f"{SPOKEN}\ntell me a joke"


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
    assert run(go()) == SAY_BRAIN["working"]
    assert said == ["Here are the three best laptops."]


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
