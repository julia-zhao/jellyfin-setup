# Design

How the parts of the media server fit together, and why. For installing and using it, see the [README](../README.md).

## Networks and boundaries

```mermaid
flowchart TB
  subgraph lan["Home network"]
    devices(["TV, phone, Kobo,<br/>other computers"])
  end

  subgraph pc["This computer"]
    browser(["Your browser"])
    backup["<b>Weekly backup</b><br/>if turned on"]

    subgraph docker["Docker"]
      subgraph open["Open to the home network"]
        seerr["<b>Seerr</b><br/>:5055"]
        jellyfin["<b>Jellyfin</b><br/>:8096"]
        books["<b>Calibre-Web</b><br/>:8083<br/>on a network of its own"]
      end

      subgraph zone["VPN zone: gluetun's network and firewall. Open to this computer only"]
        subgraph apps["Apps that search or download"]
          others["<b>Prowlarr</b> :9696<br/><b>qBittorrent</b> :8080<br/><b>Bazarr</b> :6767"]
          bindery["<b>Bindery</b><br/>:8787"]
          arr["<b>Sonarr</b> :8989<br/><b>Radarr</b> :7878<br/><b>Lidarr</b> :8686"]
        end
        tunnel{{"<b>gluetun</b>"}}
      end

      tailscale["<b>Tailscale</b><br/>off unless turned on"]
      homepage["<b>Homepage</b><br/>links to the apps"]
    end
  end

  subgraph travel["Away from home"]
    away(["Your phone or laptop"])
  end

  subgraph internet["Internet"]
    vpn{{"<b>VPN provider</b>"}}
    peers["Torrent peers"]
    indexers["Indexers"]
    sites["Film, show and book details,<br/>subtitles, Kobo store"]
    drive["Google Drive"]
  end

  browser -->|"web pages only"| zone
  browser --> open
  devices --> open
  away -.->|"encrypted, over the internet"| tailscale
  tailscale -.->|"these three ports only"| open
  seerr -->|requests| arr
  arr -->|"new files"| jellyfin
  bindery -->|"new books, through<br/>a shared folder"| books
  open -->|"normal connection"| sites
  apps ==> tunnel
  tunnel ==>|"encrypted, the only way out"| vpn
  vpn ==> peers & indexers & sites
  browser --> homepage
  backup -->|"encrypted"| drive

  classDef user fill:#e2e8f0,stroke:#64748b,color:#0f172a
  classDef media fill:#dbeafe,stroke:#2563eb,color:#0f172a
  classDef vpn fill:#dcfce7,stroke:#16a34a,color:#0f172a
  classDef remote fill:#fef3c7,stroke:#d97706,color:#0f172a
  class away,devices,browser,peers,indexers,sites,homepage,backup,drive user
  class seerr,jellyfin,books media
  class arr,bindery,others,tunnel,vpn vpn
  class tailscale remote
  style travel fill:#d9770614,stroke:#d97706
  style lan fill:#64748b14,stroke:#64748b
  style internet fill:#64748b14,stroke:#64748b
  style pc fill:#64748b0d,stroke:#64748b
  style docker fill:#64748b14,stroke:#64748b,stroke-dasharray:4
  style open fill:#2563eb1f,stroke:#2563eb
  style zone fill:#16a34a1f,stroke:#16a34a,stroke-width:3px
  style apps fill:#16a34a14,stroke:#16a34a,stroke-dasharray:4
  linkStyle 9,10,11,12,13 stroke:#16a34a,stroke-width:3px
  linkStyle 3,4 stroke:#d97706,stroke-width:2px
```

Green is behind the VPN, blue is open to the home network, yellow is remote access, and grey is everything else.

