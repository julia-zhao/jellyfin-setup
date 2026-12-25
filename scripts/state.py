#!/usr/bin/env python3
"""Remember a finished installation and compare it with what is really there.

setup.sh writes the setup file, .setup-state.json, after every successful run.

status            describe the installation (./setup.sh --status)
                  exit code: 0 installed, 1 needs attention, 3 not installed
guard [data dir]  stop setup from replacing a library it can no longer see
record            write the setup file
update-due        exit code 0 when the last update check is a week old
updated ok|failed <text>   remember how an update went
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import host

REPO = Path(__file__).resolve().parent.parent
STATE_FILE = REPO / ".setup-state.json"
ENV_FILE = REPO / ".env"
LIBRARIES = ("movies", "tv", "music", "books")


def read_env():
    env = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                env[key.strip()] = value.strip()
    return env


def read_state():
    try:
        state = json.loads(STATE_FILE.read_text())
        state["data_dir"], state["config_dir"], state["services"]
        return state
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        sys.exit(f"Error: {STATE_FILE} is damaged. Delete it and run ./setup.sh to write a new one.")


def files_in(folder):
    """Sizes of the real files in a folder, without what setup puts in an empty one."""
    for parent, _, names in os.walk(folder):
        for name in names:
            if name not in (".keep", "metadata.db"):
                try:
                    yield os.lstat(os.path.join(parent, name)).st_size
                except OSError:
                    pass  # removed while we were looking


def library_files(data_dir):
    for kind in ("media", "torrents"):
        for library in LIBRARIES:
            yield from files_in(Path(data_dir) / kind / library)


def has_files(sizes):
    return any(True for _ in sizes)


def is_library(data_dir):
    return any((Path(data_dir) / "media" / library).is_dir() for library in LIBRARIES)


def size(total):
    for unit in ("B", "KB", "MB", "GB"):
        if total < 1000:
            return f"{total:.0f} {unit}"
        total /= 1000
    return f"{total:.1f} TB"


def running_services():
    """Service name -> docker's status text, or None when Docker is not reachable."""
    command = [
        "docker", "ps", "--filter", "label=com.docker.compose.project=home-media-server",
        "--format", '{{.Label "com.docker.compose.service"}}|{{.Status}}',
    ]  # fmt: skip
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return dict(line.split("|", 1) for line in result.stdout.decode().splitlines() if "|" in line)


def troubled(state, running):
    """Name and problem of each app that should be running well but is not."""
    for service in state["services"]:
        if service not in running:
            yield service, f"{service} is not running"
        elif any(word in running[service] for word in ("unhealthy", "Restarting", "Paused")):
            yield service, f"{service}: {running[service]}"


def outside_vpn():
    """Running apps that should use gluetun's network but do not."""

    def docker(*arguments):
        result = subprocess.run(
            ["docker", *arguments], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30
        )
        return result.stdout.decode().splitlines()

    containers = docker("ps", "-q", "--filter", "label=com.docker.compose.project=home-media-server")
    details = '{{index .Config.Labels "com.docker.compose.service"}} {{.Id}} {{.HostConfig.NetworkMode}}'
    apps = [line.split() for line in docker("inspect", "-f", details, *containers)]
    allowed = {f"container:{identifier}" for service, identifier, _ in apps if service == "gluetun"}
    return [
        service
        for service, _, network in apps
        if service not in ("jellyfin", "seerr", "calibre-web", "homepage", "tailscale", "gluetun") and network not in allowed
    ]


def age(update):
    return datetime.now().astimezone() - datetime.fromisoformat(update["at"])


def update_due():
    update = (read_state() or {}).get("last_update")
    # A little under a week, so that a daily check does not slip to the eighth day.
    return 0 if not update or age(update) > timedelta(days=6, hours=12) else 1


def updated(outcome, text):
    state = read_state()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    state["last_update"] = {"at": now, "ok": outcome == "ok", "result": text}
    write_state(state)
    return 0


