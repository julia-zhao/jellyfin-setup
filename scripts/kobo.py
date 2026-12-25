#!/usr/bin/env python3
"""Make the plugged-in Kobo sync with Calibre-Web (./setup.sh --kobo).

A Kobo asks one address for its books and store. This puts Calibre-Web's address
there, which passes everything about the store on to Kobo.
"""

import base64
import re
import subprocess
import sys
from pathlib import Path

import host
from state import read_env

FILE = ".kobo/Kobo/Kobo eReader.conf"
SECTION = "[OneStoreServices]"


def with_endpoint(text, url):
    """The Kobo's settings with its sync address replaced."""
    newline = "\r\n" if "\r\n" in text else "\n"
    line = f"api_endpoint={url}"
    if re.search(r"^api_endpoint=", text, re.M):
        return re.sub(r"^api_endpoint=[^\r\n]*", lambda _: line, text, flags=re.M)
    if SECTION in text:
        return text.replace(SECTION, SECTION + newline + line, 1)
    return text.rstrip("\r\n") + newline * 2 + SECTION + newline + line + newline


class Folder:
    """A Kobo that this system can open as a folder."""

    def __init__(self, path):
        self.path = path / FILE

    def read(self):
        return self.path.read_bytes()

    def write(self, data, backup):
        if backup:
            self.path.with_name(self.path.name + ".before-calibre-web").write_bytes(self.read())
        self.path.write_bytes(data)


class WindowsDrive:
    """A Kobo on Windows. WSL does not see drives that were plugged in later."""

    def __init__(self, letter):
        self.path = f"{letter}:\\" + FILE.replace("/", "\\")

    def run(self, script):
        # Sent as input, so that the address does not show up among the running programs.
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "-"],
            input=("$ErrorActionPreference = 'Stop'; " + script + "\n").encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )  # fmt: skip
        answer = result.stdout.decode(errors="replace").strip()
        if not answer.startswith("ok:"):
            sys.exit(f"Error: could not use {self.path}. Is the Kobo still connected?")
        return answer[3:]

    def read(self):
        return base64.b64decode(self.run(f"'ok:' + [Convert]::ToBase64String([IO.File]::ReadAllBytes('{self.path}'))"))

    def write(self, data, backup):
        copy = f"Copy-Item '{self.path}' '{self.path}.before-calibre-web'; " if backup else ""
        encoded = base64.b64encode(data).decode()
        self.run(f"{copy}[IO.File]::WriteAllBytes('{self.path}', [Convert]::FromBase64String('{encoded}')); 'ok:'")


def find_kobos():
    if host.is_wsl():
        command = (
            "Get-PSDrive -PSProvider FileSystem | "
            "Where-Object { Test-Path ($_.Root + '.kobo\\Kobo\\Kobo eReader.conf') } | "
            "ForEach-Object { $_.Name }"
        )
        return [WindowsDrive(name) for name in host.output(["powershell.exe", "-NoProfile", "-Command", command]).split()]
    mounts = [path for base in ("/media", "/run/media", "/mnt") for path in Path(base).glob("*")]
    mounts += [path for mount in mounts if mount.is_dir() for path in mount.glob("*")]
    return [Folder(path) for path in mounts if (path / FILE).is_file()]


def main():
    env = read_env()
    token = Path(env.get("CONFIG_DIR", "")) / "calibre-web/kobo-token"
    if not env or not token.exists():
        sys.exit("Error: Calibre-Web is not set up yet. Run ./setup.sh first.")
    if env["LAN_ADDRESS"] == "localhost" or env["MEDIA_BIND"] != "0.0.0.0":
        sys.exit("Error: the Kobo has to reach this computer over the home network, which is not possible now.")
    kobos = find_kobos()
    if not kobos:
        sys.exit("Error: no Kobo found. Plug it in, tap Connect on its screen, and run this again.")
    if len(kobos) > 1:
        sys.exit("Error: more than one Kobo is plugged in. Leave only one connected.")
    kobo = kobos[0]
    old = kobo.read()
    text = old.decode("utf-8", "surrogateescape")
    new = with_endpoint(text, f"http://{env['LAN_ADDRESS']}:8083/kobo/{token.read_text()}")
    data = new.encode("utf-8", "surrogateescape")
    if data == old:
        print("This Kobo is already set up.")
        return
    # Keep the original settings, not a copy of ones that were already changed here.
    kobo.write(data, backup=":8083/kobo/" not in text)
    if kobo.read() != data:
        sys.exit("Error: the Kobo did not keep the change.")
    print("Done. Eject the Kobo, connect it to your home Wi-Fi, and tap Sync.")


if __name__ == "__main__":
    main()
