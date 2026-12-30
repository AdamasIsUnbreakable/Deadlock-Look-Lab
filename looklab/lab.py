"""The tests themselves: which trials to run, what one trial does, and the results on disk.

A trial is the old config plus some looks, in one scene. "base" is the old config alone. Every trial opens
Deadlock, takes a picture, records a clip, measures, and closes it again. A group test measures many looks at once
first. When they cost too little together, each look only gets its picture and clip.
"""
import json
import re
import subprocess
import sys
import threading
import time
import uuid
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
PROTOCOL = "hud-both-paired-v1"
HIDE_HUD = [f"{name} {TEMPORARY[name]}" for name in ("citadel_hide_replay_hud", "citadel_hud_visible")]


def trial_name(ids):
    return "+".join(sorted(ids)) or "base"


def file_name(ids):
    """trial_name for a file: chosen values have characters that a file name or an address can't hold."""
    name = trial_name(ids)
    return name if re.fullmatch(r"[\w+-]{1,100}", name) else digest(name.encode())[:16]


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
        self.steam = Path(install).parents[3]
        self.store = Store(self.mod, self.state, video.find(self.steam), self.steam)
        self.recording = self.state / "recording.mkv"  # big, and gone again after every test
        self.looks = {s["id"]: s for s in config["settings"]}  # the ones with a name; see look() for all of them
        self.words, self.made = json.loads(ALL_SETTINGS.read_text()), (None, None)
        # Pre-upgrade records may contain only one key of a multi-key look.
        self.store.required_video = {i: set(look["video"]) for i, look in self.looks.items() if "video" in look}
        for key, about in self.words["settings"].items():
            for value, extra in about.get("with", {}).items():
                self.store.required_video[f"{key}={value}"] = {key[6:], *extra}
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
                    self.message += " Check your video settings before deciding whether to change them again."
        except (PresetError, OSError, ValueError) as e:  # shown in the page, which still has to open
            self.message = str(e)

    def request_cancel(self):
        # A request that wins the lock before publication prevents the result.
        with self.lock:
            self.cancel.set()

    def stop(self):
        """Allow the full game close sequence, but never wait forever on a stuck worker."""
        # Shutdown must remain bounded even if a worker is stalled holding the lock.
        self.cancel.set()
        if self.worker:
            self.worker.join(120)
            if self.worker.is_alive():
                raise TimeoutError("Cleanup is still pending. Close Deadlock and reopen Look Lab to recover.")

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
        settings = self.store.video_baseline()
        menu = sorted((k, video.plain(v)) for k, v in video.read(settings, menu_only=True).items())
        identity = f"{PROTOCOL} account={self.store.account}"
        return self.state / "results" / self._key(video.picture_settings(settings) + repr(menu), identity)

    def _key(self, settings, protocol=""):
        name, _scenes = self.replay()
        replay_file = self.mod / "replays" / f"{name}.dem"
        stamp = int(replay_file.stat().st_mtime)
        key = f"{digest(self.store.baseline())} {self.build()} {name} {stamp}{settings}"
        if protocol:
            key += f" {protocol} {replay_file.stat().st_mtime_ns} {json.dumps(self.config, sort_keys=True)}"
        return digest(key.encode())[:16]

    def _history(self):
        """Old media stays browsable, never usable as a baseline or permission to save."""
        raw = self.store.video_baseline()
        settings = video.picture_settings(raw, video.legacy_plain)
        menu = sorted((k, video.legacy_plain(v)) for k, v in video.read(raw, menu_only=True).items())
        folders = {self._key(""), self._key(settings), self._key(settings + repr(menu), PROTOCOL),
                   self._key(video.picture_settings(raw))}
        return [{"folder": name, "scene": scene, "trial": trial, "picture": result.get("picture"),
                 "clip": result.get("clip"), "ms": result.get("ms")}
                for name in sorted(folders)
                for scene, rows in self._read_results(self.state / "results" / name).items()
                for trial, result in rows.items()]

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
        if not self.replay():
            return {}
        results = self._read_results(self.results_dir())
        # Preserve known scene names. Only the history list can use legacy media.
        for scene in self._read_results(self.state / "results" / self._key("")):
            results.setdefault(scene, {})
        return results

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
            version = self.store.save_version()
            old, now, found = self.store.baseline(), self.store.video_baseline(), self.replay()
            return {
                "problem": problem,
                "settings": [{**{k: look.get(k, "") for k in ("id", "name", "about", "warn", "key")},
                              "unavailable": bool(look.get("video", {}).keys() - video.read(now).keys()),
                              "limited": self._limited(look, old, now)}
                             for look in [*self.picks(), *self.looks.values()] if "video" not in look or now],
                "scenes": found[1] if found else [],
                "results": self.results(),
                "resultsId": self.results_dir().name if found else "",
                "saved": self.store.saved(),
                "saveVersion": version,
                "partialVideo": self.store.partial_video(),
                "history": self._history() if found else [],
                "job": self.job and {**self.job, "cancelling": self.cancel.is_set(), "seconds": round(time.monotonic() - self.job["since"])},
                "message": self.message,
                "tooSmallMs": self.config["test"]["tooSmallMs"],
                "fpsMarks": self.config["fpsMarks"],
            }

    @staticmethod
    def _limited(look, gameinfo, settings):
        """Whether the old config holds this look back, in gameinfo.gi or in the video settings."""
        if "video" in look:
            return look["video"].keys() <= video.read(settings).keys() and video.differs(settings, look["video"])
        return "set" in look or bool(lift(gameinfo, look.get("lines", []))[1])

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
        self.store.check_account()
        found = next((s for s in self.replay()[1] if s["id"] == scene), None)
        if not found or not all(self.look(i) for ids in trials for i in ids):
            raise PresetError("That scene or setting doesn't exist.")
        folder = self.results_dir()
        have = self._read_results(folder).get(scene, {})
        todo = [self._validate(ids) for ids in trials if ids]
        everything = sorted({i for ids in todo for i in ids})
        # Overlapping trials can overwrite their own timing source.
        group = group and len(todo) > 1 and len(everything) == sum(map(len, todo))
        if group:
            try:
                everything = self._validate(everything, automatic=True)
            except PresetError:  # individually valid but incompatible choices
                group = False
        # The same config can differ more between two evenings than most looks cost, so a group gets a fresh old config
        first = [[], everything] if group else [[]] if "base" not in have else []
        plan = first + todo

        def work():
            cheap = None
            for n, ids in enumerate(plan):
                if self.cancel.is_set():
                    raise Cancelled
                if group and n >= len(first):
                    cheap = None
                    if self.replay() and self.results_dir() == folder and self._effect(ids) <= self._effect(everything):
                        cheap = self._cheap(folder, scene, everything)
                self._step(done=n, trial=ids, clipsOnly=bool(cheap), since=time.monotonic())
                self._trial(found, ids, cheap, folder)
        self._start({"kind": "measure", "scene": scene, "trials": len(plan), "group": group, "trial": plan[0] if plan else []}, work)

    def _cheap(self, folder, scene, ids):
        """(name, ms) of the test of these looks together when it costs less than two tests of the same config can differ."""
        name, got = trial_name(ids), self._read_results(folder).get(scene, {})
        row = got.get(name, {})
        if row.get("ms") and abs(round(row["ms"] - row["baseline"]["ms"], 3)) < self.config["test"]["tooSmallMs"]:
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

    def save(self, ids, expected=None):
        with self.lock:
            if self.job:
                raise PresetError("Wait for the test to finish first.")
            if game.APP_ID in game.running_apps():
                raise PresetError("Close Deadlock first, then save.")
            self.store.check_account()
            self.store.check_clean()
            if expected is None:
                expected = self.store.save_version()
            self.store.check_version(expected)
            ordered = self._validate(ids)
            looks = {i: self.look(i) for i in ordered}
            saved = self.store.saved()
            previous = self.store.saved_video()["looks"]
            previous_values = {k: v for values in previous.values() for k, v in values.items()}
            results = self.results() if ordered else {}
            for i, look in looks.items():
                if "video" not in look and not self._limited(look, self.store.baseline(), b""):
                    raise PresetError(f"{look['name']} would not change this preset.")
                if "key" not in look:
                    continue
                effective = self._assignment(i, ordered)
                if i in saved:
                    if "video" in look:
                        if all(k in previous_values and video.same(previous_values[k], v) for k, v in effective.items()):
                            continue
                    elif self.store.matches_saved(look):
                        continue
                if not any(row.get("assignments", {}).get(i) == effective
                           for scene in results.values() for row in scene.values()):
                    raise PresetError(f"Measure {look['name']} with these values before saving.")
            ids = [i for i, look in looks.items() if "video" not in look]
            video_looks = {i: look["video"] for i, look in looks.items() if "video" in look}
            self.store.save(ids, self._lines(ids), video_looks, self._values(ids), expected)

    def _validate(self, ids, automatic=False):
        """A direct choice may refine a companion default, never another direct choice."""
        ordered = self._ordered(ids)
        if len(ordered) != len(ids):
            raise PresetError("Remove duplicate settings first.")
        seen = {}
        for i in ordered:
            look = self.look(i)
            if not look:
                raise PresetError("One of those settings no longer fits this config.")
            if "video" in look:
                video.require(self.store.video_baseline(), look["video"])
            direct = {full(k) for k in look.get("lines", [])} | look.get("set", {}).keys()
            if "video" in look:
                direct = {look["key"]} if "key" in look else {"video/" + k for k in look["video"]}
            direct = {k.lower() for k in direct}
            overlap = direct & seen.keys()
            # The automatic probe can shadow a named preset. Its losing look
            # still gets a separate benchmark. Never combine two direct picks.
            if overlap and not (automatic and "video" in look and all(seen[k] in self.looks for k in overlap)):
                raise PresetError("These settings overlap. Choose one value per setting.")
            seen.update(dict.fromkeys(direct, i))
        return ordered

    def _assignment(self, i, ids):
        look = self.look(i)
        if "video" in look:
            values = self._video(ids)
            return {k: values[k] for k in look["video"]}
        return look.get("set", {look["key"]: None})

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

    def _trial(self, scene, ids, cheap, folder):
        """With a `cheap` group test, (name, ms), only take the picture and clip, at the frame rate of that test."""
        problem = self.problem()  # again for every test: the firewall can be turned off halfway through a list
        if problem:
            raise PresetError(problem["text"])
        started, name = time.monotonic(), trial_name(ids)
        self.store.check_account()
        self.store.check_clean()
        if self.results_dir() != folder:
            raise PresetError("The test configuration changed. Start a new test.")
        folder.mkdir(parents=True, exist_ok=True)
        patched, _changed = change(self.store.baseline(), self._lines(ids), self._values(ids))
        game.nothing_open()  # before any file is swapped, because an open Deadlock can write video.txt itself
        picture = f"{scene['id']}-{file_name(ids)}-{uuid.uuid4().hex}.png"
        try:
            assignments = {i: self._assignment(i, ids) for i in ids if i not in self.looks}
            got = dict(self._in_game(scene, patched, self._video(self._ordered(ids)), folder / picture, cheap and cheap[1]))
            if self.cancel.is_set():
                raise Cancelled
            if cheap:
                got.update(group=cheap[0], groupMs=cheap[1])
        finally:
            self.recording.unlink(missing_ok=True)
        results = self._read_results(folder)
        rows = results.setdefault(scene["id"], {})
        if ids:
            got["baseline"] = rows["base"]
            got["assignments"] = assignments
        rows[name] = {**got, "picture": picture, "seconds": round(time.monotonic() - started)}
        data = json.dumps(results, indent=1).encode()
        with self.lock:
            if self.cancel.is_set():
                raise Cancelled
            write(folder / "results.json", data)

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
        hud = ("citadel_hide_replay_hud", "citadel_hud_visible")
        snapshot = {}
        for name in TEMPORARY:
            m = re.search(rf"{name}\W*=\s*\"?([\w.+-]+)", con.ask(name, settle=0.4))
            if name in hud and (not m or m[1].lower() not in ("0", "1", "true", "false")):
                raise PresetError(f"Could not read {name}. No HUD settings were changed.")
            if m:
                snapshot[name] = m[1]
        old.update(snapshot)
        for name in old:
            if TEMPORARY[name] is not None:
                con.ask(f"{name} {TEMPORARY[name]}", settle=0.2)

    def _put_back(self, con, old):
        self._step(step="Closing Deadlock")
        con.cancel = threading.Event()  # clicking Cancel again must not stop this part
        failed = []
        try:
            for name, value in old.items():
                try:
                    con.ask(f"{name} {value}", settle=0.2)
                except OSError:
                    failed.append(name)
        finally:
            closed = game.close(con)
        if not closed:
            raise RuntimeError("Deadlock didn't close. Close it yourself before the next test.")
        if failed and not sys.exc_info()[0]:
            raise PresetError("Could not restore " + ", ".join(failed))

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
        # Without a recording, use one unscored warm-up. The simulator cannot validate real timing.
        runs, count = [], test["runs"] + ("problem" in timing)
        with Gpu() as gpu:
            for n in range(1, count + 1):
                if n > 1:
                    con.sleep(3)
                self._step(step=f"Measuring, run {n} of {count}")
                con.ask("citadel_hud_visible 1", settle=0.2)  # the same in every run, and like a real match
                run = demo.benchmark(con, name, tick, tick + test["ticks"])
                if not run:
                    raise RuntimeError("Deadlock's benchmark gave no answer. Try again.")
                runs.append(run)
        kept = runs[-test["runs"]:]
        return {**{k: round(sum(r[k] for r in kept) / len(kept), 3) for k in ("ms", "p95_ms")},
                "runs": [r["ms"] for r in runs], "p95_runs": [r["p95_ms"] for r in runs], **gpu.result()}, timing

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
