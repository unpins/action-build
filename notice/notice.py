#!/usr/bin/env python3
"""The release's license file: texts, sources and build recipe of every target.

Usage: notice.py PKG TAG SELF_URL SELF_NAR_HASH NAR_SIZES NOTICE_DIR OUT
  NOTICE_DIR holds one notice-<arch>-<os>.json per target (nix-lib's
  `licenses.notice`); flake.lock is read from the current directory. SELF_URL
  and SELF_NAR_HASH are the tree the binaries were built from; NAR_SIZES is a
  JSON object, narHash -> NAR size, covering it and every flake input.
"""
import base64, glob, json, os, sys

pkg, tag, self_url, self_hash, nar_sizes, notice_dir, out = sys.argv[1:8]
CACHE = "https://cache.unpins.org/nar"
KIND = {"sources": "source", "patches": "patch", "crates": "crates"}
NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"


def nix32(b):
    s = []
    for n in range((len(b) * 8 - 1) // 5, -1, -1):
        i, j = divmod(n * 5, 8)
        c = b[i] >> j | (b[i + 1] << (8 - j) if i + 1 < len(b) else 0)
        s.append(NIX32[c & 31])
    return "".join(s)


def nar_url(hexdigest):
    return f"{CACHE}/{nix32(bytes.fromhex(hexdigest))}.nar.zst"


def unnix32(s):
    n = 0
    for c in s:
        n = n * 32 + NIX32.index(c)
    return n.to_bytes(32, "little")


def to_hex(h):
    """sha256-<base64> or sha256:<nix32>, as nix prints a NAR hash."""
    if h.startswith("sha256-"):
        return base64.b64decode(h[7:]).hex()
    assert h.startswith("sha256:") and len(h) == 59, h
    return unnix32(h[7:]).hex()


def upstream(locked):
    t = locked.get("type")
    if t == "github":
        return f"https://github.com/{locked['owner']}/{locked['repo']}/archive/{locked['rev']}.tar.gz"
    if t == "git":
        return f"{locked['url']}@{locked['rev']}"
    return locked.get("url", "")


# The recipe: the package's tree and every locked flake input.
sizes = {to_hex(h): n for h, n in json.loads(nar_sizes).items()}
recipe = [("self", to_hex(self_hash), self_url)]
with open("flake.lock") as f:
    nodes = json.load(f)["nodes"]
for name, node in sorted(nodes.items()):
    if "locked" in node:
        recipe.append((name, to_hex(node["locked"]["narHash"]), upstream(node["locked"])))

targets, components, texts = [], {}, {}
for path in sorted(glob.glob(f"{notice_dir}/notice-*.json")):
    target = os.path.basename(path)[len("notice-"):-len(".json")]
    targets.append(target)
    with open(path, encoding="utf-8") as f:
        n = json.load(f)
    texts.update(n["texts"])
    for c in n["components"]:
        key = (c["name"], c["version"])
        have = components.setdefault(key, {**c, "targets": [], "sources": {}, "texts": {}})
        have["targets"].append(target)
        for s in c["sources"]:
            have["sources"].setdefault(s["sha256"], s)
        for i, name in c["texts"]:
            have["texts"].setdefault(i, name)
    notice = n["notice"]

number = {i: k for k, i in enumerate(sorted(texts, key=lambda i: min(
    (c["name"], n) for c in components.values() for t, n in c["texts"].items() if t == i)), 1)}
rule = "=" * 72
with open(out, "w", encoding="utf-8") as f:
    w = lambda s="": print(s, file=f)
    w(f"{pkg} {tag.removeprefix('v')}: licenses, source and build recipe")
    w(rule)
    w()
    w(notice.rstrip())
    w()
    w("Each binary of this release embeds the same information for its own target:")
    w(f"`unpin license {pkg}` shows it, `unpin source {pkg}@{tag}` downloads it.")
    w("A source is a Nix archive (NAR) compressed with zstd; `nix-store --restore` or")
    w("`unpin source` unpacks it. Its sha256 is that of the uncompressed NAR.")
    w()
    w("Build recipe")
    w(rule)
    w(f"Each binary is `nix build .#packages.<system>.<target>` run in the package's tree below,")
    w("with the flake inputs below in place of flake.lock's (their NAR hashes are flake.lock's).")
    w("Lines: name, NAR size, NAR sha256, archive, upstream.")
    w()
    for name, h, up in recipe:
        w(f"recipe\t{name}\t{sizes[h]}\t{h}\t{nar_url(h)}\t{up}")
    w()
    w("Targets: " + ", ".join(targets))
    w()
    w("Components")
    w(rule)
    for (name, version), c in sorted(components.items()):
        w()
        w(f"{name} {version}: {', '.join(c['license']) or 'see its texts'}")
        if len(c["targets"]) != len(targets):
            w(f"  only in: {', '.join(c['targets'])}")
        w(f"  texts: {', '.join(f'[{number[i]}]' for i in sorted(c['texts'], key=number.get))}")
        for s in c["sources"].values():
            w(f"  {KIND[s['kind']]}\t{s['name']}\t{s['size']}\t{s['sha256']}")
            w(f"    {nar_url(s['sha256'])}")
            w(f"    upstream: {s['upstream'] or 'none, it is a file of a tree in the build recipe'}")
    w()
    w("License texts")
    w(rule)
    for i in sorted(texts, key=number.get):
        names = sorted({f"{c['name']}: {c['texts'][i]}" for c in components.values() if i in c["texts"]})
        w()
        w(f"[{number[i]}] {'; '.join(names)}")
        w("-" * 72)
        w(texts[i].rstrip())
