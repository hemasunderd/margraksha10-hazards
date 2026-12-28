"""Builds lists of places in India from the free Overture Maps places.

Without a folder: what comes with the app, in assets/places. A file for each
city marked as such, one with the landmarks of all India, and the list of
cities.

With a folder: all of India, in squares of half a degree, for the app to
download, with index.json to tell what changed. GitHub does this each month:
this file is also in the public repository margraksha10-hazards.

    pip install pyarrow
    python3 build_places.py [folder]

Columns of the places: latitude and longitude (x 100000), name, kind, address, other names
(separated by ;), 1 if well confirmed, and for landmarks what to call them.
"""

import collections
import concurrent.futures
import gzip
import hashlib
import json
import os
import re
import sys

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.fs as fs
import pyarrow.parquet as pq

WEST, SOUTH, EAST, NORTH = 68, 6, 97.5, 37.5
TILES = len(sys.argv) > 1
OUT = sys.argv[1] if TILES else os.path.join(
    os.path.dirname(__file__), '..', 'assets', 'places')

# Latitude, longitude, radius in km, least confidence, other names. The more
# places are left out, the smaller the app.
CITIES = {
    'Hyderabad': (17.45, 78.50, 60, .5, 'Secunderabad'),
    'Warangal': (17.98, 79.57, 25, .5, 'Hanamkonda'),
    'Karimnagar': (18.44, 79.13, 25, .5, ''),
    'Nizamabad': (18.67, 78.10, 25, .5, ''),
    'Khammam': (17.25, 80.15, 25, .5, ''),
    'Vijayawada': (16.51, 80.64, 25, .5, 'Bezawada'),
    'Guntur': (16.30, 80.44, 25, .5, ''),
    'Visakhapatnam': (17.72, 83.27, 25, .5, 'Vizag'),
    'Rajahmundry': (17.00, 81.80, 25, .5, 'Rajamahendravaram'),
    'Kakinada': (16.96, 82.24, 25, .5, ''),
    'Nellore': (14.44, 79.99, 25, .5, ''),
    'Tirupati': (13.63, 79.42, 25, .5, 'Tirumala'),
    'Kurnool': (15.83, 78.04, 25, .5, ''),
    'Anantapur': (14.68, 77.60, 25, .5, 'Anantapuramu'),
    'Bengaluru': (12.97, 77.59, 35, .8, 'Bangalore'),
    'Chennai': (13.05, 80.22, 35, .8, 'Madras'),
    'Mumbai': (19.10, 72.90, 35, .8, 'Bombay,Thane,Navi Mumbai'),
    'Pune': (18.53, 73.85, 35, .8, 'Poona'),
    'Delhi': (28.60, 77.20, 35, .8, 'Noida,Gurugram,Gurgaon,Ghaziabad'),
    'Kolkata': (22.57, 88.37, 35, .8, 'Calcutta,Howrah'),
    'Ahmedabad': (23.03, 72.57, 25, .7, 'Gandhinagar'),
    'Mysuru': (12.30, 76.64, 20, .7, 'Mysore'),
    'Mangaluru': (12.90, 74.86, 20, .7, 'Mangalore'),
    'Hubballi': (15.40, 75.08, 20, .7, 'Hubli,Dharwad'),
    'Kochi': (9.98, 76.29, 20, .7, 'Cochin,Ernakulam'),
    'Thiruvananthapuram': (8.51, 76.95, 20, .7, 'Trivandrum'),
    'Coimbatore': (11.01, 76.97, 20, .7, ''),
    'Madurai': (9.93, 78.12, 20, .7, ''),
    'Tiruchirappalli': (10.80, 78.69, 20, .7, 'Trichy'),
    'Goa': (15.45, 73.92, 40, .7, 'Panaji,Panjim,Margao'),
    'Nagpur': (21.15, 79.09, 20, .7, ''),
    'Nashik': (20.00, 73.78, 20, .7, 'Nasik'),
    'Aurangabad': (19.88, 75.33, 20, .7, 'Chhatrapati Sambhajinagar'),
    'Solapur': (17.66, 75.91, 20, .7, 'Sholapur'),
    'Surat': (21.19, 72.83, 20, .7, ''),
    'Vadodara': (22.31, 73.18, 20, .7, 'Baroda'),
    'Indore': (22.72, 75.86, 20, .7, ''),
    'Bhopal': (23.24, 77.42, 20, .7, ''),
    'Jaipur': (26.90, 75.80, 20, .7, ''),
    'Lucknow': (26.85, 80.95, 20, .7, ''),
    'Kanpur': (26.45, 80.33, 20, .7, 'Cawnpore'),
    'Varanasi': (25.32, 82.98, 20, .7, 'Banaras,Benares,Kashi'),
    'Patna': (25.60, 85.14, 20, .7, ''),
    'Ranchi': (23.36, 85.32, 20, .7, ''),
    'Raipur': (21.24, 81.65, 20, .7, ''),
    'Bhubaneswar': (20.29, 85.82, 20, .7, 'Bhubaneshwar'),
    'Guwahati': (26.15, 91.75, 20, .7, 'Gauhati'),
    'Chandigarh': (30.72, 76.78, 20, .7, 'Mohali,Panchkula'),
}

