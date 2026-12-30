"""Every setting that can be changed on its own, and what a chosen value means.

The list is what Grimoire's preset sets, what is in Deadlock's video settings, and the named settings in
all-settings.json, which also says what kind of value each one takes.

A chosen value has an id: "ConVars/r_drawropes=1", "SceneSystem/CubemapFog=1" or "video/r_dlss_preset=10".
Without "=" the preset's change is undone, so the game's own value counts again.
"""
import re

from . import video
from .preset import entries

VALUE = re.compile(r"[\w.\- ]{1,64}", re.A)  # nothing that could end the line, the quotes or the id
SHAPES = {"whole": r"-?\d{1,10}", "number": r"-?\d{1,10}(\.\d{1,8})?", "switch": "0|1"}
# The test decides these itself, or they belong to the monitor and the PC. They stay in Deadlock's own menu.
NOT_OURS = re.compile(r"video/(cpu_level|mem_level|gpu_mem_level|gpu_level|knowndevice|defaultres.*|refreshrate_.*|.*fullscreen.*|nowindowborder|"
                      r"mat_vsync|high_dpi|recommendedheight|useadvanced|monitor_index|aspectratiomode)|ConVars/fps_max(_ui)?", re.I)


class Catalog:
    def __init__(self, words, gameinfo, settings):
        """`words` is all-settings.json. `gameinfo` and `settings` are the old config: gameinfo.gi and video.txt."""
        self.words, self.lines = words, entries(gameinfo)
        self.known = {name.lower(): about for name, about in words["settings"].items()}
        self.video = {f"video/{name}": value for name, value in video.read(settings, menu_only=True).items()}
        self.menu = {key.lower() for key in self.video}
        ours = [key for key, line in self.lines.items() if line["tag"]]
        written = {key.lower(): key for key in self.lines}  # the game doesn't care about capitals, but a second line would clash
        named = [written.get(key.lower(), key) for key in words["settings"] if key.startswith("ConVars/") and not words["settings"][key].get("ignored")]
        self.keys = [key for key in dict.fromkeys([*self.video, *ours, *named]) if not NOT_OURS.fullmatch(key)]

    def _about(self, key):
        return self.known.get(key.lower(), {})

    def _now(self, key):
        """(the value in the old config, the game's own value). None when unknown."""
        about = self._about(key)
        if key in self.video:
            return self.video[key], about.get("game")
        line = self.lines.get(key, {"value": about.get("game"), "tag": ""})
        was = line["tag"][4:].strip('"') if line["tag"].startswith("was ") else None
        return line["value"], was or (about.get("game") if line["tag"] else line["value"])

    def _ignored(self, key):
        """Why changing it does nothing, or ""."""
        if key.lower().startswith("convars/") and f"video/{key[8:]}".lower() in self.menu:
            return "video"
        return self._about(key).get("ignored", "")

    def _kind(self, key):
        now = self._now(key)[0] or ""
        if now.lower() in ("true", "false"):
            return "switch"
        if "kind" in self._about(key):
            return self._about(key)["kind"]
        if re.fullmatch(SHAPES["whole"], now):
            return "whole"
        return "number" if re.fullmatch(SHAPES["number"], now) else "text"

    def all(self):
        rows = []
        for key in self.keys:
            about, (now, game) = self._about(key), self._now(key)
            kind = self._kind(key)
            rows.append({"key": key, "name": key.split("/", 1)[1], "title": about.get("title", ""), "about": about.get("about", ""),
                         "group": about.get("group", "video" if key in self.video else "engine"), "kind": kind,
                         "choices": [[v, label] for v, label in about.get("choices", [])
                                     if all(f"video/{k}" in self.video for k in about.get("with", {}).get(v, {}))],
                         "now": _tidy(kind, now), "game": _tidy(kind, game),
                         "undo": self._undoable(key), "ignored": self._ignored(key)})
        order = [group for group, _name in self.words["groups"]]
        return sorted(rows, key=lambda row: (order.index(row["group"]), not row["title"], (row["title"] or row["name"]).lower()))

    def _undoable(self, key):
        return key not in self.video and bool(self.lines.get(key, {}).get("tag"))

    def look(self, choice):
        """What a chosen value is, in the same form as a setting in settings.json. None when it can't be used."""
        if not isinstance(choice, str):
            return None
        key, equals, value = choice.partition("=")
        if key not in self.keys or self._ignored(key) or (equals and not self._fits(key, value)):
            return None
        about, (now, game) = self._about(key), self._now(key)
        if not equals and not self._undoable(key) or equals and video.same(value, now or ""):
            return None
        title, word = about.get("title") or key.split("/", 1)[1], dict(about.get("choices", [])).get(value, value)
        kind = about.get("kind")
        if kind == "switch":
            word = {"1": "on", "0": "off"}.get(_tidy(kind, value), value)
        look = {"id": choice, "key": key, "name": f"{title}: {word if equals else 'game’s own value'}",
                "about": " ".join(filter(None, [about.get("about", ""), self._seen(about)]))}
        if key in self.video:
            coupled = about.get("with", {}).get(value, {})
            if any(f"video/{k}" not in self.video for k in coupled):
                return None
            return {**look, "video": {**coupled, key[6:]: _like(now, value)}}
        return {**look, "set": {key: value}} if equals else {**look, "lines": [key]}

    def _seen(self, about):
        return "You won't see this one in the pictures." if about.get("group", "engine") in self.words["notInPicture"] else ""

    def _fits(self, key, value):
        about = self._about(key)
        shape = SHAPES.get(self._kind(key))
        choices = dict(about.get("choices", []))
        if any(k != label and not label.endswith("%") for k, label in choices.items()) and value not in choices:
            return False
        if not VALUE.fullmatch(value) or value != value.strip() or shape and not re.fullmatch(shape, value):
            return False
        return not shape or about.get("min", float("-inf")) <= float(value) <= about.get("max", float("inf"))


def _tidy(kind, value):
    """Switches as "1" and "0", and numbers without the zeros at the end."""
    if value is None:
        return ""
    if kind == "switch":
        return {"true": "1", "false": "0"}.get(value.lower(), value)
    try:
        return f"{float(value):g}" if kind == "number" else value
    except ValueError:
        return value


def _like(old, new):
    """`new` in the way the file writes this setting: some switches are true and false, others 1 and 0."""
    return {"1": "true", "0": "false"}.get(new, new) if old in ("true", "false") else new
