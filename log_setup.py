"""
One log format for the web app and the scheduled jobs. Everything goes to
`docker logs`, which docker-compose.yml caps at 3 files of 10 MB.

Usage:  log = log_setup.get_logger('sync')

Use this rather than print() in anything that runs unattended. Python
holds print() output back when it isn't going to a terminal, so the web
server's messages used to appear only once it stopped; logging sends each
line straight away.
"""

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

# Set here rather than taken from $TZ: cron doesn't pass $TZ on to its
# jobs, so their lines would be in UTC and the web app's in local time.
LOG_TIMEZONE = ZoneInfo('America/New_York')


class _LocalTimeFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, LOG_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S %Z')


# Our own logger, not the root one, so that other libraries' INFO messages
# don't end up in the log.
_app_logger = logging.getLogger('location_track')
_app_logger.setLevel(logging.INFO)
_app_logger.propagate = False
_handler = logging.StreamHandler()
_handler.setFormatter(_LocalTimeFormatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
_app_logger.addHandler(_handler)


def get_logger(name):
    return _app_logger.getChild(name)
