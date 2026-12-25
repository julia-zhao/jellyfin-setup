#!/usr/bin/env python3
"""Save the four logins and what the backup needs from .env in 1Password (./setup.sh --save-logins).

It uses 1Password's command-line tool, which asks you to approve through the
1Password app. In WSL that has to be the Windows version of the tool, because only
that one can talk to the app. Passwords go through its standard input, never as
arguments, which other programs could read.
"""

import json
import shutil
import subprocess
import sys

import host
from state import read_env

TAG = "home-media-server"
PASSWORDS = ("ADMIN_PASSWORD", "DOWNLOADS_PASSWORD", "QBITTORRENT_PASSWORD", "VIEWER_PASSWORD", "BACKUP_PASSWORD")
# Jellyfin, Seerr, Calibre-Web. The other two groups have admin passwords of their own.
MEDIA_PORTS = (8096, 5055, 8083)
VPN_PORTS = (9696, 8989, 7878, 8686, 6767)
QBITTORRENT_PORTS = (8080, 8787)  # and Bindery, which has to know the password of qBittorrent
TURN_ON = """In the 1Password app, turn on Windows Hello under Settings > Security, and
"Integrate with 1Password CLI" under Settings > Developer. Keep the app open and unlocked."""


def find_tool():
    if not host.is_wsl():
        return shutil.which("op")
    found = shutil.which("op.exe")
    if not found:
        # Windows programs installed since WSL started are not on its PATH yet.
        command = (
            "$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + "
            "[Environment]::GetEnvironmentVariable('Path', 'User'); (Get-Command op.exe).Source"
        )
        path = host.output(["powershell.exe", "-NoProfile", "-Command", command])
        found = shutil.which(host.output(["wslpath", "-u", path])) if path else None
    return found


def install_tool():
    if not host.is_wsl():
        sys.exit(
            "Error: 1Password's command-line tool is missing. Install it, then run this again: "
            "https://developer.1password.com/docs/cli/get-started/"
        )
    app = 'Test-Path "$env:LOCALAPPDATA\\1Password","$env:ProgramFiles\\1Password"'
    if "True" not in host.output(["powershell.exe", "-NoProfile", "-Command", app]):
        sys.exit(
            "Error: the 1Password app is missing. Install it, sign in, then run this again: "
            "https://1password.com/downloads/windows"
        )
    print("Installing 1Password's command-line tool on Windows...", flush=True)
    host.succeeds(
        ["winget.exe", "install", "--exact", "--id", "AgileBits.1Password.CLI", "--source", "winget",
         "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity"],
        timeout=300,
    )  # fmt: skip
    return find_tool() or sys.exit(
        "Error: that did not work. In PowerShell, run: winget install AgileBits.1Password.CLI"
    )


def op(*arguments, item=None):
    """Run the tool and return its JSON answer. Its output is never printed."""
    text = json.dumps(item).encode() if item else None
    source = {"input": text} if text else {"stdin": subprocess.DEVNULL}
    try:
        result = subprocess.run(
            [TOOL, *arguments, "--format", "json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, **source,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        sys.exit("Error: 1Password did not answer. Unlock its app, then try again and approve the request.")
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()
        for password in (ENV[name] for name in PASSWORDS):
            reason = reason.replace(password, "(hidden)")
        sys.exit(
            f"Error: 1Password refused: {reason.splitlines()[0] if reason else 'no reason given'}\n{TURN_ON}"
        )
    return json.loads(result.stdout.decode() or "null")


def login(title, username, password, addresses):
    return {
        "title": title,
        "category": "LOGIN",
        "tags": [TAG],
        "urls": [{"href": href, "primary": n == 0} for n, href in enumerate(addresses)],
        "fields": [
            {"id": "username", "type": "STRING", "purpose": "USERNAME", "label": "username", "value": username},
            {"id": "password", "type": "CONCEALED", "purpose": "PASSWORD", "label": "password", "value": password},
        ],
    }  # fmt: skip


def save(item, update):
    title = item["title"]
    same = [i for i in op("item", "list", "--tags", TAG) or [] if i["title"] == title]
    if not same:
        op("item", "create", "-", item=item)
        print(f"  {title}: saved")
        return
    if not update:
        print(f"  {title}: already there, left as it is")
        return
    # Only the login and our own addresses are replaced, so what was added in 1Password stays.
    saved = op("item", "get", same[0]["id"])
    wanted = {field["id"]: field["value"] for field in item["fields"]}
    changed = False
    for field in saved["fields"]:
        if field["id"] in wanted and field.get("value") != wanted[field["id"]]:
            field["value"] = wanted[field["id"]]
            changed = True
    # An address under the wrong login would offer that password to the wrong app.
    ours = {f"http://localhost:{port}" for port in MEDIA_PORTS + VPN_PORTS + QBITTORRENT_PORTS}
    urls = item["urls"] + [u for u in saved.get("urls", []) if u["href"] not in ours]
    if [u["href"] for u in urls] != [u["href"] for u in saved.get("urls", [])]:
        saved["urls"] = [{**u, "primary": n == 0} for n, u in enumerate(urls)]
        changed = True
    if changed:
        op("item", "edit", same[0]["id"], item=saved)
        now = op("item", "get", same[0]["id"])
        if {u["href"] for u in now.get("urls", [])} != {u["href"] for u in urls}:
            print(f"  {title}: 1Password kept old addresses. Remove the ones that belong to another login.")
    print(f"  {title}: {'updated' if changed else 'already up to date'}")


if __name__ == "__main__":
    ENV = read_env()
    if any(name not in ENV for name in PASSWORDS):
        sys.exit("Error: some logins are missing. Run ./setup.sh first.")
    TOOL = find_tool() or install_tool()
    lan = ENV["LAN_ADDRESS"]
    print("Saving to 1Password. Approve the request if it shows one.")
    admin = login(
        "Home server (admin)", ENV["ADMIN_USER"], ENV["ADMIN_PASSWORD"],
        [f"http://localhost:{port}" for port in MEDIA_PORTS],
    )  # fmt: skip
    downloads = login(
        "Home server (downloads admin)", ENV["ADMIN_USER"], ENV["DOWNLOADS_PASSWORD"],
        [f"http://localhost:{port}" for port in VPN_PORTS],
    )  # fmt: skip
    qbittorrent = login(
        "Home server (qBittorrent and Bindery)", ENV["ADMIN_USER"], ENV["QBITTORRENT_PASSWORD"],
        [f"http://localhost:{port}" for port in QBITTORRENT_PORTS],
    )  # fmt: skip
    viewer = login(
        "Home server (viewer)", ENV["VIEWER_USER"], ENV["VIEWER_PASSWORD"],
        [f"http://{lan}:8096", f"http://{lan}:5055", f"http://{lan}:8083"],
    )  # fmt: skip
    backup = login("Home server (backup password)", "backup in Google Drive", ENV["BACKUP_PASSWORD"], [])
    save(admin, update=True)
    save(downloads, update=True)
    save(qbittorrent, update=True)
    save(backup, update=True)
    if ENV.get("GOOGLE_CLIENT_SECRET"):
        title = "Home server (Google client for the backup)"
        save(login(title, ENV["GOOGLE_CLIENT_ID"], ENV["GOOGLE_CLIENT_SECRET"], []), update=True)
    # .env only holds the first viewer password. It may have been changed in Jellyfin.
    save(viewer, update=False)
