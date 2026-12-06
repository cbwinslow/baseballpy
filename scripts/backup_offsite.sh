#!/bin/sh
# Offsite copy of the data lake's original files to Google Drive (or any rclone remote). Plain files, no password:
# you can browse them in Drive.
#
#   sh scripts/backup_offsite.sh run       copy now, in this terminal
#   sh scripts/backup_offsite.sh start     same, but keeps running after you log out; progress in the log
#   sh scripts/backup_offsite.sh status    is it running, last log lines
#   sh scripts/backup_offsite.sh check     compare Drive with the lake (sizes and checksums), nothing is changed
#
# Only raw, quarantine, state, inbox and logs are copied: processed tables and views are rebuilt from raw.
# It never deletes: a file a later run changes goes to replaced/<date>/ first. Restore with
#   rclone copy "$BACKUP_DEST/current" <empty folder>
set -eu

lake=${BASEBALLPY_HOME:-$HOME/.baseballpy}
dest=${BACKUP_DEST:-gdrive:backups/baseballpy}
log=${BACKUP_LOG:-$lake/logs/backup-offsite.out}
parts="raw quarantine state inbox logs"

filter_args() {
    printf -- '%s\n' '- backup-offsite.*' '- *.lock'
    for part in $parts; do printf -- '+ /%s/**\n' "$part"; done
    printf -- '%s\n' '+ /VERSION' '- *'
}

run() {
    mkdir -p "$lake/state"
    exec 9> "$lake/state/backup-offsite.lock"
    flock -n 9 || { echo "A backup is already running." >&2; exit 1; }
    filter_args | rclone copy "$lake" "$dest/current" --filter-from - \
        --backup-dir "$dest/replaced/$(date +%F)" --transfers 8 --checkers 16 \
        --stats 60s --stats-one-line --log-level NOTICE
    echo "done $(date -u +%FT%TZ)"
}

case ${1:-} in
    run)
        run
        ;;
    start)
        mkdir -p "$(dirname "$log")" "$lake/state"
        flock -n "$lake/state/backup-offsite.lock" true || { echo "A backup is already running." >&2; exit 1; }
        nohup sh "$(cd "$(dirname "$0")" && pwd)/$(basename "$0")" run > "$log" 2>&1 < /dev/null &
        echo "Backup started. Progress: sh scripts/backup_offsite.sh status"
        ;;
    status)
        if pgrep -f "rclone copy $lake" > /dev/null; then echo "running"; else echo "not running"; fi
        if [ -f "$log" ]; then tail -n 5 "$log"; fi
        ;;
    check)
        filter_args | rclone check "$lake" "$dest/current" --filter-from - --one-way --log-level NOTICE
        ;;
    *)
        echo "usage: sh scripts/backup_offsite.sh run|start|status|check" >&2
        exit 2
        ;;
esac
