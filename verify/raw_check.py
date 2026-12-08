"""Compares an extract with the sector files read straight from the game's .archive bytes, with no WolvenKit code.

    python verify/raw_check.py --game-dir "<game install>" --src <extract>/2.5-ep1 [--edition base] [--limit N]

Reads every node's class and every node-data row: transform, node index, instance index, global id, streaming
distance. For a proxy mesh node that is not cooked, it reads the five proxy values from the node's own properties; a
property the file leaves out holds the class default and is counted, not compared. A cooked 2.5 proxy entry's values
sit in the cooked node's buffer, which this script does not decode, so those are counted as unchecked. --tamper changes each sector's first row before comparing, to prove the comparison can fail.
Exits 1 on any difference.
"""
import argparse
import collections
import glob
import json
import math
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rawio import fnv, game_files, kraken, load_oodle  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--game-dir", required=True)
ap.add_argument("--src", required=True)
ap.add_argument("--limit", type=int)
ap.add_argument("--edition", default="ep1", choices=["ep1", "base"])
ap.add_argument("--tamper", action="store_true")
args = ap.parse_args()
root, limit = args.game_dir, args.limit
load_oodle(root)


def sector(file):
    """(class of each node, the node-data bytes, version, each node's stored properties) read from a CR2W file."""
    assert file[:4] == b"CR2W", file[:4]
    tables = [struct.unpack_from("<III", file, 40 + k * 12) for k in range(10)]
    strings_at = tables[0][0]

    def text(offset):
        at = strings_at + offset
        return file[at:file.index(b"\0", at)].decode("utf-8")

    names = [text(struct.unpack_from("<I", file, tables[1][0] + k * 8)[0]) for k in range(tables[1][1])]
    exports = [struct.unpack_from("<HHIIIII", file, tables[4][0] + k * 24) for k in range(tables[4][1])]
    buffers = [struct.unpack_from("<IIIIII", file, tables[5][0] + k * 24) for k in range(tables[5][1])]
    root_export = exports[0]
    assert names[root_export[0]] == "worldStreamingSector", names[root_export[0]]
    at = root_export[4] + 1
    while True:
        name = struct.unpack_from("<H", file, at)[0]
        if name == 0:
            at += 2
            break
        size = struct.unpack_from("<I", file, at + 4)[0]
        at += 8 + size - 4
    # The sector's appendix: version, a size, the node-data buffer, then the node handles.
    version, _inner, buffer_size = struct.unpack_from("<iiI", file, at)
    at += 12
    rows = b""
    if buffer_size > 0x80000000:
        info = buffers[(buffer_size ^ 0x80000000) - 1]
        raw = file[info[2]:info[2] + info[3]]
        rows = raw if info[3] == info[4] else kraken(raw)
    elif buffer_size != 0x80000000:
        rows = file[at:at + buffer_size]
        at += buffer_size
    first = file[at]
    count = first & 0x3F
    at += 1
    shift = 6
    more = first & 0x40
    while more:
        b = file[at]
        at += 1
        count |= (b & 0x7F) << shift
        shift += 7
        more = b & 0x80
    handles = struct.unpack_from(f"<{count}i", file, at)
    classes = [names[exports[h - 1][0]] if h > 0 else None for h in handles]
    props = [properties(file, names, exports[h - 1][4]) if h > 0 and c and c.endswith("ProxyMeshNode") and not c.startswith("worldCooked") else None
             for h, c in zip(handles, classes)]
    return classes, rows or b"", version, props


def properties(file, names, offset):
    """An export's stored properties by name: (type name, value bytes). A property at its class default is not stored."""
    out = {}
    at = offset + 1
    while True:
        name = struct.unpack_from("<H", file, at)[0]
        if name == 0:
            return out
        kind, size = struct.unpack_from("<HI", file, at + 2)
        out[names[name]] = (names[kind], file[at + 8:at + 4 + size])
        at += 8 + size - 4


# The proxy values, in the extract's order after row, node and entry: [name, how to read the stored bytes].
PROXY_PROPS = [("nearAutoHideDistance", lambda b: struct.unpack("<f", b)[0]),
               ("forceAutoHideDistance", lambda b: struct.unpack("<f", b)[0]),
               ("nbNodesUnderProxy", lambda b: struct.unpack("<I", b)[0]),
               ("isVisibleInGame", lambda b: b[0]),
               ("isHostOnly", lambda b: b[0])]


def f32(v):
    return struct.pack("<f", v)


