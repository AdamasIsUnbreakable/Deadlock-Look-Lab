"""The tests themselves: which trials to run, what one trial does, and the results on disk.

A trial is the old config plus some looks, in one scene. "base" is the old config alone. Every trial opens
Deadlock, takes a picture, records a clip, measures, and closes it again. A group test measures many looks at once
first. When they cost too little together, each look only gets its picture and clip.
"""
import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import capture, clip, demo, game, replay, video
from .catalog import Catalog
from .preset import PresetError, change, digest, full, lift
from .store import STATE, Store, write
from .vconsole import Cancelled

INSTALL = Path.home() / ".local/share/Steam/steamapps/common/Deadlock/game"
# Values for one test. The game keeps some of them when it quits, so the old ones are put back.
# None: only remember the value, a later step changes it.
TEMPORARY = {"fps_max": 0, "fps_max_ui": 0, "citadel_hide_replay_hud": 1, "citadel_hud_visible": 0,
             "engine_no_focus_sleep": 0, "spec_autodirector": None, "timedemo_start": None, "timedemo_end": None}
ALL_SETTINGS = Path(__file__).resolve().parents[1] / "all-settings.json"
HIDE_HUD = [f"{name} {TEMPORARY[name]}" for name in ("citadel_hide_replay_hud", "citadel_hud_visible")]


def trial_name(ids):
    return "+".join(sorted(ids)) or "base"


def file_name(ids):
    """trial_name for a file: chosen values have characters that a file name or an address can't hold."""
    name = trial_name(ids)
    return name if re.fullmatch(r"[\w+-]{1,100}", name) else digest(name.encode())[:16]


def closest(runs, count):
    """The `count` runs with the most alike frame times, and how many ms the slowest of them is behind the fastest run
    of all. Other programs only make the game slower, so when the run left out was the fast one, these were disturbed."""
    runs = sorted(runs, key=lambda r: r["ms"])
    groups = [runs[n:n + count] for n in range(len(runs) - count + 1)]
    kept = min(groups, key=lambda g: round(g[-1]["ms"] - g[0]["ms"], 3))
    return kept, round(kept[-1]["ms"] - runs[0]["ms"], 3)


