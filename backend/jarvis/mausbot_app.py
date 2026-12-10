"""Keeps the MausBot app running in the background while Spidey runs, so the brain is there without starting it by hand.

Only uses what the installed MausBot app itself supports:
- `--omb-hidden`: the argument MausBot's own "open at login" item passes; the app starts in its tray, no window.
- A single-instance lock: a second launch only focuses the running app, so a duplicate can't be made even in a race.
Spidey never stops MausBot: closing Spidey leaves it running, as if you had started it yourself.

Only a MausBot on this computer is started: when MAUSBOT_API_URL points elsewhere nothing is launched.
MAUSBOT_AUTOSTART=0 turns this off; MAUSBOT_APP_PATH points at a MausBot executable in a non-default place.
Every step is written to data/mausbot-launch.log (no keys, no messages)."""
from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

HIDDEN_ARG = "--omb-hidden"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "openmausbot"
EXE_NAMES = ("Jarvis.exe", "OpenMausBot.exe")     # this laptop's Jarvis-branded build first, then the stock name
READY_WAIT_S = 90          # a cold MausBot takes ~10-40 s to open its Bot API
LAUNCH_COOLDOWN_S = 120    # never launch again sooner than this, whatever asks
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _endpoint(url: str) -> tuple[str, int] | None:
    try:
        u = urlparse(url)
        return (u.hostname or "", u.port or (443 if u.scheme == "https" else 80)) if u.hostname else None
    except ValueError:
        return None


def find_app(env: dict | None = None) -> Path | None:
    env = os.environ if env is None else env
    own = (env.get("MAUSBOT_APP_PATH") or "").strip().strip('"')
    if own:
        return Path(own) if Path(own).is_file() else None
    return next((APP_DIR / n for n in EXE_NAMES if (APP_DIR / n).is_file()), None)


def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def app_running(folder: Path) -> bool:
    """A MausBot process from the app's folder is alive (it may still be opening its Bot API)."""
    try:
        import psutil
    except ImportError:
        return False
    names = {n.lower() for n in EXE_NAMES}
    want = str(folder).lower()
    for p in psutil.process_iter(["name", "exe"]):
        try:
            if (p.info["name"] or "").lower() in names and str(p.info["exe"] or "").lower().startswith(want):
                return True
        except Exception:                                 # noqa: BLE001 — a process that went away or is protected
            continue
    return False


class MausBotApp:
    """ensure(): make sure MausBot is up, launching it hidden if needed; safe to call from any thread, any number of times.
    state: off | remote | not_set_up | not_installed | starting | ready | failed."""

    def __init__(self, url: str | None = None, log_file: Path | None = None, on_change=None, env: dict | None = None,
                 launch=None, probe=None, running=None, clock=time.monotonic, sleep=time.sleep):
        env = os.environ if env is None else env
        self.url = (env.get("MAUSBOT_API_URL", "") if url is None else url).strip()
        self.enabled = (env.get("MAUSBOT_AUTOSTART", "1").strip().lower() not in ("0", "false", "no", "off"))
        self.exe = find_app(env)
        self.log_file = log_file
        self.on_change = on_change
        self._launch = launch or self._popen
        self._probe = probe or port_open
        self._running = running or app_running
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._last_launch = None
        self.state, self.detail = "off", ""
        self.endpoint = _endpoint(self.url)

    # ---- the one entry point ----
    def ensure(self, reason: str = "start") -> str:
        """Blocks until MausBot answers on its port (or gives up). Returns the state."""
        if not self._lock.acquire(blocking=False):        # another caller is already bringing it up: wait for that
            with self._lock:
                return self.state
        try:
            return self._ensure(reason)
        finally:
            self._lock.release()

    def _ensure(self, reason: str) -> str:
        if not self.endpoint:
            return self._set("not_set_up", "MAUSBOT_API_URL isn't set; run setup.bat")
        host, port = self.endpoint
        if self._probe(host, port):
            return self._set("ready", f"MausBot is answering on {host}:{port}")
        if host not in LOCAL_HOSTS:
            return self._set("remote", f"MausBot at {host}:{port} isn't reachable; it isn't on this computer, so Spidey can't start it")
        if not self.enabled:
            return self._set("off", "MausBot isn't running and MAUSBOT_AUTOSTART=0, so Spidey won't start it")
        if self.exe is None:
            return self._set("not_installed", f"MausBot isn't installed in {APP_DIR} (set MAUSBOT_APP_PATH if it's elsewhere)")
        if self._running(self.exe.parent):
            self._log(f"{reason}: MausBot is running but its Bot API isn't open yet; waiting")
        elif self._last_launch is not None and self._clock() - self._last_launch < LAUNCH_COOLDOWN_S:
            self._log(f"{reason}: launched {self._clock() - self._last_launch:.0f}s ago; waiting instead of launching again")
        else:
            self._set("starting", f"{reason}: starting {self.exe.name} in the background")
            try:
                self._launch([str(self.exe), HIDDEN_ARG])
            except OSError as exc:
                return self._set("failed", f"couldn't start {self.exe}: {exc}")
            self._last_launch = self._clock()
        self._set("starting", "waiting for MausBot to open its Bot API")
        start = self._clock()
        while self._clock() - start < READY_WAIT_S:
            if self._probe(host, port):
                return self._set("ready", f"MausBot is answering on {host}:{port} after {self._clock() - start:.0f}s")
            self._sleep(1.0)
        return self._set("failed", f"MausBot didn't open {host}:{port} within {READY_WAIT_S}s; open it to see what's wrong")

    def show(self) -> bool:
        """Bring the MausBot window to the front: launching the app again only focuses the running one (its
        single-instance lock), so this never makes a second copy."""
        if self.exe is None:
            return False
        try:
            self._launch([str(self.exe)])
        except OSError as exc:
            self._log(f"couldn't show MausBot: {exc}")
            return False
        self._log("showed the MausBot window (an approval was waiting)")
        return True

    def start_background(self, reason: str = "start") -> threading.Thread:
        t = threading.Thread(target=self.ensure, args=(reason,), daemon=True, name="mausbot-app")
        t.start()
        return t

    def status(self) -> dict:
        return {"state": self.state, "detail": self.detail, "autostart": self.enabled,
                "app": str(self.exe) if self.exe else None}

    # ---- helpers ----
    @staticmethod
    def _popen(args: list[str]) -> None:
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP   # outlives Spidey, no console
        subprocess.Popen(args, cwd=str(Path(args[0]).parent), creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _set(self, state: str, detail: str) -> str:
        changed = (state, detail) != (self.state, self.detail)
        self.state, self.detail = state, detail
        if changed:
            self._log(f"[{state}] {detail}")
            if self.on_change:
                try:
                    self.on_change(state, detail)
                except Exception:                         # noqa: BLE001 — a listener must never stop the launcher
                    pass
        return state

    def _log(self, line: str) -> None:
        if self.log_file is None:
            return
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")
        except OSError:
            pass
