#!/bin/sh
# Runs the approved release from /data/src if there is one, otherwise the code baked into the image.
set -e
export HOME=/tmp

if [ "$1" = "setup" ]; then
  cd /opt/altyn
  exec python -m app.setup
fi
if [ "$1" = "rollback" ]; then
  # back to the code baked into the image (e.g. if an update does not start)
  rm -f /data/approved_version
  echo "Откат: при следующем запуске работает версия из образа ($(cat /opt/altyn/VERSION))."
  exit 0
fi

APP=/opt/altyn
if [ -f /data/approved_version ] && [ -f /data/src/app/main.py ]; then
  APP=/data/src
  export PYTHONPATH=/data/pydeps
fi
cd "$APP"
echo "altyn-api: starting $(cat VERSION 2>/dev/null || echo dev) from $APP"
# only the gateway can reach us (internal network), so its X-Forwarded-For is trusted
exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips '*'
