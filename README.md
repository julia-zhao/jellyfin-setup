# jellyfin-setup

A home media server in one command. You request a movie or show, and it is found, downloaded, given subtitles and added to Jellyfin.

```sh
./setup.sh
```

Media goes in `data/` inside this repo. To use another drive, run `./setup.sh --data-dir /mnt/e/media`, or use the Claude skill below, which asks you where to put it. The script is safe to run again, and doing so repairs the setup. The first run can take 10 minutes or more.

`./setup.sh --status` shows whether the server is installed, where its media is, how many files are there, and anything missing or stopped. Setup remembers this in `.setup-state.json`. If the media folder it recorded is gone, for example because a drive is unplugged, it stops instead of starting an empty library.

It needs Linux, or Windows with WSL 2 and [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/). Setup first checks that everything it needs is there. On Linux it installs Docker if it is missing, and on Ubuntu and Debian also any missing tools.

## After setup

1. Find your logins in `.env`. Use `VIEWER_USER` and `VIEWER_PASSWORD` on TVs and phones: they can watch in Jellyfin and make requests in Seerr. Use `ADMIN_USER` and `ADMIN_PASSWORD` only on this computer, to manage the apps.
2. Follow the steps in `vpn.env` to add your Proton VPN key, then run `./setup.sh` again. Until you do, only Jellyfin and Seerr run. It needs a paid Proton plan. Other providers work too.
3. Add at least one indexer in Prowlarr (Indexers > Add Indexer). Nothing can be found until you do. The other apps get it automatically.
4. Request something in Seerr. Requests made with the viewer login wait until you approve them there as admin.

| App | Address | For |
| --- | --- | --- |
| Jellyfin | http://localhost:8096 | Watching |
| Seerr | http://localhost:5055 | Requesting movies and shows |
| Prowlarr | http://localhost:9696 | Indexers (where to search) |
| Sonarr | http://localhost:8989 | Shows |
| Radarr | http://localhost:7878 | Movies |
| Lidarr | http://localhost:8686 | Music |
| Bazarr | http://localhost:6767 | Subtitles |
| qBittorrent | http://localhost:8080 | Downloads |

The rest of your home only reaches Jellyfin and Seerr. The other apps only open on this computer, and nothing is open to the internet.

## On your TV, phone and other devices

Install the Jellyfin app. It should find the server by itself; if not, type the address that `./setup.sh --status` shows, such as `http://192.168.1.20:8096`. Seerr opens in any browser at the same address with `:5055`.

To keep it reliable:

- **Stop the computer from sleeping.** Setup warns you if it does.
- **Start Docker Desktop with Windows,** in its settings.
- **Reserve the computer's address** in your router's settings, so that it stays the same. If it changes, run `./setup.sh` again.
- **Proton VPN app on the same computer:** the server does not need it, as it has its own connection. If you use it anyway, turn on "Allow LAN connections" in its settings, or other devices may lose the server.

## Save the logins in 1Password

`./setup.sh --save-logins` saves both logins to your personal vault, and updates the admin one if you change it later. It needs the 1Password app with "Integrate with 1Password CLI" turned on under Settings > Developer. On Windows it installs 1Password's command-line tool if that is missing. The passwords are not shown on screen.

## Updates

The apps update themselves once a week. A daily check at 5:00 does it when a week has passed. If the computer was off, it runs when you are back, and if someone is watching, it waits a day. The server is away for a minute or two.

If the server does not work with the new versions, the old ones are put back together with their settings. `./setup.sh --status` shows the last result, and `update.log` has the details.

To update right away, run `./setup.sh --update`. To turn the weekly update off, set `AUTO_UPDATE=off` in `.env` and run `./setup.sh`. Docker itself is not included: update Docker Desktop from its own window.

## Settings

Edit `.env`, then run `./setup.sh` again.

| Setting | Meaning |
| --- | --- |
| `DATA_DIR` | Downloads and library. Keep both on one drive so that files are not stored twice. |
| `CONFIG_DIR` | App databases |
| `SUBTITLE_LANGUAGES` | For example `en,fr`. Read on the first run only; later, change it in Bazarr. |
| `AUTO_UPDATE` | `off` stops the weekly update |
| `ADMIN_BIND` | `0.0.0.0` opens the admin apps to your network |

VPN details go in `vpn.env`. Every app except Jellyfin and Seerr only ever runs through the VPN: if it drops, so does their connection. No setting in an app can get around that.

How it all fits together: [docs/design.md](docs/design.md).

## Claude skill

`setup.sh` links `skills/setup` into Claude Code (and Codex) as `jellyfin-setup`. Use `/jellyfin-setup` to install, check, change or repair the server.