# The kinds are often wrong, so the name has to fit too.
LANDMARKS = {
    'government_office': (
        'government office', .78,
        r'\b(complex|corporation|authority|national institute|laborator|'
        r'municipal|collector|passport|secretariat|commissionerate)'),
    'stadium_arena': ('stadium', .75, r'\b(stadium|sports complex)\b'),
    'college_university': (
        'college', .88,
        r'\b(university|college of engineering|engineering college|'
        r'medical college|institute of technology)\b'),
    'hospital': ('hospital', .94, r'\bhospitals?$'),
    'police_station': ('police station', .8, r'\bpolice station$'),
    'shopping_mall': ('mall', .8, r'\bmall$'),
    'movie_theater': (
        'cinema', .7, r'\b(theat(re|er)|cinemas?|multiplex|imax|70mm)\b'),
    'train_station': ('railway station', .7, r'(?<!metro )\brailway station$'),
    'lake': ('lake', .7, r'\b(lake|cheruvu|sagar)$'),
    'hindu_place_of_worship': (
        'temple', .9, r'\b(temple|mandir|devasthanam)$'),
    'christian_place_of_worship': ('church', .95, r'\b(church|cathedral)$'),
    'muslim_place_of_worship': ('mosque', .9, r'\b(masjid|mosque|dargah)\b'),
    'museum': ('museum', .8, r'\bmuseum$'),
    'park': ('park', .9, r'\b(park|gardens?)$'),
    'monument': ('monument', .8, r'\b(fort|tomb|memorial|tower)$'),
    'public_transit_facility_or_service': (
        'bus station', .75, r'\bbus (station|depot)$'),
}
NOT_LANDMARK = re.compile(
    r'\b(metro|dr|agency|dealer|overseas|consult|academy|coaching|branch|gate|'
    r'service|quarters|hostel)\b|\d{3}', re.I)
CITY = re.compile(
    r'[\s,(-]+(haydrabad|telangana|andhra pradesh|india|' + '|'.join(
        n.lower() for city, c in CITIES.items()
        for n in [city, *c[4].split(',')] if n) + r')\W*$', re.I)
# Told by its name to be in one of the cities: "Marina Beach Chennai".
IN_CITY = [
    (re.compile(r'\b(' + '|'.join(
        n.lower() for n in [city, *c[4].split(',')] if n) + r')\W*$', re.I),
     c[0], c[1])
    for city, c in CITIES.items()
]
SMALL = {'of', 'and', 'the', 'for', 'in', 'limited', 'ltd', 'pvt', 'private'}
INSTITUTIONS = {
    'government_office', 'college_university', 'research_institute',
    'corporate_or_business_office', 'manufacturer', 'hospital',
}


def clean(text):
    return re.sub(r'\s+', ' ', text or '').strip(' ,.-|')


def read():
    s3 = fs.S3FileSystem(anonymous=True, region='us-west-2',
                         proxy_options=os.environ.get('HTTPS_PROXY') or None)
    releases = s3.get_file_info(fs.FileSelector('overturemaps-us-west-2/release'))
    latest = max(f.path for f in releases if re.search(r'/\d{4}-[\d.-]+$', f.path))
    print(latest)
    base = f'{latest}/theme=places/type=place/'
    files = [f.path for f in s3.get_file_info(fs.FileSelector(base)) if f.size]

    def groups(path):
        meta = pq.ParquetFile(s3.open_input_file(path)).metadata
        at = {meta.schema.column(i).path: i for i in range(meta.num_columns)}
        for g in range(meta.num_row_groups):
            def of(name):
                return meta.row_group(g).column(at['bbox.' + name]).statistics
            if (of('xmin').min <= EAST and of('xmax').max >= WEST
                    and of('ymin').min <= NORTH and of('ymax').max >= SOUTH):
                yield path, g

    def rows(group):
        table = pq.ParquetFile(s3.open_input_file(group[0])).read_row_group(
            group[1], columns=['names', 'basic_category', 'confidence', 'bbox',
                               'addresses', 'sources', 'operating_status'])
        lng = pc.struct_field(table['bbox'], 'xmin').to_numpy()
        lat = pc.struct_field(table['bbox'], 'ymin').to_numpy()
        sure = table['confidence'].to_numpy()
        keep = (sure >= .7) & pc.is_in(
            table['basic_category'], pa.array(list(LANDMARKS))
        ).to_numpy().astype(bool)
        if TILES:
            keep |= ((sure >= .5) & (lng >= WEST) & (lng < EAST)
                     & (lat >= SOUTH) & (lat < NORTH))
        for y, x, km, least, _ in CITIES.values():
            keep |= (sure >= least) & (away(lat, lng, y, x) <= km)
        return table.filter(pa.array(keep)).to_pylist()

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        found = [g for gs in pool.map(lambda p: list(groups(p)), files)
                 for g in gs]
        for some in pool.map(rows, found):
            yield from some


