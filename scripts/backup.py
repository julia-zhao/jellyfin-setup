#!/usr/bin/env python3
"""Encrypted backup to Google Drive (./setup.sh --backup | --backup off | --restore).

Holds what cannot be downloaded again: the app settings, .env, vpn.env and the books.
rclone encrypts it on this computer, with BACKUP_PASSWORD from .env. Only the latest
one is kept, and it is replaced only once the new one is uploaded and checked.
"""

import fcntl
import getpass
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import configure_env
import health
import host
from state import ENV_FILE, REPO, age, read_env, read_state, write_state

TOOLS = REPO / "tools"
RCLONE = TOOLS / "rclone"
# Access to Google Drive. Not part of the backup.
SIGN_IN = REPO / ".rclone.conf"
FOLDER = "home-media-server-backup"
CURRENT, NEW = "backup.tar.gz", "backup-new.tar.gz"
# These only pass on traffic or links, and keep nothing that has to stand still.
NOT_PAUSED = {"gluetun", "tailscale", "homepage"}


class BackupError(Exception):
    pass


def get_rclone():
    """Take the program out of its official image, so that it needs no installing."""
    image = "rclone/rclone:latest"
    quiet = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
    try:
        subprocess.run(["docker", "pull", "-q", image], timeout=600, check=True, **quiet)
        container = subprocess.run(["docker", "create", image], timeout=60, check=True, **quiet).stdout.decode().strip()
        try:
            TOOLS.mkdir(exist_ok=True)
            new = TOOLS / "rclone.new"
            subprocess.run(["docker", "cp", f"{container}:/usr/local/bin/rclone", str(new)], timeout=120, check=True, **quiet)
            new.replace(RCLONE)
        finally:
            subprocess.run(["docker", "rm", container], timeout=60, **quiet)
    except (OSError, subprocess.SubprocessError):
        # An older one is good enough.
        if not RCLONE.exists():
            raise BackupError("could not download rclone. Is Docker running?") from None


def rclone(*arguments, password=None, show=False, text=None, timeout=3600):
    environment = {**os.environ, "RCLONE_CONFIG": str(SIGN_IN)}
    if password:
        # Given like this, it is not in the list of running programs or in a file.
        environment.update(
            RCLONE_CONFIG_LOCKED_TYPE="crypt",
            RCLONE_CONFIG_LOCKED_REMOTE=f"gdrive:{FOLDER}",
            RCLONE_CONFIG_LOCKED_PASSWORD=rclone("obscure", "-", text=password),
        )
    result = subprocess.run(
        [str(RCLONE), *arguments], env=environment, timeout=timeout,
        input=text.encode() if text else None, stdin=None if text or show else subprocess.DEVNULL,
        stdout=None if show else subprocess.PIPE, stderr=None if show else subprocess.PIPE,
    )  # fmt: skip
    if result.returncode:
        reason = (result.stderr or b"").decode(errors="replace").strip().splitlines()
        raise BackupError(f"rclone {arguments[0]} failed" + (f": {reason[-1][:300]}" if reason else ""))
    return (result.stdout or b"").decode().strip()


def use_client():
    """Google wants a client ID for each app. rclone's own, shared one stops working during 2026."""
    env = read_env()
    client, secret = env.get("GOOGLE_CLIENT_ID"), env.get("GOOGLE_CLIENT_SECRET")
    if not (client and secret):
        if not sys.stdin.isatty():
            raise BackupError("no Google client ID in .env. Run ./setup.sh --backup in a terminal")
        print("This needs a Google client ID of your own. The README says how to make one, under Backup.")
        print("To restore, use the same one as before: only that one can see the backup.")
        client = input("Client ID: ").strip()
        if not client.endswith(".apps.googleusercontent.com"):
            raise BackupError("a client ID ends in .apps.googleusercontent.com")
        secret = getpass.getpass("Client secret (stays hidden): ").strip()
        if not secret:
            raise BackupError("the client secret is missing")
    # Like this, they are not in the list of running programs.
    os.environ.update(RCLONE_DRIVE_CLIENT_ID=client, RCLONE_DRIVE_CLIENT_SECRET=secret)
    return client, secret


def sign_in():
    client, secret = use_client()
    connect()
    # On a new computer there is no .env yet. The one in the backup has them.
    if ENV_FILE.exists():
        configure_env.write(GOOGLE_CLIENT_ID=client, GOOGLE_CLIENT_SECRET=secret)


