"""Start TeckGrow Private AI when you sign in to Windows (off unless you turn it on).

Turning it on puts one shortcut in your own Startup folder; it starts the app minimised, which also
starts the model, so the usual address works as soon as you've signed in. Turning it off deletes
that shortcut. Nothing else in Windows is changed, and it needs no administrator rights.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import audit, paths


def startup_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut() -> Path:
    """One shortcut per copy, so a second copy (a test one, say) doesn't replace yours."""
    default = Path(os.environ.get("LOCALAPPDATA", "")) / "TeckGrowAgents"
    same = paths.HOME.resolve() == default.resolve() if default.exists() else False
    return startup_dir() / ("TeckGrow Private AI.lnk" if same else f"TeckGrow Private AI ({paths.HOME.name}).lnk")


def status() -> dict:
    if sys.platform != "win32":
        return {"supported": False, "on": False}
    return {"supported": True, "on": shortcut().exists()}


def _exe() -> Path:
    return Path(sys.executable).parent / "tgagent.exe"


def enable() -> dict:
    if sys.platform != "win32":
        raise RuntimeError("Starting with the computer is only available on Windows for now.")
    lnk = shortcut()
    lnk.parent.mkdir(parents=True, exist_ok=True)
    args = f'/c set "TGAGENT_HOME={paths.HOME}" && "{_exe()}" ui --no-browser'
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TG_LNK); "
              "$s.TargetPath = \"$env:ComSpec\"; $s.Arguments = $env:TG_ARGS; $s.WindowStyle = 7; "
              "$s.WorkingDirectory = $env:TG_HOME; $s.Description = 'TeckGrow Private AI'; $s.Save()")
    env = {**os.environ, "TG_LNK": str(lnk), "TG_ARGS": args, "TG_HOME": str(paths.HOME)}
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, text=True, env=env, timeout=60)
    if r.returncode != 0 or not lnk.exists():
        raise RuntimeError("Couldn't add the shortcut to your Startup folder: " + (r.stderr or r.stdout)[-300:])
    audit.log("autostart_on", shortcut=lnk.name)
    return status()


def disable() -> dict:
    lnk = shortcut()
    if lnk.exists():
        lnk.unlink()
        audit.log("autostart_off", shortcut=lnk.name)
    return status()
