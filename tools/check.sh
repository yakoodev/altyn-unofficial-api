#!/bin/sh
# Dev check inside the image: tests + import of the whole app.
#   docker run --rm -v "$PWD:/srv" -w /srv --user root --entrypoint sh altyn-unofficial-api tools/check.sh
set -e
export DATA_DIR=/tmp/altyn-check
pip install -q pytest >/dev/null 2>&1
python -m pytest -q tests
TG_API_ID=1 TG_API_HASH=x TG_SESSION=x API_KEYS=k \
SECRET_KEY=a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s= \
python -c "import app.main, app.setup; print('import ok, routes:', len(app.main.app.routes))"
