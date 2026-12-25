#!/usr/bin/env python3
"""Turn access from outside the home on or off (./setup.sh --remote on [14d] | off | limit).

Tailscale runs in a container of its own that only passes on Jellyfin, Seerr and
Calibre-Web. While it is off, that container does not exist.
"""

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

import backup
import configure_env
import host
from state import REPO, read_env

PORTS = ((8096, "Jellyfin"), (5055, "Seerr"), (8083, "Calibre-Web"))
USAGE = (
    "Error: use ./setup.sh --remote on, --remote on 14d (ends after 14 days), --remote off, "
    "--remote limit 2 (Mbps for each video), or --remote limit off"
)


def profiles(remote):
    others = [p for p in read_env().get("COMPOSE_PROFILES", "").split(",") if p and p != "remote"]
    return ",".join(others + ["remote"] * remote) or None


def compose(*arguments, quiet=False):
    return subprocess.run(
        ["docker", "compose", "--profile", "remote", *arguments], cwd=REPO,
        stdout=subprocess.PIPE if quiet else None, stderr=subprocess.DEVNULL if quiet else None,
    )  # fmt: skip


def set_sleep(seconds):
    """Set after how long Windows sleeps while plugged in. 0 is never."""
    return host.succeeds(
        ["powercfg.exe", "/setacvalueindex", "SCHEME_CURRENT", "SUB_SLEEP", "STANDBYIDLE", str(seconds)]
    ) and host.succeeds(["powercfg.exe", "/setactive", "SCHEME_CURRENT"])


def stay_awake():
    if not host.is_wsl():
        return
    host.windows.cache_clear()
    before = host.windows().get("sleep")
    if before:
        configure_env.write(SLEEP_BEFORE_REMOTE=before)
        if set_sleep(0):
            print("This computer stays awake while remote access is on.")
        else:
            print("Warning: could not stop this computer from sleeping, which cuts off remote access.")


def restore_sleep():
    before = read_env().get("SLEEP_BEFORE_REMOTE")
    if not before:
        return
    host.windows.cache_clear()
    # Anything but 0 was set by someone since, so it stays.
    if host.windows().get("sleep") == 0:
        if not set_sleep(int(before)):
            print("Warning: could not turn sleep back on. It is tried again on the next --remote off.")
            return
        print(f"This computer sleeps after {int(before) // 60} minutes again.")
    configure_env.write(SLEEP_BEFORE_REMOTE=None)


def tailscale():
    """What Tailscale says about itself, or None when it does not run."""
    command = ["tailscale", "--socket", "/tmp/tailscaled.sock", "status", "--json"]
    try:
        return json.loads(compose("exec", "-T", "tailscale", *command, quiet=True).stdout)
    except ValueError:
        return None


def end_date(env):
    until = int(env.get("REMOTE_UNTIL") or 0)
    return datetime.fromtimestamp(until).strftime("%A %d %B %Y, %H:%M") if until else None


def summary():
    """For --status: a line, and a problem or None."""
    env = read_env()
    if env.get("REMOTE_ACCESS") != "on":
        return "Remote access: off", None
    until = int(env.get("REMOTE_UNTIL") or 0)
    if until and until <= time.time():
        return "Remote access: ended", None
    now = tailscale() or {}
    line = f"Remote access: on{f' until {end_date(env)}' if until else ', with no end date'}"
    if now.get("BackendState") != "Running":
        return line, "remote access is on but not connected. To sign in, run the same --remote command again"
    address = now["Self"]["TailscaleIPs"][0]
    line += f". Video quality: {quality(env)}"
    return f"{line}. " + ", ".join(f"http://{address}:{port} ({name})" for port, name in PORTS), None


