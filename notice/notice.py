#!/usr/bin/env python3
"""The release's license file: texts, sources and build recipe of every target.

Usage: notice.py PKG TAG SELF_URL SELF_NAR_HASH NAR_SIZES META_DIR OUT
  META_DIR holds one <os>-<arch>/notice.json per target (nix-lib's
  `licenses.notice`); flake.lock is read from the current directory. SELF_URL
  and SELF_NAR_HASH are the tree the binaries were built from; NAR_SIZES is a
  JSON object, narHash -> NAR size, covering it and every flake input.
"""
import base64, glob, json, os, sys

pkg, tag, self_url, self_hash, nar_sizes, meta_dir, out = sys.argv[1:8]
CACHE = "https://cache.unpins.org/nar"
KIND = {"sources": "source", "patches": "patch", "crates": "crates"}
NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"


def nix32(b):
    n = int.from_bytes(b, "little")
    return "".join(NIX32[n >> 5 * i & 31] for i in reversed(range((len(b) * 8 + 4) // 5)))


def nar_url(hexdigest):
    return f"{CACHE}/{nix32(bytes.fromhex(hexdigest))}.nar.zst"


def to_hex(h):
    """An SRI hash, as nix and flake.lock print it."""
    assert h.startswith("sha256-"), h
    return base64.b64decode(h[7:]).hex()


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

targets, components, texts, acknowledgements = [], {}, {}, {}
# Shown as <arch>-<os>, the spelling `unpin source --target` takes.
for path, target in sorted(((d, "-".join(reversed(os.path.basename(d[:-1]).split("-", 1))))
                            for d in glob.glob(f"{meta_dir}/*/")), key=lambda x: x[1]):
    targets.append(target)
    with open(f"{path}notice.json", encoding="utf-8") as f:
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
    # A paragraph that is the same everywhere, then one per sentence that a
    # component of this target wants shown.
    notice, *sentences = n["notice"].strip().split("\n\n")
    acknowledgements.update({" ".join(s.lower().split()): s for s in sentences})

number = {i: k for k, i in enumerate(sorted(texts, key=lambda i: min(
    (c["name"], n) for c in components.values() for t, n in c["texts"].items() if t == i)), 1)}
rule = "=" * 72
with open(out, "w", encoding="utf-8") as f:
    w = lambda s="": print(s, file=f)
    w(f"{pkg} {tag.removeprefix('v')}: licenses, source and build recipe")
    w(rule)
    w()
    for paragraph in [notice, *sorted(acknowledgements.values())]:
        w(paragraph)
        w()
    w("Each binary of this release embeds the same information for its own target:")
    w(f"`unpin license {pkg}` shows it, `unpin source {pkg}@{tag}` downloads it.")
    w("A source is a Nix archive (NAR) compressed with zstd; `nix-store --restore` or")
    w("`unpin source` unpacks it. Its sha256 is that of the uncompressed NAR.")
    w()
    w("Build recipe")
    w(rule)
    w("Each binary is `nix build .#packages.<system>.<target>` run in the package's tree below,")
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
