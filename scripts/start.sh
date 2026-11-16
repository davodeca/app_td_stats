#!/bin/sh
# Start command for the deployed service (the Procfile equivalent).
#   1. apply database migrations (safe to repeat: does nothing when up to date)
#   2. create the battle, season and players if the database is empty
#   3. serve
set -e
python -m alembic upgrade head
python -m app.seed --if-empty
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}" --proxy-headers --forwarded-allow-ips="*"
