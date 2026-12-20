#!/bin/sh
# No arguments: write the crontab from MACRO_DATA_DAILY_CRON and run it under supercronic.
# With arguments (e.g. `macro-data daily --check`): run them as given.
set -eu

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

: "${MACRO_DATA_DAILY_CRON:=45 6 * * *}"
case "$MACRO_DATA_DAILY_CRON" in
    *[!0-9A-Za-z\ \*/,-]*) echo "MACRO_DATA_DAILY_CRON: invalid characters" >&2; exit 1 ;;
esac
set -f  # the fields hold `*`: never expand them as file names
set -- $MACRO_DATA_DAILY_CRON
if [ "$#" -ne 5 ]; then
    echo "MACRO_DATA_DAILY_CRON: five fields expected" >&2
    exit 1
fi

# The root file system is read-only in the NAS recipe: the crontab lives in /tmp.
crontab_file="${CRONTAB_FILE:-/tmp/crontab}"
printf '%s macro-data daily --write\n' "$MACRO_DATA_DAILY_CRON" > "$crontab_file"
exec supercronic "$crontab_file"