def status():
    state, env = read_state(), read_env()
    if state is None:
        if not env:
            print("Status: not installed")
            return 3
        print("Status: incomplete")
        print(f"  Settings exist in {ENV_FILE}, but setup has not finished successfully.")
        print(f"  Media location in .env: {env.get('DATA_DIR', 'not set')}")
        return 1

    problems, lines = [], []
    data_dir, config_dir = state["data_dir"], state["config_dir"]

    if not is_library(data_dir):
        problems.append(f"the media folder is missing: {data_dir} (is its drive connected?)")
    else:
        for library in LIBRARIES:
            found = list(files_in(Path(data_dir) / "media" / library))
            lines.append(f"  {library:<10} {len(found)} files, {size(sum(found))}")
        found = list(files_in(Path(data_dir) / "torrents"))
        lines.append(f"  {'downloads':<10} {len(found)} files, {size(sum(found))} (may share space with the above)")

    if not has_files(files_in(config_dir)):
        problems.append(f"the app settings are missing: {config_dir}")
    if not env:
        problems.append(f"{ENV_FILE} is missing (it holds the login and API keys)")
    for key, recorded in (("DATA_DIR", data_dir), ("CONFIG_DIR", config_dir)):
        if env and env.get(key) != recorded:
            problems.append(f"{key} in .env is {env.get(key)}, which has not been applied yet")

    running = running_services()
    if running is None:
        problems.append("Docker is not reachable")
    else:
        problems += [problem for _, problem in troubled(state, running)]
        for service in outside_vpn() if running else ():
            problems.append(f"{service} is running outside the VPN. Stop it: docker stop home-media-server-{service}-1")

    update = state.get("last_update")
    automatic = env.get("AUTO_UPDATE") != "off"
    lines.append(
        f"Updates: {'automatic, every week' if automatic else 'only by hand'}. "
        + (f"Last: {update['at']}, {update['result']}" if update else "None yet.")
    )
    if update and not update["ok"]:
        problems.append(f"the last update failed: {update['result']}. See update.log.")
    since = update or {"at": state["installed_at"]}
    if automatic and age(since) > timedelta(days=21):
        problems.append("automatic updates have not run for three weeks. Run ./setup.sh --update")

    lan = host.address()
    if env and env.get("MEDIA_BIND") == "0.0.0.0" and lan != "localhost":
        lines.append(
            f"On other devices at home: http://{lan}:8096 (Jellyfin), "
            f"http://{lan}:5055 (Seerr), http://{lan}:8083 (Calibre-Web)"
        )
        if running and "jellyfin" in running and not host.answers(f"http://{lan}:8096/health"):
            problems.append(f"Jellyfin does not answer at this computer's home address, {lan}")
        if env.get("LAN_ADDRESS") not in (None, lan):
            problems.append(f"this computer's home address changed from {env['LAN_ADDRESS']} to {lan}")
    import backup  # Not at the top, as they need this file.
    import remote

    for line, problem in (backup.summary(), remote.summary()):
        lines.append(line)
        if problem:
            problems.append(problem)
    lines += [f"Note: {note}" for note in host.notes()]

    print("Status: needs attention" if problems else "Status: installed")
    print(f"Installed: {state.get('installed_at')}   Last setup: {state.get('last_setup_at')}")
    if state.get("downloads_enabled"):
        print("Downloads: on. Every app that searches or downloads runs behind the VPN")
    else:
        print("Downloads: off, and only Jellyfin, Seerr, Calibre-Web and Homepage run, until vpn.env is filled in and ./setup.sh is run")
    print(f"App settings: {config_dir}")
    print(f"Media: {data_dir}")
    for line in lines:
        print(line)
    for problem in problems:
        print(f"Problem: {problem}")
    import health

    health.refresh()
    return 1 if problems else 0


def guard(wanted):
    """Run before setup changes anything."""
    state, env = read_state(), read_env()
    if state is None:
        return 0
    recorded = state["data_dir"]
    wanted = os.path.realpath(wanted) if wanted else env.get("DATA_DIR", recorded)
    override = "To set up without it anyway, add --ignore-previous."

    if not env:
        sys.exit(
            f"Error: this server is already installed, but {ENV_FILE} is missing. It holds the "
            "login and API keys the apps use, so restore it from a backup. To start over with "
            f"new ones, move {state['config_dir']} away and add --ignore-previous. The media stays."
        )
    if not has_files(files_in(state["config_dir"])):
        sys.exit(
            f"Error: the app settings of the existing installation are missing: "
            f"{state['config_dir']}. Put them back first. {override}"
        )
    if wanted == recorded and not is_library(recorded):
        sys.exit(
            f"Error: the media folder of the existing installation is missing: {recorded}. "
            f"Connect its drive or put the folder back. {override}"
        )
    if wanted != recorded and has_files(library_files(recorded)):
        sys.exit(
            f"Error: the existing library in {recorded} still holds files. Stop the server with "
            f"'docker compose down', move the media and torrents folders to {wanted}, then run "
            f"this again. {override}"
        )
    return 0


def record():
    env = read_env()
    previous = read_state() or {}
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    services = subprocess.run(
        ["docker", "compose", "config", "--services"], cwd=REPO, stdout=subprocess.PIPE, check=True
    )
    state = {
        "state_version": 1,
        "installed_at": previous.get("installed_at", now),
        "last_setup_at": now,
        "data_dir": env["DATA_DIR"],
        "config_dir": env["CONFIG_DIR"],
        "downloads_enabled": "torrents" in env.get("COMPOSE_PROFILES", "").split(","),
        # Remote access comes and goes, and is checked by itself.
        "services": sorted(set(services.stdout.decode().split()) - {"tailscale"}),
    }
    for key in ("last_update", "last_backup"):
        if key in previous:
            state[key] = previous[key]
    write_state(state)
    return 0


def write_state(state):
    temporary = STATE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n")
    temporary.replace(STATE_FILE)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "status":
        sys.exit(status())
    if action == "guard":
        sys.exit(guard(sys.argv[2] if len(sys.argv) > 2 else ""))
    if action == "record":
        sys.exit(record())
    if action == "update-due":
        sys.exit(update_due())
    if action == "updated" and len(sys.argv) == 4:
        sys.exit(updated(sys.argv[2], sys.argv[3]))
    sys.exit("usage: state.py status | guard [data dir] | record (run ./setup.sh instead)")