def away(lat, lng, y, x):
    return np.hypot((lng - x) * 111.3 * np.cos(np.radians(y)),
                    (lat - y) * 110.6)


def row(r):
    lat, lng = r['bbox']['ymin'], r['bbox']['xmin']
    sure = r['confidence']
    country = ((r['addresses'] or [{}])[0] or {}).get('country')
    if (country != 'IN' or r['operating_status'] == 'permanently_closed'
            # Its licence asks for more than the others.
            or any(s['dataset'] == 'Foursquare' for s in r['sources'])):
        return None
    name = clean(clean((r['names'] or {}).get('primary')).split('|')[0])[:60]
    if len(re.findall('[A-Za-z]', name)) < 3:
        return None
    # Its pin is wrong. But a Bank of Baroda can be anywhere.
    if (not re.search(r'\bof \w+\W*$', name) and len(name.split()) > 1
            and any(fits.search(name)
                    and away(lat, lng, y, x) > 150
                    for fits, y, x in IN_CITY)):
        return None
    kind = r['basic_category'] or ''
    address = clean(((r['addresses'] or [{}])[0] or {}).get('freeform'))[:60]

    short = name
    while CITY.search(short):
        short = clean(CITY.sub('', short))
    others = [short] if short != name and len(short.split()) > 1 else []
    words = [w for w in re.findall('[A-Za-z]+', short) if w.lower() not in SMALL]
    if kind in INSTITUTIONS and 3 <= len(words) <= 6 and sure >= .7:
        initials = ''.join(w[0] for w in words).upper()
        others.append(initials)
        if re.search(r'\b(limited|ltd)\b', short, re.I):
            others.append(initials + 'L')

    spoken = ''
    if kind in LANDMARKS:
        what, least, fits = LANDMARKS[kind]
        if (sure >= least and len(short) <= 45
                and re.search(fits, short, re.I)
                and not NOT_LANDMARK.search(short)):
            spoken = what
    return (round(lat * 1e5), round(lng * 1e5), name, kind, address,
            ';'.join(others), '1' if sure >= .7 else '', spoken)


def square(x):
    return f'{x[0] // 50000 / 2}_{x[1] // 50000 / 2}'


def write(name, rows):
    rows = sorted(rows, key=lambda x: (x[0] // 2000, x[1] // 2000, x[3], x[2]))
    text = ''.join('\t'.join(map(str, r)) + '\n' for r in rows).encode()
    packed = gzip.compress(text, 9, mtime=0)
    with open(os.path.join(OUT, name + '.bin'), 'wb') as file:
        file.write(packed)
    return [hashlib.sha256(text).hexdigest()[:12], len(packed), len(rows)]


def main():
    cities = collections.defaultdict(set)
    landmarks = set()
    squares = collections.defaultdict(set)
    for r in read():
        x = row(r)
        if x is None:
            continue
        if x[7]:
            landmarks.add(x)
        if TILES:
            if r['confidence'] >= .5:
                squares[square(x)].add(x)
            continue
        for city, (lat, lng, km, least, _) in CITIES.items():
            if (r['confidence'] >= least
                    and away(x[0] / 1e5, x[1] / 1e5, lat, lng) <= km):
                cities[city].add(x)
    if TILES:
        # Far too few: better the list of last month than half a list.
        if sum(map(len, squares.values())) < 2_000_000 or len(landmarks) < 15000:
            sys.exit('Too few places found')
        index = {name: write(name, rows)
                 for name, rows in [*sorted(squares.items()),
                                    ('india', landmarks)]}
        with open(os.path.join(OUT, 'index.json'), 'w') as file:
            json.dump(index, file, separators=(',', ':'))
        print(len(index), 'files,', sum(i[2] for i in index.values()),
              'places,', sum(i[1] for i in index.values()), 'bytes')
        return
    for city in CITIES:
        print(city, *write(city.lower(), cities[city]))
    print('india', *write('india', landmarks))
    with open(os.path.join(OUT, 'cities.tsv'), 'w') as file:
        for city, (lat, lng, km, _, others) in CITIES.items():
            file.write(f'{city}\t{lat}\t{lng}\t{km}\t{others}\n')


main()
