# Using graph_objects

from datetime import datetime, timedelta, date, timezone
from urllib.request import Request, urlopen
from urllib.parse import urlencode, quote, urlparse
from dotenv import load_dotenv
from flask import Flask, render_template, Response, request, redirect, url_for, abort, make_response
from flask_classful import FlaskView, route
from flask_cors import CORS, cross_origin
from flask_googlemaps import GoogleMaps, Map
from json import dumps
from plotly import utils
from urllib.request import urlopen
from functools import wraps
import config
import requests
import colorsys
import geopandas as gpd
import hashlib
import hmac
import json
import jsonpickle
import location_db
import math
import numpy as np
import os
import pandas as pd
import plotly
import plotly.express as px
import plotly.graph_objects as go
from shapely.geometry import mapping, shape
from shapely.ops import transform as shapely_transform
import re
import requests
import subprocess
import time
import xmltodict
import dateutil.parser
import pytz
from flask_httpauth import HTTPBasicAuth
# from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)


# auth = HTTPBasicAuth()

# password = os.environ['PASSWORD']
# users = {
#     "admin": generate_password_hash(password),
#     "benjamin": generate_password_hash(password),
# }

# @auth.verify_password
# def verify_password(username, password):
#     if username in users and \
#            check_password_hash(users.get(username), password):
#        return username

AUTHELIA_URL='https://auth.exploretheworld.tech'

# /api/nearest_location's "within 15 minutes" cutoff, and -- when both
# bracketing points are farther than that -- the max distance between
# them for interpolation to still be considered trustworthy.
MAX_NEAREST_LOCATION_DIFF_SECONDS = 15 * 60
MAX_INTERPOLATION_ENDPOINT_DISTANCE_METERS = 3000

# gdrive resolves its account/token storage relative to $HOME/.config
# (confirmed empirically -- it does NOT respect $XDG_CONFIG_HOME despite
# that looking like the right lever from the binary's strings output).
# Left at the container's real HOME (/root), that's outside both bind
# mounts (/data, /project) and would be wiped on a container recreate --
# so every gdrive subprocess call overrides just its own env, rather
# than redirecting the whole container's HOME. Same constant/pattern as
# sync_gdrive_gps.py.
GDRIVE_HOME = '/data/gdrive_home'
# Absolute path, not a bare command name -- see sync_gdrive_gps.py's own
# GDRIVE_BIN comment. These two call sites run under gunicorn rather than
# cron, so they aren't hit by that specific crash, but they're the exact
# same fragile pattern, so fixed the same way for consistency.
GDRIVE_BIN = '/usr/local/bin/gdrive'


def _gdrive_env():
    return {**os.environ, 'HOME': GDRIVE_HOME}

def _clean_redirect_target():
    # Build the URL to send Authelia as 'rd', with any existing 'rd'
    # param stripped out. Without this, a failed verification nests the
    # previous redirect URL into the new one, and the URL grows without
    # bound on repeated failures until it exceeds the server's request
    # line limit.
    #
    # request.base_url, not used here -- see _external_base_url()'s own
    # comment for why that's broken under real ProxyFix-rewritten
    # traffic. This is the highest-impact of the three known-affected
    # call sites, since authelia_required wraps nearly every route.
    base = f"{_external_base_url()}{request.path}"
    other_args = request.args.to_dict()
    other_args.pop('rd', None)
    if other_args:
        return f"{base}?{urlencode(other_args)}"
    return base

def _rate_limited(min_interval_seconds):
    # Simple, dependency-free per-IP throttle -- correct with no
    # cross-process coordination needed since this app runs single-
    # worker gunicorn everywhere (no -w/--workers flag anywhere in
    # startup.sh). Only meant for the one route that has to be public
    # (/app_properties -- GPSLogger's URL-fetch can't do a browser
    # Authelia login), not a general-purpose mechanism.
    def decorator(f):
        last_seen = {}

        @wraps(f)
        def wrapped(*args, **kwargs):
            now = time.time()
            ip = request.remote_addr
            if len(last_seen) > 1000:
                # Cheap guard against unbounded growth over a long-
                # running process -- this route will realistically be
                # hit a handful of times ever, so losing the throttle
                # state for existing IPs on a clear is a non-issue.
                last_seen.clear()
            if now - last_seen.get(ip, 0) < min_interval_seconds:
                return Response(response='Too many requests', status=429, mimetype='text/plain')
            last_seen[ip] = now
            return f(*args, **kwargs)
        return wrapped
    return decorator


def _external_base_url():
    # NOT request.url_root/request.base_url -- confirmed empirically
    # that Werkzeug 3.1.8's Request.host (and anything built from it)
    # comes back empty specifically when ProxyFix has actually rewritten
    # the host from X-Forwarded-Host, even though ProxyFix correctly
    # writes the right value into environ['HTTP_HOST'] itself (verified
    # directly: request.environ['HTTP_HOST'] is correct, request.host is
    # not, only when there's something for ProxyFix to rewrite -- with
    # no forwarding headers at all, request.host works fine, which is
    # what let this go unnoticed elsewhere in the app so far). Reading
    # the environ value directly sidesteps the bug entirely.
    return f"{request.scheme}://{request.environ.get('HTTP_HOST', request.host)}"


def _escape_properties_value(value):
    # Java .properties syntax -- ':' and '=' are both valid key/value
    # separators, so a value containing either has to escape it (already
    # visible in the template's own log_customurl_url line).
    return value.replace('\\', '\\\\').replace(':', '\\:').replace('=', '\\=')


def _render_gpslogger_properties(database):
    # Serves config_files/gpslogger_default_profile.properties almost
    # verbatim -- substituting only the two fields that need to track
    # this app's own live state, by key rather than a placeholder token,
    # so the template file itself stays a complete, valid, sensible-
    # looking properties file if read directly.
    with open(config.gpslogger_properties_file) as f:
        lines = f.readlines()

    folder = database.get_gdrive_folder()
    folder_name = (folder['folder_name'] if folder else None) or 'GPSLogger'
    log_url = f"{_external_base_url()}/log"

    substitutions = {
        'google_drive_folder_path': folder_name,
        'log_customurl_url': log_url,
    }

    out_lines = []
    for line in lines:
        key = line.split('=', 1)[0] if '=' in line else None
        if key in substitutions:
            out_lines.append(f"{key}={_escape_properties_value(substitutions[key])}\n")
        else:
            out_lines.append(line)
    return ''.join(out_lines)


def authelia_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        clean_url = _clean_redirect_target()

        # 1. Grab the Authelia cookie from the incoming request
        authelia_cookie = request.cookies.get('authelia_session')

        if not authelia_cookie:
            # 2. Redirect to Authelia if no cookie is found
            # 'rd' tells Authelia where to return the user after login
            return redirect(f"{AUTHELIA_URL}/?rd={clean_url}")

        # 3. (Optional but Recommended) Verify the cookie with Authelia's API
        # This prevents someone from just making up a fake cookie
        verify_url = f"{AUTHELIA_URL}/api/verify?rd={clean_url}"
        try:
            # allow_redirects=False: we only care about the status code here.
            # Following Authelia's own redirect chain server-side was the
            # actual cause of the exponential 'rd' nesting bug.
            #
            # Without X-Forwarded-Host/X-Original-URL, Authelia has no way
            # to know which site this request is actually for -- it sees a
            # request literally hitting auth.exploretheworld.tech and
            # evaluates access_control against *that* domain (which has no
            # group restriction) instead of this app's real one. This let
            # any authenticated user in regardless of group membership,
            # confirmed via Authelia's own logs (same fix already applied
            # to prod's serve_flask_interface.py).
            headers = {
                'X-Forwarded-Host': request.environ.get('HTTP_HOST', request.host),
                'X-Forwarded-Proto': 'https',
                'X-Original-URL': f"{_external_base_url()}{request.path}",
            }
            response = requests.get(verify_url, cookies={'authelia_session': authelia_cookie}, headers=headers, timeout=2, allow_redirects=False)
            if response.status_code == 403:
                # Authenticated, but not authorized for this site (wrong/no
                # group). Redirecting to Authelia's login would just bounce
                # an already-logged-in user straight back here -- a real
                # deny, not a login prompt, is the correct response. Still
                # worth a real page over Flask's bare "Forbidden" though,
                # since the realistic fix for this case (multi-user
                # Authelia) is "log out and sign in as a different
                # account", not anything this user themselves can do while
                # staying logged in -- so the page offers exactly that,
                # with rd= set to the page they were actually trying to
                # reach so a successful re-login lands them there instead
                # of always back at '/'.
                return render_template('access_denied.html', logout_url=f"/logout?rd={quote(clean_url, safe='')}"), 403
            if response.status_code != 200:
                # Cookie exists but Authelia says it's expired or logged out
                return redirect(f"{AUTHELIA_URL}/?rd={clean_url}")

        except requests.exceptions.RequestException:
            # If Authelia is down, fail safe and deny access
            abort(503)

        return f(*args, **kwargs)
    return decorated_function


def api_key_required(f):
    # Machine-to-machine auth, distinct from authelia_required's browser-
    # session cookie -- for routes called by a cron job in another
    # project (no browser, so no Authelia session to present). A single
    # shared secret (LOCATION_API_KEY, .env-only, never committed) is
    # compared via hmac.compare_digest to avoid a timing side-channel.
    @wraps(f)
    def decorated_function(*args, **kwargs):
        expected = os.environ.get('LOCATION_API_KEY')
        provided = request.headers.get('X-API-Key', '')
        if not expected or not hmac.compare_digest(provided, expected):
            return {'message': 'unauthorized'}, 401
        return f(*args, **kwargs)
    return decorated_function


def _haversine_meters(lat1, lon1, lat2, lon2):
    # Plain pairwise haversine -- used by /api/nearest_location to sanity-
    # check the two points it's about to interpolate between, not a bulk/
    # vectorized version like compute_unvisited_routes.py's (different
    # file, different use case: there it's a matrix over thousands of
    # points, here it's always exactly one pair).
    R = 6371000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def _wrap_lon(lon):
    # Normalize to [-180, 180). Needed because Alaska's Aleutian
    # Islands cross the antimeridian -- some are recorded as ~-179
    # and others as ~+179, which are geographically adjacent but
    # numerically far apart unless unwrapped/rewrapped consistently.
    return ((lon + 180) % 360) - 180

