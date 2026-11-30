#!/usr/bin/env bash
set -euo pipefail
readonly PROJECT_DIR="${SYROCE_COMPOSE_DIR:-/opt/syroce-pms}"
backend="$(docker compose --project-directory "$PROJECT_DIR" -f "$PROJECT_DIR/docker-compose.prod.yml" ps --status running -q backend)"
test -n "$backend"
docker exec "$backend" python -c '
import json, os
from infra.digitalocean_backup_check import is_digitalocean_uri, verify_digitalocean_backup

uri = os.environ.get("MONGO_URL", "")
if os.environ.get("DB_NAME") != "syroce-pms" or not is_digitalocean_uri(uri):
    raise SystemExit("PMS backup monitor requires the DigitalOcean production database.")
evidence = verify_digitalocean_backup(uri, refresh=True)
print(json.dumps(evidence))
if not evidence["verified"]:
    raise SystemExit("PMS DigitalOcean backup evidence could not be verified.")
'
