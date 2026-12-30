import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import pretend
from looklab import clip, game, preset, replay, server, store, vconsole, video
from looklab.catalog import Catalog
from looklab.lab import Lab, trial_name

CONFIG = json.loads((pretend.ROOT / "settings.json").read_text())


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.install = pretend.make(self.dir)
        self.mod = self.install / "citadel"
        self.gameinfo, self.notes = self.mod / "gameinfo.gi", self.mod / "grimoire-performance.json"
        self.before = self.notes.read_bytes()
        self.video = self.dir / pretend.VIDEO_FILE

    def same(self):
        self.assertEqual(self.gameinfo.read_bytes(), pretend.GAMEINFO)
        self.assertEqual(self.video.read_bytes(), pretend.VIDEO)


class Preset(unittest.TestCase):
    def test_lift(self):
        new, changed = preset.lift(pretend.GAMEINFO, ["r_ssao", "SceneSystem/VolumetricFog", "RenderSystem/MinStreamingPoolSizeMB"])
        self.assertEqual(changed, {"ConVars/r_ssao": {"omit": True}, "SceneSystem/VolumetricFog": {"value": "1"},
                                   "RenderSystem/MinStreamingPoolSizeMB": {"value": "1024"}})
        want = pretend.GAMEINFO.replace(b'\tr_ssao "0"', b'\t// r_ssao "0"').replace(b'VolumetricFog "0"', b"VolumetricFog 1")
        self.assertEqual(new, want.replace(b'"500"', b'"1024"'))

    def test_lift_leaves_other_lines_alone(self):
        for names in ([], ["r_ssao_mine"], ["SceneSystem/r_ssao"], ["VolumetricFog"]):
            self.assertEqual(preset.lift(pretend.GAMEINFO, names), (pretend.GAMEINFO, {}))

    def test_lifting_twice_changes_nothing(self):
        once, _ = preset.lift(pretend.GAMEINFO, ["r_ssao", "SceneSystem/VolumetricFog"])
        self.assertEqual(preset.lift(once, ["r_ssao", "SceneSystem/VolumetricFog"]), (once, {}))


class Values(unittest.TestCase):
    """Settings changed to a chosen value."""
    WORDS = json.loads((pretend.ROOT / "all-settings.json").read_text())

    def setUp(self):
        self.catalog = Catalog(self.WORDS, pretend.GAMEINFO, pretend.VIDEO)

    def test_change(self):
        new, changed = preset.change(pretend.GAMEINFO, ["r_ssao", "r_drawropes"], {
            "ConVars/r_drawropes": "true", "ConVars/fog_max": "3", "SceneSystem/VolumetricFog": "2"})
        self.assertEqual(changed, {"ConVars/r_ssao": {"omit": True}, "ConVars/r_drawropes": {"value": "true"},
                                   "ConVars/fog_max": {"value": "3"}, "SceneSystem/VolumetricFog": {"value": "2"}})
        self.assertIn(b'\t\tr_drawropes "true" // grimoire-perf added\r\n', new)
        self.assertIn(b'VolumetricFog "2" // keep {this} // grimoire-perf was 1\r\n', new)
        self.assertIn(b'\t\tfog_max "3" // grimoire-perf added\r\n\t\t// ==== Grimoire Performance Config END', new)
        self.assertRaises(preset.PresetError, preset.change, pretend.GAMEINFO, [], {"SceneSystem/Unknown": "1"})

    def test_grimoires_pins_follow(self):
        notes = json.dumps({"presetId": "eskay", "pinnedConvars": {"a": {"value": "1", "enabled": True}, "b": {"value": "1", "enabled": True}}})
        after = json.loads(preset.remember(notes, "eskay", {"ConVars/a": {"value": "2"}, "ConVars/b": {"omit": True}}, b""))
        self.assertEqual(after["pinnedConvars"], {"a": {"value": "2", "enabled": True}, "b": {"value": "1", "enabled": False}})

    def test_what_can_be_chosen(self):
        look = self.catalog.look
        self.assertEqual(look("ConVars/r_drawropes=1")["set"], {"ConVars/r_drawropes": "1"})
        self.assertEqual(look("ConVars/r_drawropes")["lines"], ["ConVars/r_drawropes"])
        self.assertEqual(look("video/r_citadel_dlss_settings_mode=4")["video"], {"r_citadel_dlss_settings_mode": "4", "mat_viewportscale": "1.0"})
        for bad in ("ConVars/r_drawropes=0", "ConVars/r_drawropes=2", 'ConVars/r_texture_pool_size=1" // x', "ConVars/r_texture_pool_size=nan",
                    "ConVars/r_texture_pool_size=1\n", "ConVars/r_citadel_shadow_quality=2", "ConVars/lb_enable_lights=1", "ConVars/fps_max=5",
                    "ConVars/r_texture_pool_size=١٢", "video/defaultres=1", "video/Version=1", "ConVars/sv_cheats=1", "mat_viewportscale", ""):
            self.assertIsNone(look(bad), bad)

    def test_capitals_do_not_make_a_second_line(self):
        catalog = Catalog(self.WORDS, pretend.GAMEINFO.replace(b"r_drawropes", b"R_DrawRopes"), pretend.VIDEO)
        self.assertEqual([key for key in catalog.keys if key.lower() == "convars/r_drawropes"], ["ConVars/R_DrawRopes"])

    def test_every_offered_value_works(self):
        for row in self.catalog.all():
            for value, _name in row["choices"]:
                if not row["ignored"] and not video.same(value, row["now"]):
                    self.assertTrue(self.catalog.look(f"{row['key']}={value}"), (row["key"], value))
            if row["undo"] and not row["ignored"]:
                self.assertTrue(self.catalog.look(row["key"]), row["key"])


