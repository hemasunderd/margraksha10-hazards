"""Cuts the detailed map of India into files the app can keep on the phone.

usage: build_map.py india.mbtiles out-folder

The map is made by Planetiler from OpenStreetMap. Zoom 0 to 8 of the whole
country goes into "base.map", and zoom 9 to 14 into one file for each square
of zoom 6. All numbers in a file are little-endian and of 4 bytes:

  "MRM1", count, keys (count, sorted), offsets (count), lengths (count), tiles

A key is zoom << 28 | x << 14 | y, and an offset counts from the first tile.
Tiles are gzipped vector tiles; equal ones, such as open sea, are kept once.
"""
import array
import hashlib
import json
import os
import sqlite3
import sys
import time

BASE_ZOOM = 8
PACK_ZOOM = 6


def pack_of(z, x, y):
    if z <= BASE_ZOOM:
        return 'base'
    up = z - PACK_ZOOM
    return f'{PACK_ZOOM}_{x >> up}_{y >> up}'


def write(path, tiles):
    """tiles: (key, blob) in any order."""
    tiles.sort(key=lambda t: t[0])
    keys, offsets, lengths = (array.array('I') for _ in range(3))
    seen, blobs, at = {}, [], 0
    for key, blob in tiles:
        if blob not in seen:
            seen[blob] = at
            blobs.append(blob)
            at += len(blob)
        keys.append(key)
        offsets.append(seen[blob])
        lengths.append(len(blob))
    assert keys.itemsize == 4 and at < 1 << 32
    if sys.byteorder == 'big':
        for a in (keys, offsets, lengths):
            a.byteswap()
    digest = hashlib.sha256()
    with open(path, 'wb') as f:
        for part in (b'MRM1', len(keys).to_bytes(4, 'little'),
                     keys.tobytes(), offsets.tobytes(), lengths.tobytes(),
                     *blobs):
            f.write(part)
            digest.update(part)
    return os.path.getsize(path), digest.hexdigest()


def main(source, out):
    os.makedirs(out, exist_ok=True)
    db = sqlite3.connect(source)
    where = {}
    for z, x, row in db.execute(
            'select zoom_level, tile_column, tile_row from tiles'):
        y = (1 << z) - 1 - row  # MBTiles count from the south.
        where.setdefault(pack_of(z, x, y), []).append((z, x, row))
    index = {'made': time.strftime('%Y-%m-%d'), 'files': []}
    for name, tiles in sorted(where.items()):
        found = []
        for z, x, row in tiles:
            blob, = db.execute(
                'select tile_data from tiles where zoom_level = ? '
                'and tile_column = ? and tile_row = ?', (z, x, row)).fetchone()
            assert blob[:2] == b'\x1f\x8b', 'not gzipped'
            y = (1 << z) - 1 - row
            found.append((z << 28 | x << 14 | y, blob))
        size, sha = write(os.path.join(out, name + '.map'), found)
        index['files'].append(
            {'name': name, 'bytes': size, 'sha256': sha, 'tiles': len(found)})
        print(f'{name:12} {len(found):7} tiles {size / 1e6:8.1f} MB', flush=True)
    with open(os.path.join(out, 'index.json'), 'w') as f:
        json.dump(index, f, indent=1)
    print(f"total {sum(f['bytes'] for f in index['files']) / 1e6:.0f} MB")


if __name__ == '__main__':
    main(*sys.argv[1:])
