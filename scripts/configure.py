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
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import health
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
# For the apps behind the VPN. Never give it to an app that the home network can reach.
DOWNLOADS_PASSWORD = ENV["DOWNLOADS_PASSWORD"]
# For qBittorrent and Bindery, which has to know it. Bindery must not get the one above.
QBITTORRENT_PASSWORD = ENV["QBITTORRENT_PASSWORD"]
CONFIG = Path(ENV["CONFIG_DIR"])
# Off until vpn.env is filled in: every app that searches or downloads only runs inside the VPN.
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


# Name, port, purpose, icon. The first three are open to the home network.
APPS = (
    ("Jellyfin", 8096, "watch", "jellyfin.svg"),
    ("Seerr", 5055, "request movies and shows", "jellyseerr.svg"),
    ("Calibre-Web", 8083, "ebooks", "calibre-web.svg"),
    ("Prowlarr", 9696, "add your indexers here", "prowlarr.svg"),
    ("Sonarr", 8989, "shows", "sonarr.svg"),
    ("Radarr", 7878, "movies", "radarr.svg"),
    ("Lidarr", 8686, "music", "lidarr.svg"),
    ("Bazarr", 6767, "subtitles", "bazarr.svg"),
    ("Bindery", 8787, "find ebooks", "mdi-book-search"),
    ("qBittorrent", 8080, "downloads", "qbittorrent.svg"),
)


def apps_on_page():
    return APPS if TORRENTS else APPS[:3]


def prepare_homepage():
    folder = CONFIG / "homepage"
    folder.mkdir(parents=True, exist_ok=True)

    def card(name, port, purpose, icon):
        entry = {"href": f"http://localhost:{port}", "description": purpose, "icon": icon}
        if host.is_wsl():
            # Docker Desktop lets a container ask through the computer's own ports.
            # These four only answer without a login at /ping.
            path = "/ping" if port in (9696, 8989, 7878, 8686) else ""
            entry["siteMonitor"] = f"http://host.docker.internal:{port}{path}"
        return {name: entry}

    cards = [card(*app) for app in apps_on_page()]
    groups = [{"Watch and read": cards[:3]}] + ([{"Manage": cards[3:]}] if cards[3:] else [])
    # JSON is also valid YAML.
    (folder / "services.yaml").write_text(
        "# Written by setup.sh each time. Put links of your own in bookmarks.yaml.\n"
        + json.dumps(groups, indent=2) + "\n"
    )  # fmt: skip
    # The rest is only a start, and changes to it stay.
    manage = "  Manage:\n    style: row\n    columns: 4\n"
    row = f"  {health.GROUP}:\n    style: row\n    columns: 4\n"
    settings = folder / "settings.yaml"
    # One made before the health cards existed.
    if settings.exists() and settings.read_text().endswith(manage):
        settings.write_text(settings.read_text() + row)
    for name, text in {
        "settings.yaml": "title: Home media server\nheaderStyle: clean\nstatusStyle: dot\n"
        "hideVersion: true\ndisableUpdateCheck: true\n"
        "layout:\n  Watch and read:\n    style: row\n    columns: 3\n"
        + manage + row,
        "widgets.yaml": "- datetime:\n    format:\n      dateStyle: full\n      timeStyle: short\n",
        "bookmarks.yaml": "# https://gethomepage.dev/configs/bookmarks/\n",
        "docker.yaml": "", "kubernetes.yaml": "", "proxmox.yaml": "", "custom.css": "", "custom.js": "",
    }.items():  # fmt: skip
        if not (folder / name).exists():
            (folder / name).write_text(text)


def prepare():
    # What gluetun/port.sh logs in to qBittorrent with. Rewritten in place, because
    # the container is given this exact file.
    login = CONFIG / "gluetun/qbittorrent-login"
    login.parent.mkdir(parents=True, exist_ok=True)
    login.touch(mode=0o600)
    login.write_text(urllib.parse.urlencode({"username": USER, "password": QBITTORRENT_PASSWORD}))

    prepare_homepage()
    prepare_books()

    # qBittorrent otherwise makes up a password and only prints it in its log.
    conf = CONFIG / "qbittorrent/qBittorrent/qBittorrent.conf"
    if conf.exists():
        return
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha512", QBITTORRENT_PASSWORD.encode(), salt, 100_000)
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


# An empty Calibre library, from the Calibre-Web project itself.
EMPTY_LIBRARY = "https://raw.githubusercontent.com/janeczku/calibre-web/0.6.28/library/metadata.db"
EMPTY_LIBRARY_SHA256 = "fac2f7e37ef4bc0fb2955e9a3f612604707d4ef573af5c28bd7a8369339f4bd4"


