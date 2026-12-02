#!/usr/bin/env bash
# R-CCS Bridge: one command to refresh and restart. Usage: ./rccs.sh [refresh|restart|update <zip>|harvest|enrich|match|schedule|status|logs|backup|stop|path]
set -euo pipefail
cd "$(dirname "$0")"
CMD="${1:-refresh}"
PORT=8080; [ -f .env ] && p=$(grep -E '^BRIDGE_PORT=' .env | tail -1 | cut -d= -f2) && [ -n "${p:-}" ] && PORT="$p"
URL="http://127.0.0.1:$PORT"
if [ "$CMD" = path ]; then mkdir -p "$HOME/.local/bin"; ln -sf "$(pwd)/rccs.sh" "$HOME/.local/bin/rccs"; echo "[rccs] linked ~/.local/bin/rccs (make sure ~/.local/bin is on your PATH); then type: rccs"; exit 0; fi
docker info >/dev/null 2>&1 || { echo "[rccs] Docker is not running."; exit 1; }
[ -f .env ] || { [ -f .env.example ] && cp .env.example .env; }
wait_up() { echo "[rccs] Waiting for $URL ..."; for _ in $(seq 90); do curl -sf "$URL/api/health" >/dev/null 2>&1 && { curl -s "$URL/api/health"; echo; echo "[rccs] Ready: $URL"; return; }; sleep 2; done; echo "[rccs] not healthy; run: ./rccs.sh logs"; exit 1; }
case "$CMD" in
  refresh) docker compose up -d --build; wait_up ;;
  restart) docker compose up -d --force-recreate; wait_up ;;
  update)  Z="${2:?usage: rccs.sh update path/to/zip}"; T=$(mktemp -d); unzip -q "$Z" -d "$T"; S="$T/rccs-bridge"; [ -d "$S" ] || S="$T"
           B="data/_backup/$(date +%F_%H-%M-%S)"; mkdir -p "$B"; cp data/*.yaml "$B/" 2>/dev/null || true
           rsync -a --exclude .env --exclude '*.db' --exclude '*.zip' --exclude _backup "$S"/ ./; echo "[rccs] files updated (data/*.yaml backed up to $B)"; "$0" refresh ;;
  harvest) curl -s -m 1500 -X POST -H 'Content-Type: application/json' -d '{"force":true}' "$URL/api/teams/refresh"; echo; curl -s -m 1500 -X POST -H 'Content-Type: application/json' -d '{}' "$URL/api/discovery/run"; echo; curl -s -m 60 -X POST -H 'Content-Type: application/json' -d '{}' "$URL/api/enrich/run"; echo ;;
  enrich)  echo "[rccs] Starting company enrichment (links, profile, news) in the background."; curl -s -m 60 -X POST -H 'Content-Type: application/json' -d '{}' "$URL/api/enrich/run"; echo ;;
  match)   echo "[rccs] Starting team x company matchmaking (light pass, then AI deep-dive of promising pairs) in the background."; curl -s -m 60 -X POST -H 'Content-Type: application/json' -d '{}' "$URL/api/matchmaking/run"; echo ;;
  schedule) docker compose exec -T api python -m bridge.cli schedule ;;
  status)  curl -s "$URL/api/health"; echo; docker compose ps ;;
  logs)    docker compose logs --tail 80 ;;
  backup)  mkdir -p backup; F="backup/bridge-$(date +%Y%m%d-%H%M).db"; docker compose exec -T api python -c "import sqlite3;s=sqlite3.connect('/var/lib/bridge/bridge.db');d=sqlite3.connect('/tmp/backup.db');s.backup(d);d.close()"; docker compose cp api:/tmp/backup.db "$F"; echo "[rccs] saved $F" ;;
  stop)    docker compose down ;;
  *)       echo "Unknown command $CMD"; exit 1 ;;
esac
