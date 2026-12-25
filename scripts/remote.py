#!/usr/bin/env python3
"""Turn access from outside the home on or off (./setup.sh --remote on [14d] | off).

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

import host
from state import ENV_FILE, REPO, read_env

PORTS = ((8096, "Jellyfin"), (5055, "Seerr"), (8083, "Calibre-Web"))
USAGE = "Error: use ./setup.sh --remote on, --remote on 14d (ends after 14 days), or --remote off"


def write_env(**changes):
    """Set lines in .env. None removes one."""
    lines = [line for line in ENV_FILE.read_text().splitlines() if line.split("=", 1)[0] not in changes]
    lines += [f"{key}={value}" for key, value in changes.items() if value is not None]
    new = ENV_FILE.with_name(".env.remote")
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write("\n".join(lines) + "\n")
    new.replace(ENV_FILE)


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
        write_env(SLEEP_BEFORE_REMOTE=before)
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
    write_env(SLEEP_BEFORE_REMOTE=None)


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
    write_env(REMOTE_ACCESS="on", REMOTE_UNTIL=until, COMPOSE_PROFILES=profiles(True))
    if compose("up", "-d", "--wait", "tailscale").returncode:
        off()
        sys.exit("Error: Tailscale did not start, so remote access is off again.")
    stay_awake()
    # The daily check also cleans up after the end date.
    host.schedule(bool(until) or read_env().get("AUTO_UPDATE") != "off")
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
    write_env(REMOTE_ACCESS="off", REMOTE_UNTIL=None, COMPOSE_PROFILES=profiles(False))
    restore_sleep()
    host.schedule(read_env().get("AUTO_UPDATE") != "off")
    print("Remote access is off.")


def main(arguments):
    if arguments == ["expire"]:
        env = read_env()
        until = int(env.get("REMOTE_UNTIL") or 0)
        if env.get("REMOTE_ACCESS") == "on" and until and until <= time.time():
            off()
        return
    if arguments == ["off"]:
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
    off() if days is None else on(days)


if __name__ == "__main__":
    main(sys.argv[1:])
