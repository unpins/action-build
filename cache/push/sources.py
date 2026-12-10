#!/usr/bin/env python3
"""The source paths of what this job pushes to cache.unpins.org.

Each pushed path is mapped to the .drv that makes it through the .drv files
this job instantiated, not the deriver a substitute recorded. A path no such
.drv makes stops the push. Over the build graph of those .drvs, the derivations
cache.nixos.org does not serve are ours; their sources are their fixed-output
inputs and plain files (patches, scripts). A source matching DENY is a prebuilt
binary or Apple's SDK: listed apart, never pushed as a source.

Usage: sources.py PATHINFO_JSON PUSH_LIST DRV_LIST DENY_REGEX OUT DENIED
  OUT and DENIED get one "path<TAB>drv" line per source (drv empty for a file).
"""
import json, os, re, subprocess, sys, urllib.error, urllib.request
import concurrent.futures as cf

pathinfo, push_list, drv_list, deny, out_file, denied_file = sys.argv[1:7]
STORE = "/nix/store/"


def full(p):
    return p if p.startswith("/") else STORE + p


data = json.load(open(pathinfo))
items = list(data.items()) if isinstance(data, dict) else [(x.get("path"), x) for x in data]
local = {full(p) for p, v in items if v}
cnos_signed = {full(p) for p, v in items
               if v and any(s.startswith("cache.nixos.org-1:") for s in v.get("signatures") or [])}

push = [l for l in open(push_list).read().split() if l]
closure = set()
for i in range(0, len(push), 500):
    closure.update(subprocess.run(["nix-store", "-qR", *push[i:i + 500]], check=True,
                                  capture_output=True, text=True).stdout.split())

STR = r'"([^"]*)"'


def parse(drv):
    s = open(drv).read()
    i = s.index("],[")  # end of the outputs list
    outs = re.findall(r'\(' + STR + ',' + STR + ',' + STR + ',' + STR + r'\)', s[7:i + 1])
    rest = s[i + 2:]
    depth = 0
    for j, c in enumerate(rest):
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
    in_drvs = re.findall(r'\("(/nix/store/[^"]+\.drv)"', rest[:j + 1])
    k = rest.index("]", j + 2)
    in_srcs = re.findall(STR, rest[j + 2:k + 1])
    return {"outs": [o[1] for o in outs if o[1]], "fod": len(outs) == 1 and outs[0][3] != "",
            "in_drvs": in_drvs, "in_srcs": in_srcs}


info = {}
for d in open(drv_list).read().split():
    try:
        info[d] = parse(d)
    except (OSError, ValueError):
        pass
maker = {o: d for d, x in info.items() for o in x["outs"]}

# What we serve and cache.nixos.org does not sign needs a .drv of this job.
roots, orphans = set(), []
for p in sorted(closure - cnos_signed):
    if p.endswith(".drv"):
        continue
    if p in maker:
        roots.add(maker[p])
    else:
        orphans.append(p)
if orphans:
    for p in orphans:
        print(f"::error::{p}: no derivation of this job makes it")
    sys.exit(2)

graph, todo = set(), list(roots)
while todo:
    d = todo.pop()
    if d in graph or d not in info:
        continue
    graph.add(d)
    todo.extend(info[d]["in_drvs"])
missing_drvs = sorted({i for d in graph for i in info[d]["in_drvs"]} - set(info))
if missing_drvs:
    for d in missing_drvs:
        print(f"::error::{d}: in the build graph but not readable")
    sys.exit(2)

ask = sorted({o for d in graph if not info[d]["fod"] for o in info[d]["outs"]
              if o not in local})


def on_cnos(path):
    url = f"https://cache.nixos.org/{os.path.basename(path)[:32]}.narinfo"
    for _ in range(3):
        try:
            urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
        except Exception:
            pass
    return False  # unknown: count it as ours, so its sources are kept


with cf.ThreadPoolExecutor(32) as ex:
    served = {p for p, ok in zip(ask, ex.map(on_cnos, ask)) if ok} | cnos_signed

ours = {d for d in graph if not info[d]["fod"] and any(o not in served for o in info[d]["outs"])}
src = {}
for d in ours:
    for i in info[d]["in_drvs"]:
        if info[i]["fod"]:
            src[info[i]["outs"][0]] = i
    for f in info[d]["in_srcs"]:
        src.setdefault(f, "")

deny_re = re.compile(deny)
with open(out_file, "w") as out, open(denied_file, "w") as den:
    for p, d in sorted(src.items()):
        (den if deny_re.search(p) else out).write(f"{p}\t{d}\n")
print(f"{len(roots)} derivations pushed, {len(graph)} in their build graph, "
      f"{len(ours)} ours, {len(src)} sources")
