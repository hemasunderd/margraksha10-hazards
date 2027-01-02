"""Collects hazards that drivers sent from MargRaksha10 without an account.

The app hands each report to public Nostr relays. This reads them, checks them
and writes Reported_Hazards.csv, which the app reads. Anyone can send anything
to a relay, so only the kind (from a fixed list), the place and the day are
taken: never free text.

    python3 collect_reports.py FOLDER places.json

It also writes spots.json: where at least three phones told of hard braking on
two days or more, and where water was reported, for warnings when it rains.

FOLDER holds Reported_Hazards.csv, seen.json and brakes.json of the last run,
if any.
"""
import asyncio
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys

RELAYS = ['relay.damus.io', 'nos.lol', 'relay.primal.net', 'nostr.mom', 'offchain.pub']
TOPIC, KIND, WORK = 'margraksha10-hazard', 30078, 16
# How many days a report warns others, unless it is reported again.
DAYS = {
    'Accident': 1, 'Oil spill': 2, 'Slippery': 2, 'Stray Cattle / Obstacle': 2,
    'Waterlogging': 3, 'Landslide': 14, 'Barricade / Construction': 14,
    'Open manhole': 60, 'Pothole': 90, 'Broken road': 90, 'Rough Bump': 90,
    'Bad road': 90, 'Speed Breaker': 730,
}
BRAKE_TOPIC = 'margraksha10-brake'
BRAKE_DAYS, WATER_DAYS = 180, 1095
SAME_SPOT_M, MOST_SPOTS = 70, 3000
KEEP_NOTES_DAYS = 90   # As long as the app asks relays to keep them.
SAME_M = 80            # Closer reports of one kind are one hazard.
MOST_NEW, MOST = 300, 5000
COLUMNS = ['Road_Area', 'Issue', 'Vehicle_Affected', 'Safe_Alternative',
           'Status', 'Last_Updated', 'Reports']


def day(text):
    return dt.date.fromisoformat(text)


def metres(a, b):
    x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371000 * math.hypot(x, math.radians(b[0] - a[0]))


def place_of(row):
    m = re.search(r'(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)', row['Road_Area'])
    return m and (float(m[1]), float(m[2]))


def in_india(at, squares):
    """Only half-degree squares with places in them are in India."""
    return f'{math.floor(at[0] * 2) / 2:.1f}_{math.floor(at[1] * 2) / 2:.1f}' in squares


def is_sound(note, topic, now, verify):
    if note['kind'] != KIND or ['t', topic] not in note['tags']:
        return False
    made = note['created_at']
    if not now - KEEP_NOTES_DAYS * 86400 < made < now + 900:
        return False
    said = [0, note['pubkey'], made, note['kind'], note['tags'], note['content']]
    digest = hashlib.sha256(json.dumps(
        said, separators=(',', ':'), ensure_ascii=False).encode()).digest()
    if digest.hex() != note['id'] or int.from_bytes(digest, 'big') >> (256 - WORK):
        return False
    return verify(note['pubkey'], digest, note['sig'])


