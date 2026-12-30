"""Everything that writes to the game folder: the swap for one test, and saving to Grimoire.

Each write is preceded by a backup in STATE. A swap and a save each leave a journal until they are done, so
restore() can put things back after a power cut. A save also remembers what the files were, so it can be changed
or undone later.

The game writes video.txt itself, so a save there only remembers the settings it changed, not the whole file.
"""
import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from . import game, video
from .preset import PresetError, change, digest, preset_id, remember

STATE = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "looklab"


def _flush_folder(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, data):
    """Replace a file in one go. It is on the disk itself when this returns, so writes keep their order in a power cut."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".looklab-tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    _flush_folder(path.parent)


def remove(path):
    path.unlink(missing_ok=True)
    _flush_folder(path.parent)


def read(path):
    """The file's bytes, or None when there is no such file."""
    return path.read_bytes() if path.exists() else None


class Store:
    def __init__(self, mod, state=STATE, video_file=None):
        self.video = video_file
        # Each Steam account has its own video.txt, so its own record too. The path is .../userdata/<account>/1422450/local/cfg/
        self.video_record = Path(state) / f"saved-video-{video_file.parts[-5] if video_file else 'none'}.json"
        self.played_since = False  # restore() found a video.txt that the game had written after the swap
        self.gameinfo, self.sidecar, self.state = mod / "gameinfo.gi", mod / "grimoire-performance.json", Path(state)
        self.journal, self.record = self.state / "swap.json", self.state / "saved.json"
        self.saving = self.state / "saving.json"

    # One test

    def restore(self):
        """Undo an unfinished save or swap. Returns True when it had to put something back after a swap.
        What can't go back yet stays in the journal, and doesn't keep the other file from going back."""
        self._undo_unfinished_save()
        info, changed, problems = self._swapped(), False, []
        for keys, put_back in ((("path", "original", "patched"), self._restore_gameinfo),
                               (("video", "videoOriginal", "videoPatched"), self._restore_video)):
            if keys[0] not in info:
                continue
            try:
                did, problem = put_back(info)
                changed = changed or did
                for key in keys:
                    info.pop(key, None)
            except (PresetError, OSError) as e:
                problem = str(e)
            if problem:
                problems.append(problem)
        if info:
            write(self.journal, json.dumps(info).encode())
        elif self.journal.exists():
            remove(self.journal)
        if problems:
            raise PresetError(" ".join(problems))
        return changed

    def _swapped(self):
        """The journal: what is swapped right now. Empty when nothing is."""
        try:
            return json.loads(self.journal.read_text())
        except FileNotFoundError:
            return {}

    # These return (whether the file had to change, what to tell the user), or raise when they have to run again later

    def _restore_gameinfo(self, info):
        path, backup = Path(info["path"]), self.state / "gameinfo.backup"
        if not path.parent.exists():
            raise PresetError("Deadlock wasn't found, so gameinfo.gi can't be put back yet. Open Look Lab again when it's there.")
        original, now = backup.read_bytes(), read(path)
        if digest(original) != info["original"]:
            raise PresetError(f"The backup {backup} is damaged, so gameinfo.gi was left alone.")
        if now is not None and digest(now) not in (info["original"], info["patched"]):
            # A game update, or Grimoire. That file is newer, so it stays, and the old one is kept under its own name.
            aside = self.state / f"gameinfo-{int(time.time())}.backup"
            write(aside, original)
            return False, f"Something else changed gameinfo.gi during a test, so Look Lab left it alone. Your old one is in {aside}."
        if now != original:
            write(path, original)
        return now != original, ""

    def _restore_video(self, info):
        """The game can write this file when it closes, so it goes back whatever is in it now."""
        path, backup = Path(info["video"]), self.state / "video.backup"
        if not path.parent.exists():
            raise PresetError("Deadlock's video settings can't be put back yet, because their folder wasn't found. "
                              "Open Look Lab again when it's there.")
        original, now = backup.read_bytes(), read(path)
        if digest(original) != info["videoOriginal"]:
            raise PresetError(f"The backup {backup} is damaged, so video.txt was left alone.")
        if now != original:
            write(path, original)
        if game.APP_ID in game.running_apps():  # it still has the test's settings, and can write them when it closes
            raise PresetError("Deadlock is still open, so your video settings can't be put back for good yet. "
                              "Close Deadlock, then open Look Lab again.")
        self.played_since = now is not None and digest(now) not in (info["videoOriginal"], info["videoPatched"])
        return now != original, ""

    @contextmanager
    def swap(self, patched, values=None):
        """Run the body with `patched` as gameinfo.gi and the video settings in `values`."""
        self._check_clean()
        original = self.gameinfo.read_bytes()
        write(self.state / "gameinfo.backup", original)
        info = {"path": str(self.gameinfo), "original": digest(original), "patched": digest(patched)}
        settings = None
        if values and not self.video_baseline():
            raise PresetError("Deadlock's video settings weren't found. Open Deadlock once, then open Look Lab again.")
        if self.video_baseline():
            now = self.video.read_bytes()
            settings = video.change(self.video_baseline(), values or {})
            write(self.state / "video.backup", now)
            info.update(video=str(self.video), videoOriginal=digest(now), videoPatched=digest(settings))
        write(self.journal, json.dumps(info).encode())
        try:
            write(self.gameinfo, patched)
            if settings is not None:
                write(self.video, settings)
            yield
        finally:
            self.restore()

    def _check_clean(self):
        """Finish what an earlier test or save left behind. Raises when that still isn't possible."""
        if self.journal.exists() or self.saving.exists():
            self.restore()

    # Saving

    def _current(self):
        """gameinfo.gi, or during a test the one that goes back afterwards."""
        return (self.state / "gameinfo.backup" if "path" in self._swapped() else self.gameinfo).read_bytes()

    def _record(self):
        """What the last save did, or None when there is none or the file has changed since."""
        try:
            record = json.loads(self.record.read_text())
        except (OSError, ValueError):
            return None
        return record if record["after"] == digest(self._current()) else None

    def saved(self):
        record = self._record()
        return [*self._saved_video()["looks"], *(record["ids"] if record else [])]

    # video.txt

    def _current_video(self):
        """video.txt, or during a test the one that goes back afterwards. Empty when there is none."""
        if not self.video:
            return b""
        return read(self.state / "video.backup" if "video" in self._swapped() else self.video) or b""

    def _saved_video(self):
        """{"looks": {id: its settings}, "old": what they were}, without looks that were changed in the game since."""
        try:
            record, now = json.loads(self.video_record.read_text()), self._current_video()
        except (OSError, ValueError):
            return {"looks": {}, "old": {}}
        looks = {i: values for i, values in record["looks"].items() if not video.differs(now, values)}
        ours = {name for values in looks.values() for name in values}
        return {"looks": looks, "old": {name: value for name, value in record["old"].items() if name in ours}}

    def video_baseline(self):
        """The video settings as they were before anything Look Lab saved."""
        return video.change(self._current_video(), self._saved_video()["old"])

    def _video_files(self, looks):
        """What a save with exactly these `looks` ({id: settings}) writes."""
        if not self._current_video() or not (looks or self.video_record.exists()):
            return {}
        before = self.video_baseline()
        old, values = video.read(before), {k: v for look in looks.values() for k, v in look.items()}
        # Two looks can set the same thing. The last one wins, so only that one remembers it.
        looks = {i: {k: v for k, v in look.items() if values[k] == v} for i, look in looks.items()}
        record = json.dumps({"looks": looks, "old": {k: old[k] for k in values if k in old}}).encode() if looks else None
        return {self.video_record: record, self.video: video.change(before, values)}

    def _before(self):
        if self._record():
            return (self.state / "saved-gameinfo.before").read_bytes(), (self.state / "saved-grimoire.before").read_bytes()
        return self._current(), read(self.sidecar)

    def baseline(self):
        """The old config: gameinfo.gi as it was before anything Look Lab saved."""
        return self._before()[0]

    def save(self, ids, names, looks=None, values=None):
        """Make the saved looks exactly `ids` (in gameinfo.gi: `names` without the preset, `values` as given) and
        `looks` (video settings by id). Without any, everything goes back to how it was."""
        self._check_clean()
        old, more = self._record(), self._video_files(looks or {})
        if looks and not more:
            raise PresetError("Deadlock's video settings weren't found. Open Deadlock once, then open Look Lab again.")
        if more and sorted(ids) == sorted(old["ids"] if old else []):  # gameinfo.gi and Grimoire have no part in this
            return self._write_all(more)
        before, notes = self._before()
        preset = preset_id(before)
        if preset and notes is None:
            raise PresetError("Grimoire's own notes are missing. Apply your preset again in Grimoire, then try again.")
        if old and preset and digest(read(self.sidecar) or b"") != old["afterNotes"]:
            raise PresetError("Grimoire changed its own notes since your last save. "
                              "Apply your preset again in Grimoire, then reopen Look Lab.")
        after, after_notes, record = before, notes, None
        if ids:
            after, changed = change(before, names, values or {})
            if preset:
                after_notes = remember(notes, preset, changed, after)
            write(self.state / "saved-gameinfo.before", before)
            write(self.state / "saved-grimoire.before", notes or b"")
            record = json.dumps({"ids": ids, "after": digest(after), "afterNotes": digest(after_notes or b"")}).encode()
        files = {self.record: record, self.gameinfo: after, **more}
        if preset:  # without one, Grimoire has no part in this
            files[self.sidecar] = after_notes
        self._write_all(files)

    def _write_all(self, files):
        """Write all of `files` (None removes one), or none of them if that fails or is cut off."""
        def text(data):
            return None if data is None else data.decode("latin-1")
        write(self.saving, json.dumps([[str(path), text(read(path)), text(data)] for path, data in files.items()]).encode())
        try:
            for path, data in files.items():
                write(path, data) if data is not None else remove(path)
        except OSError:
            self._undo_unfinished_save()
            raise
        remove(self.saving)

    def _undo_unfinished_save(self):
        if not self.saving.exists():
            return
        for name, old, new in json.loads(self.saving.read_text()):
            path = Path(name)
            now = read(path)
            now = now if now is None else now.decode("latin-1")
            if path == self.video and now and old and new and now != new:
                # The game wrote it again since. Only the settings this save changed go back.
                was, ours = video.read(old.encode("latin-1")), video.read(new.encode("latin-1"))
                have = video.read(now.encode("latin-1"))
                back = {k: v for k, v in was.items() if v != ours.get(k) and k in have and video.same(have[k], ours[k])}
                write(path, video.change(now.encode("latin-1"), back))
                continue
            if now == old or now != new:  # nothing to undo, or someone else's newer file
                continue
            write(path, old.encode("latin-1")) if old is not None else remove(path)
        remove(self.saving)
