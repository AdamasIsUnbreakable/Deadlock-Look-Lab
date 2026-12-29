"""Get a public match replay that matches the installed game build."""
import json
import re
import subprocess
import urllib.request
from pathlib import Path

from .vconsole import Cancelled

API = "https://api.deadlock-api.com/v1/matches"
UA = {"User-Agent": "looklab"}
ZSTD, BZIP = b"\x28\xb5\x2f\xfd", b"BZh"


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.load(r)


def build_of(path):
    with Path(path).open("rb") as f:
        m = re.search(rb"citadel_v(\d+)", f.read(4096))
    return int(m.group(1)) if m else None


def recent_match(after):
    """A public match of normal length, played after `after` (unix time), so its replay fits the installed game."""
    good = [m for m in _get(f"{API}/recently-fetched")
            if m.get("start_time", 0) > after and 1500 <= m.get("duration_s", 0) <= 2700 and m.get("game_mode") == 1]
    if not good:
        raise ValueError("No match new enough was found. Try again in an hour.")
    return max(good, key=lambda m: m["start_time"])["match_id"]


def fetch(match_id, target, cancel):
    """Download and unpack one replay. Valve names it .bz2 but now sends zstd, so go by content."""
    target = Path(target)
    url = _get(f"{API}/{int(match_id)}/salts").get("demo_url") or ""
    if not re.match(r"https?://replay\d+\.valve\.net/1422450/\d+_\d+\.dem\.bz2\Z", url):
        raise ValueError("That match has no replay. Try again.")
    packed, part = target.with_suffix(".packed"), target.with_suffix(".part")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r, packed.open("wb") as f:
            while part_of_it := r.read(1 << 20):
                if cancel.is_set():
                    raise Cancelled
                f.write(part_of_it)
        with packed.open("rb") as f:
            magic = f.read(4)
        tool = "zstd" if magic == ZSTD else "bzip2" if magic[:3] == BZIP else None
        if not tool:
            raise ValueError(f"unknown replay format {magic!r}")
        with part.open("wb") as f:
            subprocess.run([tool, "-dc", str(packed)], stdout=f, check=True)
        part.replace(target)
    finally:
        packed.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    return build_of(target)