class Store(Case):
    def setUp(self):
        super().setUp()
        self.store = store.Store(self.mod, self.dir / "state")

    def test_swap_puts_back_on_error(self):
        with self.assertRaises(KeyError), self.store.swap(b"test"):
            self.assertEqual(self.gameinfo.read_bytes(), b"test")
            self.assertEqual(self.store.baseline(), pretend.GAMEINFO)
            raise KeyError
        self.same()

    def cut_off(self):
        with mock.patch.object(self.store, "restore"), self.store.swap(b"test"):
            pass

    def test_restore_after_a_power_cut(self):
        self.cut_off()
        self.assertTrue(store.Store(self.mod, self.dir / "state").restore())
        self.same()

    def test_restore_leaves_someone_elses_change_alone(self):
        self.cut_off()
        self.gameinfo.write_bytes(b"new from Grimoire")
        self.assertRaises(preset.PresetError, self.store.restore)
        self.assertEqual(self.gameinfo.read_bytes(), b"new from Grimoire")
        kept = list((self.dir / "state").glob("gameinfo-*.backup"))
        self.assertEqual([f.read_bytes() for f in kept], [pretend.GAMEINFO])
        with self.store.swap(b"next test"):  # and Look Lab still works afterwards
            pass
        self.assertEqual(self.gameinfo.read_bytes(), b"new from Grimoire")

    def test_restore_when_the_file_is_gone(self):
        self.cut_off()
        self.gameinfo.unlink()
        self.assertTrue(self.store.restore())
        self.same()

    def files(self):
        return self.gameinfo.read_bytes(), self.notes.read_bytes(), self.store.saved(), self.store.baseline()

    def test_a_failed_or_cut_off_save_changes_nothing(self):
        """Stops a save at every write, for a first save, a second one and an undo."""
        real = store.write
        for start in ([], ["a"]):
            for ids, names in ((["b"], ["fog_enable"]), ([], [])):
                for power_cut in (False, True):
                    for stop in range(1, 9):
                        self.store.save(start, ["r_ssao"] if start else [])
                        before, count = self.files(), 0

                        def failing(path, data):
                            nonlocal count
                            count += 1
                            if count == stop or power_cut and count > stop:
                                raise OSError("disk full")
                            real(path, data)
                        with self.subTest(start=start, ids=ids, power_cut=power_cut, stop=stop):
                            with mock.patch.object(store, "write", failing):
                                try:
                                    self.store.save(ids, names)
                                    continue  # it needed fewer writes than that
                                except OSError:
                                    pass
                            self.store = store.Store(self.mod, self.dir / "state")
                            self.store.restore()
                            self.assertEqual(self.files(), before)
                            self.store.save([], [])
                            self.same()

    def test_save_change_and_undo(self):
        self.store.save(["a"], ["r_ssao"])
        notes = json.loads(self.notes.read_text())
        self.assertEqual(notes["overridesByPreset"], {"eskay": {"ConVars/r_ssao": {"omit": True}}})
        self.assertEqual(notes["contentHash"], preset.digest(self.gameinfo.read_bytes()))
        self.assertEqual((self.store.saved(), self.store.baseline()), (["a"], pretend.GAMEINFO))
        self.store.save(["b"], ["fog_enable"])
        self.assertEqual(self.gameinfo.read_bytes(), preset.lift(pretend.GAMEINFO, ["fog_enable"])[0])
        self.assertNotIn("r_ssao", self.notes.read_text())
        self.store.save([], [])
        self.same()
        self.assertEqual((self.notes.read_bytes(), self.store.saved()), (self.before, []))

    def test_a_change_by_grimoire_starts_over(self):
        self.store.save(["a"], ["r_ssao"])
        self.gameinfo.write_bytes(pretend.GAMEINFO + b"// new\r\n")
        self.assertEqual(self.store.saved(), [])
        self.assertTrue(self.store.baseline().endswith(b"// new\r\n"))

    def test_no_save_when_grimoire_changed_its_notes(self):
        self.store.save(["a"], ["r_ssao"])
        now = self.gameinfo.read_bytes()
        self.notes.write_text('{"presetId":"eskay","pinnedConvars":{}}')
        self.assertRaises(preset.PresetError, self.store.save, [], [])
        self.assertEqual(self.gameinfo.read_bytes(), now)

    def test_save_without_a_preset(self):
        """Grimoire's preset can be turned off. Look Lab then writes its own lines, and Grimoire's notes stay as they are."""
        plain = b'"GameInfo"\r\n{\r\n\tConVars\r\n\t{\r\n\t\tr_mine "1"\r\n\t}\r\n}\r\n'
        self.gameinfo.write_bytes(plain)
        self.store.save(["ConVars/r_ssao=0"], [], None, {"ConVars/r_ssao": "0", "ConVars/r_mine": "2"})
        self.assertEqual(self.gameinfo.read_bytes(), plain.replace(b'\t\tr_mine "1"', b'\t\tr_ssao "0" // set with Look Lab\r\n\t\tr_mine "2"'))
        self.assertEqual(self.store.saved(), ["ConVars/r_ssao=0"])
        self.assertEqual(self.notes.read_bytes(), self.before)
        self.store.save([], [])
        self.assertEqual(self.gameinfo.read_bytes(), plain)

    def test_turning_the_preset_off_after_a_save(self):
        """The file is Grimoire's again, so there is nothing saved and nothing to undo over it."""
        self.store.save(["a"], ["r_ssao"])
        self.gameinfo.write_bytes(b'"GameInfo"\n{\n\tConVars\n\t{\n\t}\n}\n')
        self.assertEqual(self.store.saved(), [])
        self.assertEqual(self.store.baseline(), self.gameinfo.read_bytes())


