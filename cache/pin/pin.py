#!/usr/bin/env python3
"""Keep the source of a release in cache.unpins.org while the release is public.

Every source URL of the license file must answer, and be of a store path the
pins below protect. Then one path per target, referring to all the sources of
that target, is pushed and pinned as src-<package>-<tag>-<os>-<arch>.

Usage: pin.py PKG TAG LICENSE_FILE SOURCES_DIR
  SOURCES_DIR holds one sources-<os>-<arch>/sources.tsv per target, as
  cache/push writes it. Without NIKS3_BIN in the environment the checks and the
  local builds run, and nothing is pushed or pinned.
"""
import concurrent.futures as cf
import glob, json, os, re, subprocess, sys, time, urllib.error, urllib.request

pkg, tag, license_file, sources_dir = sys.argv[1:5]
CACHE = "https://cache.unpins.org/nar"


def fail(lines):
    for l in lines:
        print(f"::error title=Release sources::{l}")
    sys.exit(1)


def run(*cmd, **kw):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, **kw)
    if r.returncode:
        fail([f"{os.path.basename(cmd[0])} {cmd[1]} failed, see the log above"])
    return r.stdout


def chunked(cmd, paths):
    return [l for i in range(0, len(paths), 500) for l in run(*cmd, *paths[i:i + 500]).split()]


targets = {}
for f in sorted(glob.glob(f"{sources_dir}/sources-*/sources.tsv")):
    name = os.path.basename(os.path.dirname(f))[len("sources-"):]
    with open(f) as h:
        targets[name] = sorted({l.split("\t")[0] for l in h if l.strip()})
text = open(license_file, encoding="utf-8").read()
listed = re.search(r"^Targets: (.*)$", text, re.M).group(1).split(", ")
# The license file spells a target <arch>-<os>.
want = {"-".join(reversed(t.rsplit("-", 1))) for t in listed}
if set(targets) != want or not all(targets.values()):
    fail([f"source lists of {sorted(t for t in targets if targets[t])}, license file of {sorted(want)}"])

# A source that was not pushed cannot be fetched here: this stops the release.
every = sorted({p for ps in targets.values() for p in ps})
print(f"{len(targets)} targets, {len(every)} sources")
chunked(["nix-store", "-r"], every)

closure = sorted(set(chunked(["nix-store", "-qR"], every)))
pinned = {f"{CACHE}/{h.removeprefix('sha256:')}.nar.zst"
          for h in chunked(["nix-store", "-q", "--hash"], closure)}
urls = set(re.findall(re.escape(CACHE) + r"/[0-9a-z]+\.nar\.zst", text))
if not urls:
    fail(["the license file lists no source"])


def status(url):
    code = "no answer"
    for wait in (0, 5, 20):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "unpins-action-build"})
            return urllib.request.urlopen(req, timeout=30).status
        except urllib.error.HTTPError as e:
            code = e.code
        except OSError:
            pass
    return code


with cf.ThreadPoolExecutor(16) as ex:
    bad = [f"{u}: {c}" for u, c in zip(sorted(urls), ex.map(status, sorted(urls))) if c != 200]
bad += [f"{u}: in no source list, so no pin would keep it" for u in sorted(urls - pinned)]
if bad:
    fail(bad)
print(f"{len(urls)} source URLs answer, all of pinned paths")

# The path's text names every source, which is what makes them its references.
EXPR = """{ name, list }:
derivation {
  inherit name;
  system = builtins.currentSystem;
  builder = "/bin/sh";
  args = [ "-c" "while read -r p; do echo \\"$p\\"; done < \\"$pathsPath\\" > \\"$out\\"" ];
  passAsFile = [ "paths" ];
  paths = builtins.concatStringsSep "" (map (p: "${builtins.storePath p}\\n")
    (builtins.fromJSON (builtins.readFile list)));
}"""
pins = {}
for t, paths in targets.items():
    name = re.sub(r"[^a-zA-Z0-9._-]", "_", f"src-{pkg}-{tag}-{t}")
    lst = os.path.abspath(f"{sources_dir}/{t}.json")
    with open(lst, "w") as h:
        json.dump(paths, h)
    out = run("nix-build", "--no-out-link", "-E", EXPR, "--argstr", "name", name, "--argstr", "list", lst).strip()
    lost = set(paths) - set(run("nix-store", "-q", "--references", out).split())
    if lost:
        fail([f"{name} does not refer to {p}" for p in sorted(lost)])
    pins[name] = out
    print(f"{name}: {len(paths)} sources")

niks3 = os.environ.get("NIKS3_BIN")
if not niks3:
    print("no niks3 client: nothing pushed or pinned")
    sys.exit(0)
auth = ["--auth-token-script", f"{os.environ['RUNNER_TEMP']}/niks3/token.sh"]
result = run(niks3, "push", "--stdin", *auth, "--retry-timeout", "2m", input="\n".join(pins.values()) + "\n")
done = {r["path"] for r in map(json.loads, result.splitlines()) if r["status"] == "ok" and not r.get("skipped")}
if set(pins.values()) - done:
    fail([f"not pushed: {p}" for p in sorted(set(pins.values()) - done)])
for name, out in pins.items():
    run(niks3, "pins", "create", *auth, name, out, stdin=subprocess.DEVNULL)
