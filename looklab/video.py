"""Read and change Deadlock's own video settings (video.txt, the file behind the game's video menu).

They win over the same settings in gameinfo.gi, so a look that Grimoire's preset can't change may work from here.
"""
import re
from decimal import Decimal, InvalidOperation

ENTRY = re.compile(r'^([ \t]*"(setting\.)?([\w.]+)"[ \t]+")([^"]*)(".*)$', re.M)


FIRST_ACCOUNT = 76561197960265728  # Steam's long ids start here, and the folders in userdata count from it


def account(steam):
    """The folder name in userdata of the account Steam uses now, or None when it doesn't say."""
    try:
        text = (steam / "config/loginusers.vdf").read_text("utf-8", "replace")
    except OSError:
        return None
    parts = re.split(r'^\s*"(\d{17})"\s*$', text, flags=re.M)
    for long_id, about in zip(parts[1::2], parts[2::2]):
        if re.search(r'^\s*"MostRecent"\s+"1"', about, re.M | re.I):
            return str(int(long_id) - FIRST_ACCOUNT)
    return None


def find(steam):
    """The video.txt of the Steam account in use, or else of the one that played last. None when there is none."""
    def played(path):
        always = path.with_name("machine_convars.vcfg")  # written every time Deadlock starts, unlike video.txt
        return (always if always.exists() else path).stat().st_mtime
    found = steam.glob(f"userdata/{account(steam) or '*'}/1422450/local/cfg/video.txt")
    return max(found, key=played, default=None)


def read(data, menu_only=False):
    """Every value in the file, or only the settings and not the notes about the PC."""
    return {m[3]: m[4] for m in ENTRY.finditer(data.decode("latin-1")) if m[2] or not menu_only}


def legacy_plain(value):
    """Only for locating old results that used rounded keys."""
    try:
        return f"{float({'true': 1, 'false': 0}.get(value, value)):.4f}"
    except ValueError:
        return value


def plain(value):
    """Exact decimal identity, including Boolean aliases. Ignore insignificant zeroes."""
    try:
        n = Decimal({"true": "1", "false": "0"}.get(value, value))
    except InvalidOperation:
        return value
    if not n.is_finite():
        return value
    if not n:
        return "0"
    # Decimal.normalize() would round long inputs to the active context.
    sign, digits, exponent = n.as_tuple()
    significant = "".join(map(str, digits)).rstrip("0")
    return ("-" if sign else "") + significant + "e" + str(exponent + len(digits) - len(significant))


def same(a, b):
    return plain(a) == plain(b)


def change(data, values):
    """`data` with the settings in `values`. Settings the file doesn't have are left out."""
    def new(m):
        return f"{m[1]}{values[m[3]]}{m[5]}" if m[3] in values and not same(m[4], values[m[3]]) else m[0]
    return ENTRY.sub(new, data.decode("latin-1")).encode("latin-1")


def differs(data, values):
    now = read(data)
    return any(name in now and not same(now[name], value) for name, value in values.items())


def picture_settings(data, normalize=plain):
    """Everything in the file that changes the picture, as one string. Results only count while this stays the same."""
    return repr(sorted((k, normalize(v)) for k, v in read(data).items() if k.startswith(("r_", "mat_", "defaultres"))))


def require(data, values):
    from .preset import PresetError
    missing = values.keys() - read(data).keys()
    if missing:
        raise PresetError("Settings missing from video.txt: " + ", ".join(sorted(missing)))


def rollback(original, applied, current):
    """Only revert keys still at the value we wrote. Keep independent edits."""
    was, have = read(original), read(current)
    back = {k: was[k] for k, v in applied.items()
            if k in was and k in have and not same(was[k], v) and same(have[k], v)}
    return change(current, back)
