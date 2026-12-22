#! /bin/sh

# Shares its lock with cronjob_gdrive_sync.sh, which downloads into the
# folder this reads from and starts one minute earlier -- without it, a
# slow sync could have this import a half-downloaded file. Waits for the
# lock rather than skipping (-n), or a slow sync would delay new points by
# another 20 minutes. -w: gives up after 15 minutes instead of piling up.
flock -w 900 /tmp/gps_files.lock -c "/usr/local/bin/python /project/addpoints_gpx_google.py"