def _mercator_y(lat_deg):
    lat_rad = math.radians(max(min(lat_deg, 85.05), -85.05))
    return math.log(math.tan(math.pi / 4 + lat_rad / 2))

def _mercator_center_lat(min_lat, max_lat):
    # The visual midpoint of a lat range under Mercator is not the
    # simple degree average -- Mercator stretches increasingly toward
    # the poles, so a naive average sits off-center (biased toward the
    # equator relative to how the range actually renders). Matters
    # most at high latitudes, e.g. Alaska's ~54-71N span.
    y_mid = (_mercator_y(min_lat) + _mercator_y(max_lat)) / 2
    return math.degrees(2 * math.atan(math.exp(y_mid)) - math.pi / 2)

def _fit_zoom(bounds, box_width_px, box_height_px, padding=0.85):
    # Zoom level such that a lon/lat bounding box fits within a given
    # pixel-size box, accounting for the Mercator projection's
    # latitude-dependent vertical scale (a naive degrees-of-latitude
    # calculation would be wrong -- Mercator stretches vertically near
    # the poles). box_width_px/box_height_px are necessarily a fixed
    # assumption of the actual rendered container size, since that
    # isn't known server-side; tuned for a typical desktop window.
    min_lon, min_lat, max_lon, max_lat = bounds
    lon_span = max_lon - min_lon
    y_span = _mercator_y(max_lat) - _mercator_y(min_lat)
    zoom_x = math.log2((box_width_px * padding * 360) / (lon_span * 256))
    zoom_y = math.log2((box_height_px * padding * 2 * math.pi) / (y_span * 256))
    return min(zoom_x, zoom_y)

def _pad_bounds(bounds, pad_degrees):
    min_lon, min_lat, max_lon, max_lat = bounds
    return dict(
            west=_wrap_lon(min_lon - pad_degrees),
            east=_wrap_lon(max_lon + pad_degrees),
            south=max(min_lat - pad_degrees, -85.0),
            north=min(max_lat + pad_degrees, 85.0),
        )

def _country_color(code):
    # A distinct color per visited country instead of one shared
    # "visited" color, so neighboring visited countries don't blend
    # into one blob. Deliberately not doing real four-color-theorem
    # map coloring (needs adjacency data + a constraint solver) -- just
    # a hash-seeded hue per country, so two neighbors can in principle
    # land on similar colors. Hash (not the stdlib `random` module) so
    # each country's color is stable across requests/reloads rather
    # than reshuffling every page load; fixed saturation/lightness so
    # every color comes out equally vivid and legible regardless of
    # which hue a given country happens to land on.
    seed = int(hashlib.md5(code.encode()).hexdigest(), 16)
    hue = (seed % 360) / 360.0
    r, g, b = colorsys.hls_to_rgb(hue, 0.50, 0.65)
    return '#{:02x}{:02x}{:02x}'.format(round(r * 255), round(g * 255), round(b * 255))

def _hex_to_rgba(hex_color, alpha):
    # Bakes alpha directly into a colorscale stop's color, rather than
    # a per-location marker.opacity array -- see colorscale_county below
    # for why: marker.opacity=0 on a Choroplethmapbox trace that uses a
    # *shared* coloraxis (counties/states) suppresses the border too,
    # not just the fill, unlike a trace-local colorscale (/countries'
    # own trace) where the two are independent -- a real difference
    # found empirically, not documented/assumed. Baking alpha into the
    # color itself leaves marker.opacity untouched (default, fully
    # opaque) everywhere, so borders can never be suppressed this way --
    # the same trick the state-boundary overlay trace already uses
    # (rgba(0,0,0,0) fill, default opacity, border renders fine).
    hex_color = hex_color.lstrip('#')
    r = int(hex_color[0:2], 16)
    g = int(hex_color[2:4], 16)
    b = int(hex_color[4:6], 16)
    return f'rgba({r},{g},{b},{alpha})'

def _format_year_ranges(years):
    # [2015, 2018, 2019, 2020, 2021, 2022, 2024, 2025, 2026] ->
    # "2015, 2018-2022, 2024-2026" -- any run of 2+ consecutive years
    # collapses to a range.
    years = sorted(set(years))
    if not years:
        return ''
    ranges = []
    start = prev = years[0]
    for y in years[1:]:
        if y == prev + 1:
            prev = y
            continue
        ranges.append(f'{start}-{prev}' if start != prev else f'{start}')
        start = prev = y
    ranges.append(f'{start}-{prev}' if start != prev else f'{start}')
    return ', '.join(ranges)


def _build_route_summary(route, scope_label):
    # route: location_db.get_unvisited_route(scope)'s return value (a
    # dict, or None if compute_unvisited_routes.py hasn't reached this
    # scope yet -- distinct from a real 0-unvisited row). num_counties
    # can also be None on a real row whose full_tour_* was seeded (e.g.
    # copied from another environment) before its own daily columns were
    # ever computed -- treat that the same as "not ready yet", not as
    # the 0-unvisited case (None == 0 is False, but leaving this
    # unhandled crashes formatting distance_miles, also still None here).
    if route is None or route['num_counties'] is None:
        return None
    if route['num_counties'] == 0:
        return f"You've visited every county in {scope_label}!"
    plural = 'county' if route['num_counties'] == 1 else 'counties'
    summary = f"Suggested loop through {route['num_counties']} unvisited {plural}: {route['distance_miles']:,.0f} mi"
    if route['full_tour_distance_miles'] is not None:
        summary += f" (touring all of {scope_label} from scratch: {route['full_tour_distance_miles']:,.0f} mi)"
    return summary

load_dotenv()

cors = CORS(app, resources={r"/foo": {"origins": "*"}})
# SESSION_TYPE = 'redis'
app.config.from_object(__name__)
app.config['CORS_HEADERS'] = 'Content-Type'
app.config['TEMPLATES_AUTO_RELOAD'] = True
gmap_key = os.environ['GMAP_API_KEY']
app.config['GOOGLEMAPS_KEY'] = gmap_key
app.config['UPLOAD_FOLDER'] = "/data"
GoogleMaps(app)

# CARTO's raster basemap CDN (used for every Choroplethmapbox subplot's
# background) started requiring an API key in August 2026, watermarking
# ("API KEY REQUIRED") any unauthenticated tile request instead of hard
# blocking it -- confirmed directly against a real tile before this was
# added. Free under CARTO's fair-use tier (carto.com/basemaps/apikey).
# The plain style='carto-positron' shortcut has no way to carry a key, so
# this switches to a blank style='white-bg' base plus a custom raster
# `layers` entry with the key baked into the tile URL -- see
# _carto_raster_layer() and its call sites.
carto_api_key = os.environ['CARTO_API_KEY']
CARTO_TILE_URL = 'https://basemaps.cartocdn.com/rastertiles/light_all/{z}/{x}/{y}.png?key=' + carto_api_key


def _carto_raster_layer():
    # A fresh list/dict per call (not a shared module-level constant) --
    # this is passed into several independent mapbox subplot layouts per
    # request, and there's no reason for them to alias the same objects.
    return [dict(
            below='traces',
            sourcetype='raster',
            sourceattribution='© CARTO, © OpenStreetMap contributors',
            source=[CARTO_TILE_URL],
        )]