class Game(unittest.TestCase):
    def test_running_apps(self):
        procs = [(1, ["reaper", "SteamLaunch", "AppId=620"]), (2, ["Z:\\game\\bin\\win64\\deadlock.exe"]),
                 (3, ["zsh", "-c", "ps | grep deadlock.exe; SteamLaunch AppId=1"])]
        self.assertEqual(game.running_apps(procs), {"620", game.APP_ID})

    def test_never_starts_over_a_running_game(self):
        with mock.patch.object(game, "running_apps", return_value={"620"}), mock.patch.object(game.subprocess, "Popen") as popen:
            self.assertRaises(RuntimeError, game.launch, threading.Event())
            popen.assert_not_called()

    def test_leaves_a_normal_game_alone(self):
        with mock.patch.object(game, "running_apps", return_value=set()), mock.patch.object(game.subprocess, "Popen"), \
                mock.patch.object(game, "client_processes", return_value=[(1, ["deadlock.exe"])]), \
                mock.patch.object(game.os, "kill") as kill:
            self.assertRaisesRegex(RuntimeError, "normal mode", game.launch, threading.Event())
            kill.assert_not_called()

    def test_closes_only_its_own_game(self):
        exe = "Z:\\game\\bin\\win64\\deadlock.exe"
        found = [(1, [exe]), (2, [exe, "-insecure"]), (3, [exe, "-insecure", "-novid", "-vconsole"])]
        with mock.patch.object(game, "client_processes", return_value=found), mock.patch.object(game.os, "kill") as kill:
            game.stop_offline_clients()
        kill.assert_called_once_with(3, signal.SIGTERM)

    def test_cancelled_before_it_opens(self):
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(game, "running_apps", return_value=set()), mock.patch.object(game.subprocess, "Popen") as popen:
            self.assertRaises(vconsole.Cancelled, game.launch, cancel)
            popen.assert_not_called()

    def test_firewall(self):
        conf = Path(tempfile.mkdtemp()) / "ufw.conf"
        self.assertFalse(game.firewall_on(conf))
        for text, on in (("# x\nENABLED=yes\n", True), ("ENABLED=no\n", False), ("#ENABLED=yes\n", False)):
            conf.write_text(text)
            self.assertEqual(game.firewall_on(conf), on)

    def test_no_monitor(self):
        drm = Path(tempfile.mkdtemp())
        self.assertFalse(game.no_monitor(drm))  # nothing to read, so don't guess
        for name, state in (("card1-DP-1", "disconnected"), ("card1-Writeback-1", "unknown")):
            (drm / name).mkdir()
            (drm / name / "status").write_text(state + "\n")
        self.assertTrue(game.no_monitor(drm))
        (drm / "card1-DP-1/status").write_text("connected\n")
        self.assertFalse(game.no_monitor(drm))


