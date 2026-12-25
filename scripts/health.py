"""The "Server health" cards on the start page.

Homepage shows them from its settings file, so it needs no access to anything. They
are as old as the date on the first card: written after setup, backups, updates,
--status and the daily check.
"""

import json
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import host
from state import age, read_env, read_state, running_services, troubled

GROUP = "Server health"
GB = 10**9
MORE = "Run ./setup.sh --status"


def day(moment):
    return datetime.fromisoformat(moment).strftime("%b %-d")


def card(name, good, text):
    icon = "mdi-check-circle-#22c55e" if good else "mdi-alert-circle-#ef4444"
    return {name: {"icon": icon if good is not None else "mdi-minus-circle-#94a3b8", "description": text}}


def apps(state, running):
    bad = [service for service, _ in troubled(state, running)]
    now = datetime.now().strftime("%b %-d, %H:%M")
    # gluetun is the VPN, and nobody has to know that name.
    names = ", ".join("VPN" if name == "gluetun" else name for name in bad)
    return card("Apps and VPN", not bad, f"Trouble on {now}: {names}" if bad else f"All running on {now}")


def backup(state, env):
    if env.get("BACKUP") != "on":
        return card("Backup", None, "Off")
    last = state.get("last_backup")
    if not last:
        return card("Backup", False, f"None yet. {MORE}")
    good = f"Last good one: {day(last['last_good'])}" if last.get("last_good") else "No good one yet"
    if not last["ok"]:
        return card("Backup", False, f"Failed. {good}. {MORE}")
    late = age(last) > timedelta(days=21)
    return card("Backup", not late, f"Too old. {good}" if late else good)


def updates(state, env):
    last = state.get("last_update")
    if last and not last["ok"]:
        return card("Updates", False, f"Failed on {day(last['at'])}. {MORE}")
    text = f"Last: {day(last['at'])}" if last else "None yet"
    if env.get("AUTO_UPDATE") == "off":
        return card("Updates", None, f"Only by hand. {text}")
    late = age(last or {"at": state["installed_at"]}) > timedelta(days=21)
    return card("Updates", not late, f"Too long ago. {text}" if late else text)


def space(state):
    # In WSL, the settings are in a file on C: that grows, so what counts is C:.
    settings = "/mnt/c" if host.is_wsl() and os.path.isdir("/mnt/c") else state["config_dir"]
    texts, good = [], True
    for name, folder, least in (("Media", state["data_dir"], 50), ("settings", settings, 15)):
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            texts.append(f"{name} drive missing")
            good = False
            continue
        texts.append(f"{name}: {free / GB:,.0f} GB free")
        good = good and free > least * GB
    return card("Drives", good, ("" if good else "Check: ") + ", ".join(texts))


def refresh():
    """Write the cards. Never stops what called it."""
    try:
        state, env, running = read_state(), read_env(), running_services()
        # Without Docker there is no start page either.
        if not state or running is None:
            return
        file = Path(state["config_dir"]) / "homepage/services.yaml"
        # Setup writes a line of comment, and then JSON, which is also valid YAML.
        comment, _, cards = file.read_text().partition("\n")
        groups = [group for group in json.loads(cards) if GROUP not in group]
        groups.append({GROUP: [apps(state, running), backup(state, env), updates(state, env), space(state)]})
        new = file.with_suffix(".new")
        new.write_text(comment + "\n" + json.dumps(groups, indent=2) + "\n")
        new.replace(file)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Note: could not update the start page: {error}")


if __name__ == "__main__":
    refresh()
