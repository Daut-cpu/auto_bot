#!/usr/bin/env bash
# Резервная копия пользовательских и служебных таблиц (раздел 14).
# Объявления, реестр и уведомления НЕ копируются — восстанавливаются повторным сбором.
# Копия шифруется (gpg, AES256); хранится BACKUP_KEEP_DAYS дней (по умолчанию 7).
set -euo pipefail

: "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE is required}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-7}"
TABLES=(users filters subscriptions sources locations app_settings vehicle_catalog deletion_journal admin_audit_log)

mkdir -p "$BACKUP_DIR"
umask 077
ts="$(date -u +%Y%m%dT%H%M%SZ)"
out="$BACKUP_DIR/bot-$ts.dump.gpg"

args=()
for t in "${TABLES[@]}"; do args+=(--table="public.$t"); done

pg_dump --format=custom --no-owner --no-privileges --data-only "${args[@]}" \
  | gpg --batch --yes --symmetric --cipher-algo AES256 --pinentry-mode loopback \
        --passphrase-fd 3 3<<<"$BACKUP_PASSPHRASE" -o "$out"

# ротация: удаляем копии старше KEEP_DAYS — так данные удалённых аккаунтов исчезают из копий не позднее 7 дней
find "$BACKUP_DIR" -name 'bot-*.dump.gpg' -type f -mtime "+$((KEEP_DAYS - 1))" -delete
echo "backup created: $(basename "$out")"