class Video(Case):
    FULL = {"r_citadel_dlss_settings_mode": "4", "mat_viewportscale": "1.0"}

    def setUp(self):
        super().setUp()
        self.store = store.Store(self.mod, self.dir / "state", self.video)

    def test_change(self):
        new = video.change(pretend.VIDEO, {**self.FULL, "r_citadel_shadow_quality": "2.0", "missing": "1"})
        self.assertEqual(new, pretend.VIDEO.replace(b'mode"\t\t"3"', b'mode"\t\t"4"').replace(b"0.670000", b"1.0"))
        self.assertTrue(video.differs(pretend.VIDEO, self.FULL))
        self.assertFalse(video.differs(new, self.FULL))
        self.assertEqual(video.find(self.dir / "Steam"), self.video)

    def test_a_power_cut_during_a_test(self):
        with mock.patch.object(self.store, "restore"), self.store.swap(b"test", self.FULL):
            self.assertEqual(self.store.video_baseline(), pretend.VIDEO)
        self.video.write_bytes(b"the game wrote this")
        self.assertTrue(store.Store(self.mod, self.dir / "state").restore())
        self.same()

    def test_save_and_undo(self):
        looks = {"full": self.FULL, "shadows": {"r_citadel_shadow_quality": "3"}}
        self.store.save(["a"], ["fog_enable"], looks)
        self.assertEqual(self.store.saved(), ["full", "shadows", "a"])
        self.assertEqual(self.store.video_baseline(), pretend.VIDEO)
        # The game writes the file again, and someone changed the shadows in its menu
        self.video.write_bytes(video.change(self.video.read_bytes(), {"r_citadel_shadow_quality": "1"}) + b"// newer\n")
        self.assertEqual(self.store.saved(), ["full", "a"])
        with self.store.swap(b"test", {"r_dlss_preset": "10"}):
            now = video.read(self.video.read_bytes())
            self.assertEqual((now["r_dlss_preset"], now["mat_viewportscale"], now["r_citadel_shadow_quality"]), ("10", "0.670000", "1"))
        self.assertEqual(video.read(self.video.read_bytes())["mat_viewportscale"], "1.0")
        self.store.save([], [], {})
        self.assertEqual(self.video.read_bytes(), video.change(pretend.VIDEO, {"r_citadel_shadow_quality": "1"}) + b"// newer\n")
        self.assertEqual((self.store.saved(), self.gameinfo.read_bytes()), ([], pretend.GAMEINFO))

    def test_only_video_settings_leave_grimoire_alone(self):
        self.notes.unlink()
        self.store.save([], [], {"full": self.FULL})
        self.assertEqual((self.store.saved(), self.gameinfo.read_bytes()), (["full"], pretend.GAMEINFO))
        self.store.save([], [], {})
        self.same()

    def cut_off(self, values):
        with mock.patch.object(self.store, "restore"), self.store.swap(b"test", values):
            pass

    def test_one_damaged_backup_does_not_keep_the_other_file(self):
        for name, back in (("video.backup", lambda: self.gameinfo.read_bytes() == pretend.GAMEINFO),
                           ("gameinfo.backup", lambda: self.video.read_bytes() == pretend.VIDEO)):
            with self.subTest(name):
                self.cut_off(self.FULL)
                good = (self.dir / "state" / name).read_bytes()
                (self.dir / "state" / name).write_bytes(b"damaged")
                self.assertRaisesRegex(preset.PresetError, "damaged", self.store.restore)
                self.assertTrue(back())
                (self.dir / "state" / name).write_bytes(good)
                self.assertTrue(self.store.restore())
                self.same()
                self.assertFalse(self.store.journal.exists())

    def test_deadlock_still_open_after_a_test(self):
        """It writes the test's settings again when it closes, so the backup has to stay in use until then."""
        with mock.patch.object(game, "running_apps", return_value={game.APP_ID}):
            with self.assertRaisesRegex(preset.PresetError, "still open"), self.store.swap(b"test", self.FULL):
                swapped = self.video.read_bytes()
            self.same()
            self.assertEqual(self.store.video_baseline(), pretend.VIDEO)
        self.video.write_bytes(swapped)
        self.gameinfo.write_bytes(pretend.GAMEINFO + b"// Grimoire\r\n")  # already back, so this is not from the test
        self.assertEqual(self.store.baseline(), self.gameinfo.read_bytes())
        self.assertTrue(store.Store(self.mod, self.dir / "state", self.video).restore())
        self.assertEqual(self.video.read_bytes(), pretend.VIDEO)
        self.assertTrue(self.gameinfo.read_bytes().endswith(b"// Grimoire\r\n"))

    def test_a_failed_or_cut_off_save_changes_nothing(self):
        """Also when the game wrote video.txt again before Look Lab could clean up."""
        real = store.write
        shadows = {"shadows": {"r_citadel_shadow_quality": "3"}}
        for start in ({}, shadows):
            for played in (False, True):
                for stop in range(1, 12):
                    self.store.save(["a"] if start else [], ["r_ssao"] if start else [], start)
                    before, count = (self.video.read_bytes(), self.gameinfo.read_bytes(), self.store.saved()), 0

                    def failing(path, data):
                        nonlocal count
                        count += 1
                        if count >= stop:
                            raise OSError("power cut")
                        real(path, data)
                    with self.subTest(start=start, played=played, stop=stop):
                        with mock.patch.object(store, "write", failing), mock.patch.object(store, "remove", side_effect=OSError):
                            self.assertRaises(OSError, self.store.save, ["b"], ["fog_enable"], {"full": self.FULL})
                        if played:
                            self.video.write_bytes(self.video.read_bytes() + b"// played\n")
                        self.store = store.Store(self.mod, self.dir / "state", self.video)
                        self.store.restore()
                        self.assertEqual((video.read(self.video.read_bytes()), self.gameinfo.read_bytes(), self.store.saved()),
                                         (video.read(before[0]), *before[1:]))
                        self.store.save([], [], {})
                        self.assertEqual(video.read(self.video.read_bytes()), video.read(pretend.VIDEO))

    def test_saves_from_before_there_were_video_settings(self):
        store.Store(self.mod, self.dir / "state").save(["fog"], ["fog_enable"])
        saved = self.gameinfo.read_bytes()
        self.assertEqual(self.store.saved(), ["fog"])
        self.notes.write_text(self.notes.read_text() + " ")  # Grimoire's notes have no part in a video setting
        self.store.save(["fog"], ["fog_enable"], {"full": self.FULL})
        self.assertEqual((self.store.saved(), self.gameinfo.read_bytes()), (["full", "fog"], saved))
        self.notes.write_text(self.notes.read_text()[:-1])
        self.store.save([], [], {})
        self.same()
        self.assertEqual(self.notes.read_bytes(), self.before)

    def test_the_account_steam_uses(self):
        other = self.dir / pretend.VIDEO_FILE.replace("userdata/1/", "userdata/2/")
        other.parent.mkdir(parents=True)
        other.write_bytes(pretend.VIDEO)
        os.utime(self.video, (1, 1))
        users = self.dir / "Steam/config/loginusers.vdf"
        users.parent.mkdir()
        for current, want in ((0, self.video), (1, other)):
            users.write_text('"users"\n{\n' + "".join(
                f'\t"{video.FIRST_ACCOUNT + n + 1}"\n\t{{\n\t\t"PersonaName"\t\t"a}}b"\n\t\t"MostRecent"\t\t"{int(n == current)}"\n\t}}\n'
                for n in (0, 1)) + "}\n")
            self.assertEqual(video.find(self.dir / "Steam"), want)
        self.store.save([], [], {"full": self.FULL})
        self.video, first = other, self.video
        self.assertEqual(store.Store(self.mod, self.dir / "state", other).saved(), [])  # saved in the first one only
        self.video = first
        self.store.save([], [], {})
        self.same()

    def test_no_video_settings(self):
        lab = Lab(CONFIG, self.install, self.dir / "state")
        self.video.unlink()
        self.assertNotIn("resolution", [s["id"] for s in lab.status()["settings"]])
        with lab.store.swap(b"test"):
            pass
        self.assertFalse(self.video.exists())
        for go in (lambda: lab.store.swap(b"test", self.FULL).__enter__(), lambda: lab.store.save([], [], {"full": self.FULL})):
            self.assertRaisesRegex(preset.PresetError, "weren't found", go)

    def test_same_settings_written_differently(self):
        self.assertEqual(video.picture_settings(pretend.VIDEO), video.picture_settings(pretend.VIDEO.replace(b"0.670000", b"0.67")))

    def test_says_when_the_game_was_played_after_a_cut_off_test(self):
        for played in (False, True):
            self.cut_off(self.FULL)
            if played:
                self.video.write_bytes(self.video.read_bytes() + b"// played\n")
            lab = Lab(CONFIG, self.install, self.dir / "state")
            lab.recover()
            self.assertEqual("change them again" in lab.message, played)
            self.assertIn("back to how it was", lab.message)
            self.same()

    def test_older_results_still_count(self):
        lab = Lab(CONFIG, self.install, self.dir / "state")
        older = self.dir / "state/results" / lab._key("")
        older.mkdir(parents=True)
        (older / "results.json").write_text('{"neon": {}}')
        lab.recover()  # video.txt is newer than the results, because the game writes it every time
        self.assertEqual(lab.status()["results"], {"neon": {}})


