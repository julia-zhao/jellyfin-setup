#!/bin/sh
# Run by gluetun when the VPN hands out a port, and again when it takes it back.
# qBittorrent has to listen on that port for other peers to reach it.
#
#   port.sh up <port>
#   port.sh down
set -eu

if [ "$1" = up ]; then
  settings="{\"listen_port\":$2,\"random_port\":false,\"upnp\":false,\"current_network_interface\":\"tun0\"}"
else
  # Without this, qBittorrent does not reopen its port after a reconnect.
  settings='{"listen_port":0,"current_network_interface":"lo"}'
fi

api=http://127.0.0.1:8080/api/v2
cookies="$(mktemp)"
trap 'rm -f "$cookies"' EXIT

# qBittorrent starts after gluetun, so it may not be there yet.
tries=60
[ "$1" = up ] || tries=1
while :; do
  result=0
  wget -q -T 5 -t 1 -O /dev/null --keep-session-cookies --save-cookies "$cookies" \
    --post-file /qbittorrent-login "$api/auth/login" || result=$?
  [ "$result" -ne 0 ] || break
  # 6 is a refused login. Trying again would only get this address banned.
  [ "$result" -ne 6 ] || { echo "qBittorrent refused the login from .env"; exit 0; }
  tries=$((tries - 1))
  [ "$tries" -gt 0 ] || { echo "qBittorrent did not answer"; exit 0; }
  sleep 5
done
call() { wget -q -T 5 -t 2 -O - --load-cookies "$cookies" --post-data "$2" "$api/$1"; }

if ! call app/setPreferences "json=$settings"; then
  echo "qBittorrent did not take the port setting"
  exit 0
fi
echo "qBittorrent port setting: $*"

# After moving back to the tunnel, qBittorrent keeps its torrents but does not look
# for peers again, so they would stay at 0. Restarting DHT and asking the trackers
# again gets them going. DHT stays off if it was turned off.
if [ "$1" = up ]; then
  if call app/preferences "" | grep -q '"dht":true'; then
    call app/setPreferences 'json={"dht":false}'
    sleep 2
    call app/setPreferences 'json={"dht":true}'
  fi
  call torrents/reannounce hashes=all
  echo "qBittorrent is looking for peers again"
fi
