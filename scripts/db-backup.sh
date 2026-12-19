#!/bin/sh
set -eu
umask 077

backup_dir="${1:?Usage: db-backup.sh /path/to/off-host-backups}"
mkdir -p "$backup_dir"
scratch="$(mktemp -d "$backup_dir/.dentcourse.XXXXXX")"
trap 'rm -rf -- "$scratch"' EXIT
archive="$backup_dir/dentcourse-$(date -u +%Y%m%d-%H%M%S)-${scratch##*.}.dump"
docker compose exec -T db sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$scratch/backup.dump"
test -s "$scratch/backup.dump"
mv -- "$scratch/backup.dump" "$archive"
printf '%s\n' "$archive"
