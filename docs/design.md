# Design

How the parts of the media server fit together, and why. For installing and using it, see the [README](../README.md).

## Networks and boundaries

```mermaid
flowchart TB
  subgraph internet["Internet"]
    peers["Torrent peers"]
    vpn["VPN provider"]
    indexers["Indexers"]
    sites["Film and show details,<br/>subtitles"]
  end

  subgraph lan["Home network"]
    devices["TV, phone, other computers"]
  end

  subgraph pc["This computer"]
    browser["Your browser"]

    subgraph docker["Docker"]
      subgraph open["Open to the home network"]
        jellyfin["Jellyfin :8096"]
        seerr["Seerr :5055"]
      end

      subgraph zone["VPN zone: gluetun's network and firewall. Open to this computer only"]
        arr["Sonarr :8989<br/>Radarr :7878<br/>Lidarr :8686"]
        bazarr["Bazarr :6767"]
        prowlarr["Prowlarr :9696"]
        qbit["qBittorrent :8080"]
        tunnel["gluetun"]
      end
    end
  end

  devices --> open
  browser --> open
  browser -->|"web pages only"| zone
  seerr -->|requests| arr
  arr -->|"new files"| jellyfin
  open -->|"normal connection"| sites
  arr --> tunnel
  bazarr --> tunnel
  prowlarr --> tunnel
  qbit --> tunnel
  tunnel ==>|"encrypted, the only way out"| vpn
  vpn ==> peers
  vpn ==> indexers
  vpn ==> sites
```

| Boundary | What enforces it |
| --- | --- |
| Home network can reach only Jellyfin and Seerr | Port bindings: `MEDIA_BIND` is `0.0.0.0`, `ADMIN_BIND` is `127.0.0.1` |
| Devices find Jellyfin by themselves | Port 7359 (UDP) answers with `LAN_ADDRESS`, which setup looks up on each run |
| Every app needs a login | Setup sets the admin login from `.env` in each app. TVs and phones use a separate viewer login, which can only watch and request. |
| Jellyfin and Seerr reach only Sonarr and Radarr in the VPN zone | A firewall rule, see below |
| A broken-into app stays in its container | Each container starts with few rights, cannot gain more, and cannot control Docker |
| Nothing can contact a torrent site or peer outside the VPN | Every app but Jellyfin and Seerr has no network of its own, and gluetun's firewall blocks the rest (see below) |
| Nothing is reachable from the internet | No router ports are opened, and there is no remote access. |

Containers reach each other by service name, such as `http://radarr:7878`. The names of the apps in the VPN zone are aliases of gluetun.

Jellyfin and Seerr share a Docker network with gluetun, because Seerr passes requests to Sonarr and Radarr, and those tell Jellyfin about new files. A firewall rule in `gluetun/post-rules.txt` keeps the two away from the other apps in the zone.

**Known limits.** Jellyfin and Seerr can still reach other devices at home, such as the router, because Docker Desktop offers no lasting way to block that. Seerr holds the API keys of Sonarr and Radarr, which it needs to pass on requests. The connection to Jellyfin and Seerr is not encrypted, which is why the admin login should stay on this computer.

## How a request flows

```mermaid
flowchart LR
  you["You"] -->|request| seerr["Seerr"]
  seerr -->|"film or show"| arr["Radarr or Sonarr"]
  arr -->|search| prowlarr["Prowlarr"]
  prowlarr -->|results| arr
  arr -->|"best match"| qbit["qBittorrent"]
  qbit -->|"finished file"| arr
  arr -->|"link into library"| jellyfin["Jellyfin"]
  bazarr["Bazarr"] -->|subtitles| jellyfin
  jellyfin -->|watch| you
```

| Component | Role |
| --- | --- |
| Jellyfin | Plays the library |
| Seerr | Request page. Signs in with Jellyfin accounts. |
| Sonarr, Radarr, Lidarr | Pick, name and file shows, movies and music. Music is requested in Lidarr itself; Seerr does not handle it. |
| Prowlarr | Holds the list of indexers. The three above search and fetch `.torrent` files through it, never directly. |
| Bazarr | Finds subtitles for what Sonarr and Radarr have |
| qBittorrent | Downloads |
| gluetun | VPN connection and firewall for every app but Jellyfin and Seerr |

## Torrents and the VPN

Everything that searches, downloads or manages downloads runs in the VPN zone. So it does not matter what is set in those apps: an indexer added directly in Sonarr, Redirect in Prowlarr or a torrent site as a subtitle source still goes through the VPN. There is no setting to run them without it. Several things each stop a leak:

