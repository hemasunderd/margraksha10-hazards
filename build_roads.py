"""Builds the roads of India from the free Overture Maps roads, which are those
of OpenStreetMap (ODbL), so that the app can find a route and draw a map with
no internet at all.

    pip install pyarrow numpy osmium
    python3 build_roads.py tags india-latest.osm.pbf tags.json
    python3 build_roads.py FOLDER PLACES_INDEX tags.json [south west north east]

Overture leaves out what OpenStreetMap knows of street lights, how smooth a
road is, where water runs over it, and what is beside it: schools, rail
crossings, speed breakers, toll plazas, toilets. The first command reads that.

PLACES_INDEX is the index.json of build_places.py: its squares are India. In
the folder come a file for each square of half a degree, main.bin with the
larger roads of all India for the way between them, and index.json to tell
what changed. GitHub does this each month: this file is also in the public
repository margraksha10-hazards.

A file is gzip of: the letters MR1 and a line feed; the names, each with a
line feed, and an empty line; then numbers of 7 bits a byte, low bits first.
First the number of roads. For each: what it is (see KINDS and the flags), the
number of its name, how many points it has, and how much further north and east
each is than the one before (x 100000; the first after the last of the road
before). A signed number n is written 2n, or -2n - 1. Roads meet only at their
ends. At the end the turns that are forbidden: how many, and for each the road
and the next road, both x 2, + 1 if driven from its last point to its first.
After that a 1 says that ROUGH, UNLIT and FORD were looked up. Then how many
roads have a speed limit, and for each how many roads further on it is than the
one before, and its km/h. Last how many SPOTS there are, and for each what it is
and how much further north and east than the one before. Then the STOPS in the
same way: older apps stop reading before them. main.bin has neither.
"""

import collections
import concurrent.futures
import functools
import gzip
import hashlib
import json
import math
import multiprocessing
import os
import pickle
import re
import shutil
import sys
import tempfile

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.fs as fs
import pyarrow.parquet as pq

KINDS = ['motorway', 'trunk', 'primary', 'secondary', 'tertiary',
         'unclassified', 'residential', 'living_street', 'service']
KIND = {k: i for i, k in enumerate(KINDS)}
MAIN = 3  # The last kind in main.bin.
LINK, ONEWAY, PRIVATE, UNPAVED, ROUND = 16, 32, 64, 128, 256
ROUGH, UNLIT, FORD, WORKS = 512, 1024, 2048, 4096
SPEED = 16  # In a program, not in a file: the speed limit is in the bits above.
SPOTS = ['speed breaker', 'railway crossing', 'school', 'hospital', 'ford']
STOPS = ['toll booth', 'speed camera', 'toilets', 'drinking water',
         'charging station', 'rest area', 'viewpoint']
COLUMNS = ['id', 'names', 'class', 'subclass', 'connectors', 'road_surface',
           'access_restrictions', 'prohibited_transitions', 'routes', 'speed_limits',
           'road_flags', 'geometry']
DRIVES = {'car', 'motor_vehicle', 'vehicle'}
SIDE = 50000  # Half a degree.


def bucket():
    return fs.S3FileSystem(anonymous=True, region='us-west-2',
                           proxy_options=os.environ.get('HTTPS_PROXY') or None)


@functools.lru_cache(16)
def parquet(path):
    return pq.ParquetFile(bucket().open_input_file(path))


