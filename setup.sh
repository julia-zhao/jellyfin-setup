#!/usr/bin/env bash
# Sets up the whole media server. Safe to run again at any time: it keeps
# existing settings and data, and repairs whatever is missing.
#
#   ./setup.sh                      use the defaults, or what .env already says
#   ./setup.sh --data-dir /mnt/e/media
#   ./setup.sh --status             show what is installed and what needs attention
#   ./setup.sh --update             update the apps now; undone if that breaks them
#   ./setup.sh --save-logins        save the logins in 1Password
#   ./setup.sh --kobo               sync the Kobo that is plugged in with Calibre-Web
#   ./setup.sh --backup             back up to Google Drive, now and every week (or off)
#   ./setup.sh --restore            put the settings and books from that backup back
#   ./setup.sh --remote on 14d      access from outside the home, for 14 days (or on, off)
#   ./setup.sh --remote limit off   full video quality away from home (or a limit in Mbps, such as 2)
#   ./setup.sh --ignore-previous    set up even if the earlier library is missing
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$REPO_DIR"

step() { printf '\n==> %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

ARGS=("$@")
DATA_DIR_ARG=""
IGNORE_PREVIOUS=false
while (($#)); do
  case "$1" in
    --data-dir) [[ -n "${2:-}" ]] || die "--data-dir needs a path"; DATA_DIR_ARG="$2"; shift 2 ;;
    --status) exec python3 scripts/state.py status ;;
    --kobo) exec python3 scripts/kobo.py ;;
    --backup) shift; exec python3 scripts/backup.py "${@:-on}" ;;
    --restore) shift; exec python3 scripts/backup.py restore "$@" ;;
    --remote) shift; exec python3 scripts/remote.py "$@" ;;
    --save-logins) exec python3 scripts/save_logins.py ;;
    --update) shift; exec bash scripts/update.sh "$@" ;;
    --ignore-previous) IGNORE_PREVIOUS=true; shift ;;
    -h|--help) sed -n '2,15s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

[[ "$(uname -s)" == Linux ]] || die "run this on Linux, or inside WSL on Windows"
((EUID != 0)) || die "run this as your normal user, not root"

is_wsl() { grep -qi microsoft /proc/version; }

