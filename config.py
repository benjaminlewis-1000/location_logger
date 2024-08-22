
import os
import numpy as np

this_dir = os.path.dirname(os.path.realpath(__file__))
config_dir = os.path.join(this_dir, 'config_files')

database_location = '/data/location.sqlite'
# database_location = 'location.sqlite'
# database_location = '/data/location2.sqlite'
# Counties from: https://eric.clst.org/tech/usgeojson/
detailed_county_json = os.path.join(config_dir, 'gz_counties_detailed.json')
medium_county_json = os.path.join(config_dir, 'gz_counties_medium.json')
basic_county_json = os.path.join(config_dir, 'gz_counties_basic.json')
# state_json = os.path.join(config_dir, 'us-states.json')

county_fips_file = os.path.join(config_dir, 'state_and_county_fips_master.csv')
country_file = os.path.join(config_dir, 'countries.csv')

# These won't capture the entire county, but are designed
# to get the bulk of the points from the county.
# Doesn't have to be all of a county, it can just be a 
# designated area. Should be contained in a county, though.
frequent_counties = [
    {"Name": "Greene",
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0,
     "BotLat": 0.0},
    {"Name": "Clark",
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0,
     "BotLat": 0.0},
    {"Name": "Montgomery", # Verified
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0, 
     "BotLat": 0.0},
    {"Name": "Warren",
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0, 
     "BotLat": 0.0},
    {"Name": "Utah",
     "State": "UT",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0, 
     "BotLat": 0.0},
    {"Name": "Salt Lake",
     "State": "UT",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0, 
     "BotLat": 0.0},
]

# These are not counties, but are areas/borders that are frequented enough.
frequent_areas = [
    {"Name": "AreaB", # Not exact, but I'm positive I go to Montgomery frequently enough.
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0,
     "BotLat": 0.0},
    {"Name": "AreaA", 
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0,
     "BotLat": 0.0},
    {"Name": "Green County Line", # Not exact, but again, positive that I'll be in both counties.
     "State": "OH",
     "LeftLon": 0.0,
     "TopLat": 0.0,
     "RightLon": 0.0, 
     "BotLat": 0.0 }
     ]

frequent_counties += frequent_areas

for ff in frequent_counties:
    expected = set(['Name', 'State', 'LeftLon', 'TopLat', 'RightLon', 'BotLat'])
    assert expected - set(ff.keys()) == set()
    assert ff['LeftLon'] < ff['RightLon']
    assert ff['BotLat'] < ff['TopLat']
    # Check the areas for sanity
    assert np.abs(ff['LeftLon'] - ff['RightLon']) < 1
    assert np.abs(ff['BotLat'] - ff['TopLat']) < 1