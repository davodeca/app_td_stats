#!/bin/sh
# Start command for the deployed service (the Procfile equivalent).
#   1. preflight: stop with a one-line reason if the database is unusable,
#      and list anything else that is not configured yet
#   2. apply database migrations (safe to repeat: does nothing when up to date)
#   3. create the battle, season and players if the database is empty;
#      otherwise apply any SEED_* names that were changed
#   4. serve, as a single process (background reading jobs live in it)
# --proxy-headers is kept for the https scheme. The address it sets is the first
# X-Forwarded-For entry, which a visitor can write, so the wrong-passcode limit and
# the activity log read auth.client_address instead.
set -e
# One output stream, so the host's log shows these steps in the order they ran.
exec 1>&2
python -m app.doctor --startup
python -m alembic upgrade head
python -m app.seed
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}" --workers 1 --proxy-headers --forwarded-allow-ips="*"