1. **No own network.** The apps run with `network_mode: service:gluetun`, so they only have the network gluetun gives them. Name lookups go through the tunnel too.
2. **Firewall.** gluetun drops all outgoing traffic except into the tunnel, to the VPN server, and to Jellyfin and Seerr. `docker-compose.yml` fixes the settings that could loosen it, so `vpn.env` cannot.
3. **No leftovers.** When a tunnel collapses, connections that were open could carry on over the normal network. The first rule in `gluetun/post-rules.txt` drops them.
4. **Bound to the tunnel.** qBittorrent itself is set to use only the tunnel's interface, `tun0`.
5. **Off by default.** Until `vpn.env` is filled in, only Jellyfin and Seerr are started.
6. **Tested on each setup and update.** Setup tries to get out of the VPN zone over the normal connection. If that works, it stops the apps in the zone.

| If | Then |
| --- | --- |
| The VPN drops | Transfers stall. gluetun notices within a few minutes and reconnects, and transfers resume by themselves. |
| The gluetun container restarts | The other apps in the zone have no network and show as unhealthy. `./setup.sh` repairs it. |
| `vpn.env` is wrong | Setup stops with an error, and no app in the zone starts |

**Listening port.** Proton hands out a port that lets more peers connect. gluetun runs `gluetun/port.sh` to pass it to qBittorrent, and again after each reconnect. The script then makes qBittorrent look for peers again, which it does not do by itself after a drop. It logs in with a file that setup writes. Sharing the network is not enough to control qBittorrent: only Sonarr, Radarr and Lidarr are also given its login.

What the VPN does not cover:

- Jellyfin and Seerr use the normal connection, for film and show details and posters. Neither searches or downloads: Seerr only tells Sonarr or Radarr which title is wanted, and everything after that happens in the VPN zone. Unlike in the zone, this rests on what the two apps do, not on a block. Do not add plugins to Jellyfin that search or download.
- It hides the home IP address from peers and sites, but it is not complete anonymity. The VPN provider knows the home address and, usually, who pays.

## Files

```
DATA_DIR                     mounted at /data
├── torrents/{movies,tv,music}   downloads, written by qBittorrent
└── media/{movies,tv,music}      library, read by Jellyfin
CONFIG_DIR/<app>             each app's settings and database
```

- **One folder for both.** Downloads and library share a drive, so a finished file is hardlinked: it appears in both places but is stored once, and seeding can go on.
- **`.keep` files.** Jellyfin skips an empty library folder and ignores updates about it. Without these, the first item in each library would only appear at the next scheduled scan.
- **Library updates.** Folder watching does not work on Windows drives, so Sonarr, Radarr and Lidarr tell Jellyfin about new files. An item shows up after about a minute.

## Setup

`setup.sh` is the only entry point, and it can be run again at any time.

1. It checks that every tool it calls is installed and recent enough, and installs missing ones where it can. Docker is started in step 3.
2. `state.py guard` stops if a library or settings recorded earlier are missing, before anything changes.
3. It starts Docker, fills in missing values in `.env`, and creates the folders.
4. `docker compose up` starts the containers and waits until they are healthy.
5. It checks that the VPN zone cannot use the normal connection.
6. `configure.py connect` sets up logins, including the viewer login, and connections through each app's API.
7. `state.py record` writes the setup file.
8. `host.py schedule` turns the weekly update on, or off if `AUTO_UPDATE=off`.

| File (none are in git) | Holds | If lost |
| --- | --- | --- |
| `.env` | Settings, login, API keys | Restore it, or start over with new app settings |
| `vpn.env` | VPN credentials | Fill it in again |
| `.setup-state.json` | What was installed, where and when | Run `./setup.sh` |

`./setup.sh --save-logins` can copy the two logins from `.env` to 1Password. It runs only when asked for, and the server never needs 1Password. The API keys and VPN key are not copied.

Back up `.env`, `vpn.env` and `CONFIG_DIR`. `backups/` only holds copies from before updates, on the same drive.

## Updates

`setup.sh` makes a schedule: a Windows scheduled task in WSL, or a systemd user timer on Linux. Each day at 5:00 it runs `scripts/update.sh`, which does nothing until a week has passed since the last update.

1. It waits a day if Docker is not running or someone is watching.
2. It downloads the new versions while the old ones keep running, and ends here if there are none.
3. It stops the apps and saves `CONFIG_DIR` to `backups/`, keeping the last two.
4. It runs `setup.sh`, which starts the new versions, tests the VPN block, and connects the apps. That is also the test of the update.
5. If any of it fails, it puts back both the old versions and the settings. The settings matter because an update can change a database so that the old version cannot read it.

It runs on the host because a container doing this would need control over Docker, and with that over the whole computer. Updates to this repo and to Docker itself are not included.

## Choices worth knowing

- **API keys are made by setup, not by the apps,** so the apps can be connected without anyone copying keys.
- **Images use `latest`.** Security fixes arrive by themselves, but so would a compromised release: the update test only notices apps that stop working. When an update changes an API that `configure.py` uses, the update is undone until that script is fixed.
- **No indexers are included.** Choosing them is up to you.
- **Docker Desktop on Windows** makes the ports reachable from the home network without extra WSL setup. It cannot use an AMD or Intel graphics card for converting video, so that runs on the processor.
