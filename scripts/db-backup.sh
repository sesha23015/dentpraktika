#!/bin/sh
# Логический бэкап БД ДентКурс (изолированный стенд T-11).
# Копия сохраняется за пределами тестовой ВМ (см. BACKUP_DIR по умолчанию — временный
# каталог моделирует внешнее хранилище; на реальной ВМ перенесите его за пределы ВМ).
set -eu

BACKUP_DIR="${1:-/tmp/dentcourse-offsite}"
mkdir -p "$BACKUP_DIR"
TS=$(date +%Y%m%d-%H%M%S)
ARCHIVE="$BACKUP_DIR/dentcourse-$TS.sql.gz"

echo "[db-backup] проект: ${COMPOSE_PROJECT_NAME:-dentcourse}"
echo "[db-backup] pg_dumpall из контейнера db -> $ARCHIVE"
docker compose exec -T -e PGPASSWORD="${POSTGRES_PASSWORD:-}" db \
  pg_dumpall -U postgres --clean --if-exists | gzip > "$ARCHIVE"

ls -l "$ARCHIVE"
echo "[db-backup] готово: $ARCHIVE"
echo "[db-backup] скопируйте архив за пределы ВМ (например: scp $ARCHIVE backup-host:backup/)"