| Boundary | What enforces it |
| --- | --- |
| Home network can reach only Jellyfin, Seerr and Calibre-Web | Port bindings: `MEDIA_BIND` is `0.0.0.0`, `ADMIN_BIND` is `127.0.0.1` |
| Devices find Jellyfin by themselves | Port 7359 (UDP) answers with `LAN_ADDRESS`, which setup looks up on each run |
| Every app needs a login, except the start page | Homepage has none, so it only opens on this computer and holds no password or key, nor the text of an error. In the others, setup sets an admin login from `.env`. TVs and phones use a separate viewer login, which can only watch, request and read. A Kobo uses a key of its own, with the rights of the viewer. |
| A break-in to an app open to the home network does not open the rest | Three admin passwords: `ADMIN_PASSWORD` for Jellyfin, Seerr and Calibre-Web, `QBITTORRENT_PASSWORD` for qBittorrent and Bindery, `DOWNLOADS_PASSWORD` for the rest of the VPN zone. Jellyfin, Seerr and Calibre-Web never get the last two, and Bindery never gets the last one. |
| Jellyfin and Seerr reach only Sonarr and Radarr in the VPN zone | A firewall rule. Partly, see known limits |
| The start page is apart from the other apps | It is alone in the Docker network `homepage`. Partly, see known limits |
| Calibre-Web is apart from the other apps | It is in a Docker network of its own, `books`, which only Tailscale joins while remote access is on. It shares one folder with Bindery, for new books. Partly, see known limits |
| Bindery, the youngest app, can do the least | It runs without any rights, cannot change its own container, and sees only the folders for books. Partly, see known limits |
| A broken-into app stays in its container | Each container starts with few rights, cannot gain more, and cannot control Docker |
| Nothing can contact a torrent site or peer outside the VPN | Every app that searches or downloads has no network of its own, and gluetun's firewall blocks the rest (see below) |
| Strangers on the internet can reach nothing | No router ports are opened. Remote access is off by default, and when on it only lets in devices signed in to your Tailscale network (see below). |

Containers reach each other by service name, such as `http://radarr:7878`. The names of the apps in the VPN zone are aliases of gluetun.

Jellyfin and Seerr share a Docker network with gluetun, because Seerr passes requests to Sonarr and Radarr, and those tell Jellyfin about new files. A firewall rule in `gluetun/post-rules.txt` keeps the two away from the other apps in the zone on that network.

**Known limits.** With Docker Desktop, any container can open the web pages of all apps through this computer's own ports (`host.docker.internal`), whichever network it is in. Those requests look like ones from your browser, so a firewall rule cannot tell them apart. What stops a broken-into app there is that every app but the start page asks for a login, and that the VPN zone has its own passwords. This does not give any app a way around the VPN.

Jellyfin, Seerr and Calibre-Web can still reach other devices at home, such as the router, because Docker Desktop offers no lasting way to block that. Seerr holds the API keys of Sonarr and Radarr, which it needs to pass on requests, so a break-in to Seerr does reach those two. The connection to these three is not encrypted, which is why the admin login should stay on this computer. Through Tailscale it is encrypted.

Bindery has to know the login of qBittorrent and the API key of Prowlarr. The apps in the VPN zone also share one network, so no firewall rule stands between them. A break-in to Bindery therefore reaches those two, and through Prowlarr possibly Sonarr, Radarr and Lidarr, but it stays behind the VPN.

Calibre-Web opens each book that Bindery passes on, by itself. A harmful file made for a flaw in it would run there, in the container that is open to the home network.

## How a request flows

```mermaid
flowchart LR
  you(["You"]) -->|request| seerr["Seerr"]
  seerr -->|"film or show"| arr["Radarr or Sonarr"]
  arr -->|search| prowlarr["Prowlarr"]
  prowlarr -->|results| arr
  arr -->|"best match"| qbit["qBittorrent"]
  qbit -->|"finished file"| arr
  arr -->|"link into library"| jellyfin["Jellyfin"]
  bazarr["Bazarr"] -->|subtitles| jellyfin
  jellyfin -->|watch| you

  classDef user fill:#e2e8f0,stroke:#64748b,color:#0f172a
  classDef media fill:#dbeafe,stroke:#2563eb,color:#0f172a
  classDef vpn fill:#dcfce7,stroke:#16a34a,color:#0f172a
  class you user
  class seerr,jellyfin media
  class arr,prowlarr,qbit,bazarr vpn
```

Books take their own way, starting in Bindery on this computer:

```mermaid
flowchart LR
  you(["You"]) -->|"add a book"| bindery["Bindery"]
  you -->|upload| books["Calibre-Web"]
  bindery -->|search| prowlarr["Prowlarr"]
  prowlarr -->|results| bindery
  bindery -->|"best match"| qbit["qBittorrent"]
  qbit -->|"finished file"| bindery
  bindery -->|"copy, through books-ingest"| books
  books -->|"sync over Wi-Fi"| kobo(["Kobo"])

  classDef user fill:#e2e8f0,stroke:#64748b,color:#0f172a
  classDef media fill:#dbeafe,stroke:#2563eb,color:#0f172a
  classDef vpn fill:#dcfce7,stroke:#16a34a,color:#0f172a
  class you,kobo user
  class books media
  class bindery,prowlarr,qbit vpn
```