def read_brake(note, squares, now, verify):
    """(place, direction, day) of a sound report of hard braking, or None."""
    try:
        if not is_sound(note, BRAKE_TOPIC, now, verify):
            return None
        news = json.loads(note['content'])
        (lat, lng), to, on = news['at'], news['to'], day(news['on'])
        if news['type'] != 'brake' or any(type(x) not in (int, float) for x in (lat, lng, to)):
            return None
        at = (round(float(lat), 4), round(float(lng), 4))
        today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
        if not today - dt.timedelta(KEEP_NOTES_DAYS) <= on <= today + dt.timedelta(1):
            return None
        return (at, round(to) % 360, on) if in_india(at, squares) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def learn(known, notes, rows, squares, now, verify):
    """Adds to what is known of each spot: {'seen', 'brake', 'water'}."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    oldest = (today - dt.timedelta(BRAKE_DAYS)).isoformat()
    seen = {i: t for i, t in known.get('seen', {}).items()
            if t > now - (KEEP_NOTES_DAYS + 1) * 86400}
    brake = [b for b in known.get('brake', []) if max(b['days']) >= oldest]
    new = 0
    for note in sorted(notes, key=lambda n: (str(n.get('created_at')), str(n.get('id')))):
        if note.get('id') in seen or new >= MOST_NEW:
            continue
        got = read_brake(note, squares, now, verify)
        if got is None:
            continue
        new += 1
        seen[note['id']] = note['created_at']
        at, to, on = got
        for b in brake:
            turn = abs((b['to'] - to + 540) % 360 - 180)
            if turn < 45 and metres(b['at'], at) < SAME_SPOT_M:
                break
        else:
            b = {'at': list(at), 'to': to, 'days': {}}
            brake.append(b)
        b['days'][on.isoformat()] = b['days'].get(on.isoformat(), 0) + 1
    oldest = (today - dt.timedelta(WATER_DAYS)).isoformat()
    water = [w for w in known.get('water', []) if w['on'] >= oldest]
    for row in rows:
        at = place_of(row)
        if row['Issue'] != '[Waterlogging]' or row['Status'] != 'Active' or not at:
            continue
        for w in water:
            if metres(w['at'], at) < SAME_M:
                w['on'] = max(w['on'], row['Last_Updated'])
                break
        else:
            water.append({'at': list(at), 'on': row['Last_Updated']})
    brake.sort(key=lambda b: max(b['days']))
    water.sort(key=lambda w: w['on'])
    return {'seen': seen, 'brake': brake[-MOST:], 'water': water[-MOST:]}


def spots(known):
    """What the app reads. One phone sends a place only once."""
    return {
        'brake': [[*b['at'], b['to']] for b in known['brake']
                  if len(b['days']) >= 2 and sum(b['days'].values()) >= 3][-MOST_SPOTS:],
        'water': [w['at'] for w in known['water']][-MOST_SPOTS:],
    }


def read(note, squares, now, verify):
    """(kind, place, day) of a sound report, or None."""
    try:
        if not is_sound(note, TOPIC, now, verify):
            return None
        news = json.loads(note['content'])
        kind, on = news['type'], day(news['on'])
        lat, lng = news['at']
        if kind not in DAYS or type(lat) not in (int, float) or type(lng) not in (int, float):
            return None
        at = (round(float(lat), 5), round(float(lng), 5))
        today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
        # Days are counted in UTC by the app too.
        if not today - dt.timedelta(DAYS[kind]) <= on <= today + dt.timedelta(1):
            return None
        return (kind, at, on) if in_india(at, squares) else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def merge(rows, seen, notes, squares, now, verify):
    """New rows and seen ids. Rows edited or removed by hand stay so."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    kept = []
    for row in rows:
        kind = row['Issue'].strip('[]')
        try:
            if day(row['Last_Updated']) >= today - dt.timedelta(DAYS.get(kind, 90)):
                kept.append(row)
        except ValueError:
            kept.append(row)   # Written by hand.
    # Old notes are refused for their age, so their ids can be forgotten.
    seen = {i: t for i, t in seen.items() if t > now - (KEEP_NOTES_DAYS + 1) * 86400}
    new = 0
    for note in sorted(notes, key=lambda n: (str(n.get('created_at')), str(n.get('id')))):
        if note.get('id') in seen:
            continue
        got = read(note, squares, now, verify)
        if got is None:
            continue
        if new >= MOST_NEW:
            print('Too many at once; the rest waits for the next run')
            break
        new += 1
        seen[note['id']] = note['created_at']
        kind, at, on = got
        for row in kept:
            there = place_of(row)
            if (row['Issue'] == f'[{kind}]' and row['Status'] == 'Active' and there
                    and metres(there, at) < SAME_M):
                row['Reports'] = str(int(row.get('Reports') or 1) + 1)
                row['Last_Updated'] = max(row['Last_Updated'], on.isoformat())
                break
        else:
            kept.append(dict(zip(COLUMNS, [
                f'{at[0]:.5f}, {at[1]:.5f}', f'[{kind}]', 'Both', '', 'Active',
                on.isoformat(), '1'])))
    kept.sort(key=lambda r: r['Last_Updated'])
    return kept[-MOST:], seen, new


