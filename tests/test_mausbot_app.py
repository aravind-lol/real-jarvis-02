"""The MausBot app launcher: starts MausBot hidden when Spidey starts, never twice, and says clearly why not."""
import asyncio
import threading

import pytest

from jarvis import mausbot_app
from jarvis.mausbot import MausBot
from jarvis.mausbot_app import HIDDEN_ARG, MausBotApp

URL = "http://127.0.0.1:8800/hooks/api/bots/x/messages"


class World:
    """A fake computer: whether MausBot's port answers, whether its process runs, and a clock that sleep() moves."""
    def __init__(self, up=False, running=False, comes_up_after=None):
        self.up, self.is_running, self.comes_up_after = up, running, comes_up_after
        self.launched, self.t = [], 0.0

    def launch(self, args):
        self.launched.append(args)
        self.is_running = True

    def probe(self, host, port):
        if self.comes_up_after is not None and self.launched and self.t >= self.comes_up_after:
            self.up = True
        return self.up

    def sleep(self, s):
        self.t += s


def make(tmp_path, world, url=URL, env=None, exe=True):
    app_exe = tmp_path / "Jarvis.exe"
    if exe:
        app_exe.write_bytes(b"")
    e = {"MAUSBOT_API_URL": url, "MAUSBOT_APP_PATH": str(app_exe), **(env or {})}
    seen = []
    app = MausBotApp(log_file=tmp_path / "mausbot-launch.log", on_change=lambda s, d: seen.append(s), env=e,
                     launch=world.launch, probe=world.probe, running=lambda folder: world.is_running,
                     clock=lambda: world.t, sleep=world.sleep)
    return app, seen


def test_already_up_is_left_alone(tmp_path):
    w = World(up=True)
    app, seen = make(tmp_path, w)
    assert app.ensure() == "ready" and w.launched == [] and seen == ["ready"]


def test_not_running_is_started_hidden_and_waited_for(tmp_path):
    w = World(comes_up_after=12)
    app, seen = make(tmp_path, w)
    assert app.ensure() == "ready"
    assert w.launched == [[str(tmp_path / "Jarvis.exe"), HIDDEN_ARG]]
    assert seen[0] == "starting" and seen[-1] == "ready"
    log = (tmp_path / "mausbot-launch.log").read_text(encoding="utf-8")
    assert "[starting]" in log and "[ready]" in log and "after 12s" in log


def test_running_but_not_yet_open_is_not_launched_again(tmp_path):
    w = World(running=True)
    w.comes_up_after = 0
    w.launched = ["someone else"]          # its port opens a moment later
    app, _ = make(tmp_path, w)
    assert app.ensure() == "ready" and w.launched == ["someone else"]


def test_never_launches_twice_within_cooldown(tmp_path):
    w = World()                             # launched, but never comes up
    app, seen = make(tmp_path, w)
    assert app.ensure() == "failed"
    w.is_running = False                    # it died; asking again soon must not start another
    w.t = app._last_launch + 30
    assert app.ensure("request") == "failed"
    assert len(w.launched) == 1
    assert "didn't open" in app.detail


def test_concurrent_callers_launch_once(tmp_path):
    w = World(comes_up_after=3)
    app, _ = make(tmp_path, w)
    gate = threading.Event()
    real = w.launch
    w.launch = lambda args: (gate.wait(2), real(args))
    app._launch = w.launch
    out = []
    ts = [threading.Thread(target=lambda: out.append(app.ensure())) for _ in range(4)]
    for t in ts:
        t.start()
    gate.set()
    for t in ts:
        t.join(5)
    assert len(w.launched) == 1 and out.count("ready") >= 1


@pytest.mark.parametrize("env,url,exe,state", [
    ({}, "", True, "not_set_up"),
    ({}, "http://192.168.1.5:8800/x", True, "remote"),
    ({"MAUSBOT_AUTOSTART": "0"}, URL, True, "off"),
    ({}, URL, False, "not_installed"),
])
def test_clear_reasons_and_no_launch(tmp_path, env, url, exe, state):
    w = World()
    app, seen = make(tmp_path, w, url=url, env=env, exe=exe)
    assert app.ensure() == state and w.launched == [] and seen == [state]
    assert app.detail and state in (tmp_path / "mausbot-launch.log").read_text(encoding="utf-8")


def test_find_app_prefers_override_then_default(tmp_path, monkeypatch):
    monkeypatch.setattr(mausbot_app, "APP_DIR", tmp_path)
    assert mausbot_app.find_app({}) is None
    (tmp_path / "OpenMausBot.exe").write_bytes(b"")
    assert mausbot_app.find_app({}).name == "OpenMausBot.exe"
    (tmp_path / "Jarvis.exe").write_bytes(b"")
    assert mausbot_app.find_app({}).name == "Jarvis.exe"
    assert mausbot_app.find_app({"MAUSBOT_APP_PATH": str(tmp_path / "nope.exe")}) is None


def test_adapter_starts_mausbot_and_retries_once():
    asyncio.run(_starts())


async def _starts():
    import httpx
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"reply": "Hello, sir.", "thread": "t1"})

    bot = MausBot(url=URL, key="k", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    woke = []
    bot.wake = lambda reason: (woke.append(reason), "ready")[1]
    r = await bot.ask("hi")
    assert (r.state, r.text, woke, len(calls)) == ("done", "Hello, sir.", ["request"], 2)


def test_adapter_reports_offline_when_start_fails():
    asyncio.run(_fails())


async def _fails():
    import httpx

    def handler(request):
        raise httpx.ConnectError("refused")

    bot = MausBot(url=URL, key="k", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    bot.wake = lambda reason: "failed"
    r = await bot.ask("hi")
    assert r.state == "offline" and bot.last_state == "offline"
