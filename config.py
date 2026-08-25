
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
# World country boundaries, id'd by ISO alpha-3 code. Derived from
# https://github.com/datasets/geo-countries (Natural Earth-based), with
# large countries' coastlines simplified to cut file size, and a couple
# of ISO codes the source data leaves as "-99" (France, Norway) fixed up
# by name -- see the generation notes in CLAUDE.md.
world_country_json = os.path.join(config_dir, 'world-countries.geojson')

# Served at /app_properties for the GPSLogger phone app's "Default
# Profile -> From URL" import -- see CLAUDE.md.
gpslogger_properties_file = os.path.join(config_dir, 'gpslogger_default_profile.properties')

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

# Source: https://gist.github.com/rogerallen/1583593
us_state_to_abbrev = {
    "Alabama": "AL",
    "Alaska": "AK",
    "Arizona": "AZ",
    "Arkansas": "AR",
    "California": "CA",
    "Colorado": "CO",
    "Connecticut": "CT",
    "Delaware": "DE",
    "Florida": "FL",
    "Georgia": "GA",
    "Hawaii": "HI",
    "Idaho": "ID",
    "Illinois": "IL",
    "Indiana": "IN",
    "Iowa": "IA",
    "Kansas": "KS",
    "Kentucky": "KY",
    "Louisiana": "LA",
    "Maine": "ME",
    "Maryland": "MD",
    "Massachusetts": "MA",
    "Michigan": "MI",
    "Minnesota": "MN",
    "Mississippi": "MS",
    "Missouri": "MO",
    "Montana": "MT",
    "Nebraska": "NE",
    "Nevada": "NV",
    "New Hampshire": "NH",
    "New Jersey": "NJ",
    "New Mexico": "NM",
    "New York": "NY",
    "North Carolina": "NC",
    "North Dakota": "ND",
    "Ohio": "OH",
    "Oklahoma": "OK",
    "Oregon": "OR",
    "Pennsylvania": "PA",
    "Rhode Island": "RI",
    "South Carolina": "SC",
    "South Dakota": "SD",
    "Tennessee": "TN",
    "Texas": "TX",
    "Utah": "UT",
    "Vermont": "VT",
    "Virginia": "VA",
    "Washington": "WA",
    "West Virginia": "WV",
    "Wisconsin": "WI",
    "Wyoming": "WY",
    "District of Columbia": "DC",
    "American Samoa": "AS",
    "Guam": "GU",
    "Northern Mariana Islands": "MP",
    "Puerto Rico": "PR",
    "United States Minor Outlying Islands": "UM",
    "U.S. Virgin Islands": "VI",
}
    
# invert the dictionary
abbrev_to_us_state = dict(map(reversed, us_state_to_abbrev.items()))