def read_tags(source, target):
    """What is special about the ways of OpenStreetMap, by their number, and
    the SPOTS."""
    import osmium

    def points(only):
        return osmium.FileProcessor(source, osmium.osm.NODE).with_filter(only)

    def place(node):
        return round(node.lat * 1e5), round(node.lon * 1e5)

    found = {}
    for way in osmium.FileProcessor(source, osmium.osm.WAY).with_filter(
            osmium.filter.KeyFilter('highway')):
        tag = way.tags.get
        what = ((ROUGH if re.search('bad|horrible|impassable', tag('smoothness', ''))
                 or tag('surface') in ('ground', 'earth', 'mud', 'sand') else 0)
                | (UNLIT if tag('lit') == 'no' else 0)
                | (FORD if tag('ford') in ('yes', 'stream') else 0))
        if what:
            found[way.id] = what
    beside = SPOTS + STOPS

    def kind(tag):
        what = ('speed breaker' if tag('traffic_calming') in ('bump', 'hump', 'table')
                else 'railway crossing' if tag('railway') == 'level_crossing'
                else 'ford' if tag('ford') == 'yes'
                else 'toll booth' if tag('barrier') == 'toll_booth'
                else 'speed camera' if tag('highway') == 'speed_camera'
                else 'rest area' if tag('highway') in ('rest_area', 'services')
                else 'viewpoint' if tag('tourism') == 'viewpoint'
                else (tag('amenity') or '').replace('_', ' '))
        return None if what not in beside or tag('access') in ('private', 'no') else what

    grounds = {}  # Of schools and the like: a corner of each, and what it is.
    for way in osmium.FileProcessor(source, osmium.osm.WAY).with_filter(
            osmium.filter.KeyFilter('amenity', 'highway', 'tourism', 'barrier')):
        what = kind(way.tags.get)
        if what and what != 'ford':
            grounds[way.nodes[0].ref] = what
    spots = []
    for node in points(osmium.filter.KeyFilter(
            'traffic_calming', 'railway', 'amenity', 'ford', 'barrier', 'highway',
            'tourism')):
        what = kind(node.tags.get)
        if what:
            spots.append((what, *place(node)))
    if grounds:
        for node in points(osmium.filter.IdFilter(grounds)):
            spots.append((grounds[node.id], *place(node)))
    print(len(found), 'ways with more to say,', len(spots), 'spots')
    print(collections.Counter(s[0] for s in spots))

    def of(kinds):
        return [(kinds.index(s[0]), *s[1:]) for s in spots if s[0] in kinds]

    with open(target, 'w') as file:
        json.dump({'ways': found, 'spots': of(SPOTS), 'stops': of(STOPS)}, file)


def way_of(sources):
    """The number in "w123@4"."""
    for s in sources or []:
        number = re.match(r'w(\d+)', s['record_id'] or '')
        if s['dataset'] == 'OpenStreetMap' and number:
            return number[1]


def square(lat, lng):
    return f'{lat // SIDE / 2}_{lng // SIDE / 2}'


def latin(names):
    name = (names or {}).get('primary') or ''
    if name and not re.search('[A-Za-z0-9]', name):
        name = dict(names.get('common') or []).get('en') or ''
    return re.sub(r'\s+', ' ', name).strip()[:50]


def label(names, routes, kind):
    """"NH 44" is on the signs of a highway; its name rarely is."""
    if kind <= 1:
        for r in routes or []:
            number = re.fullmatch(r'(?:NH)?\s*(\d+[A-Z]*)', r['ref'] or '')
            if r['network'] == 'IN:NH' and number:
                return 'NH ' + number[1]
    return latin(names)


def covers(rule, at):
    return rule['between'] is None or rule['between'][0] <= at <= rule['between'][1]


def access(rules, at):
    """Whether a car may go forward and back, and whether it is private."""
    forward = back = True
    private = False
    for r in rules or []:
        w = r['when'] or {}
        if not covers(r, at) or w.get('during') or w.get('vehicle'):
            continue
        mode = set(w.get('mode') or [])
        if mode and not mode & DRIVES:
            continue
        may = r['access_type'] != 'denied'
        if may and (w.get('recognized') or w.get('using')):
            private = True
        if w.get('using') and not may:
            continue
        if w.get('heading') != 'backward':
            forward = may
        if w.get('heading') != 'forward':
            back = may
    return forward, back, private


def limit(rules, at):
    """The speed limit for cars, in km/h; 0 if not known."""
    for r in rules or []:
        w, most = r['when'] or {}, r['max_speed']
        if (most and most['unit'] == 'km/h' and 10 <= most['value'] <= 140
                and covers(r, at) and not any(
                    w.get(k) for k in ('during', 'using', 'vehicle', 'heading'))
                and (not w.get('mode') or set(w['mode']) & DRIVES)):
            return most['value']
    return 0


def points(wkb):
    """Points x 100000 as (lat, lng), and how far along each is, 0 to 1."""
    little = '<' if wkb[0] == 1 else '>'
    if int.from_bytes(wkb[1:5], 'little' if wkb[0] == 1 else 'big') != 2:
        return None, None
    xy = np.frombuffer(wkb, little + 'f8', offset=9).reshape(-1, 2)
    step = np.hypot(np.diff(xy[:, 0]) * math.cos(math.radians(xy[0, 1])),
                    np.diff(xy[:, 1]))
    along = np.concatenate([[0], np.cumsum(step)])
    if along[-1] == 0:
        return None, None
    return np.rint(xy[:, ::-1] * 1e5).astype(np.int64), along / along[-1]