class Whole(Case):
    """The real code from the page down to the console, with the pretend game."""

    def setUp(self):
        super().setUp()
        config = json.loads(json.dumps(CONFIG))
        for patch in (mock.patch.dict(os.environ, PATH=f"{self.dir / 'bin'}:{os.environ['PATH']}"),
                      mock.patch.object(game, "firewall_on", return_value=True),
                      mock.patch.object(vconsole.VConsole, "sleep", lambda con, s: (con.check(), time.sleep(min(s, .06)))),
                      mock.patch.object(vconsole.VConsole, "wait_quiet", lambda con, *_: con.check())):
            patch.start()
            self.addCleanup(patch.stop)
        self.lab = Lab(config, self.install, self.dir / "state")
        self.page = server.make(self.lab, 0)
        threading.Thread(target=self.page.serve_forever, daemon=True).start()
        self.addCleanup(self.page.server_close)
        self.addCleanup(self.page.shutdown)
        self.addCleanup(self.lab.stop)

    def call(self, path, body=None, **headers):
        if path == "/api/save" and "saveVersion" not in body:
            body = {**body, "saveVersion": self.call("/api/state")["saveVersion"]}
        url = f"http://127.0.0.1:{self.page.server_port}{path}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data, {"X-Look-Lab": "1", **headers})
        try:
            with urllib.request.urlopen(request) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return {"code": e.code, **json.load(e)}

    def wait(self, until=lambda s: not s["job"], timeout=40):
        # Keep the original timeout for each trial. A five-launch job can
        # legitimately take longer on a slow runner, even while making progress.
        end, done = time.monotonic() + timeout, 0
        while time.monotonic() < end:
            state = self.call("/api/state")
            if state["job"] and state["job"]["done"] > done:
                done = state["job"]["done"]
                end = time.monotonic() + timeout
            if until(state):
                return state
            time.sleep(0.05)
        self.lab.stop()
        self.fail(f"still waiting: {state['job']} {state['message']}")

    def test_stale_save_rejected_before_any_write(self):
        state = self.call("/api/save", {"ids": ["resolution", "fog"]})
        self.assertCountEqual(state["saved"], ["resolution", "fog"])
        self.video.write_bytes(video.change(self.video.read_bytes(), {"mat_viewportscale": "0.8"}))
        before = self.gameinfo.read_bytes(), self.video.read_bytes(), self.notes.read_bytes()
        for version in (state.get("saveVersion"), None):
            response = self.call("/api/save", {"ids": ["resolution"], "saveVersion": version})
            self.assertEqual(response.get("code"), 409)
            self.assertEqual((self.gameinfo.read_bytes(), self.video.read_bytes(), self.notes.read_bytes()), before)
        self.assertIn("fog", self.call("/api/state")["saved"])

    def test_chosen_values(self):
        self.assertIn("ConVars/r_drawropes", [s["key"] for s in self.call("/api/all")["settings"]])
        self.assertEqual(self.call("/api/pick", {"id": "ConVars/r_drawropes=7", "wanted": True})["code"], 409)
        self.call("/api/pick", {"id": "ConVars/r_texture_pool_size=900", "wanted": True})
        self.call("/api/pick", {"id": "ConVars/r_drawropes", "wanted": True})
        self.call("/api/pick", {"id": "video/r_dlss_preset=10", "wanted": True})
        state = self.call("/api/pick", {"id": "ConVars/r_texture_pool_size=1600", "wanted": True})  # in place of 900
        ids = ["ConVars/r_drawropes", "video/r_dlss_preset=10", "ConVars/r_texture_pool_size=1600"]
        self.assertEqual([s["id"] for s in state["settings"] if s["key"]], ids)
        self.assertIn("Measure", self.call("/api/save", {"ids": ids})["error"])
        self.same()
        self.call("/api/measure", {"scene": "neon", "trials": [ids]})
        state = self.wait()
        self.assertEqual(state["message"], "")
        self.same()
        self.assertEqual(state["results"]["neon"][trial_name(ids)]["ms"], 7.95)
        self.assertTrue((self.dir / "state/results" / state["resultsId"] / state["results"]["neon"][trial_name(ids)]["picture"]).exists())
        self.assertEqual(sorted(self.call("/api/save", {"ids": ids})["saved"]), sorted(ids))
        self.assertIn(b'r_texture_pool_size "1600" // grimoire-perf added', self.gameinfo.read_bytes())
        self.assertIn(b'// r_drawropes "false"', self.gameinfo.read_bytes())
        self.assertIn(b'r_dlss_preset"\t\t"10"', self.video.read_bytes())
        state = self.call("/api/pick", {"id": ids[0], "wanted": False})
        self.assertIn(ids[0], [s["id"] for s in state["settings"]])  # it stays in the list while it is saved
        self.call("/api/save", {"ids": []})
        self.same()

    def test_two_settings_that_change_the_same_thing(self):
        """The saved result is the tested one, whatever the order, and a group test says nothing about the one that lost."""
        full, scale = "video/r_citadel_dlss_settings_mode=4", "video/mat_viewportscale=0.5"
        for ids in ([full, scale], [scale, full]):
            with mock.patch.object(self.lab, "_in_game", return_value={"ms": 8}) as test:
                self.call("/api/measure", {"scene": "neon", "trials": [ids]})
                self.wait()
            self.call("/api/save", {"ids": ids})
            now = video.read(self.video.read_bytes())
            self.assertEqual(test.call_args[0][2], {name: now[name] for name in ("r_citadel_dlss_settings_mode", "mat_viewportscale")})
            self.assertEqual(now["mat_viewportscale"], "0.5")
            self.call("/api/save", {"ids": []})
            self.same()
        with mock.patch.object(self.lab, "_in_game", return_value={"ms": 8}) as test:
            self.call("/api/measure", {"scene": "neon", "trials": [["resolution"], [scale], ["fog"]], "group": True})
            self.wait()
        self.assertEqual([call[0][4] for call in test.call_args_list], [None, None, None, 8, 8])

    def test_undo_after_an_update(self):
        """The old replay doesn't play anymore, but a save can still be undone."""
        self.call("/api/save", {"ids": ["fog", "resolution"]})
        (self.mod / "steam.inf").write_text("ClientVersion=7000\n")
        self.assertEqual(self.call("/api/save", {"ids": []})["saved"], [])
        self.same()

    def test_measure_and_save(self):
        self.call("/api/measure", {"scene": "neon", "trials": [["shadows"], ["fog", "contact"]]})
        self.assertEqual(self.call("/api/measure", {"scene": "neon", "trials": [[]]})["code"], 409)
        self.assertEqual(self.call("/api/save", {"ids": ["fog"]})["code"], 409)
        state = self.wait()
        self.assertEqual(state["message"], "")
        self.same()
        got = {name: r["ms"] for name, r in state["results"]["neon"].items()}
        self.assertEqual(got, {"base": 7.9, "shadows": 8.52, "contact+fog": 8.6})
        base = state["results"]["neon"]["base"]
        self.assertEqual((base["gpu"], base["vram"]), (63, 5120))
        with urllib.request.urlopen(f"http://127.0.0.1:{self.page.server_port}/pictures/{state['resultsId']}/{base['picture']}") as r:
            self.assertTrue(r.read())
        for r in state["results"]["neon"].values():
            self.assertTrue(r["clip"].endswith(".mp4"), r)
            self.assertAlmostEqual(r["clipFps"], 1000 / r["ms"], delta=.1)
        self.assertFalse((self.dir / "state/recording.mkv").exists())
        clip = f"http://127.0.0.1:{self.page.server_port}/pictures/{state['resultsId']}/{base['clip']}"
        for ask, code, text in (("bytes=2-4", 206, b"234"), ("bytes=7-", 206, b"789"), ("bytes=50-", 200, b"0123456789"),
                                ("bytes=5-2", 200, b"0123456789")):
            with urllib.request.urlopen(urllib.request.Request(clip, headers={"Range": ask})) as r:
                self.assertEqual((r.status, r.read()), (code, text))
        commands = (self.dir / "commands").read_text().split("\n")
        self.assertLess(commands.index("demo_timescale 0.25"), commands.index("demo_timescale 1"))
        self.assertLess(commands.index("demo_timescale 1"), commands.index("timedemo replays/looklab_probe"))
        self.assertIn("demo_gototick 98200", commands)
        self.assertIn("timedemo_end 100120", commands)
        opened = commands.index("playdemo replays/looklab_probe")
        before_picture = commands[opened:commands.index("demo_gototick 98200")]
        for command in ("citadel_hide_replay_hud 1", "citadel_hud_visible 0"):
            self.assertIn(command, before_picture)
        hud = ""
        for command in commands:
            if command.startswith("citadel_hud_visible "):
                hud = command
            elif command.startswith(("demo_timescale 0.25", "timedemo ")):
                self.assertEqual(hud, f"citadel_hud_visible {int(command.startswith('timedemo '))}")
        for command in ("citadel_hide_replay_hud false", "citadel_hud_visible true"):
            self.assertEqual(commands.count(command), commands.count("quit"))
        self.assertEqual(commands.count("quit"), 3)
        self.assertEqual(commands.count("fps_max 240"), 3)
        self.assertGreater(commands.index("fps_max 240"), commands.index("fps_max 0"))
        self.assertEqual(self.call("/api/save", {"ids": ["fog"]})["saved"], ["fog"])
        self.assertEqual(self.call("/api/state")["results"], state["results"])
        self.assertEqual(self.call("/api/save", {"ids": []})["saved"], [])
        self.same()

    def runs(self):
        return (self.dir / "commands").read_text().split("\n").count("timedemo replays/looklab_probe")

    def test_a_cheap_group_only_gets_clips(self):
        self.call("/api/measure", {"scene": "neon", "trials": [["cables"], ["textures"], ["bloom"]], "group": True})
        state = self.wait()
        self.assertEqual(state["message"], "")
        got = state["results"]["neon"]
        self.assertEqual({k: r.get("ms") for k, r in got.items()},
                         {"base": 7.9, "bloom+cables+textures": 7.99, "cables": None, "textures": None, "bloom": None})
        self.assertEqual(self.runs(), 4)
        for name in ("cables", "textures", "bloom"):
            self.assertEqual(got[name]["group"], "bloom+cables+textures")
            self.assertAlmostEqual(got[name]["clipFps"], 1000 / 7.99, delta=.1)
        self.same()
        self.call("/api/measure", {"scene": "neon", "trials": [["cables"]]})
        self.assertEqual(self.wait()["results"]["neon"]["cables"]["ms"], 7.95)

    def test_a_costly_group_is_measured_one_by_one(self):
        self.call("/api/measure", {"scene": "neon", "trials": []})
        first = self.wait()["results"]["neon"]["base"]["picture"]
        time.sleep(1)
        self.call("/api/measure", {"scene": "neon", "trials": [["fog"], ["cables"]], "group": True})
        got = self.wait()["results"]["neon"]
        self.assertEqual({k: r["ms"] for k, r in got.items()}, {"base": 7.9, "cables+fog": 8.17, "fog": 8.12, "cables": 7.95})
        self.assertNotEqual(got["base"]["picture"], first)  # a group is compared with a fresh old config

    def test_a_clip_that_fails_while_deadlock_closes(self):
        for problem, close, text in ((RuntimeError("no space"), True, ""), (RuntimeError("no space"), False, "didn't close")):
            real = game.close
            with self.subTest(text), mock.patch.object(clip, "cut", side_effect=problem), \
                    mock.patch.object(game, "close", lambda con, close=close: real(con) and close):
                self.call("/api/measure", {"scene": "neon", "trials": [["fog"]]})
                state = self.wait()
                if text:
                    self.assertIn(text, state["message"])
                else:
                    self.assertEqual(state["message"], "")
                self.assertFalse(self.lab.recording.exists())
                self.same()
        self.assertEqual(state["results"]["neon"]["fog"]["clipProblem"], "no space")

    def test_video_settings(self):
        self.call("/api/measure", {"scene": "neon", "trials": [["resolution"], ["resolution", "fog"]]})
        state = self.wait()
        self.assertEqual({k: r["ms"] for k, r in state["results"]["neon"].items()}, {"base": 7.9, "resolution": 9.3, "fog+resolution": 9.52})
        self.same()
        self.assertEqual(self.call("/api/save", {"ids": ["resolution", "fog"]})["saved"], ["resolution", "fog"])
        self.assertEqual(self.call("/api/state")["results"], state["results"])
        self.call("/api/save", {"ids": []})
        self.same()

    def test_a_test_counts_without_a_clip(self):
        with mock.patch.object(clip, "encoder", side_effect=FileNotFoundError("no ffmpeg")):
            self.call("/api/measure", {"scene": "neon", "trials": []})
            base = self.wait()["results"]["neon"]["base"]
        self.assertEqual((base["ms"], base["clipProblem"]), (7.9, "no ffmpeg"))
        self.assertEqual(len(base["runs"]), 3)  # the simulator gives the unscored warm-up a different time
        self.assertNotIn("clip", base)

    def test_a_recording_that_stops_by_itself(self):
        """The test counts, says why there is no clip, and is measured at normal speed."""
        (self.dir / "bin/ffmpeg").write_text('#!/bin/bash\n[[ "$*" == *x11grab* ]] && echo "BadMatch" >&2 && exit 1\nexit 0\n')
        self.lab.recording.parent.mkdir(exist_ok=True)
        self.lab.recording.write_text("an old recording")
        self.call("/api/measure", {"scene": "neon", "trials": []})
        base = self.wait()["results"]["neon"]["base"]
        self.assertEqual((base["ms"], base["clipProblem"]), (7.9, "The recording stopped by itself. BadMatch"))
        self.assertFalse(self.lab.recording.exists())
        commands = [c for c in (self.dir / "commands").read_text().split("\n") if c.startswith(("demo_timescale", "timedemo "))]
        self.assertEqual(commands[1:3], ["demo_timescale 1", "timedemo replays/looklab_probe"])

    def test_a_crash_or_cancel_while_recording(self):
        """Says what really happened, also when Deadlock is already gone while the recording stops."""
        stop = clip.Recorder.stop
        for cancel, text in ((True, "cancelled"), (False, "closed by itself")):
            real, cons = clip.demo.tick_now, []

            def gone(recorder):
                stop(recorder)
                for _ in range(2):  # a closed connection only refuses the second one
                    with contextlib.suppress(OSError):
                        cons[-1].send("too late")
                    time.sleep(.1)
                return ""

            def die(con, cancel=cancel):
                cons.append(con)
                now = real(con)
                con.send("die")
                time.sleep(.3)
                if cancel:
                    self.lab.cancel.set()
                return now
            with self.subTest(text), mock.patch.object(clip.Recorder, "stop", gone), mock.patch.object(clip.demo, "tick_now", die):
                self.call("/api/measure", {"scene": "neon", "trials": []})
                state = self.wait()
                self.assertIn(text, state["message"])
                self.assertEqual(state["results"], {})
                self.assertFalse(self.lab.recording.exists())
            self.same()

    def test_an_old_recording_is_removed_at_the_start(self):
        self.lab.recording.parent.mkdir(exist_ok=True)
        self.lab.recording.write_text("cut off")
        self.lab.recover()
        self.assertFalse(self.lab.recording.exists())

    def test_cancel_while_recording(self):
        self.call("/api/measure", {"scene": "neon", "trials": []})
        self.wait(lambda s: s["job"]["step"].startswith("Recording") and (self.dir / "commands").read_text().count("demo_timescale"))
        self.call("/api/cancel", {})
        self.assertIn("cancelled", self.wait()["message"])
        self.assertEqual((self.dir / "commands").read_text().split("\n")[-2], "quit")
        self.assertFalse((self.dir / "state/recording.mkv").exists())
        self.same()

    def test_cancel(self):
        self.call("/api/measure", {"scene": "rooftop", "trials": [["fog"]]})
        self.wait(lambda s: s["job"]["step"].startswith("Taking"))
        self.call("/api/cancel", {})
        state = self.wait()
        self.assertIn("cancelled", state["message"])
        self.assertEqual(state["results"], {})
        self.assertEqual((self.dir / "commands").read_text().split("\n")[-2], "quit")
        self.assertIn("fps_max 240", (self.dir / "commands").read_text())
        self.same()

    def test_cancel_clicked_again_and_again(self):
        self.call("/api/measure", {"scene": "rooftop", "trials": [["fog"]]})
        self.wait(lambda s: s["job"]["step"].startswith("Taking"))
        deadline = time.monotonic() + 40
        while self.call("/api/cancel", {})["job"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertIn("cancelled", self.call("/api/state")["message"])
        commands = (self.dir / "commands").read_text().split("\n")
        self.assertEqual((commands[-2], commands.count("fps_max 240"), commands.count("citadel_hud_visible true")), ("quit", 1, 1))
        self.same()

    def test_firewall_turned_off_between_tests(self):
        with mock.patch.object(game, "firewall_on", side_effect=lambda: not (self.dir / "commands").exists()):
            self.call("/api/measure", {"scene": "neon", "trials": [["fog"]]})
            state = self.wait()
        self.assertIn("firewall is off", state["message"])
        self.assertEqual((self.dir / "commands").read_text().split("\n").count("quit"), 1)
        self.assertEqual(list(state["results"]["neon"]), ["base"])

    def test_an_update_during_a_test_keeps_older_results(self):
        self.call("/api/measure", {"scene": "neon", "trials": []})
        folder = self.dir / "state/results" / self.wait()["resultsId"]
        self.call("/api/measure", {"scene": "neon", "trials": [["fog"]]})
        self.wait(lambda s: s["job"]["step"].startswith("Taking"))
        (self.mod / "steam.inf").write_text("ClientVersion=7000\n")
        self.wait()
        self.assertEqual(set(json.loads((folder / "results.json").read_text())["neon"]), {"base", "fog"})

    def test_an_update_during_a_group_test(self):
        self.call("/api/measure", {"scene": "neon", "trials": [["fog"], ["cables"]], "group": True})
        self.wait(lambda s: s["job"]["done"] == 1 and s["job"]["step"].startswith("Taking"))
        (self.mod / "steam.inf").write_text("ClientVersion=7000\n")
        self.assertIn("Deadlock has updated", self.wait()["message"])
        self.same()

    def test_opens_after_a_test_it_cannot_clean_up(self):
        with mock.patch.object(self.lab.store, "restore"), self.lab.store.swap(b"test"):
            pass
        self.gameinfo.write_bytes(pretend.GAMEINFO + b"// update\r\n")
        lab = Lab(CONFIG, self.install, self.dir / "state")
        server.make(lab, 0).server_close()
        self.assertIn("Something else changed", lab.status()["message"])

    def test_cancel_while_opening(self):
        (self.dir / "port").write_text("29001")  # its console never answers
        self.call("/api/measure", {"scene": "neon", "trials": []})
        self.wait(lambda s: s["job"]["step"].startswith("Opening") and game.client_processes())
        self.call("/api/cancel", {})
        self.assertIn("cancelled", self.wait()["message"])
        self.assertFalse(game.client_processes())
        self.same()

    def test_a_crash(self):
        with mock.patch.object(vconsole.VConsole, "ask", lambda con, *_a, **_k: (con.send("die"), con.wait_for("never"))):
            self.call("/api/measure", {"scene": "neon", "trials": []})
            self.assertIn("closed by itself", self.wait()["message"])
        self.same()

    def test_a_crash_while_starting(self):
        def crash(con, *_):
            con.send("die")
            con.wait_for("never")
        for no_monitor, text in ((True, "Turn on a monitor"), (False, "closed by itself")):
            with self.subTest(no_monitor=no_monitor), mock.patch.object(vconsole.VConsole, "wait_quiet", crash), \
                    mock.patch.object(game, "no_monitor", return_value=no_monitor):
                self.call("/api/measure", {"scene": "neon", "trials": []})
                self.assertIn(text, self.wait()["message"])
            self.same()

    def test_problems_stop_a_test(self):
        (self.mod / "steam.inf").write_text("ClientVersion=7000\n")
        self.assertEqual(self.call("/api/state")["problem"]["id"], "replay")
        self.assertEqual(self.call("/api/measure", {"scene": "neon", "trials": []})["code"], 409)

    def test_new_replay(self):
        def fetch(_match, target, _cancel):
            target.write_bytes(b"citadel_v7000 ")
            return 7000
        (self.mod / "steam.inf").write_text("ClientVersion=7000\n")
        with mock.patch.object(replay, "recent_match", return_value=1), mock.patch.object(replay, "fetch", fetch):
            self.call("/api/replay", {})
            state = self.wait()
        self.assertIsNone(state["problem"])
        self.call("/api/measure", {"scene": state["scenes"][0]["id"], "trials": []})
        self.assertIn("base", self.wait()["results"]["at20"])
        self.assertIn("demo_gototick 24504", (self.dir / "commands").read_text())

    def test_other_websites_are_turned_away(self):
        self.assertEqual(self.call("/api/state", Host="evil.example")["code"], 403)
        self.assertEqual(self.call("/api/save", {"ids": ["fog"]}, **{"X-Look-Lab": ""})["code"], 403)
        self.assertEqual(self.call("/../settings.json")["code"], 404)
        self.assertEqual(self.call("/pictures/../../bin/x.png")["code"], 404)
        for site in ("cross-site", "same-site"):
            self.assertEqual(self.call("/api/state", **{"Sec-Fetch-Site": site})["code"], 403)
        self.assertIn("app", self.call("/api/state", **{"Sec-Fetch-Site": "same-origin"}))
        self.same()


class Program(Case):
    """look_lab.py itself, as its own process."""

    def start(self):
        port = socket.create_server(("127.0.0.1", 0))
        number = port.getsockname()[1]
        port.close()
        code = (f"import sys; sys.path[:0] = [{str(pretend.ROOT)!r}]\n"
                "from pathlib import Path\nimport look_lab\nfrom looklab import game, lab\n"
                f"look_lab.PORT, look_lab.URL = {number}, 'http://127.0.0.1:{number}/'\n"
                "game.firewall_on = lambda: True\n"
                f"lab.Lab.__init__.__defaults__ = (Path({str(self.install)!r}), Path({str(self.dir / 'state')!r}))\n"
                "look_lab.main()\n")
        env = {**os.environ, "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}"}
        return number, subprocess.Popen([sys.executable, "-c", code, "--no-browser"], env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_stopped_during_a_test(self):
        # The baseline swap must differ from the saved file, or a broken
        # shutdown that only unlinks the journal would look successful.
        saved = store.Store(self.mod, self.dir / "state", self.video)
        saved.save(["fog"], ["fog_enable"])
        before = self.gameinfo.read_bytes()
        self.assertNotEqual(before, pretend.GAMEINFO)
        number, program = self.start()

        def stop_program():
            if program.poll() is None:
                program.terminate()
                try:
                    program.wait(30)
                except subprocess.TimeoutExpired:
                    program.kill()
                    program.wait()
        self.addCleanup(stop_program)
        request = urllib.request.Request(f"http://127.0.0.1:{number}/api/measure",
                                         b'{"scene": "neon", "trials": []}', {"X-Look-Lab": "1"})
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                urllib.request.urlopen(request).close()
                break
            except urllib.error.URLError:
                time.sleep(0.1)
        while time.monotonic() < end and not (self.dir / "commands").exists():
            time.sleep(0.05)
        self.assertTrue((self.dir / "commands").is_file())
        self.assertEqual(self.gameinfo.read_bytes(), pretend.GAMEINFO)
        self.assertTrue((self.dir / "state/swap.json").exists())
        program.terminate()
        program.wait(30)
        self.assertFalse((self.dir / "state/swap.json").exists())
        self.assertEqual((self.dir / "commands").read_text().split("\n")[-2], "quit")
        self.assertFalse(game.client_processes())
        self.assertEqual(self.gameinfo.read_bytes(), before)
        saved.save([], [])
        self.same()


class Clip(unittest.TestCase):
    def test_clock(self):
        start, speed = clip.clock([(1.8e9 + t / 2, 98200 + t * 8 + wobble) for t, wobble in enumerate((0, .4, -.4, 0))])
        self.assertAlmostEqual(speed, 16, delta=.5)
        self.assertAlmostEqual(start + 98200 / speed, 1.8e9, delta=.1)
        for bad in ([(1, 5)], [(1, 5), (2, 5), (3, 5)]):
            self.assertRaises(RuntimeError, clip.clock, bad)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_cut(self):
        """A dot that crosses the screen at a quarter of its speed ends up at normal speed, from the right moment."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        raw, target, encode = folder / "raw.mkv", folder / "clip.mp4", clip.encoder()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:size=640x64:rate=60:duration=7", "-f", "lavfi",
                        "-i", "color=white:size=16x64:rate=60:duration=7", "-filter_complex",
                        "[0][1]overlay=x='(t-1)*100',setpts=PTS+1000/TB", *encode(16), str(raw)], check=True)
        timing = {"start": 1001, "speed": .25, "encode": encode}
        for want, got in ((50, 50), (500, 240)):
            self.assertAlmostEqual(clip.cut(raw, target, timing, 1, want, 1080), got, delta=2)
            row = subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.5", "-i", str(target), "-frames:v", "1", "-vf",
                                  "crop=640:1:0:30,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
            self.assertAlmostEqual(next(x for x, light in enumerate(row) if light > 128), 200, delta=6)


class Settings(unittest.TestCase):
    def test_file(self):
        ids = [s["id"] for s in CONFIG["settings"]]
        self.assertEqual(len(ids), len(set(ids)))
        for s in CONFIG["settings"]:
            self.assertRegex(s["id"], r"\A[a-z0-9]+\Z")
            self.assertTrue(s["name"] and s["about"] and (s.get("lines") or s.get("video")))
        self.assertEqual(trial_name(["b", "a"]), "a+b")


if __name__ == "__main__":
    unittest.main()
