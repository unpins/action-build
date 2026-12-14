#!/usr/bin/env python3
"""The source of what CI builds, in cache.unpins.org.

  sources.py push PATHINFO_JSON PUSH_LIST [INSTALLABLE]
  sources.py pin PKG TAG LICENSE_FILE META_DIR

push: the source of every path of PUSH_LIST, of every entry of INSTALLABLE's
license file and the flake inputs, pushed unless the cache has it. Only then is
$RUNNER_TEMP/niks3/sources.tsv written, one "path<TAB>drv" line per source (drv
empty for a plain file).

pin: keep the source of a release while the release is public. META_DIR holds
one <os>-<arch>/sources.tsv per target, as push writes it.

Both need cache/setup. Without NIKS3_BIN, pin checks and pushes nothing."""

import ast
import concurrent.futures as cf
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

STORE = "/nix/store/"
NARS = "https://cache.unpins.org/nar"
NIKS3 = os.environ.get("NIKS3_BIN")
WORK = f"{os.environ.get('RUNNER_TEMP', '.')}/niks3"
# Prebuilt binaries and Apple's SDK are no source. Until each has a real one
# listed, say so and leave it out.
PREBUILT = re.compile(
    r"macOS-SDK|/[a-z0-9]{32}-(rust-std|rustc|cargo|clippy|rustfmt|rust-docs)-[0-9.]+-[a-z0-9_]+-"
    r"|cosmocc-[0-9.]+\.zip"
)


def fail(*lines):
    for line in lines:
        print(f"::error title=Release sources::{line}")
    sys.exit(1)


def run(*cmd, **kw):
    r = subprocess.run(cmd, check=False, stdout=subprocess.PIPE, text=True, **kw)
    if r.returncode:
        fail(f"{' '.join([os.path.basename(cmd[0]), *cmd[1:2]])} failed, see the log above")
    return r.stdout


def chunked(cmd, paths):
    paths = list(paths)
    return [w for i in range(0, len(paths), 500) for w in run(*cmd, *paths[i : i + 500]).split()]


def head(url):
    """The HTTP status of `url`, or why there is none."""
    code = "no answer"
    for wait in (0, 5, 20):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "unpins-action-build"})
            return urllib.request.urlopen(req, timeout=30).status
        except urllib.error.HTTPError as e:
            code = e.code
            if code == 404:
                break
        except OSError:
            pass
    return code


def niks3_push(paths):
    """Push `paths`; stop unless every one of them is in the cache after it."""
    r = subprocess.run(
        [NIKS3, "push", "--stdin", "--auth-token-script", f"{WORK}/token.sh"]
        + ["--retry-timeout", "2m", "--max-concurrent-uploads", "4"],
        input="".join(f"{p}\n" for p in paths),
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    result = [json.loads(line) for line in r.stdout.splitlines()]
    done = {x["path"] for x in result if x["status"] == "ok" and not x.get("skipped")}
    if set(paths) - done:
        fail(*(f"not pushed: {p}" for p in sorted(set(paths) - done)))


def parse(drv):
    with open(drv) as f:
        outs, in_drvs, in_srcs, *_ = ast.literal_eval(f.read().removeprefix("Derive"))
    return {
        "outs": [o[1] for o in outs if o[1]],
        "fod": len(outs) == 1 and outs[0][3] != "",
        "in_drvs": [d for d, _ in in_drvs],
        "in_srcs": in_srcs,
    }


def build_sources(pathinfo, push_list):
    """Source -> .drv of the derivations behind what is pushed.

    Each pushed path is mapped to the .drv that makes it through the .drv files
    this job instantiated, not the deriver a substitute recorded. A path that no
    such .drv makes or takes as a file stops the push. Over the build graph of
    those .drvs, the derivations cache.nixos.org does not serve are ours; their
    sources are their fixed-output inputs and plain files (patches, scripts)."""
    with open(pathinfo) as f:
        local = {p: v for p, v in json.load(f).items() if v}
    signed = {
        p for p, v in local.items() if any(s.startswith("cache.nixos.org-1:") for s in v.get("signatures") or [])
    }
    with open(push_list) as f:
        closure = set(chunked(["nix-store", "-qR"], f.read().split()))

    info = {}
    for p in local:
        if p.endswith(".drv"):
            try:
                info[p] = parse(p)
            except (OSError, ValueError, SyntaxError):
                pass
    maker = {o: d for d, x in info.items() for o in x["outs"]}
    plain = {f for x in info.values() for f in x["in_srcs"]}

    ours = {p for p in closure - signed if not p.endswith(".drv")}
    # A setup hook in a stdenv is a plain file of nixpkgs: no .drv makes it.
    src = {p: "" for p in ours if p not in maker and p in plain}
    orphans = sorted(p for p in ours if p not in maker and p not in plain)
    if orphans:
        fail(*(f"{p}: no derivation of this job makes it" for p in orphans))

    roots = {maker[p] for p in ours if p in maker}
    graph, todo = set(), list(roots)
    while todo:
        d = todo.pop()
        if d in graph:
            continue
        if d not in info:
            fail(f"{d}: in the build graph but not readable")
        graph.add(d)
        todo.extend(info[d]["in_drvs"])

    # An unknown answer counts as ours, so its sources are kept.
    ask = sorted({o for d in graph if not info[d]["fod"] for o in info[d]["outs"] if o not in local})
    with cf.ThreadPoolExecutor(32) as ex:
        codes = ex.map(lambda p: head(f"https://cache.nixos.org/{p[len(STORE) :][:32]}.narinfo"), ask)
        served = signed | {p for p, code in zip(ask, codes) if code == 200}

    built = [info[d] for d in graph if not info[d]["fod"] and not served.issuperset(info[d]["outs"])]
    for x in built:
        src.update({f: "" for f in x["in_srcs"]})
        src.update({info[i]["outs"][0]: i for i in x["in_drvs"] if info[i]["fod"]})
    print(f"{len(roots)} derivations pushed, {len(graph)} in their build graph, {len(built)} ours")
    return src


def license_sources(installable):
    """The same for what the license file lists, which may be a file that an
    ordinary derivation makes (a generated patch)."""
    entry = 's: { path = builtins.unsafeDiscardStringContext "${s}"; context = builtins.getContext "${s}"; }'
    listed = json.loads(
        run("nix", "eval", "--json", f"{installable}.licenses.sources", "--apply", f"builtins.map ({entry})")
    )
    src = {}
    for s in listed:
        path = "/".join(s["path"].split("/")[:4])
        src[path] = next((d for d in s["context"] if d.endswith(".drv")), "")
    return src


def push(pathinfo, push_list, installable=None):
    src = build_sources(pathinfo, push_list)
    if installable:
        src = license_sources(installable) | src
    for p in sorted(p for p in src if PREBUILT.search(p)):
        print(f"::warning::no source for prebuilt {p}")
        del src[p]
    # The flake inputs: the recipe the binaries were built from.
    if os.path.exists("flake.lock"):
        todo = [json.loads(run("nix", "flake", "archive", "--json"))]
        while todo:
            node = todo.pop()
            src.setdefault(node["path"], "")
            todo.extend(node["inputs"].values())

    # One request says which are there and renews their age.
    key = {f"{p[len(STORE) :][:32]}.narinfo": p for p in src}
    token = json.loads(run(f"{WORK}/token.sh"))["token"]
    req = urllib.request.Request(
        f"{os.environ['NIKS3_SERVER_URL']}/api/closures/exists",
        data=json.dumps({"keys": sorted(key)}).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "unpins-action-build",
        },
    )
    for left in (2, 1, 0):
        try:
            there = set(json.load(urllib.request.urlopen(req, timeout=120))["exists"] or [])
            break
        except OSError as e:
            if not left:
                fail(f"closures/exists: {e}")
            time.sleep(5)
    missing = sorted(p for k, p in key.items() if k not in there)
    print(f"{len(src)} sources, {len(missing)} not in the cache")
    if missing:
        chunked(["nix-store", "-r"], sorted({src[p] for p in missing if src[p]}))
        niks3_push(missing)
    with open(f"{WORK}/sources.tsv", "w") as f:
        f.writelines(f"{p}\t{d}\n" for p, d in sorted(src.items()))


