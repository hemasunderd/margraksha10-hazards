"""Makes the weather files of India for the MargRaksha10 app.

usage: collect_weather.py folder

The weather is from the open forecasts of the European centre ECMWF, under
CC BY 4.0, with the chance of rain from twenty of its parallel forecasts.
Visibility (GFS), dust and fine dust (GEFS-Aerosols) are from the US National
Weather Service (NOAA), in the public domain. Both allow any use with credit,
also in an app that costs something. No phone asks them, and nobody is told
where a driver is: a phone only gets the file of its square.

  <south>_<west>.bin.gz   a square of 5 by 5 degrees, see pack()
  index.json              when the forecast was made
"""
import concurrent.futures
import datetime
import gzip
import json
import os
import random
import re
import struct
import sys
import time
import urllib.error
import urllib.request

import eccodes
import numpy as np

# ECMWF puts the same files in both. The second is often busy.
ECMWF = 'https://storage.googleapis.com/ecmwf-open-data'
SPARE = 'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com'
GFS = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com'
GEFS = 'https://noaa-gefs-pds.s3.amazonaws.com'
PUBLISHED = ('https://raw.githubusercontent.com/hemasunderd/'
             'margraksha10-hazards/weather')
STEPS = range(3, 73, 3)
MEMBERS = 20

# Rain of this many mm in three hours counts as rain.
WET = .6

# So much low cloud, of 1, can be fog.
LOW = .3

# India, in squares of BLOCK degrees with a point each .25 degrees.
SOUTH, NORTH, WEST, EAST = 5, 40, 65, 100
BLOCK = 5
POINTS = BLOCK * 4 + 1


class Missing(Exception):
    """A file is not there, or cannot be had now."""


def get(url, span=None, tries=6):
    headers = {'User-Agent': 'MargRaksha10-shared-data'}
    if span:
        headers['Range'] = f'bytes={span[0]}-{span[1]}'
    for left in reversed(range(tries)):
        try:
            # Each second time from the other store.
            at = url if left % 2 else url.replace(ECMWF, SPARE)
            with urllib.request.urlopen(
                    urllib.request.Request(at, headers=headers),
                    timeout=40) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404) or not left:
                # As it is, it cannot go from one process to another.
                raise Missing(f'{e.code} {at}') from None
        except OSError:
            if not left:
                raise
        time.sleep(min(20, 2 ** (tries - 1 - left)) * random.uniform(.5, 1))


def grid(message):
    """The values of India, from south to north and west to east."""
    h = eccodes.codes_new_from_message(message)
    try:
        ni, nj = (eccodes.codes_get(h, k) for k in ('Ni', 'Nj'))
        first = eccodes.codes_get(h, 'latitudeOfFirstGridPointInDegrees')
        lon0 = eccodes.codes_get(h, 'longitudeOfFirstGridPointInDegrees')
        assert (ni, nj, first) == (1440, 721, 90), 'another grid'
        eccodes.codes_set(h, 'missingValue', -9999)
        all = eccodes.codes_get_values(h).reshape(nj, ni)
    finally:
        eccodes.codes_release(h)
    x = round((WEST - lon0) % 360 * 4)
    part = all[(90 - NORTH) * 4:(90 - SOUTH) * 4 + 1,
               x:x + (EAST - WEST) * 4 + 1][::-1]
    return np.where(part == -9999, np.nan, part)


def read(url, wanted):
    """{name: values} for the lines of NOAA's index that match."""
    lines = get(f'{url}.idx').decode().splitlines()
    starts = [int(line.split(':')[1]) for line in lines]
    found = {}
    for name, pattern in wanted.items():
        i = next((i for i, x in enumerate(lines) if re.search(pattern, x)),
                 None)
        if i is None:
            raise LookupError(f'{name} is not in {url}')
        end = min((s for s in starts if s > starts[i]), default=None)
        found[name] = grid(
            get(url, (starts[i], '' if end is None else end - 1)))
    return found


