---
name: home-media-server
description: Set up, repair, check or change the user's Jellyfin media server (Jellyfin, Seerr, Sonarr, Radarr, Lidarr, Prowlarr, Bazarr, Bindery, qBittorrent behind a VPN, and Calibre-Web for ebooks and Kobo sync) from the home-media-server repository, for use on the home network and, when turned on, while travelling.
---

# Jellyfin media server setup

`./setup.sh` does the whole installation. This skill covers what to settle before running it, how to check the result, and the steps only the user can do.

## Decisions to keep

The user settled these. Follow them in every change, and ask before going against one. The reasons are in `docs/design.md`.

- **Nothing contacts a torrent site or peer from the home connection.** Every app but Jellyfin, Seerr, Calibre-Web, Homepage and Tailscale runs only inside the VPN container's network, whatever is set in it. If the VPN drops, their connection drops too. There is no setting to bypass this, so do not add one, and do not download a torrent any other way, even as a test. A home-made VPN server is no substitute: its traffic still leaves from the home address.
- **Indexers go in Prowlarr,** which passes them to the other apps. Presets never include a torrent site.
- **Remote access is off by default,** and only through `./setup.sh --remote on`, which runs Tailscale in a container that passes on Jellyfin, Seerr and Calibre-Web and nothing else. Do not turn it on unless the user asks. Do not install Tailscale on the computer itself, use its Funnel, subnet routes or exit node, open router ports or add a reverse proxy.
- **At home,** Jellyfin, Seerr and Calibre-Web are open to the home network, and every other app only to this computer.
- **The admin login stays on this computer.** TVs, phones and other people use the viewer login, which can watch, request and read but not manage.
- **Three admin passwords.** `ADMIN_PASSWORD` is for the apps open to the home network (Jellyfin, Seerr, Calibre-Web), `QBITTORRENT_PASSWORD` for qBittorrent and Bindery, `DOWNLOADS_PASSWORD` for the other apps behind the VPN. Never give one group the password of another, not even in a settings file, so that a break-in there does not open the rest. Sonarr, Radarr and Lidarr are the exception: they need the login of qBittorrent.
- **Bindery gets as little as possible.** It is a young app. It stays behind the VPN and open to this computer only, sees only the folders for books, and sends no usage data. It has one shared library: its serious known flaws were in the mode with separate ones (`BINDERY_ENFORCE_TENANCY`), so leave that off.
- **Apps update weekly by themselves,** and a failed update is undone. Do not replace this with a container that controls Docker: access to Docker is access to the whole computer.
- **Containers get as few rights as possible.** Keep `no-new-privileges`, the dropped capabilities, and the firewall rule that lets Jellyfin and Seerr reach only Sonarr and Radarr in the VPN zone. Calibre-Web has a network of its own. With Docker Desktop these only separate the apps partly (see known limits in the design doc), so every app must keep its login. The start page (Homepage) has none: never give it an API key, a password or access to Docker, not even for its widgets, and keep it on this computer only.
- **The user chooses where media lives.** Ask, and use the default only as a fallback.
- **An existing library is never replaced silently.** Start from `./setup.sh --status`, and respect setup when it refuses.
- **Secrets stay out of git and out of the chat.** They belong in `.env` and `vpn.env`, which are ignored along with any copies. The repo is public, and so is `vpn.env.example`: never put a real value in it.
- **The backup is encrypted before it leaves the computer,** and rclone gets access only to files it made. Do not upload settings any other way.
- **Do not promise complete anonymity.** The VPN hides the home address from peers and indexers, but the provider knows it. Jellyfin and Seerr fetch film details and posters, and Calibre-Web book details, over the normal connection.

## Files

