"""JARVIS Zero setup: pick Chat or Voice mode, and connect the brain (a bot in MausBot).

  setup.bat            (double-click), or:  .venv\\Scripts\\python.exe scripts\\setup.py

Chat  = you type (spidey's bar, Ctrl+Alt+0), JARVIS answers in text. No mic, no speaker, no voice models loaded.
Voice = you talk (Ctrl+Alt+J), JARVIS talks back.
The brain: everything Spidey's command rules don't handle goes to a MausBot bot through MausBot's Bot API. The
bot's Bot API address and key go into .env (git-ignored); the key is never printed."""
from __future__ import annotations

import asyncio
import getpass
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from jarvis.config import Settings, api_token  # noqa: E402  (reads .env)
from jarvis.mausbot import MausBot  # noqa: E402

URL = "http://127.0.0.1:8600"
ENV = ROOT / ".env"


def ask(prompt: str, choices: dict[str, str], default: str) -> str:
    while True:
        got = input(f"{prompt} [{default}]: ").strip().lower() or default
        if got in choices:
            return choices[got]
        print("  Please type one of: " + ", ".join(choices))


def running() -> bool:
    try:
        req = urllib.request.Request(f"{URL}/api/status", headers={"x-jarvis-token": api_token()})
        urllib.request.urlopen(req, timeout=2).read()
        return True
    except Exception:
        return False


def apply_settings(changes: dict) -> None:
    """Running JARVIS keeps its settings in memory (and would overwrite the file), so tell it directly."""
    if running():
        req = urllib.request.Request(f"{URL}/api/settings", data=json.dumps({"changes": changes}).encode(), method="PATCH",
                                     headers={"x-jarvis-token": api_token(), "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
    else:
        Settings().update(changes)


def save_key(var: str, key: str) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [ln for ln in lines if not ln.startswith(f"{var}=")] + [f"{var}={key}"]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[var] = key


def add_team() -> bool:
    """More MausBot bots for Spidey to hand work to ("ask Coach to..."): each needs its own Bot API turned on."""
    from jarvis.mausbot import team_from_env
    team = team_from_env()
    print("\n  Spidey can also hand work to your other MausBot bots (\"ask Coach to prep me for Acme\")."
          " Each bot needs its own Bot API turned on.")
    if team:
        print(f"  Already connected: {', '.join(team)}.")
    added = False
    while ask("  Add another bot now?  y/n", {"y": True, "yes": True, "n": False, "no": False}, "n"):
        name = input("  Its name, as in MausBot (e.g. Coach): ").strip()
        url = input("  Bot API address (http://...): ").strip()
        key = getpass.getpass("  Bot API key (hidden), then Enter: ").strip()
        if not re.fullmatch(r"[A-Za-z][\w -]{0,30}", name) or not re.fullmatch(r"https?://\S{4,300}", url) \
                or not re.fullmatch(r"[\w\-.]{8,200}", key):
            print("  That doesn't look right (name, address or key), so nothing was saved.")
            continue
        entries = [p for p in (os.environ.get("MAUSBOT_TEAM") or "").split(";")
                   if p and p.partition("=")[0].strip().lower() != name.lower()]
        save_key("MAUSBOT_TEAM", ";".join(entries + [f"{name}={url}|{key}"]))
        print("  Testing it with one message...", end=" ", flush=True)
        reply = asyncio.run(MausBot(url, key).ask("Reply with exactly: ready"))
        print("works." if reply.state == "done" else f"no answer ({reply.state}). Saved anyway.")
        added = True
    return added


def main() -> None:
    print("\n  Spidey setup\n  ------------\n")
    print("  1) Chat  - you type, Spidey answers in text. Silent and the lightest on the laptop")
    print("             (no microphone, no speaker, no voice models in memory).")
    print("  2) Voice - you talk (Ctrl+Alt+J) and Spidey talks back.\n")
    current = Settings().get("io_mode")
    mode = ask("  Which mode?  1 = Chat, 2 = Voice", {"1": "chat", "chat": "chat", "2": "voice", "voice": "voice"},
               "1" if current == "chat" else "2")
    apply_settings({"io_mode": mode})
    print(f"  -> {mode.title()} mode. You can switch any time: right-click spidey > Mode, or say/type "
          f"\"chat mode\" / \"voice mode\".\n")

    have = MausBot().configured
    print("  Spidey's brain is a bot in MausBot. In MausBot, open the bot's Bot API settings, turn the Bot API on and")
    print("  copy its address and key (the key is shown only once). Questions, look-ups, research and longer jobs go")
    print("  to that bot; Spidey's own commands (open apps, type, reminders...) still run on this laptop.")
    if have:
        print("  A MausBot bot is already connected.")
    restart = False
    if ask("  Connect a MausBot bot now?  y/n", {"y": True, "yes": True, "n": False, "no": False}, "n" if have else "y"):
        url = input("  Bot API address (http://...): ").strip()
        key = getpass.getpass("  Bot API key (hidden), then Enter: ").strip()
        if not re.fullmatch(r"https?://\S{4,300}", url) or not re.fullmatch(r"[\w\-.]{8,200}", key):
            print("  That doesn't look like a Bot API address and key, so nothing was saved.")
        else:
            save_key("MAUSBOT_API_URL", url)
            save_key("MAUSBOT_API_KEY", key)
            print("  Testing it with one message (MausBot must be running)...", end=" ", flush=True)
            reply = asyncio.run(MausBot(url, key).ask("Reply with exactly: ready"))
            print("works." if reply.state == "done" else f"no answer ({reply.state}). It's saved anyway: check that "
                  "MausBot is running and the address and key are right.")
            restart = True
    restart = add_team() or restart
    print()
    if restart and running():
        if ask("  Spidey is running. Restart it now so it picks up the brain? y/n", {"y": True, "n": False}, "y"):
            ps = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
            subprocess.run(ps + [str(ROOT / "stop-jarvis.ps1")], check=False)
            subprocess.run(ps + [str(ROOT / "launch.ps1")], check=False)
    print("  All set. Spidey's bar: click spidey or press Ctrl+Alt+0. Try \"type Hello World\" or "
          "\"look up today's top news\" (that one goes to MausBot).\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n  Setup cancelled; nothing else changed.")
