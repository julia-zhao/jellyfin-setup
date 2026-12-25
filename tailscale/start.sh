#!/bin/sh
# Runs Tailscale until the end date of remote access, if it has one. Checked in here,
# so that access ends on time even if nothing else on the computer does its part.
until="${REMOTE_UNTIL:-0}"
ended() { [ "$until" -gt 0 ] && [ "$(date +%s)" -ge "$until" ]; }

if ! ended; then
  /usr/local/bin/containerboot &
  tailscale=$!
  trap 'kill "$tailscale"; wait "$tailscale"; exit 0' TERM INT
  while kill -0 "$tailscale" 2>/dev/null && ! ended; do
    sleep 10 &
    wait $!
  done
  kill "$tailscale" 2>/dev/null
  wait "$tailscale"
  # It stopped by itself, so let Docker start it again.
  ended || exit 1
fi
trap 'exit 0' TERM INT
touch /tmp/ended
echo "Remote access has ended."
while :; do sleep 3600 & wait $!; done
