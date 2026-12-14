#!/usr/bin/env python3

import os
from pathlib import Path
import sys


SESSION_KEYS = {
    b"DISPLAY", b"XAUTHORITY", b"XDG_CURRENT_DESKTOP", b"XDG_RUNTIME_DIR",
    b"XDG_SESSION_TYPE", b"DBUS_SESSION_BUS_ADDRESS", b"WAYLAND_DISPLAY",
    b"DESKTOP_SESSION", b"GTK_MODULES", b"LANG", b"LANGUAGE", b"LC_ALL",
    b"XDG_CONFIG_DIRS", b"XDG_DATA_DIRS",
}
REQUIRED_KEYS = {b"DBUS_SESSION_BUS_ADDRESS", b"XDG_SESSION_TYPE"}

sessions = set()
for process in Path("/proc").iterdir():
    if not process.name.isdecimal():
        continue
    try:
        if process.stat().st_uid != os.getuid() or (process / "comm").read_text().strip() != "xfce4-session":
            continue
        environment = dict(
            item.split(b"=", 1) for item in (process / "environ").read_bytes().split(b"\0")
            if item.split(b"=", 1)[0] in SESSION_KEYS
        )
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        continue

    if REQUIRED_KEYS <= environment.keys() and (environment.get(b"DISPLAY") or environment.get(b"WAYLAND_DISPLAY")):
        sessions.add(tuple(sorted(environment.items())))

if len(sessions) != 1:
    sys.exit(f"Expected one XFCE desktop for Unix user {os.getuid()}, found {len(sessions)}.")

environment = {key: value for key, value in os.environb.items() if key not in SESSION_KEYS}
environment.update(dict(sessions.pop()))
os.execve("/usr/bin/agent-desktop", ["agent-desktop", *sys.argv[1:]], environment)
