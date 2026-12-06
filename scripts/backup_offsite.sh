#!/bin/sh
# Encrypted offsite copy of the data lake's original files, with restic (through an rclone remote).
#
#   sh scripts/backup_offsite.sh run       back up now (asks for a new password the first time)
#   sh scripts/backup_offsite.sh start     same, but keeps running after you log out; progress in the log
#   sh scripts/backup_offsite.sh status    is it running, last log lines, snapshots
#   sh scripts/backup_offsite.sh check     verify the stored backup (reads back 5% of the data)
#
# Restore: restic -r "$BACKUP_REPO" --password-file "$BACKUP_PASSWORD_FILE" restore latest --target <empty folder>
#
# Only raw, quarantine, state, inbox and logs are copied: processed tables and views are rebuilt from raw.
# restic never deletes old snapshots here, so a file deleted from the lake stays in earlier snapshots.
set -eu

lake=${BASEBALLPY_HOME:-$HOME/.baseballpy}
repo=${BACKUP_REPO:-rclone:gdrive:backups/baseballpy}
passfile=${BACKUP_PASSWORD_FILE:-$HOME/.config/baseballpy/restic-password}
log=${BACKUP_LOG:-$lake/logs/backup-offsite.out}

restic_() { restic -r "$repo" --password-file "$passfile" "$@"; }

ask_password() {
    [ -s "$passfile" ] && return 0
    if [ ! -t 0 ]; then
        echo "No password yet. Run this once from a terminal: sh scripts/backup_offsite.sh start" >&2
        exit 1
    fi
    echo "Choose a backup password (12 characters or more). Keep a copy somewhere else: without it the backup cannot be opened."
    trap 'stty echo' EXIT INT TERM
    stty -echo
    printf 'Password: ' && read -r first && echo
    printf 'Again:    ' && read -r second && echo
    stty echo
    trap - EXIT INT TERM
    [ "$first" = "$second" ] || { echo "The two passwords differ; nothing was saved." >&2; exit 1; }
    [ "${#first}" -ge 12 ] || { echo "Too short; nothing was saved." >&2; exit 1; }
    mkdir -p "$(dirname "$passfile")"
    (umask 077 && printf '%s\n' "$first" > "$passfile")
}

open_repo() {
    restic_ cat config > /dev/null 2>&1 || restic_ init
}

run() {
    cd "$lake"
    mkdir -p state
    exec 9> "$lake/state/backup-offsite.lock"
    flock -n 9 || { echo "A backup is already running." >&2; exit 1; }
    set --
    for part in raw quarantine state inbox logs VERSION; do
        [ -e "$part" ] && set -- "$@" "$part"
    done
    # the log file of this run and the lock change while it runs
    restic_ backup --exclude 'backup-offsite.*' --tag baseballpy "$@"
}

case ${1:-} in
    run)
        ask_password
        open_repo
        run
        ;;
    start)
        ask_password
        open_repo
        mkdir -p "$(dirname "$log")" "$lake/state"
        flock -n "$lake/state/backup-offsite.lock" true || { echo "A backup is already running." >&2; exit 1; }
        nohup sh "$(cd "$(dirname "$0")" && pwd)/$(basename "$0")" run > "$log" 2>&1 < /dev/null &
        echo "Backup started. Progress: sh scripts/backup_offsite.sh status"
        ;;
    status)
        if pgrep -f "restic -r $repo" > /dev/null; then echo "running"; else echo "not running"; fi
        if [ -f "$log" ]; then tail -n 8 "$log"; fi
        if [ -s "$passfile" ]; then restic_ snapshots --compact --no-lock | tail -n 6; else echo "no password yet: run 'start' once"; fi
        ;;
    check)
        restic_ check --read-data-subset=5%
        ;;
    *)
        echo "usage: sh scripts/backup_offsite.sh run|start|status|check" >&2
        exit 2
        ;;
esac
