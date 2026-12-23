"""Outline files for the /counties, /states and /countries maps.

The outlines are nearly all of what those pages used to send, and they never
change, so they are served as files of their own instead of being repeated in
every page. The browser downloads each one once and keeps it. The file name
contains a hash of the contents, so a changed outline gets a new address and
an old copy can never be shown by mistake.

They hold public map data only: ids and coordinates, nothing about visits.
"""

import gzip
import hashlib
import json

from shapely.geometry import shape
from shapely.ops import linemerge, unary_union

# Four decimals of a degree is about 10 m, far finer than a pixel at any zoom
# these maps are used at.
DECIMALS = 4


def _round_ring(ring):
    points = []
    for position in ring:
        point = [round(position[0], DECIMALS), round(position[1], DECIMALS)]
        # Neighboring points that round to the same place are one point.
        if not points or point != points[-1]:
            points.append(point)
    if len(points) < 4:
        # A ring needs at least four points to be valid. Only a tiny island
        # can lose that many, so leave it as it was.
        return [list(position[:2]) for position in ring]
    return points


def _round_geometry(geometry):
    if geometry['type'] == 'Polygon':
        coordinates = [_round_ring(ring) for ring in geometry['coordinates']]
    else:
        coordinates = [[_round_ring(ring) for ring in polygon] for polygon in geometry['coordinates']]
    return {'type': geometry['type'], 'coordinates': coordinates}


def compact(features):
    """The same shapes as `features`, with only what drawing them needs."""
    return {
            'type': 'FeatureCollection',
            'features': [
                    {
                        'type': 'Feature',
                        'id': feature['id'],
                        'properties': {},
                        'geometry': _round_geometry(feature['geometry']),
                    }
                    for feature in features
                ],
        }


def border_lines(collection):
    """The outlines as plain lines, with a border shared by two shapes drawn
    once."""
    borders = unary_union([shape(feature['geometry']).boundary for feature in collection['features']])
    return {
            'type': 'Feature',
            'properties': {},
            'geometry': {
                    'type': 'MultiLineString',
                    'coordinates': [list(line.coords) for line in linemerge(borders).geoms],
                },
        }


class ShapeFiles:
    """The finished files, compressed and held in memory."""

    def __init__(self):
        self._files = {}

    def add(self, name, data):
        """Store `data` and return the address it is served at."""
        body = json.dumps(data, separators=(',', ':')).encode()
        file_name = f'{name}.{hashlib.sha256(body).hexdigest()[:12]}.json'
        self._files[file_name] = gzip.compress(body)
        return f'/shapes/{file_name}'

    def get(self, file_name):
        """The gzipped contents, or None if there is no such file."""
        return self._files.get(file_name)