winner = game_files(root, args.edition)   # the game loads ep1 after the base game, so its copy of a path wins
stats = collections.Counter()
bad = []
started = time.time()
done = False
for part in sorted(glob.glob(os.path.join(args.src, "part-[0-9]*.ndjson"))):
    with open(part, encoding="utf-8") as h:
        for line in h:
            if not line.strip():
                continue
            s = json.loads(line)
            stats["sectors"] += 1
            a = winner.get(fnv(s["path"]))
            if a is None:
                stats["not in these archives"] += 1
                bad.append((s["path"], "not found"))
                continue
            try:
                classes, rows, version, props = sector(a.read(fnv(s["path"])))
            except Exception as e:
                stats["raw read failed"] += 1
                bad.append((s["path"], "raw read", repr(e)[:160]))
                continue
            if args.tamper:
                r0 = s["rows"][0]
                r0[5] += 1.0
                r0[1] += 1
                r0[4] = "123"
                r0[17] += 1.0
                s["nodes"][0]["t"] = "tampered"
                if s.get("proxies"):
                    s["proxies"][0][3] += 1.0
            types = {n["i"]: n["t"] for n in s["nodes"]}
            stats["nodes"] += len(classes)
            if len(classes) != len(types):
                stats["node count differs"] += 1
                bad.append((s["path"], "nodes", len(classes), len(types)))
            for i, c in enumerate(classes):
                if types.get(i) != c:
                    stats["node class differs"] += 1
                    if len(bad) < 30:
                        bad.append((s["path"], "class", i, c, types.get(i)))
            proxies = {(p[1], p[2]): p for p in s.get("proxies") or []}
            stats["proxy rows"] += len(proxies)
            for (node_idx, entry), p in proxies.items():
                if entry >= 0:
                    stats["proxy cooked entries unchecked"] += 1
                    continue
                stored = props[node_idx] if node_idx < len(props) else None
                if stored is None:
                    stats["proxy node not read"] += 1
                    bad.append((s["path"], "proxy node not read", node_idx))
                    continue
                for k, (name, read) in enumerate(PROXY_PROPS):
                    if name not in stored:
                        stats["proxy values at class default"] += 1
                        continue
                    stats["proxy values compared"] += 1
                    want = read(stored[name][1])
                    got = p[3 + k]
                    same = f32(want) == f32(got) if k < 2 else want == got
                    if not same:
                        stats["proxy value differs"] += 1
                        if len(bad) < 30:
                            bad.append((s["path"], "proxy", node_idx, name, want, got))
            for r in s["rows"]:
                c = classes[r[1]] if 0 <= r[1] < len(classes) else None
                if c and c.startswith("worldCooked") and c.endswith("ProxyMeshNode") and (r[1], r[2]) not in proxies:
                    stats["proxy cooked entry missing from the extract"] += 1
                    bad.append((s["path"], "cooked proxy entry missing", r[1], r[2]))
            placed_nodes = {r[1] for r in s["rows"]}
            for i, c in enumerate(classes):
                if props[i] is not None and i in placed_nodes and (i, -1) not in proxies:
                    stats["proxy node missing from the extract"] += 1
                    bad.append((s["path"], "proxy missing", i, c))
            n = len(rows) // 0x90
            stats["rows"] += n
            if len(rows) % 0x90 or n != len(s["rows"]):
                stats["row count differs"] += 1
                bad.append((s["path"], "rows", n, len(s["rows"])))
                continue
            for k, r in enumerate(s["rows"]):
                at = k * 0x90
                # position xyz w, quaternion, scale
                raw = rows[at:at + 12] + rows[at + 16:at + 32] + rows[at + 32:at + 44]
                mine = b"".join(f32(v) for v in (r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14]))
                if raw != mine:
                    # -0 and NaN compare as bytes; allow only those
                    a1 = struct.unpack("<10f", raw)
                    if any(x != y and not (math.isnan(x) and math.isnan(y)) for x, y in zip(a1, struct.unpack("<10f", mine))):
                        stats["transform differs"] += 1
                        if len(bad) < 30:
                            bad.append((s["path"], "transform", k, a1[:3], r[5:8]))
                _patched, gid, _proxy, _ext = struct.unpack_from("<QQQQ", rows, at + 80)
                if (str(gid) if gid else None) != r[4]:
                    stats["global id differs"] += 1
                if version != 62:
                    bits = struct.unpack_from("<Q", rows, at + 112)[0]
                    idx = bits & 0x7FFFF
                    _second, dist = struct.unpack_from("<ff", rows, at + 120)
                    inst = struct.unpack_from("<I", rows, at + 128)[0]
                    if (inst if inst != 0xFFFFFFFF else -1) != r[2]:
                        stats["instance index differs"] += 1
                else:
                    _second, dist = struct.unpack_from("<ff", rows, at + 112)
                    idx = struct.unpack_from("<Q", rows, at + 120)[0] & 0xFFFFF
                if idx != r[1]:
                    stats["node index differs"] += 1
                if f32(dist) != f32(r[17]):
                    stats["streaming distance differs"] += 1
            if limit and stats["sectors"] >= limit:
                done = True
                break
    if done:
        break
print(json.dumps(stats, sort_keys=True), "seconds", round(time.time() - started))
print("mismatches listed", len(bad))
for b in bad[:20]:
    print("  ", str(b)[:260])
sys.exit(1 if bad or any(k.endswith("differs") for k in stats) else 0)