# A text file that names every source, which is what makes them its references.
PIN_EXPR = r"""{ name, list }: builtins.toFile name (builtins.concatStringsSep ""
  (map (p: "${builtins.storePath p}\n") (builtins.fromJSON (builtins.readFile list))))"""


def pin(pkg, tag, license_file, meta_dir):
    targets = {}
    for d in sorted(glob.glob(f"{meta_dir}/*/")):
        with open(f"{d}sources.tsv") as f:
            targets[os.path.basename(d[:-1])] = sorted(line.split("\t")[0] for line in f)
    if not targets or not all(targets.values()):
        fail(f"no source list for: {', '.join(t for t in targets if not targets[t]) or 'any target'}")
    every = sorted({p for ps in targets.values() for p in ps})
    print(f"{len(targets)} targets, {len(every)} sources")
    # A source that was not pushed cannot be fetched here: this stops the release.
    chunked(["nix-store", "-r"], every)

    # Every source URL of the license file answers, and is of a path the pins
    # below protect.
    closure = sorted(set(chunked(["nix-store", "-qR"], every)))
    pinned = {
        f"{NARS}/{h.removeprefix('sha256:')}.nar.zst" for h in chunked(["nix-store", "-q", "--hash"], closure)
    }
    with open(license_file, encoding="utf-8") as f:
        urls = sorted(set(re.findall(re.escape(NARS) + r"/[0-9a-z]+\.nar\.zst", f.read())))
    if not urls:
        fail("the license file lists no source")
    with cf.ThreadPoolExecutor(16) as ex:
        bad = [f"{u}: {code}" for u, code in zip(urls, ex.map(head, urls)) if code != 200]
    bad += [f"{u}: in no source list, so no pin would keep it" for u in urls if u not in pinned]
    if bad:
        fail(*bad)
    print(f"{len(urls)} source URLs answer, all of pinned paths")

    pins = {}
    for t, paths in targets.items():
        name = re.sub(r"[^a-zA-Z0-9._-]", "_", f"src-{pkg}-{tag}-{t}")
        lst = os.path.abspath(f"{meta_dir}/{t}.json")
        with open(lst, "w") as f:
            json.dump(paths, f)
        out = json.loads(
            run(
                *("nix-instantiate", "--eval", "--read-write-mode", "--json", "--expr", PIN_EXPR),
                *("--argstr", "name", name, "--argstr", "list", lst),
            )
        )
        lost = set(paths) - set(run("nix-store", "-q", "--references", out).split())
        if lost:
            fail(*(f"{name} does not refer to {p}" for p in sorted(lost)))
        pins[name] = out
        print(f"{name}: {len(paths)} sources")

    if not NIKS3:
        print("no niks3 client: nothing pushed or pinned")
        return
    niks3_push(sorted(pins.values()))
    for name, out in pins.items():
        run(NIKS3, "pins", "create", "--auth-token-script", f"{WORK}/token.sh", name, out, stdin=subprocess.DEVNULL)


{"push": push, "pin": pin}[sys.argv[1]](*sys.argv[2:])
