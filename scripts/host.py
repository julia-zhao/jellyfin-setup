#!/usr/bin/env python3
"""Facts about the computer the server runs on, which in WSL means Windows."""

import functools
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TASK = "Jellyfin server updates"
# Older versions have known flaws that let a container break out or harm the
# others: https://docs.docker.com/security/security-announcements/
SAFE_DOCKER_DESKTOP = (4, 97, 0)

WINDOWS_FACTS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$net = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.HardwareInterface } | Select-Object -First 1
$power = powercfg /q SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String '0x[0-9a-f]{8}\s*$'
$run = 'HKCU:\Software\Microsoft\Windows\CurrentVersion'
$starts = [bool](Get-ItemProperty "$run\Run").'Docker Desktop'
$approved = (Get-ItemProperty "$run\Explorer\StartupApproved\Run").'Docker Desktop'
if ($approved -and ($approved[0] % 2)) { $starts = $false }
@{
  address = [string]$net.IPv4Address.IPAddress
  public = [bool]((Get-NetConnectionProfile -InterfaceIndex $net.InterfaceIndex).NetworkCategory -eq 'Public')
  # The last two numbers are the times on mains and on battery.
  sleep = [Convert]::ToInt64($power[-2].Matches[0].Value.Trim(), 16)
  autostart = $starts
  tailscale = [bool]((Get-Service Tailscale).Status -eq 'Running')
  docker = [string](Get-Item "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe").VersionInfo.ProductVersion
} | ConvertTo-Json -Compress
"""


def output(command):
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=40
        )
        return result.stdout.decode(errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def is_wsl():
    with open("/proc/version") as version:
        return "microsoft" in version.read().lower()


@functools.lru_cache(maxsize=None)
def windows():
    try:
        return json.loads(output(["powershell.exe", "-NoProfile", "-Command", WINDOWS_FACTS]))
    except ValueError:
        return {}


def address():
    """This computer's address on the home network, or localhost if unknown."""
    if is_wsl():
        return windows().get("address") or "localhost"
    words = output(["ip", "-4", "route", "get", "192.0.2.1"]).split()
    return words[words.index("src") + 1] if "src" in words else "localhost"


def answers(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return opener.open(url, timeout=5).status == 200
    except OSError:
        return False


def notes():
    """Things about this computer that make the server unavailable at times."""
    facts = windows() if is_wsl() else {}
    found = []
    if facts.get("sleep"):
        found.append(
            f"this computer goes to sleep after {facts['sleep'] // 60} minutes, and the server "
            "stops with it. To keep it awake while plugged in: powercfg.exe /change standby-timeout-ac 0"
        )
    if facts.get("tailscale"):
        found.append(
            "Tailscale also runs on Windows itself. Devices in that network can then try to reach "
            "everything on this computer that is open to your home, also when remote access is off."
        )
    if facts.get("autostart") is False:
        found.append(
            "Docker Desktop does not start with Windows, so neither does the server. Turn on "
            '"Start Docker Desktop when you sign in" in its settings.'
        )
    version = facts.get("docker") or ""
    if version and tuple(int(n) for n in re.findall(r"\d+", version)[:3]) < SAFE_DOCKER_DESKTOP:
        found.append(
            f"Docker Desktop {version} is out of date and has known security flaws that could let "
            "an app break out of its container. Update it from its own window or from "
            "https://docs.docker.com/desktop/setup/install/windows-install/"
        )
    if facts.get("public"):
        found.append(
            "Windows treats this network as public, so its firewall blocks other devices. "
            "Set it to private in Windows Settings > Network."
        )
    return found


# The check runs daily and does nothing until a week has passed, so a day on which
# the computer was off or someone was watching only delays it.
WINDOWS_TASK = r"""
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\conhost.exe" -Argument {arguments}
$trigger = New-ScheduledTaskTrigger -Daily -At 5am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 3)
Register-ScheduledTask -TaskName '{task}' -Action $action -Trigger $trigger -Settings $settings `
  -Description 'Updates the Jellyfin server apps once a week. Made by home-media-server.' -Force | Out-Null
"""

SYSTEMD_UNITS = {
    "service": """[Unit]
Description=Update the Jellyfin server apps

[Service]
Type=oneshot
ExecStart="{script}" --update --scheduled
""",
    "timer": """[Unit]
Description=Check daily whether the Jellyfin server apps are due an update

[Timer]
OnCalendar=*-*-* 05:00
Persistent=true

[Install]
WantedBy=timers.target
""",
}


def succeeds(command, timeout=60):
    try:
        return not subprocess.run(command, stdout=subprocess.DEVNULL, timeout=timeout).returncode
    except (OSError, subprocess.TimeoutExpired):
        return False


def schedule(enabled):
    """Turn the update schedule on or off. Returns whether that worked."""
    script = REPO / "setup.sh"
    if is_wsl():
        distribution, user = os.environ["WSL_DISTRO_NAME"], os.environ["USER"]
        # conhost --headless keeps a window from popping up.
        arguments = (
            f'--headless wsl.exe -d "{distribution}" -u "{user}" '
            f'--exec "{script}" --update --scheduled'
        )
        quoted = "'" + arguments.replace("'", "''") + "'"
        command = WINDOWS_TASK.replace("{arguments}", quoted).replace("{task}", TASK)
        if not enabled:
            command = (
                f"Get-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue "
                "| Unregister-ScheduledTask -Confirm:$false"
            )
        return succeeds(["powershell.exe", "-NoProfile", "-Command", command])

    timer = "home-media-server-update.timer"
    folder = Path.home() / ".config/systemd/user"
    if not enabled:
        if (folder / timer).exists():
            return succeeds(["systemctl", "--user", "disable", "--now", timer])
        return True
    folder.mkdir(parents=True, exist_ok=True)
    for kind, text in SYSTEMD_UNITS.items():
        unit = folder / f"home-media-server-update.{kind}"
        unit.write_text(text.replace("{script}", str(script).replace("%", "%%")))
    # Lingering lets it run while nobody is logged in.
    return (
        succeeds(["systemctl", "--user", "daemon-reload"])
        and succeeds(["systemctl", "--user", "enable", "--now", timer])
        and succeeds(["loginctl", "enable-linger"])
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["address"]:
        print(address())
    elif sys.argv[1:] in (["schedule", "on"], ["schedule", "off"]):
        sys.exit(0 if schedule(sys.argv[2] == "on") else 1)
    else:
        sys.exit("usage: host.py address | schedule on|off")
