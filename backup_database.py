"""
Nightly SQLite backup with daily/weekly retention. Cron entry point --
see cronjob_backup.sh (flock-wrapped) and config_files/cron-config.

Takes a consistent snapshot via sqlite3's backup API (safe to run against
the live DB while gunicorn has it open -- this is exactly what that API
is for, unlike a plain file copy which could catch a write mid-flight),
compresses it with zstd, and writes it into config.backup_dir/daily.
On Sundays, that same compressed snapshot is also copied into
config.backup_dir/weekly. Each of the two folders is then pruned to its
own retention count, independent of the other.
"""

import datetime
import os
import shutil
import sqlite3
import subprocess

import config
import log_setup

log = log_setup.get_logger('backup')

DAILY_RETENTION = 7
WEEKLY_RETENTION = 4
WEEKLY_PROMOTION_WEEKDAY = 6  # Sunday (datetime.weekday(): Mon=0 .. Sun=6)


def _snapshot_to_tmp(tmp_path):
    source = sqlite3.connect(config.database_location)
    dest = sqlite3.connect(tmp_path)
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()


def _publish(write_to, dest_path):
    # Written under a temporary name in the same folder, then renamed in
    # one step. A backup that stops halfway (full disk, container restart)
    # therefore never sits there under a real backup's name -- where it
    # would look fine, and push a good one out of the retention count.
    # _prune ignores the temporary name: it doesn't start with "location_".
    tmp_dest = os.path.join(os.path.dirname(dest_path), f'.partial_{os.path.basename(dest_path)}')
    try:
        write_to(tmp_dest)
        os.replace(tmp_dest, dest_path)
    finally:
        if os.path.exists(tmp_dest):
            os.remove(tmp_dest)


def _compress(tmp_path, dest_path):
    _publish(lambda out: subprocess.run(['zstd', '-f', tmp_path, '-o', out], check=True), dest_path)


def _prune(directory, keep):
    files = sorted(
        f for f in os.listdir(directory)
        if f.startswith('location_') and f.endswith('.sqlite.zst')
    )
    for stale in files[:-keep] if len(files) > keep else []:
        os.remove(os.path.join(directory, stale))


def main():
    daily_dir = os.path.join(config.backup_dir, 'daily')
    weekly_dir = os.path.join(config.backup_dir, 'weekly')
    os.makedirs(daily_dir, exist_ok=True)
    os.makedirs(weekly_dir, exist_ok=True)

    # Half-written files from a run that was killed outright (power cut,
    # container restart). Safe: cron's lock allows one backup at a time.
    for folder in (config.backup_dir, daily_dir, weekly_dir):
        for name in os.listdir(folder):
            if name.startswith(('.tmp_location_', '.partial_location_')):
                os.remove(os.path.join(folder, name))

    today = datetime.datetime.now(datetime.timezone.utc)
    filename = f'location_{today.strftime("%Y-%m-%d")}.sqlite.zst'
    daily_path = os.path.join(daily_dir, filename)

    tmp_path = os.path.join(config.backup_dir, f'.tmp_{filename}.sqlite')
    try:
        _snapshot_to_tmp(tmp_path)
        _compress(tmp_path, daily_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    if today.weekday() == WEEKLY_PROMOTION_WEEKDAY:
        _publish(lambda out: shutil.copy2(daily_path, out), os.path.join(weekly_dir, filename))

    _prune(daily_dir, DAILY_RETENTION)
    _prune(weekly_dir, WEEKLY_RETENTION)

    log.info(f'Backup complete: {daily_path}')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        # Cron sends this to the container log -- see cron-config.
        log.error(f'BACKUP FAILED: {e!r}')
        raise