| Component | Role |
| --- | --- |
| Jellyfin | Plays the library |
| Seerr | Request page. Signs in with Jellyfin accounts. |
| Sonarr, Radarr, Lidarr | Pick, name and file shows, movies and music. Music is requested in Lidarr itself; Seerr does not handle it. |
| Prowlarr | Holds the list of indexers. Sonarr, Radarr, Lidarr and Bindery get their indexers from it. |
| Bazarr | Finds subtitles for what Sonarr and Radarr have |
| qBittorrent | Downloads |
| Homepage | Start page with links to the apps, and the health of the server. On Docker Desktop it also shows whether each app answers. |
| gluetun | VPN connection and firewall for every app that searches or downloads |
| Bindery | Finds and downloads ebooks, and passes them to Calibre-Web. Seerr cannot request books. |
| Calibre-Web | Holds the ebook library: read books, add your own, and send them to a Kobo. This is the variant Calibre-Web Automated, which adds what Bindery puts in a folder. |

## Books and the Kobo

A Kobo asks one address for its books and its store. `./setup.sh --kobo` replaces that address on a plugged-in Kobo with Calibre-Web's, including the key, and keeps a copy of the original settings on the device. After that it syncs over Wi-Fi, at home only.

- **From Bindery.** Bindery copies each finished ebook into `books-ingest`. Calibre-Web adds it to the library within about a minute and removes it from there.
- **Format.** Calibre-Web turns EPUB into Kobo's own format when the Kobo first asks for a book.
- **Store.** Calibre-Web passes on whatever it does not know, so Kobo's store and library loans go through this computer. When the server is off, the Kobo cannot sync those either.
- **Store sign-in.** When a Kobo's sign-in has expired, the store says so with an empty answer. Calibre-Web hides that and gives the Kobo a list of its own, without OverDrive. `calibre-web/kobo_fix.py` changes this at every start, so the Kobo hears it and can renew its sign-in. If an update changes that part of Calibre-Web, the fix is left out and the log says so.
- **Address.** The Kobo remembers `LAN_ADDRESS`. If that changes, `--kobo` has to be run again.
- **Login.** The image comes with a well-known password. The container starts with `calibre-web/prepare.sh`, which replaces it before it starts anything else, every time. It gets our passwords only as hashes, not in a readable form. If it cannot, the website stays off.

## Remote access

`./setup.sh --remote on 14d` opens Jellyfin, Seerr and Calibre-Web to your own devices for 14 days. Without a number it stays on until `./setup.sh --remote off`. It uses Tailscale, a private network that only devices signed in to your account can join.

- **Off means gone.** The container only exists while remote access is on. It has to be turned on at home, before leaving.
- **Three ports only.** Tailscale runs in a container without rights and passes on what `tailscale/serve.json` lists. Installed on Windows itself, it would offer everything that is open on this computer, and would not follow this switch. Setup warns when it finds it there.
- **If it were broken into,** the container could reach what Jellyfin, Seerr and Calibre-Web can (see known limits), but not control Docker or get around the VPN.
- **It ends on time.** `tailscale/start.sh` stops Tailscale at the end date by itself. The daily check then removes the container and turns sleep back on, so that part can take a day longer.
- **Sleep.** While it is on, Windows does not sleep when plugged in. The earlier setting is kept in `.env` and put back, unless someone changed it meanwhile. On Linux this is left alone.
- **Sign-in.** The first time, setup shows an address to sign in at. The key made then is in `CONFIG_DIR/tailscale`, so later it connects by itself until Tailscale asks for a new sign-in.
- **What it rests on.** Whoever gets into the Tailscale account can add a device, and would then see the login pages of the three apps. Tailscale, the company, sees which devices connect and when, but not what they send.
- **Speed.** From inside Docker Desktop a direct connection often fails, and then the traffic takes a detour through Tailscale's relays, still encrypted. That can be too slow for video in full quality.
- **Video quality.** So Jellyfin converts what is over 2 Mbps for a device that comes in through Tailscale. `./setup.sh --remote limit` changes that number or turns the limit off, and it is kept in `.env` as `REMOTE_LIMIT_MBPS`. Jellyfin tells the devices apart by address: those at home come from the gateway of the Docker network, the Tailscale container from another address in it. Setup looks that network up on each run, as Docker can change it. Devices at home always get full quality.

It has nothing to do with the VPN for torrents, which stays as described next.

## Torrents and the VPN

