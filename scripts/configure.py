#!/usr/bin/env python3
"""Configure the media server apps through their own APIs. Run by setup.sh.

prepare  runs before the containers start
connect  runs once they are healthy
busy     prints "yes" while someone is watching something, otherwise "no"

Only the standard library is used. Everything here can be run again: things
that exist are updated or left alone, never duplicated.
"""

import base64
import hashlib
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import host

REPO = Path(__file__).resolve().parent.parent


def read_env():
    env = {}
    for line in (REPO / ".env").read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            env[key.strip()] = value.strip()
    return env


ENV = read_env()
USER = ENV["ADMIN_USER"]
PASSWORD = ENV["ADMIN_PASSWORD"]
CONFIG = Path(ENV["CONFIG_DIR"])
# Off until vpn.env is filled in: all apps but Jellyfin and Seerr only run inside the VPN.
TORRENTS = "torrents" in ENV.get("COMPOSE_PROFILES", "").split(",")


class SetupError(Exception):
    pass


class HttpError(SetupError):
    def __init__(self, method, url, status, body):
        super().__init__(f"{method} {url} returned {status}: {body[:600]}")
        self.status = status


class Client:
    def __init__(self, port, prefix="", headers=None, media=False):
        bind = ENV["MEDIA_BIND" if media else "ADMIN_BIND"]
        host = "127.0.0.1" if bind == "0.0.0.0" else bind
        self.origin = f"http://{host}:{port}"
        self.base = self.origin + prefix
        self.headers = headers or {}
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )

    def call(self, method, path, body=None, form=None, timeout=90):
        headers = dict(self.headers)
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif method != "GET":
            data = b""
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as error:
            text = error.read().decode(errors="replace")
            raise HttpError(method, self.base + path, error.code, text) from None
        except OSError as error:
            raise SetupError(f"{method} {self.base + path} failed: {error}") from None
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)

    def put(self, path, body=None, **kw):
        return self.call("PUT", path, body, **kw)