class FlaskApp(FlaskView):
    route_base = '/'

    # def __init__(self):
    @classmethod
    def _initilization(cls):
        # super(FlaskApp, self).__init__()
        
        with open(config.basic_county_json, 'rb') as geodata:
            cls.counties = json.load(geodata)

        # Edit GEO_ID field to remove the leading values
        for cc in range(len(cls.counties['features'])):
            cls.counties['features'][cc]['properties']['GEO_ID'] = re.sub(r'0500000US', '', cls.counties['features'][cc]['properties']['GEO_ID'])

        # World country outlines for the /countries choropleth, id'd by
        # ISO alpha-3 code (matches location_db's countries.code_3) --
        # see config.world_country_json for provenance.
        with open(config.world_country_json, 'rb') as geodata:
            cls.world_countries_geojson = json.load(geodata)

        # Precompute lon/lat bounds for the Alaska/Hawaii inset maps,
        # so their default center/zoom and pan limits are derived from
        # the actual geography instead of guessed constants.
        counties_gdf = gpd.GeoDataFrame.from_features(cls.counties['features'])
        ak_gdf = counties_gdf[counties_gdf['GEO_ID'].str.startswith('02')].copy()
        # Unwrap the Aleutians across the antimeridian (see _wrap_lon)
        # before taking bounds, or the islands on either side of 180
        # longitude make Alaska look like it spans the whole globe.
        ak_gdf['geometry'] = ak_gdf['geometry'].apply(
                lambda geom: shapely_transform(lambda x, y: (x - 360 if x > 0 else x, y), geom))
        # Aleutians West alone drags the bounds out to -187 (every
        # other AK county stays within -173 to -141) -- excluded here
        # so the inset's default zoom/pan fits the bulk of the state
        # instead of being dominated by one remote, thinly-populated
        # census area. It still renders normally on the map itself,
        # just outside this inset's default pan range.
        ak_fit_gdf = ak_gdf[ak_gdf['NAME'] != 'Aleutians West']
        cls.ak_bounds = tuple(ak_fit_gdf.total_bounds)
        cls.hi_bounds = tuple(counties_gdf[counties_gdf['GEO_ID'].str.startswith('15')].total_bounds)
        # AK/HI (their own insets) + territories -- present in the county
        # data and otherwise drags the "fit the continental US" bounds far
        # south/east. Shared with compute_unvisited_routes.py's mainland
        # scope via config.non_continental_fips_prefixes, so "mainland"
        # means the same thing everywhere in the app.
        is_conti = ~counties_gdf['GEO_ID'].str[:2].isin(config.non_continental_fips_prefixes)
        cls.conti_bounds = tuple(counties_gdf[is_conti].total_bounds)

        cls.database = location_db.locationDB(db_name=config.database_location, \
                                    fips_file = config.county_fips_file, \
                                    country_file=config.country_file)

        # State-level outlines for the /states choropleth: dissolve the
        # county polygons already loaded above up to state boundaries,
        # rather than sourcing a whole separate states GeoJSON -- we
        # already have every county's geometry and know its state.
        county_state_lookup = cls.database.get_county_visits_dataframe()
        fips_to_state = dict(zip(county_state_lookup['FIPS'], county_state_lookup['state']))
        states_gdf = counties_gdf.copy()
        states_gdf['state_abbrev'] = states_gdf['GEO_ID'].map(fips_to_state)
        states_gdf = states_gdf.dropna(subset=['state_abbrev'])
        states_gdf = states_gdf.dissolve(by='state_abbrev').reset_index()
        cls.states_geojson = {
                'type': 'FeatureCollection',
                'features': [
                        {
                            'type': 'Feature',
                            'id': row['state_abbrev'],
                            'properties': {'name': config.abbrev_to_us_state.get(row['state_abbrev'], row['state_abbrev'])},
                            'geometry': mapping(row['geometry']),
                        }
                        for _, row in states_gdf.iterrows()
                    ],
            }

        # Name/code list for the Add Country autocomplete (see
        # inject_country_list() below) -- name/codes are static once
        # seeded, so this is computed once here rather than re-queried
        # on every page load.
        all_countries_df = cls.database.get_all_countries_dataframe()
        cls.country_list_json = json.dumps(
                all_countries_df[['name', 'iso_2', 'iso_3']].to_dict('records'))

        cls.colorscale = plotly.colors.sequential.Viridis
        #n_colors = 40
        #cls.colorscale = px.colors.sample_colorscale("viridis", [n/(n_colors -1) for n in range(n_colors)])
        cls.colorscale = cls.colorscale[::-1]
        # cls.colorscale = ['#440154', '#482878', '#3e4989', '#31688e', '#26828e', '#1f9e89', '#35b779', '#6ece58', '#b5de2b', '#fde725', '#440154', '#482878', '#3e4989', '#31688e', '#26828e', '#1f9e89', '#35b779', '#6ece58', '#b5de2b', '#fde725']
        # Alpha baked into every stop (0.5, matching /countries' visited
        # opacity) rather than a per-location marker.opacity array --
        # see _hex_to_rgba for why. Index 0 (the unvisited/UNVISITED_Z
        # slot, since coloraxis.cmin stays pinned there -- see
        # notdash.html) gets alpha 0 instead, fully transparent, so the
        # basemap shows through untinted for unvisited counties/states.
        cls.colorscale_county = [_hex_to_rgba(c, 0.5) for c in cls.colorscale]
        cls.colorscale_county[0] = 'rgba(0,0,0,0)'

        cls.template = None
        cls.compute_running = False
        cls.num_counties_visited = 0
        tmp = cls.database.get_county_visits_dataframe()
        cls.num_counties = len(tmp)
        cls.avg_county_year = cls.database.get_average_visit_year()
        del tmp
        print("Init")
        # cls.__precompute_graph()

    def __set_map_layout(self, fig):

        fig.update_layout(
                autosize=True,
                coloraxis_colorbar_len=0.7,
                coloraxis_colorbar_title='Year',
                margin = dict(
                        l=0,
                        r=0,
                        b=0,
                        t=0,
                        pad=4,
                        autoexpand=True
                    ),
            )

        # Plotly allocates the geo subplot a fixed-size rectangle
        # ("domain") within the figure that doesn't necessarily fill
        # the whole container -- panning/zooming moves the map inside
        # that rectangle rather than growing the rectangle itself,
        # which is what made the map look boxed-in even once the
        # surrounding CSS was full-bleed. Force it to the full figure.
        fig.update_geos(domain=dict(x=[0, 1], y=[0, 1]))

        return fig

    def __mapbox_layout_base(self):
        # Continental + Alaska/Hawaii mapbox subplot layout, shared by
        # /counties and /states -- both need the same "Alaska is far
        # away" inset treatment (mapbox has no native inset projection
        # the way scope="usa" geo traces do), fit to Alaska/Hawaii's
        # true geographic bounds (computed once in _initilization).
        # Purely geometric -- independent of whatever data (counties'
        # or states' visited/year) ends up colored on top.
        ref_chart_px = (1400, 800)
        ak_domain = dict(x=[0.01, 0.28], y=[0.02, 0.42])
        hi_domain = dict(x=[0.31, 0.50], y=[0.02, 0.24])

        ak_box_px = (ref_chart_px[0] * (ak_domain['x'][1] - ak_domain['x'][0]),
                     ref_chart_px[1] * (ak_domain['y'][1] - ak_domain['y'][0]))
        hi_box_px = (ref_chart_px[0] * (hi_domain['x'][1] - hi_domain['x'][0]),
                     ref_chart_px[1] * (hi_domain['y'][1] - hi_domain['y'][0]))

        ak_zoom = _fit_zoom(self.ak_bounds, *ak_box_px)
        hi_zoom = _fit_zoom(self.hi_bounds, *hi_box_px)
        ak_center = dict(lon=(self.ak_bounds[0] + self.ak_bounds[2]) / 2,
                          lat=_mercator_center_lat(self.ak_bounds[1], self.ak_bounds[3]))
        hi_center = dict(lon=(self.hi_bounds[0] + self.hi_bounds[2]) / 2,
                          lat=_mercator_center_lat(self.hi_bounds[1], self.hi_bounds[3]))

        # Limit how far each inset can be panned/zoomed out to roughly
        # a few degrees past the state's real boundary, rather than
        # letting a small inset pan off into empty ocean.
        ak_pan_bounds = _pad_bounds(self.ak_bounds, pad_degrees=3)
        hi_pan_bounds = _pad_bounds(self.hi_bounds, pad_degrees=3)

        return dict(
                mapbox=dict(
                        style='white-bg',
                        layers=_carto_raster_layer(),
                        center=dict(lat=39.5, lon=-98.35),
                        zoom=3.3,
                        domain=dict(x=[0, 1], y=[0, 1]),
                    ),
                # Small insets in the bottom-left corner, same spot
                # the usual USA-map convention places them.
                mapbox2=dict(
                        style='white-bg',
                        layers=_carto_raster_layer(),
                        center=ak_center,
                        zoom=ak_zoom,
                        domain=ak_domain,
                        bounds=ak_pan_bounds,
                    ),
                mapbox3=dict(
                        style='white-bg',
                        layers=_carto_raster_layer(),
                        center=hi_center,
                        zoom=hi_zoom,
                        domain=hi_domain,
                        bounds=hi_pan_bounds,
                    ),
            )

    def __precompute_graph(self):

        self.compute_running = True
        self.template = None

        county_df = self.database.get_county_visits_dataframe()

        visited_df = county_df[county_df['visited']==True]
        self.avg_county_year = self.database.get_average_visit_year()
        self.num_counties_visited = int(county_df.visited.sum())

        # year_min/year_max moved out of this cached computation --
        # see serve_county_graph, computed fresh every request now, for
        # the same staleness reason firstVisitYear/countyHoverText
        # already are: a historical-points commit (or any other run
        # that only writes to county_visits without touching
        # counties.visited/year) doesn't change num_visited or
        # avg_county_year, so it would never trigger a recompute here --
        # the slider's floor could stay wrong indefinitely after adding
        # an earlier year, not just briefly.

        # Three separate mapbox subplots (continental US, plus small
        # Alaska/Hawaii insets) instead of a single geo/choropleth
        # trace. A geo trace with scope="usa" is a static, fixed-aspect
        # SVG projection -- it always letterboxes inside a container
        # whose shape doesn't match, and panning/zooming only moves
        # content within that same fixed-size canvas, which is what
        # made the map look "stuck in a box" no matter how far zoomed.
        # A mapbox trace is a real pannable/zoomable tile map that
        # fills its domain at any aspect ratio -- but mapbox has no
        # native inset concept the way scope="usa"'s Albers projection
        # does, so Alaska/Hawaii also get their own small subplots for
        # an always-visible view, in addition to (not instead of)
        # rendering at their true, far-away location on the main map --
        # the main map is a real geographic view now, so panning/
        # zooming out to actually reach them should show them colored,
        # not a blank basemap.
        main_df = county_df
        ak_df = county_df[county_df['state'] == 'AK']
        hi_df = county_df[county_df['state'] == 'HI']

        fig = go.Figure()

        # Fill opacity per county -- 0 (fully transparent) for unvisited,
        # 0.5 for visited, baked into colorscale_county's own rgba alpha
        # (see _hex_to_rgba/colorscale_county above) rather than a
        # per-location marker.opacity array -- marker.opacity on a
        # shared-coloraxis trace was found to suppress the border too,
        # not just the fill (a real Plotly/mapbox-gl quirk, found via a
        # real device, not documented/assumed beforehand -- unlike
        # /countries' trace-local colorscale, where marker.opacity only
        # affects the fill). Borders (marker_line) are completely
        # unaffected by z/color either way. The year slider (notdash.html)
        # rides along automatically: a county that drops out of "visited
        # by year X" gets z set to UNVISITED_Z, which always maps to this
        # colorscale's alpha-0 stop (coloraxis.cmin stays pinned there).
        # Solid black county borders (was thin grey #888/0.4) -- the old
        # thin grey line read fine against an opaque fill, but with
        # unvisited counties now transparent, it washed out against the
        # basemap underneath. Bumped to black so outlines stay clearly
        # visible regardless of fill. The state-boundary overlay below
        # is bumped to match (now black too, width increased 1.5->2) so
        # it still reads as visibly bolder than these county lines,
        # preserving the county-vs-state line hierarchy rather than
        # flattening it.
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.counties, locations=main_df['FIPS'], z=main_df['year'],
                coloraxis='coloraxis', subplot='mapbox', name='',
                marker_line_width=1.0, marker_line_color='#000',
            ))
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.counties, locations=ak_df['FIPS'], z=ak_df['year'],
                coloraxis='coloraxis', subplot='mapbox2', name='',
                marker_line_width=1.0, marker_line_color='#000',
            ))
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.counties, locations=hi_df['FIPS'], z=hi_df['year'],
                coloraxis='coloraxis', subplot='mapbox3', name='',
                marker_line_width=1.0, marker_line_color='#000',
            ))
        # State-boundary overlay on the main map only (not the AK/HI
        # insets, which are already single-state views) -- a second
        # trace drawn on top, transparent fill (its z/colorscale are
        # irrelevant, chosen only so no fill color shows) and a
        # thicker line than the county borders below it, so state lines
        # read clearly at a glance even zoomed into county detail.
        # hoverinfo='skip' keeps it from swallowing hover tooltips meant
        # for the county layer underneath.
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.states_geojson,
                locations=[f['id'] for f in self.states_geojson['features']],
                z=[0] * len(self.states_geojson['features']),
                colorscale=[[0, 'rgba(0,0,0,0)'], [1, 'rgba(0,0,0,0)']],
                showscale=False, subplot='mapbox', name='',
                marker_line_width=2.0, marker_line_color='#000',
                hoverinfo='skip',
            ))

        fig.update_layout(
                # showscale=False: replaced by the interactive year
                # slider below, which does the colorbar's old job.
                coloraxis=dict(colorscale=self.colorscale_county, showscale=False),
                **self.__mapbox_layout_base(),
            )

        fig = self.__set_map_layout(fig)

        graphJSON = json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)

        self.template = graphJSON
        self.compute_running = False

    def _compute_table(self, county_df):

        grouper = county_df[['state', 'visited']].groupby('state')
        n_visited = grouper.sum().rename(mapper = {'visited': 'Visited'}, axis=1)
        n_total = grouper.count().rename(mapper = {'visited': 'Total'}, axis=1)

        # Concatenating on axis=1 aligns both series by their shared
        # index (state abbreviation), so this doesn't depend on both
        # sides happening to already be sorted the same way.
        table = pd.concat((n_visited, n_total), axis=1)
        table['Name'] = [config.abbrev_to_us_state[st] for st in table.index]
        table = table.sort_values('Name')

        # A responsive card grid instead of a plain <table>: table rows
        # can't reflow into multiple columns via CSS, but a grid of
        # cards can -- one per row on narrow/mobile screens, several
        # per row on wide ones, purely from available width.
        cards = []
        for abbrev, row in table.iterrows():
            cards.append(
                f"<a class='state-card' href='state_view?state={abbrev}'>"
                f"<span class='state-card-name'>{row['Name']}</span>"
                f"<span class='state-card-stat'>{int(row['Visited'])}/{int(row['Total'])} counties</span>"
                f"</a>"
            )

        return "<div class='state-grid'>" + "".join(cards) + "</div>"

    def _compute_country_card_grid(self, rows_df):
        # Same card-grid look as _compute_table's state list, but no
        # href -- there's no per-country drill-down page the way
        # state_view is a drill-down from the state list.
        cards = []
        for _, row in rows_df.iterrows():
            cards.append(
                f"<div class='state-card'>"
                f"<span class='state-card-name'>{row['name']}</span>"
                f"<span class='state-card-stat'>{row['iso_3']}</span>"
                f"</div>"
            )

        return "<div class='state-grid'>" + "".join(cards) + "</div>"

    def _compute_country_cards(self, country_df):
        visited_df = country_df[country_df['visited'] == True].sort_values('name')
        html = self._compute_country_card_grid(visited_df)

        # Flown-through-only, not also-visited (visited supersedes
        # flown-through here too, same as the map). A separate,
        # independent grid div rather than more cards appended to the
        # one above -- a block-level element always starts its own new
        # line regardless of how many columns the grid above it
        # happened to wrap into, which two grids sharing one row could
        # never guarantee.
        flown_through_df = country_df[(country_df['flown_through'] == True) & (country_df['visited'] == False)].sort_values('name')
        if len(flown_through_df) > 0:
            html += "<h2 class='country-section-header'>Flown Through</h2>"
            html += self._compute_country_card_grid(flown_through_df)

        return html

    @route('/state_view', methods=['POST', 'GET'])
    @authelia_required
    def serve_state_view(self):
        abbrev_to_state = config.abbrev_to_us_state
        state_code = request.values['state'].upper()
        if state_code not in abbrev_to_state.keys():
            return render_template('404.html', error=f"Requested state abbreviation \"{state_code}\" \ndoes not correspond to a US state"), 404
        state_name = abbrev_to_state[state_code]


        county_df = self.database.get_county_visits_dataframe()

        # Filter to a state 
        state_df = county_df[county_df['state'] == state_code]
        # Get the first two digits of the FIPS code in order to filter down the counties. 
        fips_first_two = state_df['FIPS'].iloc[0][:2]
        # Use that to just get a subset of counties in the GEOJSON
        # that correspond to that state.
        counties_list = [c for c in self.counties['features'] if c['id'].startswith(fips_first_two)]
        counties_subset = {'features': counties_list, 'type': self.counties['type']}

        num_visited = len(state_df[state_df.visited == True])
        num_counties = len(state_df)

        visit_string = f" | {num_visited}/{num_counties} counties ({num_visited / num_counties * 100:.2f}%) visited"

        state_df = state_df.replace(True, 'Visited')
        state_df = state_df.replace(False, 'Unvisited')
        state_df = state_df.sort_values('visited')

        if num_visited == num_counties:
            colors = ['#32D172'] # Visited
        else:
            colors = ['#F5F3ED', '#32D172'] # Unvisited, Visited

        # fig = px.choropleth(state_df, geojson=self.counties, locations="FIPS", color='visited',
        fig = px.choropleth(state_df, geojson=counties_subset, locations="FIPS", color='visited',
                                   color_discrete_sequence=colors,
                                   labels={'True':'Visited', 'False':'Unvisited'},
                                   projection='mercator',
                                  )
        if state_code == 'AK':

            fig.update_geos(
                  lonaxis_range=[20, 380],
                  projection_scale=6,
                  center=dict(lat=61),
                  visible=False)
        else:
            fig.update_geos(fitbounds='locations', visible=False)


        fig = self.__set_map_layout(fig)

        graphJSON = json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)

        state_urls = self._compute_table(county_df)

        route = self.database.get_unvisited_route(state_code)
        route_summary = _build_route_summary(route, state_name)

        return render_template('notdash.html', \
                               graphJSON=graphJSON, \
                               stat_string=visit_string, \
                               title=state_name,
                               page_title=f"OwnTracks - State View: {state_name}",
                               more_html=state_urls,
                               route_summary=route_summary)

    @route('/counties')
    @authelia_required
    def serve_county_graph(self):

        # Check whether the precomputed graph is up to date.
        num_visited = self.database.get_num_counties_visited()
        avg_county_year = self.database.get_average_visit_year()

        if not self.compute_running and (num_visited != self.num_counties_visited or avg_county_year != self.avg_county_year): # or self.template is None:
            # Kick it off again.
            print("Recomputing")
            self.__precompute_graph()

        while self.template is None:
            time.sleep(0.25)

        visited_string = f' - {num_visited}/{self.num_counties} | {num_visited / self.num_counties * 100:.2f}%'

        # Computed fresh on every request, deliberately not folded into
        # the cached self.template above: the cache-freshness check just
        # above only compares num_visited/avg_county_year, and a backfill
        # run can add an *earlier* year to an already-visited county
        # without changing either of those aggregates. Baking this into
        # the cached figure would make it go stale indefinitely after a
        # backfill, not just briefly.
        county_df = self.database.get_county_visits_dataframe()
        years_by_fips = self.database.get_county_visit_years_dict()

        first_visit_year = {}
        county_hover_text = {}
        visited_years = {}
        for fips, name, state, cache_year in zip(county_df['FIPS'], county_df['name'], county_df['state'], county_df['year']):
            years = years_by_fips.get(fips, [])
            if not years and cache_year > -1:
                # No county_visits rows at all, but counties.year says
                # otherwise -- a pre-county_visits visit (the old
                # add_historical_counties.py seeding, before this ledger
                # existed to record it into). Falls back to that one
                # known year rather than treating it as literally
                # unvisited: "only" mode would otherwise have nothing to
                # ever match against for these counties (no ledger entry
                # means an always-empty year list), even though we do
                # know -- just not with full-ledger granularity -- when
                # they were visited. county_df['year'] is itself already
                # offset by -2000 (get_county_visits_dataframe's own
                # doing) -- undo that here so it's a raw year, matching
                # years_by_fips' convention, before the shared -2000
                # logic below reapplies the same offset for the client
                # payload.
                years = [cache_year + 2000]
            if years:
                first_visit_year[fips] = min(years) - 2000  # same offset convention as the z values below
                county_hover_text[fips] = f"{name}, {state} — {_format_year_ranges(years)}"
                visited_years[fips] = [y - 2000 for y in years]
            else:
                county_hover_text[fips] = f"{name}, {state} — not yet visited"

        # True global min/max across the full ledger, computed fresh here
        # (not cached in __precompute_graph -- see the comment left there)
        # rather than counties.year's min-of-per-county-*maxes*, which
        # could undercount how far back the slider's floor needs to
        # reach. Falls back to the old counties.year-based computation
        # only in the pre-backfill transitional state, when county_visits
        # is still empty.
        all_visit_years = [y for years in years_by_fips.values() for y in years]
        if all_visit_years:
            year_min = min(all_visit_years)
            year_max = max(all_visit_years)
        else:
            cached_years = county_df.loc[county_df['year'] > -1, 'year']
            if len(cached_years) > 0:
                year_min = int(cached_years.min()) + 2000
                year_max = int(cached_years.max()) + 2000
            else:
                year_min = year_max = datetime.now().year

        # The server can't know the visitor's actual screen size, so
        # the zoom/center baked into the figure above is only a
        # reasonable first-paint guess (tuned for a desktop window).
        # These bounds let the page correct each subplot's zoom
        # client-side, against its real rendered pixel size, right
        # after the map draws.
        mapbox_bounds_json = json.dumps({
                'mapbox': list(map(float, self.conti_bounds)),
                'mapbox2': list(map(float, self.ak_bounds)),
                'mapbox3': list(map(float, self.hi_bounds)),
                'yearRange': [year_min, year_max],
                'firstVisitYear': first_visit_year,
                'visitedYears': visited_years,
                'countyHoverText': county_hover_text,
            })

        route = self.database.get_unvisited_route('MAINLAND')
        route_summary = _build_route_summary(route, 'the continental US')

        return render_template('notdash.html',
                graphJSON=self.template,
                stat_string=visited_string,
                title='Visited Counties',
                page_title='OwnTracks - Visited Counties',
                full_bleed_map=True,
                mapbox_bounds_json=mapbox_bounds_json,
                show_year_slider=True,
                route_summary=route_summary)
        # return "<h1>This is my indexpage2</h1>"

    @route('/log_country', methods=['POST', 'GET'])
    @authelia_required
    def log_country(self):
        if 'country' not in request.values.keys():
            return Response(response= jsonpickle.encode({'error': 'Query must by of form "?country=<identifier>"', 'success': False}), status=400, mimetype="application/json")

        identifier = request.values['country']
        # Checkbox: absent/unchecked when not submitted at all, so
        # .get() rather than [] -- see the "Flown Through" checkbox
        # in the country-bar form.
        field = 'flown_through' if request.values.get('flown_through') == 'true' else 'visited'

        # Looked up *before* the update, so the client can tell a real
        # change from a no-op resubmit of something already set --
        # only the former is safe to track as undoable (see
        # get_country_status's docstring in location_db.py).
        existing = self.database.get_country_status(identifier)
        if existing is None:
            # JSON, not the 404.html page -- this used to render a
            # full error page since submission was a normal browser
            # navigation, but the form now submits via fetch() (see
            # notdash.html) and needs a consistent JSON shape on every
            # response path, success or not.
            return Response(response= jsonpickle.encode({'error': f'Selected identifier "{identifier}" was not found in database.', 'success': False}), status=404, mimetype="application/json")

        was_already_set = existing[field]

        if field == 'flown_through':
            country_add_success = self.database.set_flown_through_country(identifier)
        else:
            country_add_success = self.database.set_visited_country(identifier)

        return Response(response= jsonpickle.encode({
                'error': "None",
                'success': country_add_success,
                'field': field,
                'was_already_set': was_already_set,
                'name': existing['name'],
                'iso_3': existing['iso_3'],
            }), status=200, mimetype="application/json")

    @route('/undo_country', methods=['POST'])
    @authelia_required
    def undo_country(self):
        # Counterpart to /log_country for the undo button (see
        # notdash.html) -- takes the exact {country, field} an earlier
        # /log_country response said was safe to undo, and clears just
        # that one column back to False.
        if 'country' not in request.values or 'field' not in request.values:
            return Response(response= jsonpickle.encode({'error': 'Query must be of form "?country=<identifier>&field=<visited|flown_through>"', 'success': False}), status=400, mimetype="application/json")

        identifier = request.values['country']
        field = request.values['field']
        if field not in ('visited', 'flown_through'):
            return Response(response= jsonpickle.encode({'error': f'Unrecognized field "{field}".', 'success': False}), status=400, mimetype="application/json")

        if field == 'flown_through':
            undo_success = self.database.unset_flown_through_country(identifier)
        else:
            undo_success = self.database.unset_visited_country(identifier)

        if undo_success:
            return Response(response= jsonpickle.encode({'error': "None", 'success': True}), status=200, mimetype="application/json")
        else:
            return Response(response= jsonpickle.encode({'error': f'Selected identifier "{identifier}" was not found in database.', 'success': False}), status=404, mimetype="application/json")

    @route('/countries')
    @authelia_required
    def serve_country_graph(self):

        country_df = self.database.get_all_countries_dataframe()
        num_visited = int(country_df.visited.sum())

        # Same go.Choroplethmapbox approach as /counties -- a real
        # pannable/zoomable tile map instead of the old static geo
        # trace, so it isn't letterboxed inside its container. Just one
        # subplot (no AK/HI-style insets needed for a world map).
        #
        # Each visited country gets its own color (see _country_color)
        # instead of one shared "visited" color; flown-through-only
        # countries (flown_through, but not visited -- visited always
        # takes priority when both are set) share one neutral tint;
        # unvisited/never-flown countries get no color at all (opacity
        # 0, see below). A single z/colorscale normally means one
        # continuous gradient, so this builds a "stepped" colorscale
        # instead: two colorscale stops at the start/end of each
        # category's z-slice, both the same color, which creates a
        # hard-edged flat block rather than a gradient into its
        # neighbors' slices. category 0 = unvisited/never-flown,
        # category 1 = flown-through-only, categories 2..N+1 = one per
        # visited country.
        visited_codes = sorted(country_df.loc[country_df['visited'] == True, 'iso_3'])
        iso3_to_category = {code: i + 2 for i, code in enumerate(visited_codes)}
        country_df['color_category'] = country_df['iso_3'].map(iso3_to_category)
        flown_through_only = (country_df['flown_through'] == True) & (country_df['visited'] == False)
        country_df.loc[flown_through_only, 'color_category'] = 1
        country_df['color_category'] = country_df['color_category'].fillna(0).astype(int)

        FLOWN_THROUGH_COLOR = '#5B84B1'
        num_categories = len(visited_codes) + 2
        palette = ['#F5F3ED', FLOWN_THROUGH_COLOR] + [_country_color(code) for code in visited_codes]
        colorscale = []
        for k, color in enumerate(palette):
            colorscale.append([k / num_categories, color])
            colorscale.append([(k + 1) / num_categories, color])

        # Fill opacity per country -- 0 (fully transparent) for
        # unvisited/never-flown, so the basemap shows through
        # completely instead of a flat neutral fill; 0.25 for
        # flown-through-only, a light tint; 0.5 for visited, so the
        # basemap is still partly visible under the color.
        # np.select checks 'visited' first, so a country that's both
        # gets the visited opacity, matching the same priority as the
        # color category above. marker.opacity accepts a per-location
        # array same as z does; the border (marker.line) is a separate
        # style layer with its own opacity (left at its default, fully
        # opaque) so country outlines stay visible everywhere
        # regardless of fill opacity.
        country_df['fill_opacity'] = np.select(
                [country_df['visited'], country_df['flown_through']],
                [0.5, 0.25],
                default=0.0,
            )

        # Hover: bare name for visited/unvisited (unchanged), but
        # flown-through-only countries get a qualifier -- otherwise
        # there'd be no way to tell from the hover alone why a country
        # is tinted differently than a fully unvisited one.
        country_df['hover_label'] = country_df['name']
        country_df.loc[flown_through_only, 'hover_label'] = country_df.loc[flown_through_only, 'name'] + ' (flown through)'

        fig = go.Figure()
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.world_countries_geojson, locations=country_df['iso_3'],
                # +0.5: the middle of each category's z-slice, so it's
                # unambiguously inside its own step rather than sitting
                # right on a boundary between two colors. This z is
                # purely an internal color-bucket index (see above),
                # meaningless to a viewer, so it's kept out of the
                # hover entirely -- hovertemplate replaces the default
                # location(iso_3)+z hover with just the country name
                # (via customdata, since `locations` has to stay the
                # iso_3 code for the geojson lookup to work) and
                # <extra></extra> drops the default trace-name box too.
                z=country_df['color_category'] + 0.5, zmin=0, zmax=num_categories,
                marker_opacity=country_df['fill_opacity'],
                customdata=country_df['hover_label'], hovertemplate='%{customdata}<extra></extra>',
                coloraxis='coloraxis', subplot='mapbox',
                marker_line_width=0.4, marker_line_color='#888',
            ))

        # Visited micro-countries (Vatican, Monaco, San Marino, ...)
        # are a sub-pixel dot on a world map -- their choropleth fill
        # is technically there but never visible. Flag any visited
        # country whose bounding-box diagonal is under this threshold
        # (picked by eyeballing the actual size distribution: it
        # catches true microstates/city-states without also flagging
        # merely-small-but-still-visible countries like Luxembourg or
        # Qatar) with a marker at its centroid instead.
        #
        # mode='markers' (a plain circle), not marker(symbol='star') or
        # mode='text' with a star glyph -- both were tried and neither
        # actually showed up on screen. symbol='star' needs Mapbox's
        # hosted icon sprites, which needs a Mapbox access token this app
        # deliberately doesn't have (it uses a CARTO raster basemap
        # instead -- see _carto_raster_layer()). mode='text' compiles to a mapbox-gl
        # *symbol* layer, which has collision detection *on* by
        # default -- if it decides the glyph would overlap the
        # basemap's own labels (a city name, a sea label, etc.) at
        # that zoom, it silently drops it, and Plotly's declarative API
        # doesn't expose the style-spec property to turn that off. A
        # plain circle marker compiles to a *circle* layer instead,
        # which isn't part of that collision system at all -- it
        # always draws.
        TINY_COUNTRY_DIAGONAL_DEGREES = 0.5
        iso3_to_name = dict(zip(country_df['iso_3'], country_df['name']))
        id_to_geometry = {f['id']: f['geometry'] for f in self.world_countries_geojson['features']}

        star_lons, star_lats, star_names = [], [], []
        for code in visited_codes:
            geom = shape(id_to_geometry[code])
            minx, miny, maxx, maxy = geom.bounds
            if math.hypot(maxx - minx, maxy - miny) < TINY_COUNTRY_DIAGONAL_DEGREES:
                centroid = geom.centroid
                star_lons.append(centroid.x)
                star_lats.append(centroid.y)
                star_names.append(iso3_to_name[code])

        if star_lons:
            fig.add_trace(go.Scattermapbox(
                    lon=star_lons, lat=star_lats,
                    mode='markers', marker=dict(size=16, color='#000000'),
                    customdata=star_names, hovertemplate='%{customdata}<extra></extra>',
                    subplot='mapbox', showlegend=False,
                ))

        fig.update_layout(
                coloraxis=dict(colorscale=colorscale, showscale=False),
                mapbox=dict(
                        style='white-bg',
                        layers=_carto_raster_layer(),
                        center=dict(lat=20, lon=0),
                        # A fixed, eyeballed default (like the
                        # continental US subplot's zoom=3.3) rather
                        # than a bounds-fit calculation -- fitting the
                        # world's *true* lat extent pulls the center
                        # toward the high-Arctic countries, which looks
                        # wrong for a "world overview" default. The
                        # user can freely pan/zoom from here.
                        zoom=0.8,
                        domain=dict(x=[0, 1], y=[0, 1]),
                    ),
            )

        fig = self.__set_map_layout(fig)
        visited_string = f' | {num_visited} Countries Visited'

        graphJSON = json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)

        country_cards = self._compute_country_cards(country_df)

        return render_template('notdash.html',
            graphJSON=graphJSON,
            stat_string=visited_string,
            title='Visited Countries',
            more_html=country_cards,
            full_bleed_map=True,
            show_country_bar=True,
            page_title='OwnTracks - Visited Countries',
            # No bounds to fit (this page's zoom/center is a deliberate
            # fixed default, not bounds-derived -- see the comment on
            # mapbox.zoom above). Still needs a truthy value here so
            # notdash.html's shared resize-recovery refit actually runs
            # on this page: without it, nothing redraws the mapbox
            # subplot once mobile's address-bar-collapse resize settles,
            # which is the same already-documented cause of the AK/HI
            # insets briefly vanishing on mobile (see refitMaps's own
            # comment) -- here it instead left the single world subplot
            # visibly off-center against the final, settled viewport.
            mapbox_bounds_json=json.dumps({}))


    @route('/states')
    @authelia_required
    def serve_state_graph(self):

        state_df = self.database.get_state_visits_dataframe()
        num_visited = len(state_df[state_df.visited == True])

        dc_visited = bool(state_df[state_df.state == 'DC'].visited.any())
        if dc_visited:
            num_visited -= 1

        # Same go.Choroplethmapbox + continental/AK/HI inset approach
        # as /counties (states has the same "Alaska is far away"
        # problem), colored by visit year -- unlike /countries, states
        # does track that, so keep the gradient + year slider instead
        # of switching to a binary visited/unvisited color. State
        # outlines come from self.states_geojson (counties dissolved up
        # to state boundaries at startup, see _initilization). AK/HI
        # are included on the main map (not just their insets) so
        # panning/zooming out to their true location shows them
        # colored rather than a blank basemap.
        main_df = state_df
        ak_df = state_df[state_df['state'] == 'AK']
        hi_df = state_df[state_df['state'] == 'HI']

        fig = go.Figure()
        # Same opacity-by-visited treatment as /counties above (baked
        # into colorscale_county's rgba alpha, not marker.opacity -- see
        # that trace's comment for the full reasoning). Solid black
        # borders (was thin grey #888/0.4), same reasoning as /counties'
        # county borders -- /states has no separate overlay trace, so
        # this is the only line work on this page.
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.states_geojson, locations=main_df['state'], z=main_df['year'],
                coloraxis='coloraxis', subplot='mapbox', name='',
                marker_line_width=1.5, marker_line_color='#000',
            ))
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.states_geojson, locations=ak_df['state'], z=ak_df['year'],
                coloraxis='coloraxis', subplot='mapbox2', name='',
                marker_line_width=1.5, marker_line_color='#000',
            ))
        fig.add_trace(go.Choroplethmapbox(
                geojson=self.states_geojson, locations=hi_df['state'], z=hi_df['year'],
                coloraxis='coloraxis', subplot='mapbox3', name='',
                marker_line_width=1.5, marker_line_color='#000',
            ))

        fig.update_layout(
                coloraxis=dict(colorscale=self.colorscale_county, showscale=False),
                **self.__mapbox_layout_base(),
            )

        fig = self.__set_map_layout(fig)
        visited_string = f' | {num_visited}/50 States{" & DC" if dc_visited else ""} Visited'

        graphJSON = json.dumps(fig, cls=plotly.utils.PlotlyJSONEncoder)

        county_df = self.database.get_county_visits_dataframe()
        state_cards = self._compute_table(county_df)

        # Per-state visit-year history, same idea as /counties'
        # firstVisitYear/visitedYears/countyHoverText (see
        # serve_county_graph above) -- powers both the cumulative
        # "up to this year" slider mode and the "only this year" mode.
        years_by_state = self.database.get_state_visit_years_dict()
        first_visit_year = {}
        state_hover_text = {}
        visited_years = {}
        for state, cache_year in zip(main_df['state'], main_df['year']):
            state_name = config.abbrev_to_us_state.get(state, state)
            years = years_by_state.get(state, [])
            if not years and cache_year > -1:
                # Same pre-county_visits fallback as serve_county_graph
                # above -- a state whose only evidence is a county visited
                # via the old add_historical_counties.py seeding, before
                # this ledger existed. cache_year is already offset by
                # -2000 (get_state_visits_dataframe's own doing, same
                # convention as counties) -- undo that before reusing the
                # shared -2000 logic below.
                years = [cache_year + 2000]
            if years:
                first_visit_year[state] = min(years) - 2000
                state_hover_text[state] = f"{state_name} — {_format_year_ranges(years)}"
                visited_years[state] = [y - 2000 for y in years]
            else:
                state_hover_text[state] = f"{state_name} — not yet visited"

        # True global min/max across the full ledger, computed fresh here
        # every request -- same fix /counties has in serve_county_graph
        # (deliberately *not* cached in a __precompute_graph-style method
        # for either page, so a historical-points commit that only adds
        # an earlier year can't leave this stale). A state's own cached
        # year used to be the max of its counties' *max* years, which
        # could sit later than that state's true first visit. Falls back
        # to the old counties-cache-derived computation only if the
        # ledger is empty (pre-backfill transitional state).
        all_years = [y for years in years_by_state.values() for y in years]
        if all_years:
            year_min = min(all_years)
            year_max = max(all_years)
        else:
            cached_years = state_df.loc[state_df['year'] > -1, 'year']
            if len(cached_years) > 0:
                year_min = int(cached_years.min()) + 2000
                year_max = int(cached_years.max()) + 2000
            else:
                year_min = year_max = datetime.now().year

        mapbox_bounds_json = json.dumps({
                'mapbox': list(map(float, self.conti_bounds)),
                'mapbox2': list(map(float, self.ak_bounds)),
                'mapbox3': list(map(float, self.hi_bounds)),
                'yearRange': [year_min, year_max],
                'firstVisitYear': first_visit_year,
                'visitedYears': visited_years,
                'countyHoverText': state_hover_text,
            })

        return render_template('notdash.html',
                graphJSON=graphJSON,
                stat_string=visited_string,
                title='Visited States',
                page_title='OwnTracks - Visited States',
                more_html=state_cards,
                full_bleed_map=True,
                mapbox_bounds_json=mapbox_bounds_json,
                show_year_slider=True)


    @route('/Owntracks Profile', methods=['GET'])
    @_rate_limited(min_interval_seconds=3)
    # GPSLogger's own "Default Profile -> From URL" import feature fetches
    # this directly from the phone, with no browser session -- same
    # reason /log and /client/index.php below are also unauthenticated.
    # See CLAUDE.md and /engineering's "Phone app setup" instructions.
    #
    # The slug is literally the display name, not a REST-y path -- found
    # empirically (real device test): GPSLogger names the imported
    # profile after the URL's last path segment, not the file's own
    # current_profile_name value. Confirmed Werkzeug correctly routes a
    # %20-encoded request here (not '+', which is query-string-only).
    def serve_gpslogger_properties(self):
        properties_text = _render_gpslogger_properties(self.database)
        return Response(response=properties_text, status=200, mimetype='text/plain')

    @route('/api/nearest_location', methods=['GET'])
    @api_key_required
    # Machine-to-machine lookup for another project (e.g. picasa, via a
    # cron job) to ask "where was I at time X" -- e.g. to geotag a photo
    # whose own EXIF has no GPS. ?datetime= must be a full ISO 8601
    # string with an explicit offset or 'Z' (no bare-local-time guessing
    # -- see CLAUDE.md for why that was made an explicit requirement
    # rather than assumed).
    #
    # Finds the two real points bracketing the target time and time-
    # weight-interpolates between them -- rather than just snapping to
    # whichever single point is nearest -- whenever at least one side is
    # within MAX_NEAREST_LOCATION_DIFF_SECONDS. If *both* sides are
    # farther than that, interpolation is still attempted but only if
    # the two bracketing points are themselves within
    # MAX_INTERPOLATION_ENDPOINT_DISTANCE_METERS of each other (a long
    # gap with the device essentially stationary on both ends -- see
    # CLAUDE.md for the real case this was built from); otherwise 404,
    # since a long gap with the endpoints far apart means real,
    # un-trackable movement happened in between.
    def serve_nearest_location(self):
        raw_datetime = request.args.get('datetime')
        if not raw_datetime:
            return {'message': "missing required query param 'datetime'"}, 400
        try:
            parsed = datetime.fromisoformat(raw_datetime)
        except ValueError:
            return {'message': f"could not parse 'datetime' value: {raw_datetime!r} -- "
                                "expected full ISO 8601 with an explicit offset or 'Z'"}, 400
        if parsed.tzinfo is None:
            return {'message': "'datetime' must include an explicit UTC offset or 'Z' "
                                "(ambiguous without one)"}, 400

        target_utc = parsed.timestamp()
        before, after = self.database.get_bracketing_positions(target_utc)

        if before is None and after is None:
            return {'message': 'no positions recorded at all'}, 404

        # Dataset-boundary case -- target_utc is before the very first
        # point ever logged, or after the very last one. No second point
        # to interpolate with, so fall back to the single-point check.
        if before is None or after is None:
            only = before if before is not None else after
            diff_seconds = abs(only['utc_time'] - target_utc)
            if diff_seconds > MAX_NEAREST_LOCATION_DIFF_SECONDS:
                return {'message': f'nearest recorded position is {diff_seconds:.0f}s away, '
                                    f'outside the {MAX_NEAREST_LOCATION_DIFF_SECONDS:.0f}s window'}, 404
            return {
                'interpolated': False,
                'latitude': only['latitude'],
                'longitude': only['longitude'],
                'accuracy': only['accuracy'],
                'utc_time': only['utc_time'],
                'date_utc': only['date'],
                'diff_seconds': diff_seconds,
            }, 200

        gap_before_seconds = target_utc - before['utc_time']
        gap_after_seconds = after['utc_time'] - target_utc
        endpoint_distance_meters = _haversine_meters(
            before['latitude'], before['longitude'], after['latitude'], after['longitude'])

        close_in_time = (gap_before_seconds <= MAX_NEAREST_LOCATION_DIFF_SECONDS
                          or gap_after_seconds <= MAX_NEAREST_LOCATION_DIFF_SECONDS)
        close_in_space = endpoint_distance_meters <= MAX_INTERPOLATION_ENDPOINT_DISTANCE_METERS

        if not close_in_time and not close_in_space:
            return {'message': f'nearest bracketing positions are {gap_before_seconds:.0f}s '
                                f'before / {gap_after_seconds:.0f}s after, '
                                f'{endpoint_distance_meters:.0f}m apart -- too far in both '
                                'time and space to interpolate'}, 404

        weight = gap_before_seconds / (gap_before_seconds + gap_after_seconds)
        interpolated_lat = before['latitude'] + (after['latitude'] - before['latitude']) * weight
        interpolated_lon = before['longitude'] + (after['longitude'] - before['longitude']) * weight

        return {
            'interpolated': True,
            'latitude': interpolated_lat,
            'longitude': interpolated_lon,
            'gap_before_seconds': gap_before_seconds,
            'gap_after_seconds': gap_after_seconds,
            'endpoint_distance_meters': endpoint_distance_meters,
        }, 200

    @route('/log', methods=['GET', 'POST'])
    # Deprecated -- the GPSLogger-over-Google-Drive pipeline (see
    # sync_gdrive_gps.py/addpoints_gpx_google.py) is now the default
    # ingest path, superseding this OwnTracks-style direct-POST
    # endpoint. Left in place rather than removed, since nothing proved
    # no device is still configured to hit it -- a 410 plus a server-
    # side log line means a still-configured device shows up here
    # instead of just silently failing with no record anywhere, and the
    # URL can be fully deleted later once that's confirmed quiet for a
    # while.
    def logger(self):
        print(f"/log hit by a still-configured device after deprecation -- remote_addr={request.remote_addr}, body={request.data.decode('utf-8', 'replace')[:500]!r}")
        return Response(
            response=jsonpickle.encode({'error': '/log is deprecated -- location logging now goes through Google Drive sync instead.'}),
            status=410,
            mimetype="application/json",
        )


    def __calc_map_center(self, lat_list, lon_list):

        min_lat = min(lat_list)
        max_lat = max(lat_list)
        min_lon = min(lon_list)
        max_lon = max(lon_list)

        c_lat = (max_lat - min_lat) / 2 + min_lat
        c_lon = (max_lon - min_lon) / 2 + min_lon

        min_lat *= math.pi / 180
        max_lat *= math.pi / 180
        min_lon *= math.pi / 180
        max_lon *= math.pi / 180

        dlon = max_lon - min_lon
        dlat = max_lat - min_lat

        a = math.sin(dlat / 2)**2 + math.cos(min_lat) * math.cos(max_lat) * math.sin(dlon / 2)**2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        # approximate radius of earth in km
        R = 6373.0
        distance = R * c * 1000 
        distance = max(distance, 20)
        # print(distance)

        num_pix = 800
        meter_per_pix = distance / num_pix

        # Source: https://stackoverflow.com/questions/9356724/google-map-api-zoom-range
        zoom = round(math.log2( 1 / (meter_per_pix / 156543 / math.cos(min_lat)) ))
        zoom = min(zoom, 19)

        # Calculate zoom level
        GLOBE_WIDTH=256
        lat_ang = max_lat - min_lat
        if lat_ang < 0:
            lat_ang += 360

        return c_lat, c_lon, zoom


    @route('/', methods=['GET', 'POST'])
    @authelia_required
    @cross_origin(origin='*',headers=['Content-Type','Authorization'])
    def main_map(self):

        today = date.today()
        default_start = today - timedelta(days=90)
        default_start = datetime.combine(default_start, datetime.min.time())

        vals = request.args
        if 'start' in vals:
            start, specific_start = self.database.calc_start( vals['start'], default_start='1970')
        else:
            start = default_start # dateutil.parser.parse('1970-1-1')
            specific_start = False
        if 'end' in vals:
            end, specific_end = self.database.calc_end(vals['end'])
        else:
            end = datetime.now()
            specific_end = False

        if end < start:
            et = end
            end = start
            start = et

        start_utc = int(start.strftime('%s'))
        end_utc = int(end.strftime('%s'))
        if specific_start:
            start_datetime = start.strftime('%Y-%m-%d %H:%M:%S')
        else:
            start_datetime = start.strftime('%Y-%m-%d')
        if specific_end:
            end_datetime = end.strftime('%Y-%m-%d %H:%M:%S')
        else:
            end_datetime = end.strftime('%Y-%m-%d')

        data = self.database.retrieve_points(start_utc = start_utc, end_utc = end_utc)

        polyline_path = []
        markers = []

        def even_select(N, M):
            if M > N/2:
                cut = np.ones(N, dtype=int)
                q, r = divmod(N, N-M)
                indices = [q*i + min(i, r) for i in range(N-M)]
                cut[indices] = False
            else:
                cut = np.zeros(N, dtype=int)
                q, r = divmod(N, M)
                indices = [q*i + min(i, r) for i in range(M)]
                cut[indices] = True
            return cut

        if len(data) > 100000:
            idcs = even_select(len(data), 100000)
            idcs = np.where(idcs == 1)[0]
            data = data.iloc[idcs]
            print("Subsampled", len(data))

        # Sample the data evenly so that we have a manageable chunk. 

        if len(data) > 0:

            null_dates = data.datetime.isnull()
            not_null_dates = ~null_dates

            data = data[not_null_dates]

            data_lats = data['lat'].tolist()
            data_lons = data['lon'].tolist()
            data_ids = data['id'].tolist()

            # request.base_url, not used here -- see _external_base_url()'s
            # own comment for why that's broken under real ProxyFix-
            # rewritten traffic. The http->https force-replace is kept
            # as-is on top, preserving the original defensive behavior
            # rather than assuming ProxyFix's x_proto rewrite alone is
            # now sufficient.
            base_url_https = re.sub('^http:', 'https:', f"{_external_base_url()}{request.path}")

            if 'points' in vals:
                markers = [{'icon': 'http://maps.google.com/mapfiles/ms/icons/green-dot.png', 
                                    'lat': data_lats[ridx], 
                                    'lng': data_lons[ridx],
                                    'infobox': f'''<form action={base_url_https}execute_delete method="post">
                                                   <input type=hidden name=id value={data_ids[ridx]}>
                                                   <button type='submit' name='delete' value='Delete'>Delete Point</button>
                                                   </form>
                                                '''} \
                            for ridx in range(len(data)) ]
            else:
                polyline_path = [{'lat': data_lats[ridx], 'lng': data_lons[ridx]} \
                    for ridx in range(len(data))]

            c_lat, c_lon, zoom = self.__calc_map_center(data_lats, data_lons)

            # __calc_map_center's zoom is a single diagonal-distance
            # heuristic against a hardcoded 800px assumption -- it has no
            # idea how wide the browser's actual map div is, so it's only
            # ever a reasonable *initial* guess. That mismatch is mostly
            # invisible for a geographically compact range, but for a
            # wide one (e.g. a trip to Greece alongside months of normal
            # San Diego-area points) the true required zoom depends on
            # the real viewport's aspect ratio -- most visibly wrong on a
            # narrow phone screen, where the assumed 800px overstates the
            # actual width by a lot. bounds_sw/bounds_ne let the client
            # correct this for real via Google Maps' own fitBounds(),
            # which already knows the map div's true rendered size.
            bounds_sw = {'lat': min(data_lats), 'lng': min(data_lons)}
            bounds_ne = {'lat': max(data_lats), 'lng': max(data_lons)}

        else:
            zoom = 3
            polyline_path = []
            c_lat = 45
            c_lon = -85
            bounds_sw = None
            bounds_ne = None

        if 'points' in vals:
            sndmap = Map(
                identifier="sndmap",
                lat=c_lat,
                lng=c_lon,
                style=(
                    "height:100%;"
                    "width:100%;"
                    "top:0;"
                    "left:0;"
                    "position:absolute;"
                    "z-index:200;"
                ),
                zoom=zoom,
                # polylines=[polyline_path],
                markers=markers
            )

            return render_template('mapview.html', map=sndmap, start=start_datetime, end=end_datetime, delete=False, points=True, bounds_sw=bounds_sw, bounds_ne=bounds_ne)
        else:
            # print(polyline_path)

            polyline = {
                "stroke_color": "#0AB0DE",
                "stroke_opacity": 1.0,
                "stroke_weight": 3,
                "path": polyline_path,
            }
            plinemap = Map(
                identifier="plinemap",
                varname="plinemap",
                lat=c_lat,
                lng=c_lon,
                zoom=zoom,
                polylines=[polyline],
                style=(
                    "height:100%;"
                    "width:100%;"
                    "top:0;"
                    "left:0;"
                    "position:absolute;"
                    "z-index:200;"
                ),
            )

            print(plinemap)
            return render_template('mapview.html', map=plinemap, start=start_datetime, end=end_datetime, delete=False, points=False, bounds_sw=bounds_sw, bounds_ne=bounds_ne)



    # This is for loggin ulogger, if you choose. 
    @route('/client/index.php', methods=['GET', 'POST'])
    def ulogger_log(self):
        vals = request.values

        if vals['action'] == 'auth':
            # Fields are user and pass
            return Response(response= jsonpickle.encode({'error': 'false'}), status=200, mimetype="application/json")
        elif vals['action'] == 'addtrack':
            # Fields are track
            return Response(response= jsonpickle.encode({'trackid': '1', 'error': 'false'}), status=200, mimetype="application/json")
        elif vals['action'] == 'addpos':
            pos_data = {}
            
            cur_datetime = datetime.utcfromtimestamp(int(vals['time']))

            pos_data['utc'] = vals['time']
            pos_data['lat'] = vals['lat']
            pos_data['lon'] = vals['lon']
            pos_data['battery'] = vals['battery'] if 'battery' in vals.keys() else -1
            pos_data['accuracy'] = vals['accuracy']
            pos_data['date'] = cur_datetime
            pos_data['dev_id'] = 'ben'
            pos_data['source'] = 'ulogger'

            if vals['provider'] == 'gps':
                pos_data['altitude'] = float(vals['altitude'])
                pos_data['speed'] = vals['speed'] if 'speed' in vals.keys() else 0
            else:
                pos_data['altitude'] = 0
                pos_data['speed'] = 0

            response = self.database.insert_location(pos_data)

            return Response(response= jsonpickle.encode({'error': 'false'}), status=200, mimetype="application/json")

    @route('/execute_delete', methods=['POST'])
    @authelia_required
    def execute_delete(self):
        print('deleting')
        print(request)
        
        vals = request.form

        if 'id' not in vals:
            resp = {'error': f"The key 'id' was not in the URL payload."}
            return Response(response= jsonpickle.encode(resp), status=200, mimetype="application/json")

        # start_utc, end_utc, lat_top, lat_bot, lon_left, 
        # lon_right, start_datetime, end_datetime = __del_request_prep__(vals)
        # self.database.delete_point(vals)
        del_id = vals['id']
        if type(del_id) == str:
            del_id = int(del_id)

        self.database.delete_by_id(data_id = del_id)

        return Response(response=jsonpickle.encode({"status": "OK", "deleted": del_id}), status=200, mimetype="application/json")


    @route('/log_flight', methods=['POST', 'GET'])
    @authelia_required
    def log_flight(self):
        test = False
        data_file = '/data/tmp_flight.kml'

        if request.method == 'POST':
            # FlightAware now puts a Cloudflare JS challenge in front of
            # the google_earth/KML export URL specifically (the plain
            # /live/flight/<id> page still loads fine without one) --
            # confirmed directly: the server-side urlopen() fetch below
            # gets back a "managed challenge" page (cf_chl_opt, "Enable
            # JavaScript and cookies to continue"), not the KML, and
            # there's no header that gets a plain script past that. A
            # real browser clears the challenge transparently, so the
            # upload field lets the user download the KML themselves
            # (FlightAware's own page for that URL still offers it) and
            # hand the file straight to the existing parser below,
            # skipping the now-broken server-side fetch entirely.
            uploaded_file = request.files.get('flight_kml_file')
            url = request.form.get('flight_kml', '').strip()

            if uploaded_file and uploaded_file.filename:
                uploaded_file.save(data_file)
            elif url:
                if not test:
                    if 'flightaware.com' not in url:
                        return render_template('flight_log_form.html', message=f'Non flightaware url: {url}')

                    try:
                        req = Request(
                            url=url,
                            headers={'User-Agent': 'Mozilla/5.0'}
                        )

                    except:
                        return render_template('flight_log_form.html', message=f'Bad url: {url}')

                    webpage = urlopen(req).read()
                    web_decode = webpage.decode('utf-8')

                    with open(data_file, "w") as file:
                        print(web_decode, file=file)
            else:
                return render_template('flight_log_form.html', message='Please paste a FlightAware URL or upload a KML file.')

            ##### Now we do this regardless.
            print("Proess")
            uuid = self.database.get_user_id('ben')


            with open(data_file, 'r') as fh:
                data = fh.read()

            try:
                data = xmltodict.parse(data)
                when = data['kml']['Document']['Placemark'][2]['gx:Track']['when']
                where = data['kml']['Document']['Placemark'][2]['gx:Track']['gx:coord']
            except Exception:
                return render_template('flight_log_form.html', message="Couldn't parse that as a FlightAware KML file -- make sure it's the Google Earth / KML export, not a different file.")

            assert len(when) == len(where)

            for ptidx in range(len(when)):
                zulutime = when[ptidx]
                loc = where[ptidx]
                lon, lat, alt = loc.split(' ')
                lat = float(lat)
                lon = float(lon)
                alt = float(alt)
                timeiso = dateutil.parser.isoparse(zulutime).astimezone(timezone.utc)
                utc_time  = int(timeiso.timestamp())

                pos_data = {}
                pos_data['uuid'] = uuid
                pos_data['dev_id'] = 'ben'
                pos_data['utc'] = utc_time
                pos_data['lat'] = lat
                pos_data['lon'] = lon
                pos_data['battery'] = -1
                pos_data['accuracy'] = -1
                pos_data['date'] = timeiso
                pos_data['altitude'] = alt
                pos_data['speed'] = 0
                pos_data['source'] = 'hist'

                self.database.insert_location(pos_data)

            return redirect(url_for('FlaskApp:main_map'))
        return render_template('flight_log_form.html')

    @route('/logout')
    def logout(self):
        # 1. Clear any local Flask session data if you use it
        # session.clear()
        # Optional ?rd= -- lets a caller (the access-denied page's "log
        # out and switch accounts" link) send the user back to the page
        # they actually wanted after they log back in, instead of always
        # '/'. It arrives as attacker-controllable request input, though,
        # so it's validated against this app's own host before being
        # forwarded into Authelia's own rd= -- an unvalidated pass-
        # through here would be an open redirect (Authelia would happily
        # send a logged-in user's browser to rd='s value after login).
        # request.url_root, not used here -- see _external_base_url()'s
        # own comment for why that's broken under real ProxyFix-
        # rewritten traffic.
        base = _external_base_url()
        requested_rd = request.args.get('rd')
        post_logout_target = f"{base}/"
        if requested_rd:
            parsed = urlparse(requested_rd)
            # Only accept it if it resolves to this app's own origin --
            # either no netloc at all (a bare relative path, the normal
            # case) or a netloc that matches this request's own host
            # exactly (handles an absolute URL for this same app, which
            # is what _clean_redirect_target() -- the source of the
            # value the access-denied page links with -- actually
            # produces).
            own_netloc = urlparse(base).netloc
            if parsed.netloc in ('', own_netloc) and parsed.path.startswith('/'):
                post_logout_target = f"{base}{parsed.path}"
                if parsed.query:
                    post_logout_target += f"?{parsed.query}"
        target = f"{AUTHELIA_URL}/logout?rd={post_logout_target}"
        response = make_response(redirect(target))
    
        # 2. Explicitly clear the cookie on the browser
        # Replace 'example.com' with your actual root domain
        response.set_cookie('authelia_session', '', expires=0, domain='.exploretheworld.tech')
    
        # 2. Redirect to Authelia's logout, which then sends them back to your app
        # After Authelia logs out, the user will be unauthenticated next time they visit.
        return response

    @route('/engineering')
    @authelia_required
    def serve_engineering(self):
        # No link to this page anywhere in the nav -- URL-only, by design.
        progress = self.database.get_processing_progress()
        # Computed here, not as {{ request.url_root }} in the template --
        # see _external_base_url()'s own comment for why that's broken.
        properties_url = f"{_external_base_url()}/{quote('Owntracks Profile')}"
        return render_template('engineering.html',
                page_title='OwnTracks - Engineering',
                properties_url=properties_url,
                **progress)

    @route('/engineering_status')
    @authelia_required
    def serve_engineering_status(self):
        progress = self.database.get_processing_progress()
        return Response(response=jsonpickle.encode(progress), status=200, mimetype="application/json")

    @route('/upload_gdrive_credentials', methods=['POST'])
    @authelia_required
    def upload_gdrive_credentials(self):
        if 'credentials_tar' not in request.files or not request.files['credentials_tar'].filename:
            return Response(response=jsonpickle.encode({'success': False, 'error': 'No file selected.'}),
                    status=400, mimetype="application/json")

        # Fixed, server-controlled path -- never derived from the
        # client-supplied filename, since this feeds directly into a
        # subprocess call below. Deleted again immediately after import
        # either way: it's a one-time-use secret, no reason to leave a
        # second copy on disk once gdrive has consumed it.
        os.makedirs('/data/gdrive_config', exist_ok=True)
        fixed_path = '/data/gdrive_config/uploaded_import.tar'
        request.files['credentials_tar'].save(fixed_path)

        try:
            result = subprocess.run([GDRIVE_BIN, 'account', 'import', fixed_path],
                    capture_output=True, text=True, timeout=60, env=_gdrive_env())
        except subprocess.TimeoutExpired:
            result = subprocess.CompletedProcess([], returncode=1, stdout='', stderr='gdrive command timed out')
        finally:
            if os.path.exists(fixed_path):
                os.remove(fixed_path)

        if result.returncode != 0:
            return Response(response=jsonpickle.encode({'success': False, 'error': result.stderr.strip() or 'Import failed.'}),
                    status=400, mimetype="application/json")

        return Response(response=jsonpickle.encode({'success': True, 'message': 'Google Drive credentials imported.'}),
                status=200, mimetype="application/json")

    @route('/browse_gdrive_folders', methods=['GET'])
    @authelia_required
    def browse_gdrive_folders(self):
        parent = request.args.get('parent') or 'root'
        # gdrive silently drops --query whenever --parent is also passed
        # (confirmed empirically -- --parent alone wins, folder-only
        # filtering never took effect) -- the parent constraint has to be
        # folded into the query string itself instead, via Drive's own
        # query syntax. parent is validated first since it feeds
        # directly into that string: real Drive ids/the 'root' alias are
        # always plain alphanumeric/-/_, so anything else is rejected
        # rather than risking it breaking out of the quoted clause.
        if not re.fullmatch(r'[A-Za-z0-9_-]+', parent):
            return Response(response=jsonpickle.encode({'success': False, 'error': 'Invalid folder id.'}),
                    status=400, mimetype="application/json")
        try:
            result = subprocess.run(
                    [GDRIVE_BIN, 'files', 'list',
                     '--query', f"'{parent}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false",
                     '--skip-header', '--max', '100', '--field-separator', '|'],
                    capture_output=True, text=True, timeout=30, env=_gdrive_env())
        except subprocess.TimeoutExpired:
            return Response(response=jsonpickle.encode({'success': False, 'error': 'gdrive command timed out.'}),
                    status=504, mimetype="application/json")

        if result.returncode != 0:
            return Response(response=jsonpickle.encode({'success': False, 'error': result.stderr.strip() or 'Could not list folders.'}),
                    status=400, mimetype="application/json")

        folders = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split('|')
            if len(parts) < 2:
                continue
            folders.append({'id': parts[0], 'name': parts[1]})

        return Response(response=jsonpickle.encode({'success': True, 'parent': parent, 'folders': folders}),
                status=200, mimetype="application/json")

    @route('/set_gdrive_folder', methods=['POST'])
    @authelia_required
    def set_gdrive_folder(self):
        folder_id = request.values.get('folder_id')
        folder_name = request.values.get('folder_name', '')
        # The full breadcrumb path (e.g. "My Drive / Ultra GPS Logger /
        # GPSLogger") -- the client already has this from its own trail
        # state at selection time, cheaper than reconstructing it here
        # via repeated gdrive files info calls walking up parents.
        folder_path = request.values.get('folder_path', folder_name)
        if not folder_id:
            return Response(response=jsonpickle.encode({'success': False, 'error': 'No folder specified.'}),
                    status=400, mimetype="application/json")

        self.database.set_gdrive_folder(folder_id, folder_name, folder_path)
        return Response(response=jsonpickle.encode({'success': True, 'folder_id': folder_id, 'folder_name': folder_name, 'folder_path': folder_path}),
                status=200, mimetype="application/json")


# The Add Country form lives in the shared top nav (.country-bar),
# rendered on every page, so its autocomplete data needs to be in
# every template's context rather than just one route's.
@app.context_processor
def inject_country_list():
    return dict(country_list_json=FlaskApp.country_list_json)


# This weird technique, and not having an
# __init__ in the traditional sense, is because the
# register function runs __init__ once for each route.
# Solution is from flask_classful issues at
# https://github.com/pallets-eco/flask-classful/issues/114
# and is admittedly a hack but it works.
FlaskApp._initilization()
FlaskApp.register(app,route_base = '/')


if __name__ == '__main__':
    print("Run")
    app.run(debug=True, port=8090, host='0.0.0.0')