def read(job):
    """Splits the roads of one part where they meet others."""
    path, group, folder, number, area = job
    squares, wanted, tags = SQUARES, WANTED, TAGS
    table = parquet(path).read_row_group(
        group, columns=COLUMNS + ['subtype', 'bbox', 'sources'])
    low = [pc.struct_field(table['bbox'], n).to_numpy() for n in ('ymin', 'xmin')]
    keep = (pc.is_in(table['class'], pa.array(list(KIND))).to_numpy()
            & pc.equal(table['subtype'], 'road').to_numpy()
            & (low[0] >= area[0]) & (low[1] >= area[1])
            & (low[0] < area[2]) & (low[1] < area[3]))
    subclass = pc.is_in(table['subclass'], pa.array(['driveway', 'parking_aisle']))
    # Overture adds links from others between streets of OpenStreetMap. Nobody
    # checked them, and some cross open land or walls.
    mapped = np.array([any(s['dataset'] == 'OpenStreetMap' for s in of or [])
                       for of in table['sources'].to_pylist()], dtype=bool)
    table = table.filter(pa.array(keep & mapped & ~subclass.to_numpy()))
    roads = collections.defaultdict(list)
    ends = collections.defaultdict(list)
    turns, onward = [], {}
    columns = [table[c].to_pylist() for c in COLUMNS + ['sources']]
    for (ident, names, kind, sub, meets, surface, rules, bans, routes, limits,
         flags, wkb, sources) in zip(*columns):
        line, along = points(wkb)
        if line is None:
            continue
        kind = KIND[kind]
        name = label(names, routes, kind)
        more = tags.get(way_of(sources), 0)
        at = sorted({(int(np.abs(along - c['at']).argmin()), c['connector_id'])
                     for c in meets or []})
        cuts = sorted({0, len(line) - 1, *(i for i, _ in at)})
        for a, b in zip(cuts, cuts[1:]):
            part = line[a:b + 1]
            part = part[np.concatenate(
                [[True], (np.diff(part, axis=0) != 0).any(axis=1)])]
            if len(part) < 2:
                continue
            middle = (along[a] + along[b]) / 2
            forward, back, private = access(rules, middle)
            if not forward and not back:
                continue
            if not forward:
                part = part[::-1]
            what = kind | more
            if sub == 'link':
                what |= LINK
            if forward != back:
                what |= ONEWAY
                if (part[0] == part[-1]).all() or (line[0] == line[-1]).all():
                    what |= ROUND
            if private:
                what |= PRIVATE
            if any(covers(s, middle) and s['value'] in ('unpaved', 'gravel', 'dirt')
                   for s in surface or []):
                what |= UNPAVED
            if any(covers(f, middle) and 'is_under_construction' in (f['values'] or [])
                   for f in flags or []):
                what |= WORKS
            what |= limit(limits, middle) << SPEED
            first, last = tuple(part[0].tolist()), tuple(part[-1].tolist())
            home = square(*first)
            if home in squares:
                roads[home].append((what, name, part.astype(np.int32).tobytes()))
            for end in (first, last):
                ends[square(*end)].append((*end, what))
        spots = {c: i for i, c in at}
        # Where a forbidden turn starts, and which road it would lead to.
        for ban in bans or []:
            if not is_simple(ban):
                continue
            step, heading = ban['sequence'][0], ban['when'].get('heading')
            i = spots.get(step['connector_id'])
            if i is None:
                continue
            for way, before in (('forward', i - 1), ('backward', i + 1)):
                if heading in (None, way) and 0 <= before < len(line):
                    via = tuple(line[i].tolist())
                    turns.append((via, tuple(line[before].tolist()),
                                  step['connector_id'], step['segment_id'],
                                  ban['final_heading']))
        if ident in wanted:
            for i, c in at:
                for way, after in (('forward', i + 1), ('backward', i - 1)):
                    if 0 <= after < len(line):
                        onward[c, ident, way] = tuple(line[after].tolist())
    with open(os.path.join(folder, f'{number}.part'), 'wb') as file:
        pickle.dump((dict(roads), dict(ends), turns, onward), file, 4)
    return sum(map(len, roads.values()))


