#!/bin/sh
# Starts as root, makes /data writable by PUID:PGID, then drops to that user.
# Matching PUID/PGID to your host user keeps ./docker-data owned by you.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
if [ "$(id -u)" = "0" ]; then
    mkdir -p /data
    chown -R "$PUID:$PGID" /data
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
