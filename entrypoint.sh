#!/bin/sh
set -eu

# The upstream Muse2API image persists an auto-generated admin/API key in its
# data volume with owner-only permissions.  Read it once while this container
# starts as root, then drop privileges for the actual bot process.
if [ "$(id -u)" = "0" ]; then
    if [ -z "${MUSE_API_KEY:-}" ] && [ -n "${MUSE_API_KEY_FILE:-}" ]; then
        attempts=0
        limit="${MUSE_KEY_FILE_WAIT_SECONDS:-120}"
        while [ ! -s "$MUSE_API_KEY_FILE" ] && [ "$attempts" -lt "$limit" ]; do
            sleep 1
            attempts=$((attempts + 1))
        done
        if [ -s "$MUSE_API_KEY_FILE" ]; then
            MUSE_API_KEY="$(tr -d '\r\n' < "$MUSE_API_KEY_FILE")"
            export MUSE_API_KEY
        fi
    fi
    exec gosu app "$@"
fi

exec "$@"
