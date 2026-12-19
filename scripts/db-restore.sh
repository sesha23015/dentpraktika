#!/bin/sh
# Восстановление БД в отдельном экземпляре (имитация отдельной среды/ВМ).
# usage: db-restore.sh backup.sql.gz [db-name]
set -eu

BACKUP_FILE="${1:?usage: $0 backup.sql.gz [db-name]}"
[ -f "$BACKUP_FILE" ] || { echo "backup file not found: $BACKUP_FILE" >&2; exit 1; }
RESTORE_DB="${2:-dentcourse}"
CONTAINER="dentcourse-restore-db"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-dentcourse-restore}"

echo "[db-restore] отдельный экземпляр: $CONTAINER (127.0.0.1:5433, база $RESTORE_DB)"
docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
docker volume rm dentcourse-restore-pgdata >/dev/null 2>&1 || true
docker volume create dentcourse-restore-pgdata >/dev/null

docker run -d --name "$CONTAINER" \
  -p 127.0.0.1:5433:5432 \
  -e POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
  -v dentcourse-restore-pgdata:/var/lib/postgresql/data \
  postgres:16-alpine >/dev/null

echo "[db-restore] ожидание готовности PostgreSQL..."
for i in $(seq 1 30); do
  if docker exec -T "$CONTAINER" pg_isready -U postgres >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec -T "$CONTAINER" pg_isready -U postgres

docker exec -T "$CONTAINER" psql -U postgres -d postgres -tAc "SELECT 1" >/dev/null
docker exec -T "$CONTAINER" psql -U postgres -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='$RESTORE_DB'" | grep -q 1 \
  || docker exec -T "$CONTAINER" createdb -U postgres "$RESTORE_DB"

echo "[db-restore] восстановление из $BACKUP_FILE"
gunzip -c "$BACKUP_FILE" | docker exec -i "$CONTAINER" psql -U postgres -d "$RESTORE_DB" -v ON_ERROR_STOP=1

COUNTS=$(docker exec -T "$CONTAINER" psql -U postgres -d "$RESTORE_DB" -tAc "
  SELECT 'accounts=' || count(*) FROM accounts UNION ALL
  SELECT 'organizers=' || count(*) FROM organizers UNION ALL
  SELECT 'courses=' || count(*) FROM courses;
")
echo "$COUNTS"
echo "[db-restore] готово: $CONTAINER, порт хоста 127.0.0.1:5433, база $RESTORE_DB"