def ecmwf(run, step, stream, kind):
    return (f'{ECMWF}/{run:%Y%m%d}/{run:%H}z/ifs/0p25/{stream}/'
            f'{run:%Y%m%d%H}0000-{step}h-{stream}-{kind}')


def part(url, line):
    at = line['_offset']
    return grid(get(f'{url}.grib2', (at, at + line['_length'] - 1)))


def index(url):
    return [json.loads(x) for x in get(f'{url}.index').decode().splitlines()]


WANTED = {'2t': 'temp', '2d': 'dew', '10u': 'u', '10v': 'v', '10fg': 'gust',
          'mucape': 'cape', 'tcc': 'cloud',
          'lcc': 'low', 'tp': 'rain'}


def weather(run, step):
    url = ecmwf(run, step, 'oper', 'fc')
    found = {WANTED[x['param']]: part(url, x) for x in index(url)
             if x['levtype'] == 'sfc' and x['param'] in WANTED}
    assert len(found) == len(WANTED), f'{set(found)} in {url}'
    return found


def members(run, step):
    """Where a rain line of each parallel forecast is."""
    url = ecmwf(run, step, 'enfo', 'ef')
    found = sorted((int(x['number']), x) for x in index(url)
                   if x['param'] == 'tp' and x['type'] == 'pf')[:MEMBERS]
    assert len(found) == MEMBERS, url
    return [(url, x) for _, x in found]


def sight(run, step):
    return read(f'{GFS}/gfs.{run:%Y%m%d}/{run:%H}/atmos/'
                f'gfs.t{run:%H}z.pgrb2.0p25.f{step:03}',
                {'vis': ':VIS:surface:'})


def air(run, step):
    url = (f'{GEFS}/gefs.{run:%Y%m%d}/{run:%H}/chem/pgrb2ap25/'
           f'gefs.chem.t{run:%H}z.a2d_0p25.f{step:03}.grib2')
    return read(url, {
        'pm25': ':PMTF:surface:.*aerosol=Total aerosol:',
        'dust': ':PMTC:surface:.*aerosol=Dust dry:',
    })


def three_hours(totals):
    """Rain in each step, in mm, from metres since the start."""
    return [np.maximum(b - a, 0) * 1000
            for a, b in zip([0, *totals], totals)]


def humidity(temp, dew):
    """Per cent, from kelvins (Magnus)."""
    t, d = temp - 273.15, dew - 273.15
    return np.clip(100 * np.exp(17.625 * d / (243.04 + d)
                                - 17.625 * t / (243.04 + t)), 0, 100)


def sees(g):
    """How far one sees, in metres. GFS hardly knows the winter fog of the
    north, so it is also told from air that is full of water, hardly moves and
    has cloud at the ground."""
    fog = ((humidity(g['temp'], g['dew']) >= 96.5)
           & (np.hypot(g['u'], g['v']) * 3.6 < 9)
           & (g['low'] >= LOW) & (g['rain'] < .3))
    return np.where(fog, np.minimum(g['vis'], 400), g['vis'])


def newest(now):
    """The last forecast of which all parts are there."""
    at = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    last = STEPS[-1]
    for back in range(8):
        run = at - datetime.timedelta(hours=6 * back)
        day, hour = f'{run:%Y%m%d}', f'{run:%H}'
        try:
            for url in (
                ecmwf(run, last, 'oper', 'fc') + '.index',
                ecmwf(run, last, 'enfo', 'ef') + '.index',
                f'{GFS}/gfs.{day}/{hour}/atmos/'
                f'gfs.t{hour}z.pgrb2.0p25.f{last:03}.idx',
                f'{GEFS}/gefs.{day}/{hour}/chem/pgrb2ap25/'
                f'gefs.chem.t{hour}z.a2d_0p25.f{last:03}.grib2.idx',
            ):
                get(url)
            return run
        except Missing as e:
            print('Not yet:', e)
    raise SystemExit('No forecast of the last two days is there')