def calibre_web_hash(password):
    """A password the way Calibre-Web stores it, so that it never gets the password."""
    salt = os.urandom(12).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 600_000)
    return f"pbkdf2:sha256:600000${salt}${digest.hex()}"


def prepare_books():
    # Read by calibre-web/prepare.py inside the container.
    login = CONFIG / "calibre-web/setup-login.json"
    login.parent.mkdir(parents=True, exist_ok=True)
    login.touch(mode=0o600)
    names = {
        "admin": USER,
        "admin_hash": calibre_web_hash(PASSWORD),
        "viewer": ENV["VIEWER_USER"],
        "viewer_hash": calibre_web_hash(ENV["VIEWER_PASSWORD"]),
    }
    login.write_text(json.dumps(names))

    library = Path(ENV["DATA_DIR"]) / "media/books/metadata.db"
    if library.exists():
        return
    if any(path.name != ".keep" for path in library.parent.iterdir()):
        raise SetupError(
            f"{library.parent} has files but no metadata.db, so it is not a Calibre library. "
            "Restore metadata.db, or move the files elsewhere and add them in Calibre-Web."
        )
    try:
        data = urllib.request.urlopen(EMPTY_LIBRARY, timeout=30).read()
    except OSError as error:
        raise SetupError(f"could not download the empty book library: {error}") from None
    if hashlib.sha256(data).hexdigest() != EMPTY_LIBRARY_SHA256:
        raise SetupError("the downloaded empty book library is not the expected file")
    library.write_bytes(data)


# --- Calibre-Web -------------------------------------------------------------


def calibre_web_accepts_login():
    books = Client(8083, media=True)
    page = retry(lambda: books.get("/login"))
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    form = {"username": USER, "password": PASSWORD, "csrf_token": token[1] if token else ""}
    try:
        return 'id="logout"' in books.post("/login", form=form)
    except HttpError as error:
        if error.status == 401:
            return False
        raise


def setup_calibre_web():
    if calibre_web_accepts_login():
        return
    # It takes the login from .env when it starts, so a changed one needs a restart.
    subprocess.run(["docker", "compose", "restart", "calibre-web"], stderr=subprocess.DEVNULL, check=True)
    if not calibre_web_accepts_login():
        raise SetupError("Calibre-Web did not accept the admin login. See: docker compose logs calibre-web")


# --- qBittorrent -------------------------------------------------------------


def setup_qbittorrent():
    qbit = Client(8080, "/api/v2")
    qbit.headers["Referer"] = qbit.origin

    def accepts(password):
        # Not repeated when refused: qBittorrent bans an address after a few of those.
        try:
            qbit.post("/auth/login", form={"username": USER, "password": password})
            qbit.get("/app/version")  # refused unless the login worked
            return True
        except HttpError as error:
            if error.status in (401, 403):
                return False
            raise

    if not retry(lambda: accepts(QBITTORRENT_PASSWORD), 20):
        # Earlier versions of this setup gave it the password of the other apps.
        if not (accepts(DOWNLOADS_PASSWORD) or accepts(PASSWORD)):
            raise SetupError(
                "qBittorrent rejected the login in .env. If you changed QBITTORRENT_PASSWORD, "
                "change it in qBittorrent's own settings too."
            )
        qbit.post("/app/setPreferences", form={"json": json.dumps({"web_ui_password": QBITTORRENT_PASSWORD})})
        if not accepts(QBITTORRENT_PASSWORD):
            raise SetupError("qBittorrent did not take the new password")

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
    for category in ("movies", "tv", "music", "books"):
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
            password=DOWNLOADS_PASSWORD,
            passwordConfirmation=DOWNLOADS_PASSWORD,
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
            "password": QBITTORRENT_PASSWORD,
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
        ("settings-auth-password", DOWNLOADS_PASSWORD),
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


# --- Bindery -----------------------------------------------------------------