# Everything the scripts call besides Docker, as command:package. Checked before
# anything else, and all at once, so that nothing fails halfway for lack of a tool.
check_tools() {
  local pair missing=() packages=()
  for pair in python3:python3 curl:curl flock:util-linux mountpoint:util-linux tar:tar gzip:gzip \
    find:findutils xargs:findutils realpath:coreutils sed:sed grep:grep; do
    command -v "${pair%%:*}" >/dev/null && continue
    missing+=("${pair%%:*}")
    [[ " ${packages[*]-} " == *" ${pair##*:} "* ]] || packages+=("${pair##*:}")
  done
  if ((${#missing[@]})); then
    echo "Missing: ${missing[*]}"
    # Only with someone there to type the password, so never from the schedule.
    if command -v apt-get >/dev/null && command -v sudo >/dev/null && [[ -t 0 ]]; then
      echo "Installing ${packages[*]} (asks for your sudo password)..."
      sudo apt-get update -qq && sudo apt-get install -y "${packages[@]}" || die "could not install: ${packages[*]}"
    else
      die "install these packages, then run ./setup.sh again: ${packages[*]}"
    fi
  fi
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' ||
    die "Python 3.8 or newer is needed, but this is $(python3 --version)"
  if is_wsl; then
    command -v powershell.exe >/dev/null ||
      die "WSL cannot start Windows programs. Check that /etc/wsl.conf does not turn off [interop], then run 'wsl --shutdown' in PowerShell."
  fi
}
check_tools

# One at a time. An update runs this script too, and already holds the lock. With -o
# the lock is not passed on, because a helper that Docker leaves running would keep it.
if [[ -z "${SETUP_LOCKED:-}" ]]; then
  code=0
  SETUP_LOCKED=1 flock -n -o -E 75 .setup.lock "$REPO_DIR/setup.sh" ${ARGS[@]+"${ARGS[@]}"} || code=$?
  ((code != 75)) || die "setup or an update is already running"
  exit "$code"
fi

wait_for_docker() {
  local deadline=$((SECONDS + 180))
  until docker info >/dev/null 2>&1; do
    ((SECONDS < deadline)) || return 1
    sleep 2
  done
}

ensure_docker() {
  docker info >/dev/null 2>&1 && return 0

  local desktop='/mnt/c/Program Files/Docker/Docker/Docker Desktop.exe'
  if is_wsl && [[ -f "$desktop" ]]; then
    echo "Starting Docker Desktop (can take a minute or two)..."
    (cd /mnt/c && powershell.exe -NoProfile -Command \
      "Start-Process 'C:\\Program Files\\Docker\\Docker\\Docker Desktop.exe'") || true
    wait_for_docker && return 0
    die "Docker Desktop did not become available in this WSL distribution. Open it, turn on Settings > Resources > WSL integration for this distribution, then run ./setup.sh again."
  fi
  if is_wsl; then
    die "Docker Desktop is not installed. Install it on Windows from https://docs.docker.com/desktop/setup/install/windows-install/, then run ./setup.sh again."
  fi

  if ! command -v docker >/dev/null 2>&1; then
    echo "Installing Docker with its official install script (asks for your sudo password)..."
    local installer
    installer="$(mktemp)"
    curl -fsSL https://get.docker.com -o "$installer"
    sudo sh "$installer"
    rm -f "$installer"
  fi
  sudo systemctl enable --now docker
  if ! docker info >/dev/null 2>&1; then
    sudo usermod -aG docker "$USER"
    die "added $USER to the docker group. Log out and back in, then run ./setup.sh again."
  fi
}

# .env is read as plain KEY=value lines, never sourced, so paths may hold spaces.
env_get() { sed -n "s/^$1=//p" .env | tail -n 1; }
env_default() { grep -q "^$1=" .env || printf '%s=%s\n' "$1" "$2" >>.env; }
env_set() {
  local tmp
  tmp="$(mktemp .env.XXXXXX)"
  grep -v "^$1=" .env >"$tmp" || true
  printf '%s=%s\n' "$1" "$2" >>"$tmp"
  mv "$tmp" .env
}
env_unset() {
  local tmp
  tmp="$(mktemp .env.XXXXXX)"
  grep -v "^$1=" .env >"$tmp" || true
  mv "$tmp" .env
}
vpn_configured() { grep -Eq '^(WIREGUARD_PRIVATE_KEY|OPENVPN_USER)=[^[:space:]]' vpn.env; }
random_hex() { python3 -c 'import secrets; print(secrets.token_hex(16))'; }

write_env() {
  (umask 077; touch .env)
  chmod 600 .env
  # A hand-edited last line may lack its newline.
  [[ ! -s .env || -z "$(tail -c 1 .env)" ]] || echo >>.env

  env_default DATA_DIR "$REPO_DIR/data"
  env_default CONFIG_DIR "$REPO_DIR/config"
  env_default ADMIN_USER admin
  # Three admin passwords, so that a break-in to one group does not open the rest:
  # for the apps the home network can reach (Jellyfin, Seerr, Calibre-Web), for
  # those behind the VPN, and for qBittorrent and Bindery. Bindery has to know the
  # password of qBittorrent, and is a younger app than the others.
  env_default ADMIN_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
  env_default DOWNLOADS_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
  env_default QBITTORRENT_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
  # The login for TVs and phones. It can watch and request, not manage.
  env_default VIEWER_USER viewer
  env_default VIEWER_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
  env_default AUTO_UPDATE on
  # Encrypts the backup in Google Drive. Without it, that cannot be opened.
  env_default BACKUP_PASSWORD "$(random_hex)"
  env_default BACKUP off
  # Changed by ./setup.sh --remote.
  env_default REMOTE_ACCESS off
  # The most that Jellyfin sends to one device away from home. 0 is no limit.
  env_default REMOTE_LIMIT_MBPS 2
  env_default SUBTITLE_LANGUAGES en
  # Jellyfin, Seerr and Calibre-Web are open to the home network; the admin apps are not.
  env_default MEDIA_BIND 0.0.0.0
  env_default ADMIN_BIND 127.0.0.1
  env_default HOMEPAGE_PORT 80
  env_default TZ "$(cat /etc/timezone 2>/dev/null || readlink -f /etc/localtime | sed 's#.*/zoneinfo/##')"
  env_default PUID "$(id -u)"
  env_default PGID "$(id -g)"
  local app
  for app in SONARR RADARR LIDARR PROWLARR SEERR BINDERY; do
    env_default "${app}_API_KEY" "$(random_hex)"
  done

  # Looked up every time, because routers can hand out a new one.
  env_set LAN_ADDRESS "$(python3 scripts/host.py address)"
  if [[ -n "$DATA_DIR_ARG" ]]; then
    env_set DATA_DIR "$(realpath -m -- "$DATA_DIR_ARG")"
  fi

  # Every app that searches or downloads runs inside the VPN or not at all. There is no
  # setting to change that.
  [[ -f vpn.env ]] || (umask 077; cp vpn.env.example vpn.env)
  chmod 600 vpn.env
  local profiles=""
  ! vpn_configured || profiles=torrents
  [[ "$(env_get REMOTE_ACCESS)" != on ]] || profiles="${profiles:+$profiles,}remote"
  if [[ -n "$profiles" ]]; then
    env_set COMPOSE_PROFILES "$profiles"
  else
    env_unset COMPOSE_PROFILES
  fi
}

make_folders() {
  local data config
  data="$(env_get DATA_DIR)"
  config="$(env_get CONFIG_DIR)"
  # An unplugged drive would otherwise be replaced by an empty folder on the
  # system disk. /mnt/<letter> is a Windows drive in WSL.
  if is_wsl && [[ "$data" =~ ^/mnt/[a-z](/|$) ]]; then
    mountpoint -q "${data:0:6}" || die "Windows drive ${data:0:6} is not mounted in WSL"
  fi
  # Created here because Docker would create them owned by root.
  mkdir -p "$data"/{media,torrents}/{movies,tv,music,books} "$data/media/books-bindery" \
    "$config"/{jellyfin,jellyfin-cache,seerr,gluetun,qbittorrent,prowlarr,sonarr,radarr,lidarr,bazarr,calibre-web,bindery,books-ingest,tailscale,homepage}
  # The apps leave files with keys in them readable to every user.
  chmod 700 "$config"
  # Jellyfin skips an empty library folder and ignores updates about it, so the
  # first download would not show up until its next scheduled scan.
  touch "$data"/media/{movies,tv,music}/.keep
  [[ -w "$data/media" ]] || die "cannot write to $data"
}

link_skill() {
  local agent_dir target
  for agent_dir in "$HOME/.claude" "$HOME/.codex"; do
    [[ -d "$agent_dir" ]] || continue
    target="$agent_dir/skills/home-media-server"
    if [[ -e "$target" && ! -L "$target" ]]; then
      echo "Not a link, leaving it untouched: $target" >&2
      continue
    fi
    mkdir -p "$agent_dir/skills"
    ln -sfn "$REPO_DIR/skills/setup" "$target"
  done
}

step "Checking requirements"
# Before anything changes, so that a refusal leaves the installation as it was.
[[ "$IGNORE_PREVIOUS" == true ]] || python3 scripts/state.py guard "$DATA_DIR_ARG"
ensure_docker
compose="$(docker compose version --short 2>/dev/null)" || die "Docker Compose is missing. Update Docker, or install its docker-compose-plugin package."
compose="${compose#v}"
[[ "$(printf '%s\n' 2.15.0 "$compose" | sort -V | head -n 1)" == 2.15.0 ]] ||
  die "Docker Compose 2.15 or newer is needed, but this is $compose. Update Docker."
echo "All tools are there. Docker is running."

step "Preparing settings and folders"
[[ ! -f .env ]] || python3 scripts/remote.py expire
write_env
make_folders
link_skill
python3 scripts/configure.py prepare

# A backup that was cut off can leave apps paused.
docker ps -q --filter label=com.docker.compose.project=home-media-server --filter status=paused |
  xargs -r docker unpause >/dev/null

step "Starting the apps (the first run downloads several GB and can take 10 minutes)"
vpn_apps=(qbittorrent prowlarr sonarr radarr lidarr bazarr bindery)
app_container() {
  docker ps -aq --filter label=com.docker.compose.project=home-media-server \
    --filter "label=com.docker.compose.service=$1"
}
# Compose leaves containers running when their profile is off, and does not notice
# that these lost their network when gluetun restarted. Both are handled here.
for service in "${vpn_apps[@]}"; do
  container="$(app_container "$service")"
  if [[ -n "$container" ]] && { ! vpn_configured ||
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null)" != healthy ]]; }; then
    docker rm -f "$container" >/dev/null
  fi
done
vpn_configured || app_container gluetun | xargs -r docker rm -f >/dev/null
if ! docker compose up -d --wait --remove-orphans; then
  if vpn_configured && [[ "$(docker compose ps -q gluetun | xargs -r docker inspect -f '{{.State.Health.Status}}')" != healthy ]]; then
    docker compose logs --tail 15 gluetun >&2 || true
    die "the VPN did not connect, so the apps behind it stay off. Check the details in vpn.env, then run ./setup.sh again."
  fi
  die "an app did not start. See: docker compose ps, and docker compose logs <app>"
fi

# Ask for the normal connection from inside the VPN zone. Being unable to connect
# (7), running out of time (28) or having no such interface (45) all mean blocked.
if vpn_configured; then
  probe=0
  docker compose exec -T qbittorrent \
    curl -s -m 5 -o /dev/null --interface eth0 https://1.1.1.1 || probe=$?
  if [[ ! "$probe" =~ ^(7|28|45)$ ]]; then
    docker compose stop "${vpn_apps[@]}"
    die "the VPN zone could reach the internet without the VPN (test result $probe), so the apps in it were stopped"
  fi
fi

step "Connecting the apps to each other"
python3 scripts/configure.py connect
python3 scripts/state.py record
python3 scripts/health.py

if [[ -z "${UPDATE_RUNNING:-}" ]]; then
  schedule=on
  # The daily check also makes the backup, and cleans up after remote access.
  [[ "$(env_get AUTO_UPDATE)" != off || "$(env_get BACKUP)" == on || -n "$(env_get REMOTE_UNTIL)" ]] || schedule=off
  python3 scripts/host.py schedule "$schedule" ||
    printf '\nNote: could not turn the weekly update schedule %s. Update by hand with ./setup.sh --update\n' "$schedule"
fi