class Gpu:
    """Average load and highest memory use of an Nvidia card while the body runs. Stays empty on other cards."""

    def __enter__(self):
        self.rows = []
        try:
            self.proc = subprocess.Popen(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used",
                                          "--format=csv,noheader,nounits", "-l", "1"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            self.proc = None
            return self
        self.thread = threading.Thread(target=lambda: self.rows.extend(self.proc.stdout), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        if self.proc:
            self.proc.terminate()
            self.proc.wait()
            self.thread.join(2)
            self.proc.stdout.close()

    def result(self):
        got = [[int(n) for n in re.findall(r"\d+", row)] for row in self.rows]
        got = [row for row in got if len(row) == 2]
        if not got:
            return {}
        return {"gpu": round(sum(row[0] for row in got) / len(got)), "vram": max(row[1] for row in got)}


class Lab:
    def __init__(self, config, install=INSTALL, state=STATE):
        self.config, self.mod, self.state = config, Path(install) / "citadel", Path(state)
        self.store = Store(self.mod, self.state, video.find(Path(install).parents[3]))
        self.recording = self.state / "recording.mkv"  # big, and gone again after every test
        self.looks = {s["id"]: s for s in config["settings"]}  # the ones with a name; see look() for all of them
        self.words, self.made = json.loads(ALL_SETTINGS.read_text()), (None, None)
        self.picks_file = self.state / "picks.json"
        self.lock, self.cancel = threading.RLock(), threading.Event()
        self.job, self.message, self.worker = None, "", None

    def recover(self):
        """Clean up after a test that was cut off. Only call this when no other Look Lab can be running."""
        try:
            self.recording.unlink(missing_ok=True)
            if self.store.journal.exists() and game.stop_offline_clients():
                game.wait_and_stop(15)  # it can write video.txt while it closes
            if self.store.restore():
                self.message = "The last test was cut off. Your config is back to how it was."
                if self.store.played_since:
                    self.message += " If you changed video settings in Deadlock since then, change them again."
        except (PresetError, OSError, ValueError) as e:  # shown in the page, which still has to open
            self.message = str(e)
        try:
            self._keep_older_results()
        except (OSError, ValueError):
            pass  # no Deadlock, which the page says by itself

    def stop(self):
        """Cancel the running test and wait until the game is closed and the files are back."""
        self.cancel.set()
        if self.worker:
            self.worker.join()

    # What there is to test

    def build(self):
        return int(re.search(r"ClientVersion=(\d+)", (self.mod / "steam.inf").read_text())[1])

    def replay(self):
        """(name, scenes) of a replay that fits the installed game, or None."""
        ours, new, build = self.config["replay"], self.config["newReplay"], self.build()
        moments = [{"id": f"at{p}", "name": f"Moment {i}", "percent": p} for i, p in enumerate(new["moments"], 1)]
        for name, scenes in ((ours["file"], ours["scenes"]), (new["file"], moments)):
            path = self.mod / "replays" / f"{name}.dem"
            if path.exists() and replay.build_of(path) == build:
                return name, scenes
        return None

    def results_dir(self):
        """Results only count for the same config, video settings, game build and replay."""
        return self.state / "results" / self._key(video.picture_settings(self.store.video_baseline()))

    def _keep_older_results(self):
        """Look Lab didn't look at video.txt at first, so it can't know which settings results from then had.
        They move to the settings of now, because losing them would be worse."""
        if not self.store.video_baseline() or not self.replay():
            return
        older, newer = self.state / "results" / self._key(""), self.results_dir()
        if (older / "results.json").exists() and not newer.exists():
            older.rename(newer)

    def _key(self, settings):
        name, _scenes = self.replay()
        stamp = int((self.mod / "replays" / f"{name}.dem").stat().st_mtime)
        return digest(f"{digest(self.store.baseline())} {self.build()} {name} {stamp}{settings}".encode())[:16]

    # Chosen values

    def catalog(self):
        """Every setting there is, for the config of now."""
        gameinfo, settings = self.store.baseline(), self.store.video_baseline()
        if self.made[0] != (gameinfo, settings):
            self.made = (gameinfo, settings), Catalog(self.words, gameinfo, settings)
        return self.made[1]

    def look(self, choice):
        """A setting from settings.json or a chosen value, by id. None when there is no such thing."""
        return self.looks.get(choice) or self.catalog().look(choice)

    def picks(self):
        """The chosen values that are in the list of tests, and the ones that are saved."""
        try:
            picks = json.loads(self.picks_file.read_text())
        except (OSError, ValueError):
            picks = []
        saved = [i for i in self.store.saved() if i not in self.looks]
        return [look for look in map(self.catalog().look, dict.fromkeys([*picks, *saved])) if look]

    def pick(self, choice, wanted=True):
        """Put a chosen value in the list of tests, in place of an earlier one for the same setting, or take it out."""
        with self.lock:
            if self.job:
                raise PresetError("Wait for the test to finish first.")
            look = self.catalog().look(choice)
            if wanted and not look:
                raise PresetError("Deadlock can't use that value, or your config already has it.")
            ids = [p["id"] for p in self.picks() if p["id"] != choice and not (look and p["key"] == look["key"])]
            write(self.picks_file, json.dumps([*ids, *([choice] if wanted else [])]).encode())

    def results(self):
        """Empty without a replay, which is also what happens when Deadlock updates."""
        return self._read_results(self.results_dir()) if self.replay() else {}

    @staticmethod
    def _read_results(folder):
        try:
            return json.loads((folder / "results.json").read_text())
        except (OSError, ValueError):
            return {}

    def problem(self):
        """What stops a test right now: {"id", "text"} or None."""
        if not self.store.gameinfo.exists() or not (self.mod / "steam.inf").exists():
            return {"id": "install", "text": "Deadlock wasn't found on this PC."}
        if not self.replay():
            return {"id": "replay", "text": "Deadlock has updated, so the old replay won't play anymore."}
        if not game.firewall_on():
            return {"id": "firewall", "text": "Your firewall is off. Turn it on before testing, because Deadlock can be "
                                              "controlled over your network while a test runs."}
        return None

    def status(self):
        with self.lock:
            problem = self.problem()
            if problem and problem["id"] == "install":
                return {"problem": problem, "settings": [], "scenes": [], "results": {}, "saved": [], "job": None,
                        "message": self.message}
            old, now, found = self.store.baseline(), self.store.video_baseline(), self.replay()
            return {
                "problem": problem,
                "settings": [{**{k: look.get(k, "") for k in ("id", "name", "about", "warn", "key")},
                              "limited": self._limited(look, old, now)}
                             for look in [*self.picks(), *self.looks.values()] if "video" not in look or now],
                "scenes": found[1] if found else [],
                "results": self.results(),
                "resultsId": self.results_dir().name if found else "",
                "saved": self.store.saved(),
                "job": self.job and {**self.job, "cancelling": self.cancel.is_set(), "seconds": round(time.monotonic() - self.job["since"])},
                "message": self.message,
                "tooSmallMs": self.config["test"]["tooSmallMs"],
                "fpsMarks": self.config["fpsMarks"],
            }

    @staticmethod
    def _limited(look, gameinfo, settings):
        """Whether the old config holds this look back, in gameinfo.gi or in the video settings."""
        return "key" in look or bool(lift(gameinfo, look.get("lines", []))[1]) or video.differs(settings, look.get("video", {}))

    # Jobs

    def _start(self, job, work):
        with self.lock:
            if self.job:
                raise PresetError("A test is already running.")
            self.cancel.clear()
            self.message = ""
            self.job = {"step": "", "done": 0, "since": time.monotonic(), **job}
            self.worker = threading.Thread(target=self._run, args=(work,), daemon=True)
            self.worker.start()

    def _run(self, work):
        message = ""
        try:
            work()
        except Cancelled:
            message = "Download cancelled." if self.job["kind"] == "replay" else \
                "Test cancelled. Your config is back to how it was."
        except Exception as e:  # shown in the page, because nobody reads the terminal
            message = str(e) or type(e).__name__
        with self.lock:
            self.message, self.job = message, None

    def _step(self, **now):
        with self.lock:
            self.job.update(now)

    def measure(self, scene, trials, group=False):
        """Test each list of looks in `trials`. With `group`, test all of them together first."""
        problem = self.problem()
        if problem:
            raise PresetError(problem["text"])
        found = next((s for s in self.replay()[1] if s["id"] == scene), None)
        if not found or not all(self.look(i) for ids in trials for i in ids):
            raise PresetError("That scene or setting doesn't exist.")
        have = self.results().get(scene, {})
        todo = [ids for ids in trials if ids]
        everything = sorted({i for ids in todo for i in ids})
        group = group and len(todo) > 1
        # The same config can differ more between two evenings than most looks cost, so a group gets a fresh old config
        first = [[], everything] if group else [[]] if "base" not in have or [] in trials else []
        plan = first + todo

        def work():
            cheap = None
            for n, ids in enumerate(plan):
                # Two settings can change the same thing. The one that lost wasn't in the group test, so it gets its own
                if group and n >= len(first):
                    cheap = self._cheap(scene, everything) if self._effect(ids) <= self._effect(everything) else None
                self._step(done=n, trial=ids, clipsOnly=bool(cheap), since=time.monotonic())
                self._trial(found, ids, cheap)
        self._start({"kind": "measure", "scene": scene, "trials": len(plan), "group": group, "trial": plan[0] if plan else []}, work)

    def _cheap(self, scene, ids):
        """(name, ms) of the test of these looks together when it costs less than two tests of the same config can differ."""
        name, got = trial_name(ids), self.results().get(scene, {})
        if any(got.get(n, {}).get("disturbed") for n in ("base", name)):
            return None  # these numbers can't rule anything out
        if "base" in got and name in got and got[name]["ms"] - got["base"]["ms"] < self.config["test"]["tooSmallMs"]:
            return name, got[name]["ms"]
        return None

    def new_replay(self):
        def work():
            self._step(step="Downloading a replay")
            match = replay.recent_match((self.mod / "steam.inf").stat().st_mtime)
            target = self.mod / "replays" / f"{self.config['newReplay']['file']}.dem"
            target.parent.mkdir(exist_ok=True)
            if replay.fetch(match, target, self.cancel) != self.build():
                raise PresetError("That replay is from a different version of Deadlock. Try again in an hour.")
        self._start({"kind": "replay"}, work)

    def save(self, ids):
        with self.lock:
            if self.job:
                raise PresetError("Wait for the test to finish first.")
            if game.APP_ID in game.running_apps():
                raise PresetError("Close Deadlock first, then save.")
            looks = {i: self.look(i) for i in self._ordered(ids)}
            tried = {i for scene in self.results().values() for name in scene for i in name.split("+")} | set(self.store.saved())
            for i, look in looks.items():
                if not look:
                    raise PresetError("One of those settings doesn't fit your config anymore. Remove it, then save again.")
                if "key" in look and i not in tried:
                    raise PresetError(f"Measure {look['name']} once before you save it, so you know Deadlock still opens with it.")
            ids = [i for i, look in looks.items() if "video" not in look]
            self.store.save(ids, self._lines(ids), {i: look["video"] for i, look in looks.items() if "video" in look}, self._values(ids))

    # One trial

    def _ordered(self, ids):
        """The last one wins when two change the same thing. The order is fixed, so a save does what was tested:
        settings.json first, then chosen values, and of those the ones that also change something else first."""
        chosen = {i for i in ids if i not in self.looks}
        return [i for i in self.looks if i in ids] + sorted(chosen, key=lambda i: (-len((self.look(i) or {}).get("video", {})), i))

    def _effect(self, ids):
        """Everything these looks change together, as {(name, value)}. A line that only loses the preset's part has None."""
        lines = {**{full(line): None for line in self._lines(ids)}, **self._values(ids)}
        return {*lines.items(), *self._video(self._ordered(ids)).items()}

    def _lines(self, ids):
        """The gameinfo.gi lines behind these looks."""
        return [line for i in ids for line in self.look(i).get("lines", [])]

    def _values(self, ids):
        return {key: value for i in ids for key, value in self.look(i).get("set", {}).items()}

    def _video(self, ids):
        return {name: value for i in ids for name, value in self.look(i).get("video", {}).items()}

    def _trial(self, scene, ids, cheap=None):
        """With a `cheap` group test, (name, ms), only take the picture and clip, at the frame rate of that test."""
        problem = self.problem()  # again for every test: the firewall can be turned off halfway through a list
        if problem:
            raise PresetError(problem["text"])
        started, name = time.monotonic(), trial_name(ids)
        folder = self.results_dir()
        folder.mkdir(parents=True, exist_ok=True)
        patched, _changed = change(self.store.baseline(), self._lines(ids), self._values(ids))
        game.nothing_open()  # before any file is swapped, because an open Deadlock can write video.txt itself
        picture = f"{scene['id']}-{file_name(ids)}-{int(time.time())}.png"
        try:
            got = self._in_game(scene, patched, self._video(self._ordered(ids)), folder / picture, cheap and cheap[1])
            if cheap:
                got["group"] = cheap[0]
        finally:
            self.recording.unlink(missing_ok=True)
        results = self._read_results(folder)
        results.setdefault(scene["id"], {})[name] = {**got, "picture": picture,
                                                     "seconds": round(time.monotonic() - started)}
        write(folder / "results.json", json.dumps(results, indent=1).encode())

    def _in_game(self, scene, patched, values, picture, speed=None):
        """Without `speed` (ms per frame) the game is measured. With it, that is the speed of the clip."""
        # The clip is finished while Deadlock closes. The first `with` waits for that, also when closing fails
        with ThreadPoolExecutor(1) as aside, self.store.swap(patched, values), \
                (self.state / "console.log").open("w") as log:
            self._step(step="Opening Deadlock")
            con, old = game.launch(self.cancel, log=log), {}
            try:
                try:
                    con.wait_quiet(6, 120)
                except ConnectionError:
                    if game.no_monitor():
                        raise RuntimeError("Deadlock can't open without a monitor. Turn on a monitor and try again.") from None
                    raise
                self._remember(con, old)
                self._step(step="Loading the replay")
                got, timing = self._look(con, scene, picture, measure=speed is None)
                made = aside.submit(self._cut, picture.with_suffix(".mp4"), timing, speed or got["ms"])
            finally:
                self._put_back(con, old)
        return {**got, **made.result()}

    def _remember(self, con, old):
        for name, value in TEMPORARY.items():
            m = re.search(rf"{name}\W*=\s*\"?([\w.+-]+)", con.ask(name, settle=0.4))
            if m:
                old[name] = m[1]
                if value is not None:
                    con.ask(f"{name} {value}", settle=0.2)

    def _put_back(self, con, old):
        self._step(step="Closing Deadlock")
        con.cancel = threading.Event()  # clicking Cancel again must not stop this part
        try:
            for name, value in old.items():
                con.ask(f"{name} {value}", settle=0.2)
        except OSError:
            pass  # the game is gone already
        finally:
            closed = game.close(con)
        if not closed:
            raise RuntimeError("Deadlock didn't close. Close it yourself before the next test.")

    def _look(self, con, scene, picture, measure):
        test, (name, _scenes) = self.config["test"], self.replay()
        ticks = demo.load(con, name)
        if not ticks:
            raise RuntimeError("The replay didn't load. Try again.")
        for command in HIDE_HUD:  # opening a replay shows the HUD again
            con.ask(command, settle=0.2)
        tick = scene.get("tick") or int(ticks * scene["percent"] / 100)
        self._step(step="Taking the picture")
        if not demo.hold(con, tick):
            raise RuntimeError("The replay didn't pause. Try again.")
        if not capture.by_window(picture):
            raise RuntimeError("No picture could be taken of the Deadlock window.")
        timing = self._record(con, tick)
        if not measure:
            return {}, timing
        # The first run is up to 8% faster when no clip was recorded before it, so then there is one more, and it doesn't count
        skip = int("problem" in timing)
        runs, planned = [], test["runs"] + skip

        def benchmark():
            if runs:
                con.sleep(3)
            self._step(step=f"Measuring, run {len(runs) + 1} of {max(planned, len(runs) + 1)}")
            con.ask("citadel_hud_visible 1", settle=0.2)  # the same in every run, and like a real match
            run = demo.benchmark(con, name, tick, tick + test["ticks"])
            if not run:
                raise RuntimeError("Deadlock's benchmark gave no answer. Try again.")
            runs.append(run)

        with Gpu() as gpu:
            for _ in range(planned):
                benchmark()
            kept, behind = closest(runs[skip:], test["runs"])
            if behind > test["runsApartMs"]:  # something else kept the PC busy, so run once more and leave the odd one out
                benchmark()
                kept, behind = closest(runs[skip:], test["runs"])
        got = {k: round(sum(r[k] for r in kept) / len(kept), 3) for k in ("ms", "p95_ms")}
        if behind > test["runsApartMs"]:
            got["disturbed"] = True
        return {**got, "runs": [r["ms"] for r in runs], "p95_runs": [r["p95_ms"] for r in runs], **gpu.result()}, timing

    # The clip. A test without one still counts, so a problem here is only noted in the results.

    def _record(self, con, tick):
        want = self.config["clip"]
        self._step(step="Recording the clip")
        try:
            return clip.record(con, tick, want["seconds"], want["slowMotion"], want["recordFps"], self.recording)
        except ConnectionError:
            raise  # Deadlock itself is gone
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            return {"problem": str(e)}

    def _cut(self, target, timing, ms):
        """What the results say about the clip."""
        if "problem" in timing:
            return {"clipProblem": timing["problem"]}
        want = self.config["clip"]
        try:
            fps = clip.cut(self.recording, target, timing, want["seconds"], 1000 / ms, want["height"])
            return {"clip": target.name, "clipFps": round(fps, 1)}
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            target.unlink(missing_ok=True)
            return {"clipProblem": str(e)}
