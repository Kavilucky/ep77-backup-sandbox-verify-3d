#!/usr/bin/env bash
# Ночной дамп PostgreSQL с шифрованием и отправкой в объектное хранилище (rclone).
# Запускается на боевом сервере. Настройки берутся из .env рядом со скриптом.
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a
: "${PGDATABASE:?}" "${BACKUP_PASS:?}" "${BACKUP_SOURCE:?}"
umask 077
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
file="$work/${PGDATABASE}_$(date +%F_%H%M).dump.enc"
# pipefail: ошибка pg_dump не даст отправить обрезанный файл
pg_dump -Fc "$PGDATABASE" | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:BACKUP_PASS -out "$file"
test -s "$file"
rclone copy "$file" "$BACKUP_SOURCE"
# Правило 3-2-1: вторая копия на другом носителе
if [ -n "${SECOND_COPY_DIR:-}" ]; then
  mkdir -p "$SECOND_COPY_DIR"
  cp "$file" "$SECOND_COPY_DIR/"
fi
echo "готово: $(basename "$file")"