- `setup.sh`: the one entry point. Checks for every tool the scripts call (`check_tools`; add new ones there), starts or installs Docker, writes `.env`, creates folders, starts the containers, connects the apps, links this skill. Safe to re-run.
- `scripts/configure.py`: configures every app through its API. Called by `setup.sh`.
- `scripts/update.sh`: the updater, behind `./setup.sh --update`. Backs up `config/` to `backups/`, updates, and undoes it all if setup then fails. Logs to `update.log`.
- `docker-compose.yml`: all services. gluetun (the VPN) and every app but Jellyfin, Seerr, Calibre-Web, Homepage and Tailscale are in the `torrents` profile, which setup turns on through `COMPOSE_PROFILES` in `.env` once `vpn.env` is filled in.
- `docs/design.md`: how the parts fit together, with a network diagram. Read it before changing the structure.
- `scripts/backup.py`: the encrypted backup to Google Drive, behind `./setup.sh --backup`, `--backup off` and `--restore`. `scripts/configure_env.py` changes lines in `.env`.
- `scripts/health.py`: writes the "Server health" cards on the start page. They hold only names, dates and free space, never the text of an error.
- `scripts/save_logins.py`: saves the four logins and what the backup needs in 1Password, behind `./setup.sh --save-logins`. Only runs when asked for.
- `scripts/host.py`: finds this computer's home address and things that take the server offline, such as sleep. Also makes the update schedule: a Windows scheduled task in WSL, a systemd user timer on Linux.
- `gluetun/`: two extra firewall rules, and the script that passes Proton's port to qBittorrent.
- `calibre-web/`: sets the logins and Kobo sync before anything in the container starts, in place of the image's well-known password. The image is Calibre-Web Automated. `kobo_fix.py` there passes an expired store sign-in on to the Kobo.
- `scripts/remote.py` and `tailscale/`: remote access, behind `./setup.sh --remote on [14d]` and `off`. Also keeps Windows awake meanwhile.
- `scripts/kobo.py`: points a plugged-in Kobo at Calibre-Web, behind `./setup.sh --kobo`.
- `scripts/state.py`: writes and checks the setup file, `.setup-state.json`, which records when setup last succeeded, where media and app settings are, and which services belong to it. Do not edit that file by hand.
- `.env`: settings, logins and API keys. `vpn.env`: VPN credentials.
- `config/` holds app databases and `data/` holds media, unless `.env` points elsewhere.

## Setup

1. Find the repo with `readlink -f` on this skill's folder; do not assume its location. On Windows, work inside WSL.
2. Run `./setup.sh --status`. It compares the setup file with what is on disk and running, and changes nothing but the health cards on the start page. Act on its first line:
   - **`Status: not installed`**: continue with step 3.
   - **`Status: installed`**: tell the user when it was installed, where media lives and how many files are there. Do not install again or ask the setup questions; ask what they want to do (check, update, move media, change a setting). If the library has 0 files, offer to choose another location now, while there is nothing to move. If it says `Downloads: off`, offer step 4.
   - **`Status: needs attention`**: explain each `Problem:` line. If services are stopped, a setting is not applied or the home address changed, run `./setup.sh`. If an app runs outside the VPN, stop it at once with the command in the line, then find out why. If the last update failed, read `update.log`. If the media folder, app settings or `.env` is missing, do not run setup: have the user reconnect the drive or restore the files first.
   - **`Status: incomplete`**: an earlier run did not finish. Tell the user the location in `.env`, confirm it, then go to step 5.
3. Settle where media should live. Always ask the user, with your question tool if you have one, unless they already named a location. Do not choose silently.
   - Look at the drives first, so the choices are real:

     ```sh
     df -h --output=target,size,avail / /mnt/[a-z] 2>/dev/null   # WSL
     df -h --output=target,size,avail -x tmpfs -x devtmpfs       # Linux
     ```

   - Offer the drive with the most free space first, as `<drive>/media` (for example `/mnt/e/media`), then the default, `data` inside this repo. Show the free space of each. The user can also type any other path. In WSL, say that the default sits on the Windows drive that holds WSL, usually C:, so that drive's free space is the real limit, not the figure for `/`.
   - If the chosen folder already exists, look inside. If it has `media` or `torrents` folders with files, it may be an earlier library: say what is there and ask whether to use it. Files already in `media/movies`, `media/tv` and `media/music` show up in Jellyfin; Radarr and Sonarr need them added with their Import Existing option. Setup adds `media` and `torrents` folders inside it and leaves other files alone.
   - **Fallback:** if the user has no preference, skips the question or cannot be asked, use the default by leaving out `--data-dir`. Tell them which location was used and that it can be changed later.
4. Set up the VPN. `vpn.env.example` is written for Proton VPN, which needs a paid plan and one key from Proton's site.
   - Copy it to `vpn.env` if that is missing, and walk the user through the steps in it. They paste the key into the file themselves.
   - Ask which country to connect to if the preset one does not suit them. Nearby is fastest.
   - For another provider, use its page in the gluetun wiki linked in the file.
   - **Fallback:** with no VPN yet, go on. Only Jellyfin, Seerr, Calibre-Web and Homepage start. The other apps stay off until there is a key and setup is run again.
