#!/usr/bin/env bash
# Ежедневное резервное копирование (контейнер backup).
set -uo pipefail
while true; do
  /usr/local/bin/backup.sh || echo "backup failed" >&2
  sleep 86400
done
