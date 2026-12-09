"""27 Oct: the assistant is Spidey now, and it reacts to every turn: a mood at once (spidey acts it out), then a meme
for the moment in a panel beside spidey: a plain reaction picture for the mood, picked on the laptop. Nothing here
touches the network, and nothing goes to the brain."""
import asyncio
import io

import httpx
import pytest
from PIL import Image

from conftest import FakeBrain
from jarvis import memes
from jarvis.board import STORE
from jarvis.conversation import Conversation, route_all
from jarvis.engine import find_wake_word
from jarvis.tools import Reminders, ToolBox


def _png(w=600, h=400):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (90, 120, 200)).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("rate, mood, turn, shown", [
    ("always", "happy", 1, True), ("strong", "happy", 3, False), ("strong", "laughing", 1, True),
    ("sometimes", "happy", 1, False), ("sometimes", "happy", 2, False), ("sometimes", "happy", 3, True),
    ("sometimes", "sad", 1, True),
])
def test_how_often(rate, mood, turn, shown):
    assert memes.should_show(rate, mood, turn) is shown


@pytest.mark.parametrize("said, mood", [
    ("lol i fell asleep in class", "laughing"), ("I got the internship!! i did it", "proud"),
    ("i got selected for the internship!! No way, that's huge!", "proud"),     # seen live: was "surprised"
    ("my exam is tomorrow and i'm nervous", "scared"), ("ugh this is so annoying", "annoyed"),
    ("i'm so tired today", "tired"), ("open youtube", "happy"), ("why is the sky blue", "thinking"),
])
def test_guess_mood(said, mood):
    assert memes.guess_mood(said) == mood


def test_fallback_is_a_plain_reaction_picture():
    import random
    for mood in memes.MOODS:
        p = memes.fallback_pick(mood, random.Random(1))
        assert memes.TEMPLATES[p["t"]][1] == "tb" and not any(p["c"])


@pytest.mark.parametrize("layout", ["tb", "right2", "left3", "left4"])
def test_render_every_layout(layout):
    caps = ["A caption that is long enough to wrap onto two lines", "Short"] + ["Row"] * 2
    im = Image.open(io.BytesIO(memes.render(_png(1200, 900), layout, caps[:memes.SLOTS[layout]])))
    assert max(im.size) == memes.OUT_MAX and im.format == "PNG"


def test_template_addresses():
    assert memes.allowed_template_url("https://i.imgflip.com/30b1gx.jpg")
    for bad in ("http://i.imgflip.com/30b1gx.jpg", "https://i.imgflip.com.evil.com/a.jpg", "https://evil.com/a.jpg",
                "https://i.imgflip.com/../x.svg", "https://i.imgflip.com/a.svg"):
        assert not memes.allowed_template_url(bad)


def test_maker_downloads_once_and_only_pictures(tmp_path):
    asked = []

    def handler(req):
        asked.append(str(req.url))
        if req.url.host == "api.imgflip.com":
            return httpx.Response(200, json={"data": {"memes": [
                {"id": "181913649", "url": "https://i.imgflip.com/30b1gx.jpg"},
                {"id": "5496396", "url": "https://evil.example/x.jpg"},                 # not Imgflip's picture server
                {"id": "55311130", "url": "https://i.imgflip.com/wxica.jpg"}]}})
        if req.url.path == "/wxica.jpg":
            return httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})
        return httpx.Response(200, content=_png(), headers={"content-type": "image/jpeg"})
    m = memes.MemeMaker(tmp_path, httpx.Client(transport=httpx.MockTransport(handler)))
    png = m.make({"t": "drake", "mood": "smug", "c": ["Coffee", "Tea"]})
    assert Image.open(io.BytesIO(png)).size[0] <= memes.OUT_MAX
    m.make({"t": "drake", "mood": "smug", "c": ["again", ""]})
    assert len(asked) == 2                                       # the list and the picture, once each
    with pytest.raises(LookupError):
        m.picture("leo_cheers")                                  # its address wasn't Imgflip's: never fetched
    with pytest.raises(ValueError):
        m.picture("this_is_fine")                                # not a picture: not kept
    assert not list(tmp_path.glob("55311130.*"))


@pytest.mark.parametrize("heard, woke", [("hey spidey open youtube", True), ("Spidy, what time is it", True),
                                         ("okay speedy play lofi", True), ("there's a spider in my room", False),
                                         ("something spicy for dinner", False)])
def test_spidey_wake_word(heard, woke):
    assert find_wake_word(heard, "spidey")[0] is woke


@pytest.mark.parametrize("text, on", [("stop the memes", False), ("no more memes", False), ("turn off memes", False),
                                      ("memes on", True), ("show memes again", True), ("turn the memes back on", True)])
def test_meme_switch_routes(settings, text, on):
    assert route_all(text, settings) == [("set_memes", {"on": on})]


# ---------- every turn gets a mood and a meme ----------
class FakeMaker:
    def __init__(self):
        self.made = []

    def make(self, pick):
        self.made.append(pick)
        return _png(60, 40)


def _conv(settings, brain, channel="local", rate="always"):
    settings.update({"meme_rate": rate})
    tools = ToolBox(settings, Reminders(settings.path.parent / "r.json"))
    tools.memes = FakeMaker()
    conv = Conversation(settings, brain, tools, channel)
    events = []
    conv.notify = events.append
    return conv, events


def _turn(conv, text):
    async def go():
        said = [s async for s in conv.reply(text)]
        await asyncio.gather(*list(conv._learning))        # the meme is made in the background
        return said
    return asyncio.run(go())


def test_a_command_gets_a_mood_then_a_meme(settings):
    brain = FakeBrain()
    conv, events = _conv(settings, brain)
    _turn(conv, "remind me in 10 minutes to drink water")
    assert [e["type"] for e in events] == ["mood", "meme"] and STORE.get(events[-1]["id"]) is not None
    assert brain.calls == []                               # a meme never asks the brain


def test_without_the_cloud_a_reaction_picture_for_the_mood(settings):
    conv, events = _conv(settings, FakeBrain())
    _turn(conv, "remind me in 10 minutes to drink water")
    assert events[-1]["type"] == "meme" and conv.tools.memes.made[-1]["c"] == ["", ""]


def test_no_memes_when_off_on_calls_or_typing(settings):
    settings.update({"memes": False})
    conv, events = _conv(settings, FakeBrain())
    _turn(conv, "remind me in 10 minutes to drink water")
    assert [e["type"] for e in events] == ["mood"] and not conv.brain.calls     # spidey still acts it out; no meme
    assert "no more memes" in " ".join(_turn(conv, "stop the memes")).lower() or settings.get("memes") is False
    settings.update({"memes": True})
    conv, events = _conv(settings, FakeBrain(), channel="phone")
    _turn(conv, "hello there friend")
    assert not [e for e in events if e["type"] in ("mood", "meme")]
    conv, events = _conv(settings, FakeBrain())
    conv.typing = {"hwnd": None, "where": "Notepad", "at": 0, "n": 0}
    brain = conv.brain
    try:
        _turn(conv, "my secret diary entry")
    except Exception:
        pass
    assert not brain.calls and not [e for e in events if e["type"] in ("mood", "meme")]


def test_switch_memes_off_and_on(settings):
    conv, events = _conv(settings, FakeBrain())
    _turn(conv, "stop the memes")
    assert settings.get("memes") is False and {"type": "memes", "on": False} in events
    _turn(conv, "memes on")
    assert settings.get("memes") is True
