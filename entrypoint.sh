#!/bin/sh
# Idempotent startup: migrate + seed fictional demo data, then serve.
# On Render's free tier the disk is ephemeral, so this runs on every boot
# and the demo workspace (owner@demo.in / demo12345) always exists.
# Set DATABASE_URL to Postgres for persistent real data; seed then skips
# itself once the demo org exists.
set -e
python backend/manage.py migrate --noinput
python backend/manage.py seed_demo
exec gunicorn config.wsgi:application --chdir backend \
  --bind "0.0.0.0:${PORT:-8000}" --workers 2 --threads 4 --timeout 120
