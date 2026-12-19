#!/bin/sh
set -eu

archive="${1:?Usage: db-restore.sh backup.dump name-of-empty-postgres-container}"
container="${2:?Choose an already running dedicated restore container}"
[ -f "$archive" ]
compose_db="$(docker compose ps -q db)"
target="$(docker inspect --format '{{.Id}}' "$container")"
if [ "$target" = "$compose_db" ]; then
  printf '%s\n' 'Refusing to restore into the running application database.' >&2
  exit 1
fi

tables="$(docker exec "$container" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select count(*) from pg_tables where schemaname = current_schema()"')"
[ "$tables" = 0 ] || { printf '%s\n' 'Restore database must be empty.' >&2; exit 1; }
docker exec -i "$container" sh -c 'pg_restore --exit-on-error --single-transaction --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$archive"
docker exec "$container" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select count(*) as courses from courses"'
