#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
    echo "Errore: docker non trovato." >&2
    exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
    echo "Errore: docker compose non disponibile." >&2
    exit 1
fi

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Creato .env da .env.example: inserisci le credenziali myVAILLANT e riavvia." >&2
    exit 1
fi

if grep -qE '^VAILLANT_(USERNAME|PASSWORD)=(la_tua_email|la_tua_password)?$' .env; then
    echo "Errore: compila VAILLANT_USERNAME e VAILLANT_PASSWORD in .env." >&2
    exit 1
fi

mkdir -p data

docker compose up -d --build

PORT="$(sed -n 's/^WEB_PORT=//p' .env | tail -n 1)"
PORT="${PORT:-8080}"

echo "Attendo che il servizio sia pronto..."
for _ in $(seq 1 30); do
    STATUS="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}starting{{end}}' vaillant-monitor 2>/dev/null || echo unknown)"
    if [ "$STATUS" = "healthy" ]; then
        break
    fi
    sleep 2
done

echo "Dashboard: http://localhost:${PORT}"
echo "Log:       docker compose logs -f"
echo "Stop:      docker compose down"
