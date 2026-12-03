#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
    echo "Errore: docker non trovato." >&2
    exit 1
fi

docker compose down

echo "Servizio fermato. I dati restano in ./data."
