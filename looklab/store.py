"""Everything that writes to the game folder: the swap for one test, and saving to Grimoire.

Each write is preceded by a backup in STATE. A swap and a save each leave a journal until they are done, so
restore() can put things back after a power cut. A save also remembers what the files were, so it can be changed
or undone later.
"""
import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from .preset import PresetError, digest, lift, preset_id, remember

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
    def __init__(self, mod, state=STATE):
        self.gameinfo, self.sidecar, self.state = mod / "gameinfo.gi", mod / "grimoire-performance.json", Path(state)
        self.journal, self.record = self.state / "swap.json", self.state / "saved.json"
        self.saving = self.state / "saving.json"

    # One test

    def restore(self):
        """Undo an unfinished save or swap. Returns True when it had to put gameinfo.gi back after a swap."""
        self._undo_unfinished_save()
        if not self.journal.exists():
            return False
        info = json.loads(self.journal.read_text())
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
            remove(self.journal)
            raise PresetError("Something else changed gameinfo.gi during a test, so Look Lab left it alone. "
                              f"Your old one is in {aside}.")
        if now != original:
            write(path, original)
        remove(self.journal)
        return now != original

    @contextmanager
    def swap(self, patched):
        """Run the body with `patched` as gameinfo.gi."""
        self._check_clean()
        original = self.gameinfo.read_bytes()
        write(self.state / "gameinfo.backup", original)
        write(self.journal, json.dumps({"path": str(self.gameinfo), "original": digest(original),
                                        "patched": digest(patched)}).encode())
        try:
            write(self.gameinfo, patched)
            yield
        finally:
            self.restore()

    def _check_clean(self):
        if self.journal.exists() or self.saving.exists():
            raise PresetError("An earlier test or save was not cleaned up. Close Look Lab and open it again.")

    # Saving

    def _current(self):
        """gameinfo.gi, or during a test the one that goes back afterwards."""
        return (self.state / "gameinfo.backup" if self.journal.exists() else self.gameinfo).read_bytes()

    def _record(self):
        """What the last save did, or None when there is none or the file has changed since."""
        try:
            record = json.loads(self.record.read_text())
        except (OSError, ValueError):
            return None
        return record if record["after"] == digest(self._current()) else None

    def saved(self):
        record = self._record()
        return record["ids"] if record else []

    def _before(self):
        if self._record():
            return (self.state / "saved-gameinfo.before").read_bytes(), (self.state / "saved-grimoire.before").read_bytes()
        return self._current(), read(self.sidecar)

    def baseline(self):
        """The old config: gameinfo.gi as it was before anything Look Lab saved."""
        return self._before()[0]

    def save(self, ids, names):
        """Make the saved looks exactly `ids`. An empty list puts both files back as they were."""
        self._check_clean()
        old = self._record()
        before, notes = self._before()
        preset = preset_id(before)
        if not preset or notes is None:
            raise PresetError("Grimoire's performance preset isn't applied, so there is nothing to change.")
        if old and digest(read(self.sidecar) or b"") != old["afterNotes"]:
            raise PresetError("Grimoire changed its own notes since your last save. "
                              "Apply your preset again in Grimoire, then reopen Look Lab.")
        after, after_notes, record = before, notes, None
        if ids:
            after, changed = lift(before, names)
            after_notes = remember(notes, preset, changed, after)
            write(self.state / "saved-gameinfo.before", before)
            write(self.state / "saved-grimoire.before", notes)
            record = json.dumps({"ids": ids, "after": digest(after), "afterNotes": digest(after_notes)}).encode()
        self._write_all({self.record: record, self.gameinfo: after, self.sidecar: after_notes})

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
            if now == old or now != new:  # nothing to undo, or someone else's newer file
                continue
            write(path, old.encode("latin-1")) if old is not None else remove(path)
        remove(self.saving)
