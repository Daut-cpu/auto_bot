#!/usr/bin/env bash
# Перед восстановлением: сохранить журнал удалений из текущей (повреждённой/старой) БД, если она доступна.
set -euo pipefail
out="${1:-deletion_journal.csv}"
psql -v ON_ERROR_STOP=1 -c "\\copy (SELECT telegram_id_hash, deleted_at FROM deletion_journal) TO '$out' WITH (FORMAT csv)"
echo "journal exported to $out"