# One byte each. What the app multiplies and adds is in weather_book.dart.
SCALES = [
    ('temp', lambda g: (g['temp'] - 273.15 + 50) * 2),
    ('rain', lambda g: g['rain'] / 3 * 10),  # Tenths of mm an hour.
    ('chance', lambda g: g['chance'] * 100),
    ('wind', lambda g: np.hypot(g['u'], g['v']) * 3.6),
    ('gust', lambda g: g['gust'] * 3.6),
    ('vis', lambda g: sees(g) / 100),
    ('rh', lambda g: humidity(g['temp'], g['dew'])),
    ('cloud', lambda g: g['cloud'] * 100),
    ('cape', lambda g: g['cape'] / 20),
    ('pm25', lambda g: g['pm25'] / 3),
    ('dust', lambda g: g['dust'] / 6),
]


def pack(run, planes, south, west):
    """"MW", version, steps, hours of a step, points of a side, the hour of the
    run since 1970 (4 bytes, little end first), then for each kind, step, row
    from the south and point from the west a byte, as the difference to the
    step before."""
    y, x = (south - SOUTH) * 4, (west - WEST) * 4
    part = planes[:, :, y:y + POINTS, x:x + POINTS]
    steps = np.diff(part, axis=1, prepend=np.uint8(0))
    head = struct.pack('<2sBBBBI', b'MW', 1, len(STEPS), 3, POINTS,
                       int(run.timestamp()) // 3600)
    return gzip.compress(head + steps.astype(np.uint8).tobytes(), 9, mtime=0)


def main(folder):
    run = newest(datetime.datetime.now(datetime.timezone.utc))
    print('Forecast of', run.isoformat(), flush=True)
    made = int(run.timestamp())
    try:
        if json.loads(get(f'{PUBLISHED}/index.json'))['run'] >= made and \
                '--again' not in sys.argv:
            print('It is published already')
            return
    except (Missing, OSError, ValueError, KeyError) as e:
        print('Nothing published is known:', e)
    with concurrent.futures.ProcessPoolExecutor(
            max(8, (os.cpu_count() or 2) * 4)) as pool:
        jobs = [[pool.submit(f, run, s) for s in STEPS]
                for f in (weather, air, sight)]
        rains = [pool.submit(members, run, s) for s in STEPS]
        rains = [[pool.submit(part, *x) for x in f.result()] for f in rains]
        grids = [a.result() | b.result() | c.result() for a, b, c in zip(*jobs)]
        rains = [[f.result() for f in one] for one in rains]
    others = [three_hours(one) for one in zip(*rains)]
    rain = three_hours([g['rain'] for g in grids])
    planes = []
    steps = []
    for i, g in enumerate(grids):
        g['rain'] = rain[i]
        g['chance'] = np.mean([one[i] >= WET for one in others], axis=0)
        steps.append(g)
    for name, scaled in SCALES:
        values = np.stack([scaled(g) for g in steps])
        assert np.isfinite(values).all(), f'{name} has holes'
        planes.append(np.clip(np.rint(values), 0, 255).astype(np.uint8))
        print(f'{name:7}', *(round(float(f(values)), 1)
                             for f in (np.min, np.mean, np.max)))
    planes = np.stack(planes)
    os.makedirs(folder, exist_ok=True)
    size = 0
    for south in range(SOUTH, NORTH, BLOCK):
        for west in range(WEST, EAST, BLOCK):
            data = pack(run, planes, south, west)
            size += len(data)
            with open(f'{folder}/{south}_{west}.bin.gz', 'wb') as f:
                f.write(data)
    with open(f'{folder}/index.json', 'w') as f:
        json.dump({'run': made, 'steps': len(STEPS), 'hours': 3}, f)
    print(f'{size / 1e6:.2f} MB in all')


if __name__ == '__main__':
    main(sys.argv[1])