def retry(action, seconds=90):
    """Apps can answer their health check slightly before their API is ready."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return action()
        except SetupError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)


# --- before the containers start ---------------------------------------------


def prepare():
    # What gluetun/port.sh logs in to qBittorrent with. Rewritten in place, because
    # the container is given this exact file.
    login = CONFIG / "gluetun/qbittorrent-login"
    login.parent.mkdir(parents=True, exist_ok=True)
    login.touch(mode=0o600)
    login.write_text(urllib.parse.urlencode({"username": USER, "password": PASSWORD}))

    # qBittorrent otherwise makes up a password and only prints it in its log.
    conf = CONFIG / "qbittorrent/qBittorrent/qBittorrent.conf"
    if conf.exists():
        return
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha512", PASSWORD.encode(), salt, 100_000)
    encoded = ":".join(base64.b64encode(part).decode() for part in (salt, digest))
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(
        "[BitTorrent]\n"
        "Session\\DefaultSavePath=/data/torrents\n"
        "Session\\Interface=tun0\n"
        "Session\\InterfaceName=tun0\n\n"
        "[LegalNotice]\nAccepted=true\n\n"
        "[Preferences]\n"
        "WebUI\\Address=*\n"
        "WebUI\\Port=8080\n"
        f"WebUI\\Username={USER}\n"
        f'WebUI\\Password_PBKDF2="@ByteArray({encoded})"\n'
    )


# --- qBittorrent -------------------------------------------------------------


def setup_qbittorrent():
    qbit = Client(8080, "/api/v2")
    qbit.headers["Referer"] = qbit.origin

    def log_in():
        qbit.post("/auth/login", form={"username": USER, "password": PASSWORD})
        qbit.get("/app/version")  # refused unless the login worked

    try:
        retry(log_in, 20)
    except HttpError as error:
        raise SetupError(
            f"qBittorrent rejected the login in .env ({error}). If you changed the "
            "password, change it in qBittorrent's own settings too."
        ) from None

    # Bound to the VPN's own network interface, as a second lock besides the firewall.
    prefs = {
        "save_path": "/data/torrents",
        "auto_tmm_enabled": True,
        "current_network_interface": "tun0",
        # Prowlarr shares this network, so being local is no reason to be let in.
        "bypass_local_auth": False,
    }
    qbit.post("/app/setPreferences", form={"json": json.dumps(prefs)})
    if qbit.get("/app/preferences")["current_network_interface"] != "tun0":
        raise SetupError("qBittorrent did not accept being bound to the VPN interface")
    existing = qbit.get("/torrents/categories")
    for category in ("movies", "tv", "music"):
        action = "editCategory" if category in existing else "createCategory"
        form = {"category": category, "savePath": f"/data/torrents/{category}"}
        if existing.get(category, {}).get("savePath") != form["savePath"]:
            qbit.post(f"/torrents/{action}", form=form)


# --- Sonarr, Radarr, Lidarr, Prowlarr ----------------------------------------


class Arr(Client):
    def __init__(self, name, port, version, folder=None):
        self.name = name
        self.port = port
        self.folder = folder
        self.key = ENV[f"{name.upper()}_API_KEY"]
        super().__init__(port, f"/api/{version}", {"X-Api-Key": self.key})

    def set_login(self):
        host = retry(lambda: self.get("/config/host"))
        host.update(
            authenticationMethod="forms",
            authenticationRequired="enabled",
            username=USER,
            password=PASSWORD,
            passwordConfirmation=PASSWORD,
        )
        self.put(f"/config/host/{host['id']}", host)

    def upsert(self, resource, name, implementation, fields, **extra):
        """Create or update a provider. The app tests the connection as it saves."""
        item = next((i for i in self.get(resource) if i["name"] == name), None)
        if item is None:
            schemas = self.get(f"{resource}/schema")
            item = next(s for s in schemas if s["implementation"] == implementation)
            item.update(name=name, **extra)
        for field in item["fields"]:
            if field["name"] in fields:
                field["value"] = fields[field["name"]]
        # The test can fail for a moment after the other container was replaced.
        if item.get("id"):
            retry(lambda: self.put(f"{resource}/{item['id']}", item), 30)
        else:
            retry(lambda: self.post(resource, item), 30)


SONARR = Arr("Sonarr", 8989, "v3", "tv")
RADARR = Arr("Radarr", 7878, "v3", "movies")
LIDARR = Arr("Lidarr", 8686, "v1", "music")
PROWLARR = Arr("Prowlarr", 9696, "v1")


def setup_library_app(app, jellyfin_key):
    app.set_login()

    root = f"/data/media/{app.folder}"
    if not any(r["path"].rstrip("/") == root for r in app.get("/rootfolder")):
        folder = {"path": root}
        if app is LIDARR:
            folder.update(
                name="Music",
                defaultQualityProfileId=app.get("/qualityprofile")[0]["id"],
                defaultMetadataProfileId=app.get("/metadataprofile")[0]["id"],
                defaultMonitorOption="all",
                defaultNewItemMonitorOption="all",
                defaultTags=[],
            )
        app.post("/rootfolder", folder)
        # First run only, so that a later choice in the app is kept.
        naming = app.get("/config/naming")
        for option in ("renameEpisodes", "renameMovies", "renameTracks"):
            if option in naming:
                naming[option] = True
        app.put(f"/config/naming/{naming['id']}", naming)

    category = {"tv": "tvCategory", "movies": "movieCategory", "music": "musicCategory"}
    app.upsert(
        "/downloadclient",
        "qBittorrent",
        "QBittorrent",
        {
            "host": "qbittorrent",
            "port": 8080,
            "username": USER,
            "password": PASSWORD,
            category[app.folder]: app.folder,
        },
        enable=True,
    )

    # Jellyfin cannot see file changes on Windows drives, so the apps tell it.
    events = (
        "onDownload", "onReleaseImport", "onUpgrade", "onRename",
        "onSeriesDelete", "onEpisodeFileDelete",
        "onMovieDelete", "onMovieFileDelete",
        "onArtistDelete", "onAlbumDelete",
    )  # fmt: skip
    schema = next(
        s for s in app.get("/notification/schema") if s["implementation"] == "MediaBrowser"
    )
    app.upsert(
        "/notification",
        "Jellyfin",
        "MediaBrowser",
        {
            "host": "jellyfin",
            "port": 8096,
            "apiKey": jellyfin_key,
            "notify": False,
            "updateLibrary": True,
        },
        **{event: True for event in events if event in schema},
    )


def setup_prowlarr():
    PROWLARR.set_login()
    for app in (SONARR, RADARR, LIDARR):
        PROWLARR.upsert(
            "/applications",
            app.name,
            app.name,
            {
                "prowlarrUrl": "http://prowlarr:9696",
                "baseUrl": f"http://{app.name.lower()}:{app.port}",
                "apiKey": app.key,
            },
            syncLevel="fullSync",
        )


# --- Bazarr ------------------------------------------------------------------


def setup_bazarr():
    def find_key():
        path = CONFIG / "bazarr/config/config.yaml"
        section = re.search(r"^auth:\n((?:[ ]+.*\n)+)", path.read_text(), re.M) if path.exists() else None
        key = re.search(r"^\s+apikey:\s*['\"]?(\w+)", section[1], re.M) if section else None
        if not key:
            raise SetupError("Bazarr has not written its API key yet")
        return key[1]

    bazarr = Client(6767, "/api", {"X-API-KEY": retry(find_key)})
    current = retry(lambda: bazarr.get("/system/settings"))

    form = [
        ("settings-auth-type", "form"),
        ("settings-auth-username", USER),
        ("settings-auth-password", PASSWORD),
        ("settings-analytics-enabled", "false"),
        ("settings-general-use_sonarr", "true"),
        ("settings-sonarr-ip", "sonarr"),
        ("settings-sonarr-port", "8989"),
        ("settings-sonarr-apikey", SONARR.key),
        ("settings-general-use_radarr", "true"),
        ("settings-radarr-ip", "radarr"),
        ("settings-radarr-port", "7878"),
        ("settings-radarr-apikey", RADARR.key),
    ]
    if not bazarr.get("/system/languages/profiles"):
        languages = [c.strip() for c in ENV["SUBTITLE_LANGUAGES"].split(",") if c.strip()]
        profile = {
            "profileId": 1,
            "name": "Default",
            "cutoff": None,
            "items": [
                {
                    "id": number,
                    "language": code,
                    "audio_exclude": "False",
                    "audio_only_include": "False",
                    "hi": "False",
                    "forced": "False",
                }
                for number, code in enumerate(languages, 1)
            ],
            "mustContain": [],
            "mustNotContain": [],
            "originalFormat": None,
            "tag": None,
        }
        form += [("languages-enabled", code) for code in languages]
        form += [
            ("languages-profiles", json.dumps([profile])),
            ("settings-general-serie_default_enabled", "true"),
            ("settings-general-serie_default_profile", "1"),
            ("settings-general-movie_default_enabled", "true"),
            ("settings-general-movie_default_profile", "1"),
        ]
    if not current["general"]["enabled_providers"]:
        # They need no account, and none is a torrent site.
        for provider in ("embeddedsubtitles", "yifysubtitles", "tvsubtitles"):
            form.append(("settings-general-enabled_providers", provider))
    bazarr.post("/system/settings", form=form)


# --- Jellyfin ----------------------------------------------------------------


CLIENT_ID = 'MediaBrowser Client="jellyfin-setup", Device="setup", DeviceId="jellyfin-setup", Version="1"'


def jellyfin_client():
    return Client(8096, headers={"Authorization": CLIENT_ID}, media=True)


def jellyfin_login(jellyfin):
    try:
        login = jellyfin.post("/Users/AuthenticateByName", {"Username": USER, "Pw": PASSWORD})
    except HttpError as error:
        raise SetupError(
            f"Jellyfin rejected the login in .env ({error}). ADMIN_USER and "
            "ADMIN_PASSWORD must match a Jellyfin administrator."
        ) from None
    jellyfin.headers["Authorization"] = f'{CLIENT_ID}, Token="{login["AccessToken"]}"'


def busy():
    jellyfin = jellyfin_client()
    jellyfin_login(jellyfin)
    return any(session.get("NowPlayingItem") for session in jellyfin.get("/Sessions"))


def setup_jellyfin():
    """Return an API key for the other apps."""
    jellyfin = jellyfin_client()

    if not retry(lambda: jellyfin.get("/System/Info/Public"))["StartupWizardCompleted"]:
        jellyfin.post(
            "/Startup/Configuration",
            {"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"},
        )
        retry(lambda: jellyfin.get("/Startup/User"))  # creates the first user
        jellyfin.post("/Startup/User", {"Name": USER, "Password": PASSWORD})
        jellyfin.post(
            "/Startup/RemoteAccess",
            {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False},
        )
        jellyfin.post("/Startup/Complete")

    jellyfin_login(jellyfin)

    # For watching. The admin login can delete media and opens every app, so it
    # should not be typed into TVs or cross the Wi-Fi. New users are not admins.
    viewer = ENV["VIEWER_USER"]
    if not any(u["Name"].lower() == viewer.lower() for u in jellyfin.get("/Users")):
        jellyfin.post("/Users/New", {"Name": viewer, "Password": ENV["VIEWER_PASSWORD"]})

    used = {
        path for folder in jellyfin.get("/Library/VirtualFolders") for path in folder["Locations"]
    }
    for name, kind, folder in (
        ("Movies", "movies", "movies"),
        ("Shows", "tvshows", "tv"),
        ("Music", "music", "music"),
    ):
        path = f"/data/media/{folder}"
        if path not in used:
            query = urllib.parse.urlencode(
                {"name": name, "collectionType": kind, "paths": path, "refreshLibrary": "true"}
            )
            # Both are off by default here, unlike in the web page. Without real-time
            # monitoring Jellyfin also ignores the updates Sonarr and Radarr send.
            options = {"EnableRealtimeMonitor": True, "EnableInternetProviders": True}
            jellyfin.post(f"/Library/VirtualFolders?{query}", {"LibraryOptions": options})

    def find_key():
        keys = jellyfin.get("/Auth/Keys")["Items"]
        return next((k["AccessToken"] for k in keys if k["AppName"] == "media-stack"), None)

    if not find_key():
        jellyfin.post("/Auth/Keys?app=media-stack")
    return find_key()


# --- Seerr -------------------------------------------------------------------


def setup_seerr():
    seerr = Client(5055, "/api/v1", media=True)
    ready = retry(lambda: seerr.get("/settings/public"))["initialized"]
    if not ready:
        login = {"username": USER, "password": PASSWORD}
        server = {
            "hostname": "jellyfin",
            "port": 8096,
            "useSsl": False,
            "urlBase": "",
            "email": f"{USER}@localhost",
            "serverType": 2,  # Jellyfin
        }
        try:
            seerr.post("/auth/jellyfin", {**login, **server})
        except HttpError:
            # An interrupted earlier run already saved the server address.
            seerr.post("/auth/jellyfin", login)
    seerr.headers["X-Api-Key"] = ENV["SEERR_API_KEY"]

    libraries = seerr.post("/settings/jellyfin/library/sync")
    if not any(library["enabled"] for library in libraries):
        for library in libraries:
            seerr.put(f"/settings/jellyfin/library/{library['id']}", {"enabled": True})

    for app in (RADARR, SONARR) if TORRENTS else ():
        kind = app.name.lower()
        if seerr.get(f"/settings/{kind}"):
            continue
        profiles = app.get("/qualityprofile")
        profile = next((p for p in profiles if p["name"] == "HD-1080p"), profiles[0])
        server = {
            "name": app.name,
            "hostname": kind,
            "port": app.port,
            "apiKey": app.key,
            "useSsl": False,
            "baseUrl": "",
            "activeProfileId": profile["id"],
            "activeProfileName": profile["name"],
            "activeDirectory": f"/data/media/{app.folder}",
            "is4k": False,
            "isDefault": True,
            "syncEnabled": True,
            "preventSearch": False,
            "tagRequests": False,
            "tags": [],
        }
        if app is RADARR:
            server["minimumAvailability"] = "released"
        else:
            server.update(
                seriesType="standard",
                animeSeriesType="anime",
                activeAnimeProfileId=profile["id"],
                activeAnimeProfileName=profile["name"],
                activeAnimeDirectory=server["activeDirectory"],
                animeTags=[],
                enableSeasonFolders=True,
            )
        seerr.post(f"/settings/{kind}", server)

    if not ready:
        seerr.post("/settings/initialize")


# --- run ---------------------------------------------------------------------

def report_health():
    """Pass on the problems the apps themselves report."""
    for app in (SONARR, RADARR, LIDARR, PROWLARR):
        # Results are from startup, before anything was connected, so check again.
        check = app.post("/command", {"name": "CheckHealth"})
        for _ in range(20):
            if app.get(f"/command/{check['id']}")["status"] not in ("queued", "started"):
                break
            time.sleep(1)
        for problem in app.get("/health"):
            # A missing indexer gets its own message below.
            if problem["type"] in ("warning", "error") and "ndexer" not in problem["source"]:
                print(f"  warning: {app.name}: {problem['message']}")


def connect():
    def run(name, action, *args):
        result = action(*args)
        print(f"  {name}: ready")
        return result

    jellyfin_key = run("Jellyfin", setup_jellyfin)
    if TORRENTS:
        run("qBittorrent", setup_qbittorrent)
        for app in (SONARR, RADARR, LIDARR):
            run(app.name, setup_library_app, app, jellyfin_key)
        run("Prowlarr", setup_prowlarr)
        run("Bazarr", setup_bazarr)
    run("Seerr", setup_seerr)
    if TORRENTS:
        report_health()

    print("\nDone. The logins are in .env:")
    print("  VIEWER_USER and VIEWER_PASSWORD  for watching in Jellyfin and requesting in Seerr")
    print("  ADMIN_USER and ADMIN_PASSWORD    for managing every app, on this computer\n")
    for name, port, purpose in (
        ("Jellyfin", 8096, "watch"),
        ("Seerr", 5055, "request movies and shows"),
        ("Prowlarr", 9696, "add your indexers here"),
        ("Sonarr", 8989, "shows"),
        ("Radarr", 7878, "movies"),
        ("Lidarr", 8686, "music"),
        ("Bazarr", 6767, "subtitles"),
        ("qBittorrent", 8080, "downloads"),
    ):
        if TORRENTS or name in ("Jellyfin", "Seerr"):
            print(f"  {name:<12} http://localhost:{port}  {purpose}")
    lan = ENV["LAN_ADDRESS"]
    if ENV["MEDIA_BIND"] == "0.0.0.0" and lan != "localhost":
        print("\nOn your TV, phone and other devices at home:")
        print(f"  Jellyfin     http://{lan}:8096")
        print(f"  Seerr        http://{lan}:5055")
    for note in host.notes():
        print(f"\nNote: {note}")
    if TORRENTS and not PROWLARR.get("/indexer"):
        print("\nNext step: nothing can be found or downloaded until you add an indexer. In")
        print("Prowlarr, open Indexers > Add Indexer. It is passed on to the other apps.")
    if not TORRENTS:
        print("\nNext step: the apps that search and download are off, because they only run behind a VPN.")
        print("Follow the steps in vpn.env, then run ./setup.sh again.")


if __name__ == "__main__":
    commands = {
        "prepare": prepare,
        "connect": connect,
        "busy": lambda: print("yes" if busy() else "no"),
    }
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("usage: configure.py prepare|connect|busy (run ./setup.sh instead)")
    try:
        commands[sys.argv[1]]()
    except SetupError as error:
        sys.exit(f"Error: {error}")
