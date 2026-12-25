#!/usr/bin/env bash
# Updates the apps. Run through ./setup.sh --update, or daily by the schedule that
# setup.sh makes, which adds --scheduled and waits until a week has passed.
#
# An update can change an app's database so that the old version cannot read it.
# So the settings are backed up first, and if the server does not work afterwards,
# both the old versions and the old settings are put back.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."

SCHEDULED=false
[[ "${1:-}" != --scheduled ]] || SCHEDULED=true

say() { printf '%s  %s\n' "$(date '+%F %T')" "$*"; }
env_get() { sed -n "s/^$1=//p" .env | tail -n 1; }

# The same lock as in setup.sh, which explains -o.
if [[ -z "${SETUP_LOCKED:-}" ]]; then
  code=0
  SETUP_LOCKED=1 flock -n -o -E 75 .setup.lock bash scripts/update.sh "$@" || code=$?
  ((code != 75)) || echo "Setup or an update is already running." >&2
  if [[ "$SCHEDULED" == true ]]; then
    # After sleep, the VPN and the apps need a moment before they count as down.
    sleep 120
  fi
  python3 scripts/health.py || true
  exit "$code"
fi
(umask 077; touch update.log)
if [[ "$SCHEDULED" == true ]]; then
  if [[ -f update.log ]] && (($(stat -c %s update.log) > 1000000)); then
    mv update.log update.log.old
    (umask 077; touch update.log)
  fi
  # Tailscale has stopped by itself by then. This also turns sleep back on.
  python3 scripts/remote.py expire >>update.log 2>&1 || true
  # Before an update, so that it holds settings that work. Does nothing until it is time.
  if [[ "$(env_get BACKUP)" == on && "$(python3 scripts/configure.py busy 2>/dev/null)" != yes ]]; then
    result="$(python3 scripts/backup.py scheduled 2>&1)" || true
    [[ -z "$result" ]] || say "$result" >>update.log
  fi
  [[ "$(env_get AUTO_UPDATE)" != off ]] || exit 0
  python3 scripts/state.py update-due || exit 0
  exec >>update.log 2>&1
  # Not started from here: it is off because someone closed it.
  docker info >/dev/null 2>&1 || { say "Docker is not running. Trying again tomorrow."; exit 0; }
else
  exec > >(tee -a update.log) 2>&1
fi

python3 scripts/state.py guard ""
[[ -f .setup-state.json ]] || { say "Not installed yet. Run ./setup.sh first."; exit 1; }

someone_is_watching() {
  [[ "$SCHEDULED" == true && "$(python3 scripts/configure.py busy 2>/dev/null)" == yes ]]
}
if someone_is_watching; then
  say "Someone is watching. Trying again tomorrow."
  exit 0
fi

image_id() { docker image inspect -f '{{.Id}}' "$1" 2>/dev/null; }

# Image name -> what runs now, which is what to go back to.
declare -A before=()
while read -r image; do
  before[$image]="$(image_id "$image" || true)"
done < <(docker compose config --images | sort -u)
while read -r container; do
  read -r image id < <(docker inspect -f '{{.Config.Image}} {{.Image}}' "$container")
  [[ -z "${before[$image]+known}" ]] || before[$image]="$id"
done < <(docker compose ps -q)

restore_images() {
  local image
  for image in "${!before[@]}"; do
    [[ -z "${before[$image]}" ]] || docker tag "${before[$image]}" "$image"
  done
}

CONFIG_DIR="$(env_get CONFIG_DIR)"
backup=""
stage=downloading

restore_settings() {
  # Unpacked next to the current settings first, so a failure here loses nothing.
  # Chained, because bash ignores `set -e` in a function whose result is tested.
  rm -rf "$CONFIG_DIR.restored" &&
    mkdir "$CONFIG_DIR.restored" &&
    tar -xpzf "$backup" -C "$CONFIG_DIR.restored" &&
    mv "$CONFIG_DIR" "$CONFIG_DIR.failed-update" &&
    mv "$CONFIG_DIR.restored" "$CONFIG_DIR" &&
    rm -rf "$CONFIG_DIR.failed-update"
}

undo() {
  say "The update did not work. Putting the previous versions back."
  docker compose down || return 1
  restore_images || return 1
  [[ -z "$backup" ]] || restore_settings || return 1
  UPDATE_RUNNING=1 ./setup.sh
}

finish() {
  local code=$?
  trap - EXIT
  case "$stage" in
    done) exit "$code" ;;
    downloading)
      restore_images || true
      # Not remembered as an update, so the schedule tries again tomorrow.
      say "Could not download the updates. Nothing was changed."
      ;;
    updating)
      if undo; then
        say "The previous versions are running again."
        python3 scripts/state.py updated failed "undone, because the server did not work with ${changed[*]}" || true
      else
        say "The previous versions did not start either. Backup of the settings: ${backup:-none}"
        python3 scripts/state.py updated failed "the server does not start; settings backup: ${backup:-none}" || true
      fi
      ;;
  esac
  exit 1
}
trap finish EXIT
trap 'exit 1' INT TERM HUP

changed=()
say "Looking for updates."
docker compose pull -q
for image in "${!before[@]}"; do
  [[ "$(image_id "$image")" == "${before[$image]}" ]] || changed+=("$(basename "${image%%:*}")")
done

if ((${#changed[@]} == 0)); then
  stage=done
  say "Everything is up to date."
  python3 scripts/state.py updated ok "already up to date"
  exit 0
fi
if someone_is_watching; then
  # Otherwise the next ./setup.sh would start the new versions without a backup.
  restore_images
  stage=done
  say "Someone started watching. Trying again tomorrow."
  exit 0
fi

say "Updating: ${changed[*]}"
stage=updating
# Removing the containers also makes sure the torrent apps join the new VPN container.
docker compose down
(umask 077; mkdir -p backups)
file="backups/settings-$(date +%Y%m%d-%H%M%S).tar.gz"
(umask 077; touch "$file.part")
tar -czf "$file.part" --exclude=./jellyfin-cache -C "$CONFIG_DIR" .
mv "$file.part" "$file"
backup="$file"
UPDATE_RUNNING=1 ./setup.sh
stage=done

say "Updated: ${changed[*]}"
python3 scripts/state.py updated ok "updated ${changed[*]}"
# Keep the last two backups, and drop the versions that were replaced.
find backups -name 'settings-*.tar.gz*' | sort -r | tail -n +3 | xargs -r -d '\n' rm -f
for image in "${!before[@]}"; do
  [[ -z "${before[$image]}" || "$(image_id "$image")" == "${before[$image]}" ]] ||
    docker image rm "${before[$image]}" >/dev/null 2>&1 || true
done