Everything that searches for media, downloads or manages downloads runs in the VPN zone. So it does not matter what is set in those apps: an indexer added directly in Sonarr, Redirect in Prowlarr or a torrent site as a subtitle source still goes through the VPN. There is no setting to run them without it. Several things each stop a leak:

1. **No own network.** The apps run with `network_mode: service:gluetun`, so they only have the network gluetun gives them. Name lookups go through the tunnel too.
2. **Firewall.** gluetun drops all outgoing traffic except into the tunnel, to the VPN server, and to Jellyfin and Seerr. `docker-compose.yml` fixes the settings that could loosen it, so `vpn.env` cannot.
3. **No leftovers.** When a tunnel collapses, connections that were open could carry on over the normal network. The first rule in `gluetun/post-rules.txt` drops them.
4. **Bound to the tunnel.** qBittorrent itself is set to use only the tunnel's interface, `tun0`.
5. **Off by default.** Until `vpn.env` is filled in, only Jellyfin, Seerr, Calibre-Web and Homepage are started.
6. **Tested on each setup and update.** Setup tries to get out of the VPN zone over the normal connection. If that works, it stops the apps in the zone.

| If | Then |
| --- | --- |
| The VPN drops | Transfers stall. gluetun notices within a few minutes and reconnects, and transfers resume by themselves. |
| The gluetun container restarts | The other apps in the zone have no network and show as unhealthy. `./setup.sh` repairs it. |
| `vpn.env` is wrong | Setup stops with an error, and no app in the zone starts |

**Listening port.** Proton hands out a port that lets more peers connect. gluetun runs `gluetun/port.sh` to pass it to qBittorrent, and again after each reconnect. The script then makes qBittorrent look for peers again, which it does not do by itself after a drop. It logs in with a file that setup writes. Sharing the network is not enough to control qBittorrent: only Sonarr, Radarr, Lidarr and Bindery are also given its login.

What the VPN does not cover:

- The backup goes to Google Drive over the normal connection.
- Homepage only links to the apps. Your browser loads its icons from a public site (jsDelivr).
- Tailscale uses the normal connection while remote access is on. It carries only the three apps below.
- Jellyfin, Seerr and Calibre-Web use the normal connection, for film, show and book details, pictures and the Kobo store. None of them searches for media or downloads it: Seerr only tells Sonarr or Radarr which title is wanted, and everything after that happens in the VPN zone. Unlike in the zone, this rests on what the three apps do, not on a block. Do not add plugins to Jellyfin that search or download.
- It hides the home IP address from peers and sites, but it is not complete anonymity. The VPN provider knows the home address and, usually, who pays.

## Files

```
DATA_DIR                     mounted at /data
├── torrents/{movies,tv,music,books}   downloads, written by qBittorrent
├── media/{movies,tv,music}            library, read by Jellyfin
├── media/books                        Calibre library, managed by Calibre-Web
└── media/books-bindery                Bindery's own copy of the books it found
CONFIG_DIR/<app>                   each app's settings and database
CONFIG_DIR/homepage                the start page: services.yaml is rewritten by the scripts, the rest is yours
CONFIG_DIR/books-ingest            new books on their way from Bindery to Calibre-Web
```

- **One folder for both.** Downloads and library share a drive, so a finished film, show or album is hardlinked: it appears in both places but is stored once, and seeding can go on. Ebooks are copied instead, as they are small and Calibre-Web changes its copy.
- **`.keep` files.** Jellyfin skips an empty library folder and ignores updates about it. Without these, the first item in each library would only appear at the next scheduled scan.
- **Library updates.** Folder watching does not work on Windows drives, so Sonarr, Radarr and Lidarr tell Jellyfin about new files. An item shows up after about a minute.
- **`books-ingest` is with the settings,** not the media, because Calibre-Web watches that folder.
- **Books.** `metadata.db` in `media/books` is the list of books, in the format of the Calibre program. Setup starts with an empty one from the Calibre-Web project, checked against a known checksum. Do not open the library in Calibre while Calibre-Web runs, as both write to that file.

## Setup

`setup.sh` is the only entry point, and it can be run again at any time.

1. It checks that every tool it calls is installed and recent enough, and installs missing ones where it can. Docker is started in step 3.
2. `state.py guard` stops if a library or settings recorded earlier are missing, before anything changes.
3. It starts Docker, fills in missing values in `.env`, and creates the folders and an empty book library.
4. `docker compose up` starts the containers and waits until they are healthy.
5. It checks that the VPN zone cannot use the normal connection.
6. `configure.py connect` sets up the admin logins, the viewer login, and connections through each app's API.
7. `state.py record` writes the setup file, and `health.py` the health cards on the start page.
8. `host.py schedule` turns the daily check on, or off if neither updates, backups nor an end of remote access need it.

