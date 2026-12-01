#!/bin/sh
# Run from the deployment checkout. The previous images stay available for rollback.
set -eu
cd "$(dirname "$0")/.."
git diff --quiet HEAD -- || { echo "Commit tracked deployment changes first" >&2; exit 1; }
APP_REVISION=$(git rev-parse HEAD)
export APP_REVISION
compose() { docker compose --profile appeals "$@"; }
compose build migrate web appeals-web
docker image tag max-photos-backend:local "max-photos-backend:$APP_REVISION"
compose up -d --no-build --wait --wait-timeout 240
backend_id=$(docker image inspect "max-photos-backend:$APP_REVISION" --format '{{.Id}}')
for service in migrate api appeals-api worker publisher receiver trainer web appeals-web; do
    container=$(compose ps -aq "$service")
    image=$(docker inspect --format '{{.Image}}' "$container")
    revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
    test "$revision" = "$APP_REVISION"
    case "$service" in
        web|appeals-web) ;;
        *) test "$image" = "$backend_id" ;;
    esac
done
compose exec -T api python - <<'PY'
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from app.config import base_settings
from app.db import database_engine
from app.models import Organization
from app.organization_registry import control_session, scope_for

head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
urls = [base_settings().database_url]
if base_settings().organizations_enabled:
    with control_session() as db:
        records = db.scalars(select(Organization).where(
            Organization.legacy.is_(False), Organization.status.in_(["ACTIVE", "PAUSED"])))
        urls.extend(scope_for(record).database_url for record in records)
for url in urls:
    with database_engine(url).connect() as connection:
        if connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all() != [head]:
            raise SystemExit("A workspace has an unexpected migration")
print(f"Verified migration {head} in {len(urls)} databases")
PY
echo "Verified release $APP_REVISION"
if [ -x /opt/metka-monitor/.venv/bin/python ] && [ -f /etc/metka-monitor/config.json ]; then
    PYTHONPATH=/opt/metka-monitor /opt/metka-monitor/.venv/bin/python deploy/confirm-integrity.py
fi