def is_simple(ban):
    """Always, for cars, and straight from one road to the next."""
    w = ban['when'] = ban['when'] or {}
    return (len(ban['sequence']) == 1
            and not any(w.get(k) for k in ('during', 'using', 'vehicle'))
            and (not w.get('mode') or bool(set(w['mode']) & DRIVES)))


def targets(job):
    """The roads that forbidden turns lead to."""
    table = parquet(job[0]).read_row_group(
        job[1], columns=['prohibited_transitions'])
    column = table['prohibited_transitions']
    return {ban['sequence'][0]['segment_id']
            for bans in column.drop_null().to_pylist() for ban in bans
            if is_simple(ban)}


# ---- One square ----

def join(roads, count):
    """Makes one road of two that meet where no other does."""
    roads = [[what, name, np.frombuffer(line, np.int32).reshape(-1, 2)]
             for what, name, line in roads]
    at = collections.defaultdict(list)
    for n, (_, _, line) in enumerate(roads):
        at[tuple(line[0].tolist())].append(n)
        at[tuple(line[-1].tolist())].append(n)
    into = list(range(len(roads)))

    def find(n):
        while into[n] != n:
            into[n] = into[into[n]]
            n = into[n]
        return n

    for spot, two in at.items():
        if len(two) != 2 or count.get(spot) != 2:
            continue
        a, b = find(two[0]), find(two[1])
        if a == b or roads[a][:2] != roads[b][:2]:
            continue
        one, other = roads[a][2], roads[b][2]
        if tuple(one[-1].tolist()) != spot:
            one, other, a, b = other, one, b, a
        starts = tuple(other[0].tolist()) == spot
        if tuple(one[-1].tolist()) != spot:  # Both start here.
            if roads[a][0] & ONEWAY:
                continue
            one = one[::-1]
        elif not starts:  # Both end here.
            if roads[a][0] & ONEWAY:
                continue
            other = other[::-1]
        roads[a][2] = np.concatenate([one, other[1:]])
        into[b] = a
        roads[b][2] = None
    roads = [r for r in roads if r[2] is not None]
    round_ones(roads)
    return roads


def round_ones(roads):
    """Marks roundabouts, which are in pieces: small rings, about as round as
    a circle, of one-way roads that keep bending right."""
    out = collections.defaultdict(list)
    for n, (what, _, line) in enumerate(roads):
        if what & ONEWAY and len(line) > 1:
            out[tuple(line[0].tolist())].append(n)
    size = [1.106, 1.113 * math.cos(math.radians(roads[0][2][0, 0] / 1e5))]

    def way(a, b):
        return math.atan2((b[1] - a[1]) * size[1], (b[0] - a[0]) * size[0])

    for n, (what, _, line) in enumerate(roads):
        if not what & ONEWAY or what & ROUND:
            continue
        ring, seen = [n], set()
        start = tuple(line[0].tolist())
        far = 0
        while ring:
            last = roads[ring[-1]][2]
            far += np.hypot(*(np.diff(last, axis=0) * size).T).sum()
            if far > 320 or len(ring) > 16:
                ring = []
                break
            spot = tuple(last[-1].tolist())
            if spot == start:
                break
            seen.add(spot)
            ahead = way(last[-2], last[-1])
            # Inwards, as far right as it goes.
            turns = [((way(*roads[m][2][:2]) - ahead + 3 * math.pi)
                      % (2 * math.pi) - math.pi, m) for m in out[spot]]
            turns = [t for t in turns if -.5 < t[0] < 2]
            if not turns or tuple(roads[max(turns)[1]][2][-1].tolist()) in seen:
                ring = []
                break
            ring.append(max(turns)[1])
        if not ring or far < 25:
            continue
        xy = np.concatenate([roads[m][2][:-1] for m in ring])
        xy = (xy - xy[0]) * size
        area = (np.roll(xy[:, 1], -1) @ xy[:, 0] - np.roll(xy[:, 0], -1) @ xy[:, 1]) / 2
        # Clockwise, as India drives on the left.
        if area > 0 and 4 * math.pi * area / far ** 2 > .8:
            for m in ring:
                roads[m][0] |= ROUND


