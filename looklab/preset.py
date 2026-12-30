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
    """(line, section) for every line. The section is every block it is in, without the outermost: "ConVars", or "A/B"."""
    path, last = [], ""
    for line in text.split("\n"):
        bare = re.sub(r'"[^"]*"', lambda m: re.sub(r"[{}]", " ", m.group()), line.split("//")[0]).strip()
        yield line, "/".join(path[1:])
        for part in re.findall(r"[{}]|[^{}]+", bare):
            if part == "{":
                path.append(last)
            elif part == "}":
                if path:
                    path.pop()
            elif part.strip():
                last = part.strip().strip('"')


def full(name):
    """"cvar" or "Section/Key" as the "Section/Key" that Grimoire uses."""
    return name if "/" in name else f"ConVars/{name}"


def entries(data):
    """{"Section/Key": {"value", "tag"}} of every line in use. "tag" is what Grimoire noted: "added", "was VALUE" or ""."""
    found = {}
    for line, section in _lines(data.decode("latin-1")):
        m = ENTRY.match(line)
        if m and section:
            tag = line.split(TAG, 1)[1].strip() if TAG in line else ""
            found[f"{section}/{m[3]}"] = {"value": m[4].strip('"'), "tag": tag}
    return found


def lift(data, names):
    """Undo the preset for `names`. Returns (new data, what changed for Grimoire)."""
    return change(data, names, {})


def change(data, names, values):
    """`data` without the preset's part in `names`, and with every setting in `values` ({"Section/Key": value}) set.
    A setting that has no line yet gets one, which only works in ConVars. Returns (new data, what changed for Grimoire)."""
    lifted = {full(n) for n in names} - set(values)
    out, changed = [], {}
    for line, section in _lines(data.decode("latin-1")):
        m = ENTRY.match(line)
        key = f"{section}/{m[3]}" if m else None
        how = line.split(TAG, 1)[1].strip() if TAG in line else ""
        if key in values:
            if m[4].strip('"') != values[key]:
                line = f'{m[1]}{m[2]}"{values[key]}"{m[5]}'
            changed[key] = {"value": values[key]}
        elif key in lifted and how == "added":
            line = f"{m[1]}// {line[len(m[1]):]}"
            changed[key] = {"omit": True}
        elif key in lifted and how.startswith("was "):
            old = how[4:]
            if old.strip('"') != m[4].strip('"'):
                line = f"{m[1]}{m[2]}{old}{m[5]}"
                changed[key] = {"value": old.strip('"')}
        out.append(line)
    new = {key: value for key, value in values.items() if key not in changed}
    if new:
        _add(out, new)
        changed.update({key: {"value": value} for key, value in new.items()})
    return "\n".join(out).encode("latin-1"), changed


def _add(lines, new):
    """Put new lines in ConVars: in Grimoire's block, where it takes them for the user's own, or else at the top."""
    at = next((i for i, line in enumerate(lines) if "Grimoire Performance Config END" in line), None)
    note = f"{TAG}added"
    if at is None:
        sections = [section for _line, section in _lines("\n".join(lines))]
        at, note = next((i for i, section in enumerate(sections) if section == "ConVars"), None), "// set with Look Lab"
    if at is None or any(not key.startswith("ConVars/") for key in new):
        raise PresetError("gameinfo.gi has no place for that setting.")
    end = "\r" if lines[at].endswith("\r") else ""
    lines[at:at] = [f'\t\t{key.split("/", 1)[1]} "{value}" {note}{end}' for key, value in new.items()]


def preset_id(data):
    m = BEGIN.search(data.decode("latin-1"))
    return m[1] if m else None


def remember(sidecar, preset, changed, data):
    """Grimoire's own file with `changed` added to the user's edits for `preset`."""
    state = json.loads(sidecar)
    if state.get("presetId") != preset:
        raise PresetError("Grimoire's notes are about a different preset. Apply your preset in Grimoire, then try again.")
    state.setdefault("overridesByPreset", {}).setdefault(preset, {}).update(changed)
    pins = state.get("pinnedConvars") or {}  # Grimoire puts these on top of everything else
    for key, now in changed.items():
        pin = pins.get(key.removeprefix("ConVars/"))
        if pin:
            pin.update({"enabled": False} if now.get("omit") else {"value": now["value"], "enabled": True})
    state["contentHash"] = digest(data)
    return json.dumps(state, separators=(",", ":"), ensure_ascii=False).encode()
