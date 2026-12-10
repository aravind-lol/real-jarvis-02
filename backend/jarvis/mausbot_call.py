"""MausBot's own Live call, driven from Spidey: one long-running mausbot_call.ps1 (-Action serve) presses the call's
buttons ("Live call with Jarvis", "Hang up", "Mute"/"Unmute") through Windows UI Automation and reports the state.
Keeping it running means a key press reaches MausBot without starting PowerShell each time."""
from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

SCRIPT = Path(__file__).with_name("mausbot_call.ps1")
ACTIONS = {"state", "start", "end", "mute", "unmute", "mutetoggle", "restore"}


class CallDriver:
    def __init__(self, bot: str = "Jarvis", script: Path = SCRIPT):
        self.bot, self.script = bot, script
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> subprocess.Popen:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.script),
                 "-Action", "serve", "-Bot", self.bot],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                encoding="utf-8", creationflags=0x08000000)                     # CREATE_NO_WINDOW
        return self._proc

    def run(self, action: str, timeout: float = 40) -> dict:
        """One action; blocks until MausBot's window answers. Never raises: problems come back as {"error": ...}."""
        if action not in ACTIONS:
            return {"on_call": False, "error": "unknown action"}
        with self._lock:                                  # one at a time: the script reads one line, answers one line
            try:
                proc = self._ensure()
                proc.stdin.write(action + "\n")
                proc.stdin.flush()
                out: list[str] = []
                reader = threading.Thread(target=lambda: out.append(proc.stdout.readline()), daemon=True)
                reader.start()
                reader.join(timeout)
                if not out or not out[0].strip():
                    self.close()                          # stuck or gone: start a fresh one next time
                    return {"on_call": False, "error": "MausBot's window didn't answer in time"}
                return json.loads(out[0])
            except (OSError, ValueError) as exc:
                self.close()
                return {"on_call": False, "error": f"{type(exc).__name__}: {exc}"}

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
