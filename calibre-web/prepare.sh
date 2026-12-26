#!/bin/sh
# Starts the container in place of the image's own command. The image opens its
# website with a well-known password, so our logins have to be in place first.
set -eu
as_user() {
  HOME=/tmp setpriv --reuid "$PUID" --regid "$PGID" --clear-groups "$@"
}

# The image would leave these folders to root, and then could not write in them.
as_user mkdir -p /config/.config/calibre/plugins
if [ ! -f /config/app.db ]; then
  # Only creates the settings, the same way the image does it.
  (cd /app/calibre-web-automated && CALIBRE_DBPATH=/config as_user python3 cps.py -d >/dev/null 2>&1) || true
fi
if ! as_user python3 /setup/prepare.py; then
  echo "Could not set the logins, so Calibre-Web stays off."
  exit 1
fi
# The Kobo's store is not worth keeping the library off for.
python3 /setup/kobo_fix.py || echo "Could not add the fix for expired Kobo sign-ins."
exec /init