def sign_in():
    """Wait for the connection, and for someone to sign in the first time."""
    shown, wait = None, time.time() + 60
    while time.time() < wait:
        now = tailscale() or {}
        state, url = now.get("BackendState"), now.get("AuthURL")
        if state == "Running":
            return True
        if state == "NeedsMachineAuth" and shown != state:
            shown, wait = state, time.time() + 600
            print("Approve this server at https://login.tailscale.com/admin/machines")
        elif state == "NeedsLogin" and url and shown != url:
            print(f"\nOpen this address and sign in to Tailscale:\n\n  {url}\n", flush=True)
            shown, wait = url, time.time() + 600
            if not sys.stdout.isatty():
                break
            print("Waiting for you to sign in...", flush=True)
        time.sleep(2)
    return False


def on(days):
    until = int(time.time()) + days * 86400 if days else None
    folder = os.path.join(read_env()["CONFIG_DIR"], "tailscale")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    configure_env.write(REMOTE_ACCESS="on", REMOTE_UNTIL=until, COMPOSE_PROFILES=profiles(True))
    if compose("up", "-d", "--wait", "tailscale").returncode:
        off()
        sys.exit("Error: Tailscale did not start, so remote access is off again.")
    if subprocess.run([sys.executable, "scripts/configure.py", "limit-remote"], cwd=REPO).returncode:
        print("Warning: could not set the video quality for outside the home. Run ./setup.sh")
    stay_awake()
    # The daily check also cleans up after the end date.
    backup.update_schedule()
    if not sign_in():
        sys.exit("Not connected yet. Sign in, then check with ./setup.sh --status, or run the same command again.")
    print(summary()[0])
    print("Reachable only from devices signed in to your Tailscale network.")
    for note in host.notes():
        print(f"\nNote: {note}")


def off():
    # The container goes first, and the setting last, so that a failure is not hidden.
    if compose("rm", "--stop", "--force", "tailscale").returncode:
        sys.exit("Error: could not stop Tailscale, so remote access may still be on. Is Docker running?")
    configure_env.write(REMOTE_ACCESS="off", REMOTE_UNTIL=None, COMPOSE_PROFILES=profiles(False))
    restore_sleep()
    backup.update_schedule()
    print("Remote access is off.")


def quality(env):
    limit = env.get("REMOTE_LIMIT_MBPS", "0")
    return "full" if float(limit) == 0 else f"up to {limit} Mbps"


def set_limit(limit):
    before = read_env().get("REMOTE_LIMIT_MBPS")
    configure_env.write(REMOTE_LIMIT_MBPS=limit)
    if subprocess.run([sys.executable, "scripts/configure.py", "limit-remote"], cwd=REPO).returncode:
        configure_env.write(REMOTE_LIMIT_MBPS=before)
        sys.exit("Error: could not change the limit. Is the server running?")
    print(f"Video quality away from home: {quality(read_env())}. At home it is always full.")
    print("A video that is playing keeps its quality until it is started again.")


def main(arguments):
    if arguments == ["expire"]:
        env = read_env()
        until = int(env.get("REMOTE_UNTIL") or 0)
        if env.get("REMOTE_ACCESS") == "on" and until and until <= time.time():
            off()
        return
    limit = None
    if arguments[:1] == ["limit"] and len(arguments) == 2:
        if arguments[1] != "off" and not re.fullmatch(r"(0\.[5-9]|[1-9]\d{0,2}(\.\d)?)", arguments[1]):
            sys.exit(USAGE)
        limit = "0" if arguments[1] == "off" else arguments[1]
    elif arguments == ["off"]:
        days = None
    elif arguments[:1] == ["on"] and len(arguments) <= 2:
        length = re.fullmatch(r"([1-9]\d{0,2})d", arguments[1]) if arguments[1:] else None
        if arguments[1:] and not length:
            sys.exit(USAGE)
        days = int(length[1]) if length else 0
    else:
        sys.exit(USAGE)
    if "CONFIG_DIR" not in read_env():
        sys.exit("Error: the server is not installed yet. Run ./setup.sh first.")

    # The same lock as in setup.sh.
    lock = open(REPO / ".setup.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Error: setup or an update is already running")
    if limit is not None:
        set_limit(limit)
    elif days is None:
        off()
    else:
        on(days)


if __name__ == "__main__":
    main(sys.argv[1:])
