"""Read and change the lines Grimoire's performance preset put in gameinfo.gi.

Grimoire tags every line it writes: `// grimoire-perf added` or `// grimoire-perf was VALUE`. Turning a look
back on means undoing its lines the way Grimoire itself understands a hand edit: an added line is commented
out, a changed line gets its old value back. Grimoire keeps such edits when it applies the preset again.
The same changes also go in Grimoire's own file (grimoire-performance.json), which it reads after a game
update has wiped gameinfo.gi.
"""
import hashlib
import json
import re

TAG = "// grimoire-perf "
BEGIN = re.compile(r"Grimoire Performance Config BEGIN \(preset=([\w-]+) ")
ENTRY = re.compile(r'^([ \t]*)("?([A-Za-z_]\w*)"?[ \t]+)("[^"]*"|[^\s/]+)(.*)$')


class PresetError(Exception):
    """Something about the files makes it unsafe to go on. The text is shown to the user."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _lines(text):
    """(line, section) for every line. The section is the innermost block's name."""
    path, last = [], ""
    for line in text.split("\n"):
        bare = re.sub(r'"[^"]*"', lambda m: re.sub(r"[{}]", " ", m.group()), line.split("//")[0]).strip()
        yield line, path[-1] if path else ""
        for part in re.findall(r"[{}]|[^{}]+", bare):
            if part == "{":
                path.append(last)
            elif part == "}":
                if path:
                    path.pop()
            elif part.strip():
                last = part.strip().strip('"')


def lift(data, names):
    """Undo the preset for `names` ("cvar" or "Section/Key"). Returns (new data, what changed for Grimoire)."""
    wanted = {n if "/" in n else f"ConVars/{n}" for n in names}
    out, changed = [], {}
    for line, section in _lines(data.decode("latin-1")):
        m = ENTRY.match(line)
        key = f"{section}/{m[3]}" if m else None
        if key in wanted and TAG in line:
            how = line.split(TAG, 1)[1].strip()
            if how == "added":
                line = f"{m[1]}// {line[len(m[1]):]}"
                changed[key] = {"omit": True}
            elif how.startswith("was "):
                old = how[4:]
                if old.strip('"') != m[4].strip('"'):
                    line = f"{m[1]}{m[2]}{old}{m[5]}"
                    changed[key] = {"value": old.strip('"')}
        out.append(line)
    return "\n".join(out).encode("latin-1"), changed


def preset_id(data):
    m = BEGIN.search(data.decode("latin-1"))
    return m[1] if m else None


def remember(sidecar, preset, changed, data):
    """Grimoire's own file with `changed` added to the user's edits for `preset`."""
    state = json.loads(sidecar)
    if state.get("presetId") != preset:
        raise PresetError("Grimoire's notes are about a different preset. Apply your preset in Grimoire, then try again.")
    state.setdefault("overridesByPreset", {}).setdefault(preset, {}).update(changed)
    state["contentHash"] = digest(data)
    return json.dumps(state, separators=(",", ":"), ensure_ascii=False).encode()