def simplify(line, most=3.0):
    """Leaves out points less than so many metres beside the line."""
    if len(line) < 3:
        return line
    xy = (line - line[0]) * np.array(
        [1.106, 1.113 * math.cos(math.radians(line[0, 0] / 1e5))])
    keep = np.zeros(len(line), bool)
    keep[[0, -1]] = True
    todo = [(0, len(line) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        d, p = xy[b] - xy[a], xy[a + 1:b] - xy[a]
        size = d @ d
        t = np.clip(p @ d / size, 0, 1) if size else np.zeros(len(p))
        off = np.hypot(*(p - t[:, None] * d).T)
        i = int(off.argmax())
        if off[i] > most:
            keep[a + 1 + i] = True
            todo += [(a, a + 1 + i), (a + 1 + i, b)]
    return line[keep]


def pack(roads, turns, spots=(), stops=()):
    """The bytes of a file, see above."""
    roads.sort(key=lambda r: (r[2][0, 0] // 1000, r[2][0, 1] // 1000, r[0]))
    # The way a road is left or entered by, before points are left out.
    way = {}
    for n, (what, _, line) in enumerate(roads):
        a, b = map(tuple, (line[:2].tolist()))
        way[a, b] = n * 2
        b, a = map(tuple, (line[-2:].tolist()))
        way[a, b] = n * 2 + 1
    # Into the crossing on a road is out of it the other way.
    bans = sorted({(way[via, before] ^ 1, way[via, after])
                   for via, before, after in turns
                   if (via, before) in way and (via, after) in way})
    names = {}
    numbers = [len(roads)]
    last = np.zeros(2, np.int64)
    for what, name, line in roads:
        line = simplify(line)
        steps = np.diff(np.concatenate([[last], line]), axis=0)
        last = line[-1].astype(np.int64)
        numbers += [what & 0xFFFF, names.setdefault(name, len(names)), len(line)]
        numbers += np.where(steps < 0, -2 * steps - 1, 2 * steps).ravel().tolist()
    numbers.append(len(bans))
    for ban in bans:
        numbers += ban
    numbers.append(1)
    limits = [(n, r[0] >> SPEED) for n, r in enumerate(roads) if r[0] >> SPEED]
    numbers.append(len(limits))
    before = 0
    for n, most in limits:
        numbers += [n - before, most]
        before = n
    for some in (spots, stops):
        numbers.append(len(some))
        last = (0, 0)
        for kind, *spot in sorted(some, key=lambda s: (s[1], s[2], s[0])):
            numbers.append(kind)
            numbers += [-2 * (a - b) - 1 if a < b else 2 * (a - b)
                        for a, b in zip(spot, last)]
            last = spot
    out = bytearray('MR1\n'.encode())
    # An empty line ends the names, so no name is a full stop.
    out += ''.join((n or '.') + '\n' for n in names).encode() + b'\n'
    for n in numbers:
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        out.append(n)
    return bytes(out)


def write(folder, name, data, roads):
    packed = gzip.compress(data, 9, mtime=0)
    with open(os.path.join(folder, name + '.bin'), 'wb') as file:
        file.write(packed)
    return [hashlib.sha256(data).hexdigest()[:12], len(packed), roads]


def one_square(job):
    """Writes one square, and returns its larger roads."""
    out, name, folder, spots, stops = job
    with open(os.path.join(folder, name + '.square'), 'rb') as file:
        roads, ends, turns = [], [], []
        while True:
            try:
                some = pickle.load(file)
            except EOFError:
                break
            for to, more in zip((roads, ends, turns), some):
                to += more
    if not roads:
        return name, None, [], [], []
    larger = [r for r in roads if r[0] & 15 <= MAIN]
    count = collections.Counter(e[:2] for e in ends)
    joined = join(roads, count)
    entry = write(out, name, pack(joined, turns, spots, stops), len(joined))
    return name, entry, larger, [e[:2] for e in ends if e[2] & 15 <= MAIN], turns


def main():
    out, places, tags = sys.argv[1:4]
    with open(tags) as file:
        special = json.load(file)
    tags = special['ways']
    # Before the long work, not after it.
    if len(sys.argv) < 5 and min(
            len(tags), len(special['spots']), len(special['stops'])) < 5_000:
        sys.exit('Too few tags found')
    spots, stops = collections.defaultdict(list), collections.defaultdict(list)
    for to, some in ((spots, special['spots']), (stops, special['stops'])):
        for spot in some:
            to[square(*spot[1:])].append(spot)
    area = [float(x) for x in sys.argv[4:8]] or [6, 68, 37.5, 97.5]
    with open(places) as file:
        known = {tuple(int(float(x) * 2) for x in n.split('_'))
                 for n in json.load(file) if '_' in n}
    # And those without a place, such as desert, but with India around them.
    squares = {f'{y / 2}_{x / 2}' for y in range(12, 76) for x in range(136, 196)
               if sum((y + i, x + j) in known
                      for i in (-1, 0, 1) for j in (-1, 0, 1)) >= 4
               or (y, x) in known}
    os.makedirs(out, exist_ok=True)
    s3 = bucket()
    releases = s3.get_file_info(fs.FileSelector('overturemaps-us-west-2/release'))
    latest = max(f.path for f in releases if re.search(r'/\d{4}-[\d.-]+$', f.path))
    print(latest, len(squares), 'squares', flush=True)
    files = [f.path for f in s3.get_file_info(fs.FileSelector(
        f'{latest}/theme=transportation/type=segment/')) if f.size]

    def groups(path):
        meta = pq.ParquetFile(s3.open_input_file(path)).metadata
        at = {meta.schema.column(i).path: i for i in range(meta.num_columns)}
        for g in range(meta.num_row_groups):
            def of(name):
                return meta.row_group(g).column(at['bbox.' + name]).statistics
            if (of('ymax').max >= area[0] and of('xmax').max >= area[1]
                    and of('ymin').min < area[2] and of('xmin').min < area[3]):
                yield path, g

    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        parts = [g for gs in pool.map(lambda p: list(groups(p)), files) for g in gs]
    folder = tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(out)))
    # Not a copy of this process: its connections cannot be shared.
    context = multiprocessing.get_context('spawn')
    try:
        # Mostly waiting for the network.
        with context.Pool(os.cpu_count() * 3) as pool:
            wanted = set().union(*pool.imap_unordered(targets, parts, 8))
            print(len(parts), 'parts,', len(wanted), 'forbidden turns', flush=True)
        share = os.path.join(folder, 'share')
        with open(share, 'wb') as file:
            pickle.dump((squares, wanted, tags), file)
        with context.Pool(os.cpu_count(), begin, (share,)) as pool:
            jobs = [(*p, folder, n, area) for n, p in enumerate(parts)]
            total = 0
            for i, n in enumerate(pool.imap_unordered(read, jobs, 4)):
                total += n
                if i % 100 == 0:
                    print(i, total, flush=True)
        onward, turns = {}, []
        # From parts to squares.
        for n in range(len(parts)):
            path = os.path.join(folder, f'{n}.part')
            with open(path, 'rb') as file:
                roads, ends, some, more = pickle.load(file)
            os.remove(path)
            turns += some
            onward.update(more)
            for name in squares & {*roads, *ends}:
                with open(os.path.join(folder, name + '.square'), 'ab') as file:
                    pickle.dump((roads.get(name, []), ends.get(name, []), []), file, 4)
        by = collections.defaultdict(list)
        for via, before, meeting, road, heading in turns:
            after = onward.get((meeting, road, heading))
            if after:
                by[square(*via)].append((via, before, after))
        for name, some in by.items():
            path = os.path.join(folder, name + '.square')
            if os.path.exists(path):
                with open(path, 'ab') as file:
                    pickle.dump(([], [], some), file, 4)
        names = sorted(f[:-7] for f in os.listdir(folder) if f.endswith('.square'))
        index, large, large_ends, bans = {}, [], [], []
        with context.Pool(os.cpu_count()) as pool:
            for name, entry, roads, ends, turns in pool.imap_unordered(
                    one_square,
                    [(out, n, folder, spots[n], stops[n]) for n in names]):
                if entry:
                    index[name] = entry
                large += roads
                large_ends += ends
                bans += turns
        joined = join(large, collections.Counter(large_ends))
        index['main'] = write(out, 'main', pack(joined, bans), len(joined))
    finally:
        shutil.rmtree(folder)
    roads = sum(e[2] for e in index.values())
    print(len(index), 'files,', roads, 'roads,',
          sum(e[1] for e in index.values()), 'bytes, main', index['main'])
    # Far too few: better the list of last month than half a list.
    if len(sys.argv) < 5 and roads < 5_000_000:
        sys.exit('Too few roads found')
    with open(os.path.join(out, 'index.json'), 'w') as file:
        json.dump(dict(sorted(index.items())), file, separators=(',', ':'))


def begin(share):
    global SQUARES, WANTED, TAGS
    with open(share, 'rb') as file:
        SQUARES, WANTED, TAGS = pickle.load(file)


if __name__ == '__main__':
    if sys.argv[1] == 'tags':
        read_tags(*sys.argv[2:4])
    else:
        main()