5. Run `./setup.sh --data-dir "<path>"`, or plain `./setup.sh` for the default. Downloads and library share this one folder, so files are not stored twice. The first run downloads several GB and builds the databases, which can take 10 minutes or more, so run it in the background. On Linux without Docker it asks for a sudo password; have the user run it if you cannot enter one.
6. Every app should print `ready`. Pass on any `warning:` line.
7. Tell the user what is left for them:
   - **Add indexers** in Prowlarr (http://localhost:9696, Indexers > Add Indexer). It is only available once the VPN is set up, and nothing can be found until there is one. Prowlarr passes them to the other apps. Let the user choose; do not pick sites for them.
   - Logins, all in `.env`: `VIEWER_USER` and `VIEWER_PASSWORD` for TVs, phones and other people, `ADMIN_USER` with `ADMIN_PASSWORD` for managing Jellyfin, Seerr and Calibre-Web, `ADMIN_USER` with `QBITTORRENT_PASSWORD` for qBittorrent and Bindery, and `ADMIN_USER` with `DOWNLOADS_PASSWORD` for all other apps. The admin ones are only for this computer. Viewer requests in Seerr wait for approval by the admin.
   - Offer `./setup.sh --save-logins` if they use 1Password. They approve it in the app themselves. Do not print the logins in the chat instead.
   - If they have a Kobo: plug it in, tap Connect, and run `./setup.sh --kobo`. Books are found in Bindery (http://localhost:8787), or uploaded in Calibre-Web as admin.
   - Updates run weekly. Pass on the note about an outdated Docker Desktop if setup prints it; the user has to update that themselves.
   - Optional: more subtitle providers in Bazarr. The preset ones need no account.
   - The addresses for other devices, which setup prints, and every `Note:` line (sleep, autostart, public network). Offer to change the sleep setting; do not change it without asking.
   - Suggest reserving the computer's address in the router. If they run the Proton VPN app on the same computer, it needs "Allow LAN connections" turned on.

## Check it

```sh
./setup.sh --status
```

It should print `Status: installed` with no `Problem:` lines. It also checks that no app but Jellyfin, Seerr, Calibre-Web, Homepage and Tailscale has a network outside the VPN. Then re-run `./setup.sh`: it logs in to every app and makes Sonarr, Radarr, Lidarr, Prowlarr and Bindery test their connections as it saves them, so a clean run means the connections work.

With downloads on, check the VPN for the apps in it, before adding any torrent. Bindery is not in the list because its image has no shell; it uses the same network, which `--status` checks. The first command must print the provider's address, not the home one, and the second must fail:

```sh
for app in qbittorrent prowlarr sonarr radarr lidarr bazarr; do
  docker compose exec $app curl -s https://ifconfig.me; echo
  docker compose exec $app curl -s -m 5 --interface eth0 https://1.1.1.1 || echo "blocked, as it should be"
done
```

Once the VPN check passes and there is an indexer, request a movie in Seerr (http://localhost:5055) and follow it through Radarr and qBittorrent into Jellyfin. The library file should be a hardlink: `stat -c %h <file>` prints 2 while the torrent still exists.

## Change it

- **Any setting**: edit `.env`, then re-run `./setup.sh`.
- **Media location**: stop with `docker compose down`, move the `media` and `torrents` folders to the new place, then run `./setup.sh --data-dir <new path>`. Setup refuses while the old location still holds files.
- **VPN provider, country or key**: edit `vpn.env`, then re-run `./setup.sh`. Emptying the key (`WIREGUARD_PRIVATE_KEY`, or `OPENVPN_USER` for OpenVPN) turns every app but Jellyfin, Seerr and Calibre-Web off.
- **Viewer password**: change it in Jellyfin, and separately in Calibre-Web. `.env` only holds the first one.
- **Admin passwords**: for `ADMIN_PASSWORD`, change it inside Jellyfin first; for `QBITTORRENT_PASSWORD`, inside qBittorrent first. Then set it in `.env` and re-run. The other apps take the new one from there, and `DOWNLOADS_PASSWORD` only needs the change in `.env`. Keep the three different.
- **Backup**: `./setup.sh --backup` makes one and turns on the weekly one. The user first makes a Google client ID (steps in the README), and types it and signs in themselves, so have them run it in their terminal. The app must be published, or the sign-in ends after a week. Then make sure `BACKUP_PASSWORD` is also kept outside this computer (`--save-logins`); do not print it. `./setup.sh --restore` replaces the current settings, so only run it when the user asks.
- **Update the apps now**: `./setup.sh --update`. Do not use `docker compose pull`, which makes no backup.
- **Weekly updates on or off**: `AUTO_UPDATE` in `.env`, then `./setup.sh`.
- **Access while travelling**: `./setup.sh --remote on 14d`, at home before leaving. The first time it prints an address where the user signs in to Tailscale; run it in the user's terminal, or pass the address on. `./setup.sh --remote off` ends it. `--status` shows whether it is on and the addresses to use. Videos are capped at 2 Mbps there, as Tailscale's relays are slow; `./setup.sh --remote limit off` or `limit 5` changes that, also while it is on.
- **Start page**: http://localhost. Its links are rewritten by setup from `APPS` in `scripts/configure.py`; other links go in `homepage/bookmarks.yaml` in the settings folder.
- **Admin apps from other devices**: closed by choice. If the user asks for it, set `ADMIN_BIND=0.0.0.0`.

## Problems

- **Setup refuses because something of the existing installation is missing**: it is protecting a library it cannot see, often on an unplugged drive. Use `--ignore-previous` only when the user confirms they want to go on without the old library or settings.
- **Docker Desktop is not available in WSL**: turn on Settings > Resources > WSL integration for the distribution.
- **"the VPN did not connect"**: the details in `vpn.env` are wrong or expired (a Proton key lasts a year), or the provider is down. `docker compose logs gluetun` says more. Torrents stay blocked meanwhile.
- **All apps but Jellyfin, Seerr and Calibre-Web are unhealthy**: the VPN container restarted and they lost their network, which is the safe outcome. Run `./setup.sh`.
- **"could reach the internet without the VPN"**: setup stopped the apps in the VPN zone on purpose. Do not start them. Find out what changed in gluetun first.
- **Port 80 is already in use**: set `HOMEPAGE_PORT` in `.env` to another one, such as 3000.
- **An app is unhealthy**: `docker compose logs --tail 50 <service>`.
- **"rejected the login in .env"**: the password was changed in the app but not in `.env`, or the reverse. See Admin passwords above.
- **"the last backup failed"**: the line says why. If the Google sign-in has expired, delete `.rclone.conf` and run `./setup.sh --backup` again.
- **An update keeps being undone**: `update.log` shows which step failed. Often an app's API has changed. Read the app's API description and fix `scripts/configure.py`.
- **Other devices cannot reach Jellyfin**: run `./setup.sh --status`. Then check, in order: the computer is awake, the device is on the same Wi-Fi and not a guest network, the Proton VPN app allows LAN connections, and Windows Firewall allows Docker Desktop on private networks.
- **No connection from outside**: the computer must be on with Docker running, `--status` must show remote access as on, and the device must be signed in to the same Tailscale account with the app turned on. Slow video usually means the traffic goes through a relay: `docker compose exec tailscale tailscale --socket /tmp/tailscaled.sock status` shows this. Pick a lower quality in Jellyfin.
- **The Kobo does not sync**: it must be on the home Wi-Fi, and the computer awake. If the home address changed, run `./setup.sh`, then `./setup.sh --kobo` with the Kobo plugged in.
- **Borrowing with OverDrive fails on the Kobo**: tap Sync, then try again. `docker compose logs calibre-web` should not say "Failed to receive or parse response from Kobo's init endpoint" or that the fix for expired sign-ins was left out. If it still fails, sign in to OverDrive again on the Kobo.
- **A book from Bindery does not show up in Calibre-Web**: `docker compose logs calibre-web`, and look in `books-ingest` in the settings folder. Files that could not be added go to `calibre-web/processed_books/failed`.
- **Calibre-Web stays off**: `docker compose logs calibre-web`. It does not open without our logins.
- **Playback stutters while transcoding**: Docker Desktop cannot use the AMD or Intel GPU for this. Prefer clients that play the file directly.

Do not delete `config/`, `data/` or `.env`, or run `docker compose down -v`, unless the user asks. They hold the library, watch history and keys.

## Keep it repeatable

Do not install or configure anything by hand. Add the step to `setup.sh` or `scripts/configure.py`, keep it safe to re-run, apply it by running `./setup.sh`, and update this file and `README.md` in the same change. When the user makes a new design decision, add it to "Decisions to keep".

**Every design change includes a review of `docs/design.md`.** The user requires this. A design change is anything that alters which apps there are, what can reach what, the VPN, logins, files, setup steps or updates. Before calling it done or committing:

1. Reread the whole document, not only the part you edited, and compare each statement with `docker-compose.yml`, `gluetun/`, `setup.sh` and `scripts/`.
2. Check the diagrams the same way: every app, boundary and arrow.
3. If a diagram changed, render it and look at the result.
4. Tell the user what you corrected, or that it was already right.
