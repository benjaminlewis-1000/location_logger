#! /bin/bash

# Cron (GPS/county-visit ingestion) should only ever run against the
# real prod data -- APP_ENV=dev is set in dev's docker-compose.yml only,
# so this is a no-op there by default (prod never sets APP_ENV, so it
# keeps running cron with no change needed on that side).
if [ "$APP_ENV" != "dev" ]; then
    cron
else
    echo "APP_ENV=dev -- skipping cron startup"
fi

# Dev-only convenience, separate from the cron gate above: the Google
# Drive sync (sync_gdrive_gps.py) is exercised against real data here at
# a real, frequent cadence, rather than staying dormant like the other
# cron jobs. Additive -- doesn't touch the cron daemon or those jobs'
# own dev-off behavior. Prod gets this job through the normal
# cron-config entry instead.
if [ "$APP_ENV" = "dev" ]; then
    ( while true; do
        sh /project/config_files/cronjob_gdrive_sync.sh
        sleep 900
    done ) &
fi

# Reload on file changes in dev only.
RELOAD=""
if [ "$APP_ENV" = "dev" ]; then
    RELOAD="--reload"
fi

# Send any leftover print() straight to `docker logs`. Without this Python
# holds it back until the web server stops. (The app itself logs through
# log_setup.py, which doesn't have that problem.)
export PYTHONUNBUFFERED=1

# exec: gunicorn takes this script's place instead of running behind it,
# so if the web server dies the container stops too, and Docker's
# "restart: always" brings it back. It used to run in the background
# behind an endless sleep, which kept the container "Up" with no site.
exec /usr/local/bin/python /usr/local/bin/gunicorn $RELOAD -b 0.0.0.0:5000 serve_flask_interface:app
