#!/usr/bin/env bash
# Восстановление из зашифрованной копии.
#   1) схема должна быть создана миграциями (alembic upgrade head) на ПУСТОЙ БД;
#   2) данные копии загружаются в таблицы;
#   3) повторно применяется журнал удалений (удалённые после копии аккаунты не «воскресают»);
#   4) все источники переводятся в режим первичной загрузки — объявления собираются заново без рассылки.
# Использование: scripts/restore.sh backups/bot-YYYYmmddTHHMMSSZ.dump.gpg [файл_журнала_удалений.csv]
set -euo pipefail
: "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE is required}"
file="$1"
extra_journal="${2:-}"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT

gpg --batch --quiet --decrypt --pinentry-mode loopback --passphrase-fd 3 3<<<"$BACKUP_PASSPHRASE" "$file" > "$tmp"
pg_restore --data-only --no-owner --disable-triggers -d "${PGDATABASE}" "$tmp"
# Журнал удалений из «живой» БД, если он был сохранён перед восстановлением (scripts/export-journal.sh)
if [[ -n "$extra_journal" && -s "$extra_journal" ]]; then
  psql -v ON_ERROR_STOP=1 -c "\\copy deletion_journal(telegram_id_hash, deleted_at) FROM '$extra_journal' WITH (FORMAT csv)"
fi
# Сдвигаем последовательности после загрузки данных
psql -v ON_ERROR_STOP=1 -q <<'SQL'
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT c.table_name FROM information_schema.columns c
           WHERE c.table_schema='public' AND c.column_name='id' AND c.column_default LIKE 'nextval%'
  LOOP
    EXECUTE format('SELECT setval(pg_get_serial_sequence(%L, ''id''), GREATEST(COALESCE((SELECT max(id) FROM %I), 0), 1))', r.table_name, r.table_name);
  END LOOP;
END $$;
SQL
echo "data restored; run: python -m app.manage apply-deletion-journal && python -m app.manage warmup-all"
