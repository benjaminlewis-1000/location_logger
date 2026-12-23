#! /usr/bin/env python

import os
import gpxpy
import shutil
from datetime import datetime, timedelta

import location_db
import log_setup
import config

log = log_setup.get_logger('import')

database = location_db.locationDB(db_name=config.database_location, \
        fips_file = config.county_fips_file, \
        country_file=config.country_file)

source_folder = '/data/gdrive_data/unprocessed'
dest_folder = '/data/gdrive_data/processed/GPSLogger'

def read_process_gps(file):
    assert os.path.exists(file)


    gpx_file = open(file, 'r')

    gpx = gpxpy.parse(gpx_file)
    num_points = num_new = 0

    for track in gpx.tracks:
        for segment in track.segments:
            for point in segment.points:
                data = {'la'}
                # print(f'Point at ({point.latitude},{point.longitude}) -> {point.elevation}')

                # print(dir(point))

                uid_dict = {}
                user_id = 'ben'
                if user_id in uid_dict.keys():
                    uuid = uid_dict[user_id]
                else:
                    uuid = database.get_user_id(user_id)
                    uid_dict[user_id] = uuid


                # point.time is timezone-aware (UTC, per the GPX spec) --
                # .timestamp() converts it correctly regardless of the
                # process's own local timezone. time.mktime(timetuple())
                # used to be here instead, which silently re-interpreted
                # the already-UTC value as local time -- a no-op only by
                # accident, whenever $TZ happened to be unset (as it is
                # for this script's real cron invocation, but not for a
                # plain `docker exec`; confirmed both ways empirically).
                utc = point.time.timestamp()
                # print(point.latitude, point.longitude, point.speed)

                
                pos_data = {}
                pos_data['uuid'] = uuid
                pos_data['dev_id'] = user_id
                pos_data['utc'] = utc
                pos_data['lat'] = point.latitude
                pos_data['lon'] = point.longitude
                pos_data['battery'] = -1
                pos_data['accuracy'] = -1
                pos_data['date'] = point.time
                pos_data['altitude'] = point.elevation
                if pos_data['altitude'] is None:
                    pos_data['altitude'] = -100
                pos_data['speed'] = 0
                pos_data['source'] = 'hist'

                result = database.insert_location(pos_data)
                num_points += 1
                if result['message'] == 'logged':
                    num_new += 1
                
                # print("Here")
                # exit()

    return num_points, num_new

no_fails = True
num_files = 0
for root, dirs, files in os.walk(source_folder):
    for f in files:
        source_path = os.path.join(root, f)
        if not source_path.endswith('.gpx'):
            continue

        dest_path = os.path.join(dest_folder, f)
        num_files += 1

        try:
            num_points, num_new = read_process_gps(source_path)
            shutil.move(source_path, dest_path)
            log.info(f"{f}: {num_new} new points ({num_points} in the file)")
        except Exception:
            log.exception(f"Could not import {source_path}")
            no_fails = False

if num_files == 0:
    log.info("No new GPX files to import")
