"""Read and change Deadlock's own video settings (video.txt, the file behind the game's video menu).

They win over the same settings in gameinfo.gi, so a look that Grimoire's preset can't change may work from here.
"""
import re

ENTRY = re.compile(r'^([ \t]*"(?:setting\.)?([\w.]+)"[ \t]+")([^"]*)(".*)$', re.M)


def find(steam):
    """The video.txt of the Steam account that played last, or None."""
    found = steam.glob("userdata/*/1422450/local/cfg/video.txt")
    return max(found, key=lambda path: path.stat().st_mtime, default=None)


def read(data):
    return {m[2]: m[3] for m in ENTRY.finditer(data.decode("latin-1"))}


def same(a, b):
    """0.67 and 0.670000 are the same, and so are 1 and true."""
    words = {"true": "1", "false": "0"}
    try:
        return abs(float(words.get(a, a)) - float(words.get(b, b))) < 1e-4
    except (TypeError, ValueError):
        return a == b


def change(data, values):
    """`data` with the settings in `values`. Settings the file doesn't have are left out."""
    def new(m):
        return f"{m[1]}{values[m[2]]}{m[4]}" if m[2] in values and not same(m[3], values[m[2]]) else m[0]
    return ENTRY.sub(new, data.decode("latin-1")).encode("latin-1")


def differs(data, values):
    now = read(data)
    return any(name in now and not same(now[name], value) for name, value in values.items())


def picture_settings(data):
    """Everything in the file that changes the picture, as one string. Results only count while this stays the same."""
    return repr(sorted((k, v) for k, v in read(data).items() if k.startswith(("r_", "mat_", "defaultres"))))
