#!/usr/bin/env python3
"""Keep prebuilt third-party binaries out of the push to cache.unpins.org.

A fixed output matching DENY (cosmocc's zip, rust-overlay's tarballs, Apple's
SDK) has no source we can offer. It, the outputs of any derivation that takes
it directly (an unpacked copy), and every local path that refers to either at
run time are removed from the push list.

Usage: prebuilt.py PUSH_LIST DRV_LIST DENY_REGEX
  Rewrites PUSH_LIST in place and prints what it removed.
"""
import os, re, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drvfile import parse_all  # noqa: E402

push_list, drv_list, deny = sys.argv[1:4]
deny_re = re.compile(deny)
info = parse_all(open(drv_list).read().split())

bad = {d for d, x in info.items() if x["fod"] and any(deny_re.search(o) for o in x["outs"])}
tainted = {o for d in bad for o in info[d]["outs"]}
for x in info.values():
    if bad.intersection(x["in_drvs"]) or any(deny_re.search(f) for f in x["in_srcs"]):
        tainted.update(x["outs"])

invalid = set(subprocess.run(["nix-store", "--check-validity", "--print-invalid", *sorted(tainted)],
                            check=True, capture_output=True, text=True).stdout.split()) if tainted else set()
valid = sorted(tainted - invalid)
drop = set()
for i in range(0, len(valid), 200):
    drop.update(subprocess.run(["nix-store", "-q", "--referrers-closure", *valid[i:i + 200]],
                               check=True, capture_output=True, text=True).stdout.split())

push = [l for l in open(push_list).read().split() if l]
kept = [p for p in push if p not in drop]
for p in push:
    if p in drop:
        print(f"prebuilt, not pushed: {p}")
with open(push_list, "w") as fh:
    fh.write("".join(p + "\n" for p in kept))
