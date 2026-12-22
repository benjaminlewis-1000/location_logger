#! /bin/sh

# Shared lock with cronjob_15_min.sh -- see the note there.
flock -w 900 /tmp/gps_files.lock -c "/usr/local/bin/python /project/sync_gdrive_gps.py"
