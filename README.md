# Home media server

A home media server in one command. You request a movie or show, and it is found, downloaded, given subtitles and added to Jellyfin. Ebooks get the same treatment, with a library that can sync to a Kobo.

```sh
./setup.sh
```

Media goes in `data/` inside this repo. To use another drive, run `./setup.sh --data-dir /mnt/e/media`, or use the Claude skill below, which asks you where to put it. The script is safe to run again, and doing so repairs the setup. The first run can take 10 minutes or more.

`./setup.sh --status` shows whether the server is installed, where its media is, how many files are there, and anything missing or stopped. Setup remembers this in `.setup-state.json`. If the media folder it recorded is gone, for example because a drive is unplugged, it stops instead of starting an empty library.

It needs Linux, or Windows with WSL 2 and [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/). Setup first checks that everything it needs is there. On Linux it installs Docker if it is missing, and on Ubuntu and Debian also any missing tools.

## After setup

1. Find your logins in `.env`. Use `VIEWER_USER` and `VIEWER_PASSWORD` on TVs and phones: they can watch in Jellyfin, make requests in Seerr, and read in Calibre-Web. Use the admin logins only on this computer. All have the name in `ADMIN_USER`:
   - `ADMIN_PASSWORD` manages Jellyfin, Seerr and Calibre-Web.
   - `QBITTORRENT_PASSWORD` opens qBittorrent and Bindery.
   - `DOWNLOADS_PASSWORD` opens all the other apps.

   They are separate so that a break-in to one group does not open the rest.
2. Follow the steps in `vpn.env` to add your Proton VPN key, then run `./setup.sh` again. Until you do, only Jellyfin, Seerr, Calibre-Web and the start page run. It needs a paid Proton plan. Other providers work too.
3. Add at least one indexer in Prowlarr (Indexers > Add Indexer). Nothing can be found until you do. The other apps get it automatically.
4. Request something in Seerr. Requests made with the viewer login wait until you approve them there as admin.

On this computer, **http://localhost** is a start page with links to all apps. It also shows if something needs attention, such as a failed backup, checked once a day:

| App | Address | For |
| --- | --- | --- |
| Jellyfin | http://localhost:8096 | Watching |
| Seerr | http://localhost:5055 | Requesting movies and shows |
| Calibre-Web | http://localhost:8083 | Reading ebooks |
| Bindery | http://localhost:8787 | Finding ebooks |
| Prowlarr | http://localhost:9696 | Indexers (where to search) |
| Sonarr | http://localhost:8989 | Shows |
| Radarr | http://localhost:7878 | Movies |
| Lidarr | http://localhost:8686 | Music |
| Bazarr | http://localhost:6767 | Subtitles |
| qBittorrent | http://localhost:8080 | Downloads |

The rest of your home only reaches Jellyfin, Seerr and Calibre-Web. The other apps only open on this computer, and nothing is open to the internet. To use the server while travelling, see below.

## On your TV, phone and other devices

Install the Jellyfin app. It should find the server by itself; if not, type the address that `./setup.sh --status` shows, such as `http://192.168.1.20:8096`. Seerr opens in any browser at the same address with `:5055`, and Calibre-Web with `:8083`.

To keep it reliable:

- **Stop the computer from sleeping.** Setup warns you if it does.
- **Start Docker Desktop with Windows,** in its settings.
- **Reserve the computer's address** in your router's settings, so that it stays the same. If it changes, run `./setup.sh` again.
- **Proton VPN app on the same computer:** the server does not need it, as it has its own connection. If you use it anyway, turn on "Allow LAN connections" in its settings, or other devices may lose the server.

## Away from home

Remote access is off until you turn it on, which has to be done at home, before you leave:

```sh
./setup.sh --remote on 14d    # on for 14 days; leave out 14d for no end date
./setup.sh --remote off
./setup.sh --remote limit off # full video quality away from home; "limit 2" caps it at 2 Mbps again
```

It uses [Tailscale](https://tailscale.com), a private network for your own devices. The first time, setup shows an address where you sign in or make an account. Then install the Tailscale app on your phone or laptop, sign in to the same account, and open the addresses that setup prints, which start with `http://100.`. Only Jellyfin, Seerr and Calibre-Web can be reached.

- **Do not install Tailscale on the server computer itself.** There it would open more than these three, and stay on.
- Turn on two-factor login for the account you sign in with, and device approval in Tailscale's settings.
- Windows does not go to sleep while remote access is on. After a restart, someone has to sign in to Windows, and Docker Desktop has to start with it.
- At home nothing changes, and no device there needs Tailscale.

## Ebooks and your Kobo

To get a book, add it in Bindery on this computer. It is searched for and downloaded, then shows up in Calibre-Web. Add single books: adding an author gets everything they wrote. Books you already have go straight into Calibre-Web, with the admin login and the upload button.

To have them appear on a Kobo by themselves:

1. Plug the Kobo in with a USB cable and tap **Connect** on its screen.
2. Run `./setup.sh --kobo`.
3. Eject the Kobo, connect it to your home Wi-Fi, and tap **Sync**.

Kobo's store and library loans are passed on, but only sync while the server is on and you are at home. If the computer's address changes, repeat the steps. To undo it, put back `Kobo eReader.conf.before-calibre-web`, which is next to `Kobo eReader.conf` in the hidden folder `.kobo/Kobo` on the device.

## Backup

```sh
./setup.sh --backup
```

This backs up the app settings, logins and books to your Google Drive, now and then every week. Films, shows and music are not included. The backup is encrypted before it leaves this computer, and only the latest one is kept.

The first time, it asks for a Google client ID, and then you sign in. Make the client ID once, for free, in the [Google Cloud console](https://console.cloud.google.com):

1. Make a new project, such as "Home server backup".
2. Search for "Google Drive API" at the top, and enable it.
3. Under **APIs & Services > OAuth consent screen**, choose **Get started**. Enter a name and your email address, and pick **External**.
4. Under **Branding**, enter `https://github.com/julia-zhao/home-media-server` as the home page and `https://github.com/julia-zhao/home-media-server/blob/main/docs/privacy.md` as the privacy policy, with `github.com` as an authorized domain. Google asks for these even if only you use it.
5. Under **Audience**, choose **Publish app**. In testing mode, Google ends the sign-in after a week.
6. Under **Clients**, make a client of the type **Desktop app**. Copy its client ID and secret.

**Keep `BACKUP_PASSWORD` from `.env` somewhere else too,** together with the client ID and secret, for example with `./setup.sh --save-logins`. Without the password nobody can open the backup.

To put it back, also on a new computer, run `./setup.sh --restore`, then `./setup.sh`. If the media is in another place there, add its folder: `./setup.sh --restore /mnt/e/media`. `./setup.sh --backup off` ends the weekly backup.

## Save the logins in 1Password

`./setup.sh --save-logins` saves the four logins and what the backup needs to your personal vault, and updates the admin ones if you change them later. It needs the 1Password app with "Integrate with 1Password CLI" turned on under Settings > Developer. On Windows it installs 1Password's command-line tool if that is missing. The passwords are not shown on screen.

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
| `ADMIN_BIND` | `0.0.0.0` opens the admin apps, and the start page, to your network |
| `HOMEPAGE_PORT` | Port of the start page. Change it if something else uses 80. |

VPN details go in `vpn.env`. Every app that searches or downloads only ever runs through the VPN: if it drops, so does their connection. No setting in an app can get around that.

How it all fits together: [docs/design.md](docs/design.md).

## Claude skill

`setup.sh` links `skills/setup` into Claude Code (and Codex) as `home-media-server`. Use `/home-media-server` to install, check, change or repair the server.
