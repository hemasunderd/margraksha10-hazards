"""Collects the bus speeds of some Indian cities for the MargRaksha10 app.

usage: collect_traffic.py folder

They are measured by reclaim.city from the live tracking of city buses, and
licensed under CC BY 4.0. One request for each city twice an hour, here, saves
that service a request from every phone. No driver's place is told to anyone.

  index.json     the cities: where, and how fast buses go in each hour
  <city>.json    roads where buses are much slower now than usual at this hour,
                 and "today": how much longer than usual all roads take now
  <city>-hours.json   the usual traffic: how much longer than on a free road it
                 takes in each square of about 1 km, for each hour, in percent.
                 Made anew once a day.
  check.json     how well the usual traffic told the real one, each time
"""
import json
import math
import os
import statistics
import sys
import time
import urllib.parse
import urllib.request

API = 'https://api.reclaim.city/traffic/v1'
AGENT = 'MargRaksha10-shared-data'
PUBLISHED = ('https://raw.githubusercontent.com/hemasunderd/'
             'margraksha10-hazards/traffic')

# The squares of the usual traffic, in degrees.
SQUARE = .01

# Larger areas are states. Their buses mostly run between towns.
CITY = 2

DAY = 24 * 3600

# How much slower than usual a road must be to be of interest.
SLOWER = .7

# The app does not use older speeds.
OLD = 2 * 3600
KEEP = ('from_stop', 'to_stop', 'length_m', 'speed_kmph_now',
        'speed_kmph_typical', 'buses_last_hour')


def ask(path, **query):
    url = f'{API}/{path}'
    if query:
        url += '?' + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={'User-Agent': AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return json.load(answer)
        except Exception as error:
            print(url, error)
            time.sleep(5 * (attempt + 1))
    return None


def published(name):
    """What the last run left, or None."""
    try:
        with urllib.request.urlopen(f'{PUBLISHED}/{name}', timeout=30) as f:
            return json.load(f)
    except Exception as error:
        print(name, error)
        return None


def square(road):
    line = road['geometry']['coordinates']
    x, y = line[len(line) // 2]
    return f'{math.floor(y / SQUARE)},{math.floor(x / SQUARE)}'


def usual_hours(name, bbox):
    """The usual traffic of a city from the speeds of the last seven days.

    A square leans on the whole city where few roads are measured in it.
    Tested on roads left out: half of them were told within 9 (Chennai), 12
    (Delhi) and 15 percent (Hyderabad); by the city alone 11, 15 and 18.
    """
    found = ask(f'{name}/speeds', when='typical', profile=1, limit=20000,
                bbox=','.join(map(str, bbox)))
    roads = []
    for road in (found or {}).get('features', []):
        p = road['properties']
        speeds = p.get('typical_kmph_by_hour') or []
        known = sorted(v for v in speeds if v and v > 1)
        if len(speeds) != 24 or p['length_m'] < 200 or len(known) < 10:
            continue
        free = known[-2]
        roads.append((square(road), [
            max(0, math.log(free / v)) if v and v > 1 else None
            for v in speeds]))
    if len(roads) < 100:
        return None
    city = []
    for hour in range(24):
        known = [r[hour] for _, r in roads if r[hour] is not None]
        city.append(statistics.median(known) if len(known) >= 20 else 0)
    squares = {}
    for at, road in roads:
        squares.setdefault(at, []).append(road)

    def percent(value):
        return round(100 * math.exp(value))

    return {
        'made': round(time.time()),
        'hours': [percent(v) for v in city],
        'squares': {
            at: [percent((sum(known) + city[h]) / (len(known) + 1))
                 for h in range(24)
                 for known in [[r[h] for r in inside if r[h] is not None]]]
            for at, inside in squares.items()
        },
    }


def today(roads):
    """How much longer than usual at this hour the roads take now, and how far
    off a forecast by that is for half and for four fifths of the roads."""
    more = [p['speed_kmph_typical'] / p['speed_kmph_now']
            for p in (road['properties'] for road in roads)
            if p.get('speed_kmph_now') and p['speed_kmph_now'] > 2
            and p.get('speed_kmph_typical') and p['length_m'] >= 200]
    if len(more) < 100:
        return None
    now = statistics.median(more)
    off = sorted(abs(now / m - 1) for m in more)
    return {
        'more': round(min(max(now, .8), 1.6), 3),
        'half': round(off[len(off) // 2], 3),
        'most': round(off[len(off) * 4 // 5], 3),
        'roads': len(more),
    }


def is_slow(road):
    now, usual = road.get('speed_kmph_now'), road.get('speed_kmph_typical')
    return bool(now and usual) and now <= SLOWER * usual


def write(folder, name, value):
    with open(os.path.join(folder, name), 'w') as f:
        json.dump(value, f, separators=(',', ':'), ensure_ascii=False)


def main(folder):
    os.makedirs(folder, exist_ok=True)
    found = ask('cities')
    if not found:
        sys.exit('The service does not answer; the old files stay.')
    check = published('check.json')
    if not isinstance(check, list):
        check = []
    cities = []
    for city in found['cities']:
        name = city['id']
        # It becomes the name of a file.
        if not city.get('speeds') or not name.replace('-', '').isalnum():
            continue
        time.sleep(1)
        hours = (ask(f'{name}/speeds/city') or {}).get('median_kmph_by_hour')
        # Where no bus runs in the night, the road is as free as it gets.
        if hours and len(hours) == 24 and sum(map(bool, hours)) >= 16:
            hours = [h or max(filter(None, hours)) for h in hours]
        else:
            print(name, 'has no usual speeds')
            continue
        cities.append({'id': name, 'bbox': city['bbox'], 'hours': hours})
        west, south, east, north = city['bbox']
        if (east - west) * (north - south) <= CITY:
            usual = published(f'{name}-hours.json')
            if not usual or time.time() - usual.get('made', 0) > DAY:
                time.sleep(1)
                usual = usual_hours(name, city['bbox']) or usual
            if usual:
                write(folder, f'{name}-hours.json', usual)
                print(name, len(usual['squares']), 'squares')
        time.sleep(1)
        speeds = ask(f'{name}/speeds', sort='congested', min_buses=3,
                     max_kmph=25, limit=3000)
        if not speeds:
            continue
        updated = (speeds.get('freshness') or {}).get('source_updated')
        if not updated or time.time() - updated > OLD:
            print(name, 'has only old speeds')
            continue
        roads = [
            {
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [
                        [round(x, 5), round(y, 5)]
                        for x, y in road['geometry']['coordinates']
                    ],
                },
                'properties': {k: road['properties'].get(k) for k in KEEP},
            }
            for road in speeds['features'] if is_slow(road['properties'])
        ]
        time.sleep(1)
        busy = ask(f'{name}/speeds', sort='buses', min_buses=4, limit=1500)
        now = today((busy or {}).get('features', []))
        write(folder, f'{name}.json',
              {'updated': updated, 'today': now, 'features': roads})
        if now:
            check.append({'city': name, 'at': updated, **now})
        print(name, len(roads), 'slow roads of', len(speeds['features']),
              round((time.time() - updated) / 60), 'minutes old')
    if not cities:
        sys.exit('No city is known; the old files stay.')
    write(folder, 'index.json', {'cities': cities})
    write(folder, 'check.json',
          [c for c in check if time.time() - c['at'] < 21 * DAY])


if __name__ == '__main__':
    main(sys.argv[1])
