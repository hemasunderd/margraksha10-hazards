"""Collects the bus speeds of some Indian cities for the MargRaksha10 app.

usage: collect_traffic.py folder

They are measured by reclaim.city from the live tracking of city buses, and
licensed under CC BY 4.0. One request for each city twice an hour, here, saves
that service a request from every phone. No driver's place is told to anyone.

  index.json     the cities: where, and how fast buses go in each hour
  <city>.json    roads where buses are much slower now than usual at this hour
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

API = 'https://api.reclaim.city/traffic/v1'
AGENT = 'MargRaksha10-shared-data'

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
        write(folder, f'{name}.json', {'updated': updated, 'features': roads})
        print(name, len(roads), 'slow roads of', len(speeds['features']),
              round((time.time() - updated) / 60), 'minutes old')
    if not cities:
        sys.exit('No city is known; the old files stay.')
    write(folder, 'index.json', {'cities': cities})


if __name__ == '__main__':
    main(sys.argv[1])