def setup_bindery():
    bindery = Client(8787, "/api/v1", {"X-Api-Key": ENV["BINDERY_API_KEY"]})
    login = {"username": USER, "password": QBITTORRENT_PASSWORD}
    if retry(lambda: bindery.get("/auth/status"))["setupRequired"]:
        bindery.post("/auth/setup", login)
    try:
        Client(8787, "/api/v1").post("/auth/login", login)
    except HttpError as error:
        if error.status != 401:
            raise
        # The password in .env was changed.
        user = next((u for u in bindery.get("/auth/users") if u["username"] == USER), None)
        if not user:
            raise SetupError(f"Bindery has no user named {USER}") from None
        bindery.put(f"/auth/users/{user['id']}/reset-password", {"password": QBITTORRENT_PASSWORD})

    bindery.put("/setting/import.mode", {"value": "copy"})
    # Calibre-Web takes new books from here.
    bindery.put("/setting/cwa.ingest_path", {"value": "/cwa-book-ingest"})

    def upsert(resource, item):
        old = next((i for i in bindery.get(resource) if i["name"] == item["name"]), None)
        saved = bindery.put(f"{resource}/{old['id']}", item) if old else bindery.post(resource, item)
        path = f"{resource}/{saved['id']}"
        test = bindery.post(f"{path}/test")
        if isinstance(test, dict) and test.get("ok") is False:
            raise SetupError(f"Bindery cannot use {item['name']}: {test.get('error')}")
        return path

    upsert(
        "/downloadclient",
        {
            "name": "qBittorrent",
            "type": "qbittorrent",
            "host": "qbittorrent",
            "port": 8080,
            "username": USER,
            "password": QBITTORRENT_PASSWORD,
            "category": "books",
            "enabled": True,
        },
    )
    prowlarr = upsert(
        "/prowlarr",
        {"name": "Prowlarr", "url": "http://prowlarr:9696", "apiKey": PROWLARR.key, "enabled": True},
    )
    if PROWLARR.get("/indexer"):
        bindery.post(f"{prowlarr}/sync")


# --- Jellyfin ----------------------------------------------------------------


CLIENT_ID = 'MediaBrowser Client="home-media-server", Device="setup", DeviceId="home-media-server", Version="1"'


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


def at_home(subnet, gateway):
    """What counts as home for Jellyfin: every private address, except the other containers.

    Docker passes devices at home on from the gateway of its network, or on Linux with
    their own address. Tailscale is another container, so what comes through it is remote.
    """
    docker, ranges = ipaddress.ip_network(subnet), []
    for private in map(ipaddress.ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        ranges += private.address_exclude(docker) if docker.subnet_of(private) else [private]
    return [f"{gateway}/32"] + [str(network) for network in sorted(ranges)]


def limit_remote(jellyfin=None):
    """Set how much Jellyfin sends to a device that is not at home. Applies at once."""
    if not jellyfin:
        jellyfin = jellyfin_client()
        jellyfin_login(jellyfin)
    # Looked up each time, because Docker can give the network other addresses.
    details = "{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}} {{end}}"
    command = ["docker", "network", "inspect", "home-media-server_default", "-f", details]
    subnet, gateway = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout.decode().split()[:2]
    home = at_home(subnet, gateway)
    network = jellyfin.get("/System/Configuration/network")
    if network["LocalNetworkSubnets"] != home:
        jellyfin.post("/System/Configuration/network", {**network, "LocalNetworkSubnets": home})
    settings, limit = jellyfin.get("/System/Configuration"), int(float(ENV["REMOTE_LIMIT_MBPS"]) * 1_000_000)
    if settings["RemoteClientBitrateLimit"] != limit:
        jellyfin.post("/System/Configuration", {**settings, "RemoteClientBitrateLimit": limit})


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
    limit_remote(jellyfin)

    # For watching. The admin login can delete media, so it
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
        run("Bindery", setup_bindery)
    run("Seerr", setup_seerr)
    run("Calibre-Web", setup_calibre_web)
    if TORRENTS:
        report_health()

    print("\nDone. The logins are in .env:")
    print("  VIEWER_USER and VIEWER_PASSWORD  for watching, requesting and reading")
    print("  ADMIN_USER and ADMIN_PASSWORD    for managing Jellyfin, Seerr and Calibre-Web, on this computer")
    if TORRENTS:
        print("  ADMIN_USER and QBITTORRENT_PASSWORD  for qBittorrent and Bindery, on this computer")
        print("  ADMIN_USER and DOWNLOADS_PASSWORD  for all other apps, on this computer")
    print()
    page = ENV["HOMEPAGE_PORT"]
    print(f"  Start page   http://localhost{'' if page == '80' else ':' + page}  links to all of these")
    for name, port, purpose, _ in apps_on_page():
        print(f"  {name:<12} http://localhost:{port}  {purpose}")
    lan = ENV["LAN_ADDRESS"]
    if ENV["MEDIA_BIND"] == "0.0.0.0" and lan != "localhost":
        print("\nOn your TV, phone and other devices at home:")
        print(f"  Jellyfin     http://{lan}:8096")
        print(f"  Seerr        http://{lan}:5055")
        print(f"  Calibre-Web  http://{lan}:8083")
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
        "limit-remote": limit_remote,
        "busy": lambda: print("yes" if busy() else "no"),
    }
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit("usage: configure.py prepare|connect|busy|limit-remote (run ./setup.sh instead)")
    try:
        commands[sys.argv[1]]()
    except SetupError as error:
        sys.exit(f"Error: {error}")
