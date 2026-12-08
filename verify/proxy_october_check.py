"""Compares proxy_nodes in a 2.31 version database with an independent read of the same proxies: a placements.json
made from a WolvenKit JSON dump of every 2.31 sector, one entry per proxy with hide, fhide, under, visibleInGame
and hostOnly.

    python verify/proxy_october_check.py --db out/2.31/world-index.db --placements <placements.json>

Each bench placement is keyed by sector, node index and row; a sector name ending " (ep1)" is the copy under
default\\ep1\\. Distances compare as 32-bit floats. Exits 1 on any difference or any placement the index lacks.
"""
import argparse
import collections
import json
import sqlite3
import struct
import sys

BS = chr(92)
PREFIX = BS.join(["base", "worlds", "03_night_city", "_compiled", "default"]) + BS
FIELDS = [("hide", "near_autohide_distance"), ("fhide", "force_autohide_distance"), ("under", "nodes_under_proxy"),
          ("visibleInGame", "visible_in_game"), ("hostOnly", "host_only")]


def f32(v):
    return struct.pack("<f", v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--placements", required=True)
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?immutable=1", uri=True)
    index = collections.defaultdict(list)
    for row in con.execute("""SELECT sp.text, x.node_idx, n.row_idx, x.near_autohide_distance, x.force_autohide_distance,
                                     x.nodes_under_proxy, x.visible_in_game, x.host_only
                              FROM proxy_nodes x JOIN sectors s ON s.id = x.sector_id JOIN strings sp ON sp.id = s.path_id
                              JOIN nodes n ON n.sector_id = x.sector_id AND n.node_idx = x.node_idx
                                          AND n.instance_index IS x.instance_index"""):
        if row[3:] not in index[(row[0], row[1], row[2])]:
            index[(row[0], row[1], row[2])].append(row[3:])
    with open(a.placements, encoding="utf-8") as f:
        bench = json.load(f)["placements"]
    stats = collections.Counter()
    examples = []
    for p in bench:
        if not p["nodeType"].endswith("ProxyMeshNode"):
            continue
        name = p["sector"]
        path = PREFIX + ("ep1" + BS + name[:-6] if name.endswith(" (ep1)") else name) + ".streamingsector"
        stats["bench proxies"] += 1
        found = index.get((path, p["nodeIndex"], p["nodeDataIndex"]))
        if not found:
            stats["not in the index"] += 1
            if len(examples) < 10:
                examples.append(("missing", path, p["nodeIndex"], p["nodeDataIndex"]))
            continue
        have = [k for k, (field, _) in enumerate(FIELDS) if field in p]
        if len(have) < len(FIELDS):
            stats["bench placements missing a field: " + p["nodeType"]] += 1
        want = [p[FIELDS[k][0]] for k in have]
        ok = any(all((f32(w) == f32(got[k])) if k < 2 else (int(w) == int(got[k])) for k, w in zip(have, want))
                 for got in found)
        stats["values compared"] += len(have)
        stats["equal" if ok else "differ"] += 1
        if not ok and len(examples) < 10:
            examples.append(("differ", path, p["nodeIndex"], want, found[0]))
    print(json.dumps(stats, sort_keys=True))
    for e in examples:
        print("  ", e)
    sys.exit(1 if stats["differ"] or stats["not in the index"] else 0)


if __name__ == "__main__":
    main()
