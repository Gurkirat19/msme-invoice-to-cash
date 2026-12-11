#!/bin/sh
# Idempotent startup: migrate + seed fictional demo data, then serve.
# On Render's free tier the disk is ephemeral, so this runs on every boot
# and the demo workspace (owner@demo.in / demo12345) always exists.
# Set DATABASE_URL to Postgres for persistent real data and SEED_DEMO=0
# for a real deployment. Seed is non-destructive: it skips if the demo
# org or demo usernames already exist and never deletes/resets data.
set -e
python backend/manage.py migrate --noinput
if [ "${SEED_DEMO:-1}" = "1" ]; then
  python backend/manage.py seed_demo
fi
exec gunicorn config.wsgi:application --chdir backend \
  --bind "0.0.0.0:${PORT:-8000}" --workers 2 --threads 4 --timeout 120
