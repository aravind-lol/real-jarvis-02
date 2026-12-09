"""The clean Edge profile, continuous scrolling and filling fields by label. Fakes only."""
import json

import pytest

from conftest import FakeBrain
from jarvis.browser import BrowserError, EdgeController
from jarvis.conversation import Conversation, route_all
from jarvis.tools import Reminders, ToolBox

from test_conv_iterations import FakeEdge, say

FORM = [{"id": 1, "kind": "field", "tag": "input", "type": "text", "label": "Full name", "value": ""},
        {"id": 2, "kind": "field", "tag": "input", "type": "email", "label": "Email address", "value": "", "required": True},
        {"id": 3, "kind": "field", "tag": "select", "type": "", "label": "Country", "options": ["Choose", "India", "Nepal"]},
        {"id": 4, "kind": "field", "tag": "input", "type": "checkbox", "label": "I agree to the terms", "checked": False},
        {"id": 5, "kind": "field", "tag": "input", "type": "password", "label": "Password", "value": ""},
        {"id": 6, "kind": "button", "tag": "button", "type": "submit", "label": "Sign up"}]


class FormEdge(FakeEdge):
    def __init__(self):
        super().__init__("https://example.com/signup")
        self.scrolling, self.acts = False, []

    def snapshot(self):
        return {"title": "Sign up", "url": self.url, "text": "Create your account", "elements": FORM}

    def act(self, el_id, action, value=None):
        self.acts.append((el_id, action, value))
        el = next(e for e in FORM if e["id"] == el_id)
        if action == "select":
            return {"ok": value in el.get("options", []), "label": value}
        if action == "fill" and el.get("type") == "password":         # what the real EdgeController does
            return {"ok": False, "sensitive": True, "label": el["label"]}
        return {"ok": True, "label": el["label"], "password": el.get("type") == "password"}

    def banner(self, text):
        self.banner_text = text

    def auto_scroll(self, on, speed="normal"):
        self.scrolling, self.scroll_speed = on, speed
        return on

    def auto_scrolling(self):
        return self.scrolling


@pytest.fixture
def tb(settings, tmp_path):
    settings.update({"browser": "edge", "save_conversations": False})
    box = ToolBox(settings, Reminders(tmp_path / "r.json"), launcher=lambda a: None, browser=lambda u: None,
                  opener=lambda p: None, runner=lambda a: "ok", edge=FormEdge())
    return box


# ---------- continuous scrolling ----------
def test_keep_scrolling_until_stop(settings, tb):
    conv = Conversation(settings, FakeBrain(), tb)
    assert "Say stop" in say(conv, "keep on scrolling")
    assert tb.edge.scrolling
    assert say(conv, "faster") == "Faster." and tb.edge.scroll_speed == "fast"
    assert say(conv, "stop") == "Stopped scrolling." and not tb.edge.scrolling   # bare "stop" stops the scroll


def test_stop_scrolling_phrases(settings):
    for t in ["stop scrolling", "that's enough", "stop there"]:
        assert route_all(t, settings) == [("browser_scroll", {"direction": "stop"})], t


# ---------- one field at a time ----------
@pytest.mark.parametrize("text, step", [
    ("type Yash in the name field", ("browser_fill", {"field": "name", "value": "Yash"})),   # capitals kept
    ("fill the email field with yash@example.com", ("browser_fill", {"field": "email", "value": "yash@example.com"})),
    ("choose India from the country dropdown", ("browser_fill", {"field": "country", "value": "india"})),
    ("tick the terms checkbox", ("browser_check", {"label": "terms", "on": True})),
])
def test_field_phrases(settings, text, step):
    assert route_all(text, settings) == [step]


@pytest.mark.parametrize("text, first", [("type hello in notepad", "browser_type"), ("type lofi in the search box", "browser_type"),
                                         ("set the volume to 40", "system_volume"), ("check my messages", "cant")])
def test_field_rules_leave_other_commands_alone(settings, text, first):
    assert route_all(text, settings)[0][0] == first


def test_fill_by_label(tb):
    assert tb.call("browser_fill", {"field": "email", "value": "a@b.c"}).text == "Typed “a@b.c” into Email address."
    assert tb.edge.acts[-1] == (2, "fill", "a@b.c")
    assert tb.call("browser_fill", {"field": "country", "value": "India"}).text == "Picked India for Country."
    assert "Please type that one yourself" in tb.call("browser_fill", {"field": "password", "value": "hunter2"}).text
    assert "can't see" in tb.call("browser_fill", {"field": "favourite colour", "value": "red"}).text


# ---------- the clean profile ----------
def test_profile_is_locked_out_of_accounts(tmp_path):
    edge = EdgeController(tmp_path / "edge-agent")
    edge._lock_out_accounts()
    prefs = json.loads((tmp_path / "edge-agent" / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["signin"]["allowed"] is False and prefs["sync"]["requested"] is False
    assert edge.signed_in_account() == ""
    (tmp_path / "edge-agent" / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {"user_name": "someone@outlook.com"}}}}), encoding="utf-8")
    closed = []
    edge.close_browser = lambda: closed.append(True)
    with pytest.raises(BrowserError, match="signed itself into someone@outlook.com"):
        edge._check_signed_out()
    assert closed and edge.account_alert == "someone@outlook.com"