def connect():
    if SIGN_IN.exists():
        return
    print("Sign in to Google. If your browser does not open by itself, open the 127.0.0.1 address below.")
    print("rclone can then only see files that it made itself.\n", flush=True)
    os.close(os.open(SIGN_IN, os.O_WRONLY | os.O_CREAT, 0o600))
    try:
        rclone("config", "create", "gdrive", "drive", "scope=drive.file", show=True, timeout=900)
        rclone("lsf", "gdrive:")
    except BaseException:
        SIGN_IN.unlink()
        raise


def compose(*arguments):
    return subprocess.run(
        ["docker", "compose", *arguments], cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120
    )


def pack(target, env):
    """Write the archive. The apps stand still meanwhile, so that no database is half written."""
    config = Path(env["CONFIG_DIR"])
    listed = compose("ps", "--services", "--status", "running")
    running = [s for s in listed.stdout.decode().split() if s not in NOT_PAUSED] if not listed.returncode else []

    def wanted(entry):
        # Made again by the app, and sockets cannot be packed.
        skip = entry.name == "config/jellyfin-cache" or entry.name.startswith("config/jellyfin/log/")
        return None if skip else entry

    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    try:
        if running and compose("pause", *running).returncode:
            raise BackupError("could not pause the apps")
        # Light compression, so that they do not stand still for long.
        with tarfile.open(target, "w:gz", compresslevel=1) as archive:
            for name in (".env", "vpn.env"):
                if (REPO / name).exists():
                    archive.add(REPO / name, name)
            archive.add(config, "config", filter=wanted)
            books = Path(env["DATA_DIR"]) / "media/books"
            if not books.is_dir():
                raise BackupError(f"the books are missing: {books}. Is their drive connected?")
            archive.add(books, "books")
    finally:
        if running:
            # Also after a pause that only half worked, so the result does not matter.
            for service in running:
                try:
                    compose("unpause", service)
                except (OSError, subprocess.SubprocessError):
                    pass  # ./setup.sh does it too


def back_up():
    env = read_env()
    password = env["BACKUP_PASSWORD"]
    if not SIGN_IN.exists():
        raise BackupError("not signed in to Google. Run ./setup.sh --backup")
    use_client()
    get_rclone()
    (REPO / "backups").mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=REPO / "backups", prefix="upload-") as folder:
        file = Path(folder) / NEW
        pack(file, env)
        rclone("copyto", str(file), f"locked:{NEW}", password=password)
        # Compares what arrived with the file here.
        rclone("cryptcheck", folder, "locked:", "--one-way", password=password)
        size = file.stat().st_size
    # The one before goes to the bin of Google Drive.
    rclone("moveto", f"locked:{NEW}", f"locked:{CURRENT}", password=password)
    return size


def remember(ok, result):
    state = read_state()
    if state:
        previous = state.get("last_backup") or {}
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        state["last_backup"] = {
            "at": now, "ok": ok, "result": result, "last_good": now if ok else previous.get("last_good"),
        }  # fmt: skip
        write_state(state)


def run():
    try:
        size = back_up()
    except (BackupError, OSError, subprocess.SubprocessError, tarfile.TarError, KeyError) as error:
        remember(False, str(error))
        raise BackupError(str(error)) from None
    remember(True, f"{size / 1e6:.0f} MB")
    print(f"Backed up to Google Drive: {size / 1e6:.0f} MB, encrypted and checked.")


def scheduled():
    if read_env().get("BACKUP") != "on":
        return
    last = (read_state() or {}).get("last_backup")
    # Again the next day after a failure.
    if last and last["ok"] and age(last) < timedelta(days=6, hours=12):
        return
    run()


def summary():
    """For --status: a line, and a problem or None."""
    if read_env().get("BACKUP") != "on":
        return "Backup to Google Drive: off", None
    last = (read_state() or {}).get("last_backup")
    if not last:
        return "Backup to Google Drive: every week. None yet.", None
    good = last.get("last_good")
    line = f"Backup to Google Drive: every week. Last good one: {good or 'none'}"
    if not last["ok"]:
        return line, f"the last backup failed: {last['result']}. Try again with ./setup.sh --backup"
    if age(last) > timedelta(days=21):
        return line, "there has been no backup for three weeks. Run ./setup.sh --backup"
    return line, None


def update_schedule():
    env = read_env()
    host.schedule(env.get("AUTO_UPDATE") != "off" or env.get("BACKUP") == "on" or bool(env.get("REMOTE_UNTIL")))