| File (none are in git) | Holds | If lost |
| --- | --- | --- |
| `.env` | Settings, logins, API keys | Restore it, or start over with new app settings |
| `vpn.env` | VPN credentials | Fill it in again |
| `.setup-state.json` | What was installed, where and when, and the last update and backup | Run `./setup.sh` |
| `.rclone.conf` | Access to the backup folder in Google Drive | Sign in again with `./setup.sh --backup` |

`./setup.sh --save-logins` can copy the four logins and what the backup needs from `.env` to 1Password. It runs only when asked for, and the server never needs 1Password. The API keys and VPN key are not copied.

## Backup

`./setup.sh --backup` makes a backup in Google Drive, and turns on a weekly one. It is off until then. `scripts/backup.py` does the work:

1. It pauses the apps, so that no database is half written, packs the files and lets the apps go on. That takes seconds. gluetun is not paused, so the VPN stays up.
2. rclone encrypts the file on this computer and uploads it under a temporary name.
3. rclone compares what arrived with the file here. Only then does the new backup take the place of the old one, which goes to the bin of Google Drive.

- **What is in it.** `.env`, `vpn.env`, `CONFIG_DIR` and `media/books`. Not films, shows and music, nor what Jellyfin makes again by itself.
- **Encryption.** rclone's `crypt`: XSalsa20-Poly1305, with a key made from `BACKUP_PASSWORD` by scrypt. Google sees the size and time, but no names or contents. A changed or damaged file does not open.
- **The password** is in `.env`, so that the weekly backup needs nobody. It has to be kept somewhere else too: without it, the backup is worth nothing.
- **Access.** rclone signs in with a Google client ID of your own, as its shared one stops working during 2026. It only sees files that this client ID made, so a restore needs the same one. The Google account can make a new secret for it. Whoever gets into this computer could delete the backup.
- **One copy.** A mistake that goes unnoticed for a week is in the backup too. The bin of Google Drive and the copies from before updates in `backups/` help for a while.
- **Restore.** `./setup.sh --restore` downloads it, asks before it changes anything, and keeps what was there in `backups/`. On a new computer it needs the repo, the Google account, the client ID with its secret, and the password. `./setup.sh` then starts the server.

`backups/` also holds copies from before updates and restores, on the same drive as the settings.

## Updates

`setup.sh` makes a schedule: a Windows scheduled task in WSL, or a systemd user timer on Linux. Each day at 5:00 it runs `scripts/update.sh`, which does nothing until a week has passed since the last update. A backup that is due comes first, so that it holds settings that work.

1. It waits a day if Docker is not running or someone is watching.
2. It downloads the new versions while the old ones keep running, and ends here if there are none.
3. It stops the apps and saves `CONFIG_DIR` to `backups/`, keeping the last two.
4. It runs `setup.sh`, which starts the new versions, tests the VPN block, and connects the apps. That is also the test of the update.
5. If any of it fails, it puts back both the old versions and the settings. The settings matter because an update can change a database so that the old version cannot read it.

The same check makes the weekly backup and cleans up after remote access with an end date, so for these the schedule also runs with `AUTO_UPDATE=off`.

**Health on the start page.** `scripts/health.py` writes four cards into Homepage's own settings: apps and VPN, backup, updates and drive space. So Homepage itself needs no access to anything. They are written after setup, updates, backups and `--status`, and at the end of each daily check. The first card has the date, because they do not change in between: only the dots next to the apps are live. Nothing is sent to anyone, so a problem is only seen by who opens the page.

The daily check runs on the host because a container doing this would need control over Docker, and with that over the whole computer. Updates to this repo and to Docker itself are not included.

## Choices worth knowing

- **API keys are made by setup, not by the apps,** so the apps can be connected without anyone copying keys.
- **Images use `latest`.** Security fixes arrive by themselves, but so would a compromised release: the update test only notices apps that stop working. When an update changes an API that `configure.py` uses, the update is undone until that script is fixed.
- **No indexers are included.** Choosing them is up to you.
- **Docker Desktop on Windows** makes the ports reachable from the home network without extra WSL setup. It cannot use an AMD or Intel graphics card for converting video, so that runs on the processor.