async def ask(host, since, topic):
    import websockets
    found = []
    try:
        async with websockets.connect(f'wss://{host}', open_timeout=20, max_size=2**22) as ws:
            until = None
            for _ in range(20):    # Pages of up to 500.
                want = {'kinds': [KIND], '#t': [topic], 'since': since, 'limit': 500}
                if until is not None:
                    want['until'] = until
                await ws.send(json.dumps(['REQ', 'all', want]))
                page = []
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 20))
                    if m[0] == 'EVENT' and isinstance(m[2], dict):
                        page.append(m[2])
                    elif m[0] in ('EOSE', 'CLOSED'):
                        break
                found += page
                if len(page) < 500:
                    break
                oldest = min(n['created_at'] for n in page)
                until = oldest if oldest != until else oldest - 1
    except Exception as e:
        print(host, 'failed:', repr(e)[:200])
        return found, False
    print(host, len(found), topic)
    return found, True


def verifier():
    from coincurve import PublicKeyXOnly

    def verify(key, digest, sig):
        try:
            return PublicKeyXOnly(bytes.fromhex(key)).verify(bytes.fromhex(sig), digest)
        except ValueError:
            return False
    return verify


async def main(folder, places):
    now = int(dt.datetime.now(dt.timezone.utc).timestamp())
    csv_path, seen_path = (os.path.join(folder, n) for n in ('Reported_Hazards.csv', 'seen.json'))
    rows, seen = [], {}
    if os.path.exists(csv_path):
        with open(csv_path, newline='') as f:
            rows = [{c: r.get(c) or '' for c in COLUMNS} for r in csv.DictReader(f)]
    if os.path.exists(seen_path):
        with open(seen_path) as f:
            seen = json.load(f)
    with open(places) as f:
        squares = json.load(f)
    answers = await asyncio.gather(*(ask(h, now - KEEP_NOTES_DAYS * 86400, TOPIC) for h in RELAYS))
    if not any(ok for _, ok in answers):
        sys.exit('No relay could be reached')
    notes = {n['id']: n for found, _ in answers for n in found if isinstance(n.get('id'), str)}
    rows, seen, new = merge(rows, seen, notes.values(), squares, now, verifier())
    with open(csv_path, 'w', newline='') as f:
        out = csv.DictWriter(f, COLUMNS, lineterminator='\n')
        out.writeheader()
        out.writerows(rows)
    with open(seen_path, 'w') as f:
        json.dump(seen, f, sort_keys=True, indent=0)
    print(new, 'new reports,', len(rows), 'hazards listed')

    path = os.path.join(folder, 'brakes.json')
    known = {}
    if os.path.exists(path):
        with open(path) as f:
            known = json.load(f)
    answers = await asyncio.gather(
        *(ask(h, now - KEEP_NOTES_DAYS * 86400, BRAKE_TOPIC) for h in RELAYS))
    brakes = {n['id']: n for found, _ in answers for n in found if isinstance(n.get('id'), str)}
    known = learn(known, brakes.values(), rows, squares, now, verifier())
    with open(path, 'w') as f:
        json.dump(known, f, sort_keys=True, indent=0)
    told = spots(known)
    with open(os.path.join(folder, 'spots.json'), 'w') as f:
        json.dump(told, f, separators=(',', ':'))
    print(len(told['brake']), 'braking spots,', len(told['water']), 'water spots')


if __name__ == '__main__':
    asyncio.run(main(*sys.argv[1:3]))