def on():
    if not read_state() or "BACKUP_PASSWORD" not in read_env():
        sys.exit("Error: the server is not installed yet, or by an older version. Run ./setup.sh first.")
    get_rclone()
    sign_in()
    print("Backing up. The apps stand still for a few seconds.", flush=True)
    run()
    configure_env.write(BACKUP="on")
    update_schedule()
    health.refresh()
    print("From now on this happens every week.")
    print("\nWithout BACKUP_PASSWORD from .env, nobody can open the backup, and it cannot be reset.")
    print("A new computer also needs the Google client ID and secret.")
    print("Keep a copy of all three away from this computer: ./setup.sh --save-logins puts them in 1Password.")


def off():
    configure_env.write(BACKUP="off")
    update_schedule()
    health.refresh()
    print("The weekly backup is off. The last one stays in Google Drive.")


def unpack(archive, folder):
    with tarfile.open(archive) as file:
        for entry in file:
            path = Path(entry.name)
            if path.is_absolute() or ".." in path.parts or path.parts[0] not in (".env", "vpn.env", "config", "books"):
                raise BackupError(f"unexpected file in the backup: {entry.name}")
            file.extract(entry, folder)


def put_back(folder, data_dir):
    """Move the unpacked files into place. What is there now is kept next to it."""
    folder, stamp = Path(folder), datetime.now().strftime("%Y%m%d-%H%M%S")
    current = read_env()
    config = Path(current.get("CONFIG_DIR", REPO / "config"))
    old = REPO / "backups" / f"before-restore-{stamp}"
    old.mkdir(parents=True, mode=0o700)
    for source, target in ((".env", ENV_FILE), ("vpn.env", REPO / "vpn.env"), ("config", config)):
        if not (folder / source).exists():
            continue
        if target.exists():
            shutil.move(str(target), str(old / source))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder / source), str(target))
    # The backup can come from another computer or folder.
    recorded = read_env().get("DATA_DIR", "")
    data = Path(data_dir or current.get("DATA_DIR") or (recorded if os.path.isdir(recorded) else REPO / "data"))
    configure_env.write(
        CONFIG_DIR=config, DATA_DIR=data, PUID=None, PGID=None, COMPOSE_PROFILES=None,
        REMOTE_ACCESS="off", REMOTE_UNTIL=None, SLEEP_BEFORE_REMOTE=None,
    )  # fmt: skip
    books = data / "media/books"
    if books.exists():
        shutil.move(str(books), str(old / "books"))
    books.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder / "books", books)
    return old


def restore(data_dir):
    get_rclone()
    sign_in()
    password = read_env().get("BACKUP_PASSWORD")
    if not password or input("Use the backup password from .env? [Y/n] ").strip().lower() == "n":
        password = getpass.getpass("Backup password (in 1Password, or BACKUP_PASSWORD in the old .env): ").strip()
    (REPO / "backups").mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=REPO / "backups", prefix="restore-") as folder:
        file = Path(folder) / CURRENT
        print("Downloading...", flush=True)
        try:
            when = rclone("lsf", "--format", "t", f"locked:{CURRENT}", password=password)
            rclone("copyto", f"locked:{CURRENT}", str(file), password=password)
        except BackupError:
            raise BackupError(
                "could not open a backup. The password is wrong, it is another Google account, or the file is damaged"
            ) from None
        unpack(file, folder)
        file.unlink()
        print(f"This backup is from {when}. It replaces the current settings, logins and books.")
        print("What is there now is kept in backups/. Films, shows and music are not touched.")
        if input('Type "restore" to go on: ').strip() != "restore":
            sys.exit("Nothing was changed.")
        if ENV_FILE.exists() and compose("down").returncode:
            raise BackupError("could not stop the apps, so nothing was changed")
        old = put_back(folder, data_dir)
    print(f"Restored. The files from before are in {old}")
    print("Now run ./setup.sh to start the server.")


def main(arguments):
    # The updater already holds the lock.
    if arguments == ["scheduled"]:
        return scheduled()
    if arguments not in (["on"], ["off"]) and not (arguments[:1] == ["restore"] and len(arguments) <= 2):
        sys.exit("Error: use ./setup.sh --backup, --backup off, or --restore [media folder]")
    lock = open(REPO / ".setup.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Error: setup or an update is already running")
    if arguments == ["on"]:
        on()
    elif arguments == ["off"]:
        off()
    else:
        restore(os.path.realpath(arguments[1]) if arguments[1:] else None)


if __name__ == "__main__":
    # Being stopped must not leave the apps paused.
    for stop in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(stop, lambda *_: sys.exit(1))
    try:
        main(sys.argv[1:])
    except BackupError as error:
        sys.exit(f"Error: {error}")
