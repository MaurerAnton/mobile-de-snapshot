#!/usr/bin/env python3
"""Put every picture we ever saw into archive.org (one item per month).

`--ia` on its own only handles today; this walks all snapshots, oldest first, so
the whole timeline survives even if the local mirror dies. already-uploaded
pictures are skipped via archive.json, so it can be re-run any time.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import importlib.util

spec = importlib.util.spec_from_file_location("m", os.path.join(HERE, "mobile-de-snapshot.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)          # loaded as "m", so its main() stays asleep

snaps = []
for fn in sorted(os.listdir(os.path.join(HERE, "snapshots"))):
    if fn.endswith(".json") and fn != "index.json":
        with open(os.path.join(HERE, "snapshots", fn)) as f:
            snaps.append(json.load(f))

print(f"{len(snaps)} days, uploading what is missing")
rc = 0
for s in snaps:
    rc |= m.ia_upload("", s["date"], [s])
    print(f"  done {s['date']}", flush=True)
print("finished, rc =", rc)
