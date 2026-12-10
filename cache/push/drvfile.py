"""Read .drv files (ATerm) without nix: outputs, inputs, fixed-output or not."""
import re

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


def parse_all(paths):
    info = {}
    for d in paths:
        try:
            info[d] = parse(d)
        except (OSError, ValueError):
            pass
    return info
