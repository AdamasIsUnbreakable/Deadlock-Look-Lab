"""Safety and measurement contracts. Only the game boundary is simulated."""
import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pretend
from test_look_lab import Case, CONFIG
from looklab import game, store, video
from looklab.catalog import Catalog
from looklab.lab import Lab, trial_name
from looklab.preset import PresetError

MODE = "r_citadel_dlss_settings_mode"
SCALE = "mat_viewportscale"
SHADOW = "r_citadel_shadow_quality"
FULL = {MODE: "4", SCALE: "1.0"}


class Fixture(Case):
    def setUp(self):
        super().setUp()
        for p in [patch.object(game, "running_apps", return_value=set()), patch.object(game, "firewall_on", return_value=True)]:
            p.start()
            self.addCleanup(p.stop)
        self.lab = Lab(CONFIG, self.install, self.dir / "state")
        guard = patch.object(self.lab, "_in_game", side_effect=AssertionError("Unexpected launch"))
        guard.start()
        self.addCleanup(guard.stop)
        self.addCleanup(self.lab.stop)
        self.store = self.lab.store

    def edit(self, changes):
        self.video.write_bytes(video.change(self.video.read_bytes(), changes))

    def measure(self, trials, times, group=False):
        with patch.object(self.lab, "_in_game", side_effect=[{"ms": n} if n else {} for n in times]) as run:
            self.lab.measure("neon", trials, group)
            self.lab.worker.join(10)
            self.assertFalse(self.lab.worker.is_alive())
            self.assertEqual(self.lab.message, "")
            self.assertEqual(run.call_count, len(times))
            self.assertEqual([call.args[4] is None for call in run.call_args_list],
                             [n is not None for n in times], "wrong benchmark/clip-only plan")
        return self.lab.results()["neon"]


class Hud(Fixture):
    def test_both_snapshots_required_before_any_write(self):
        for missing in ("citadel_hide_replay_hud", "citadel_hud_visible"):
            con, old = Mock(), {}
            con.ask.side_effect = lambda k, **kw: "" if k == missing else f"{k} = 1"
            with self.subTest(missing), self.assertRaises(PresetError):
                self.lab._remember(con, old)
            self.assertEqual(old, {})
            self.assertFalse(any(" " in c.args[0] for c in con.ask.call_args_list))

    def test_restore_attempts_both_even_when_first_fails(self):
        con = Mock()
        con.ask.side_effect = [OSError(), ""]
        with patch.object(game, "close", return_value=True) as close, patch.object(self.lab, "_step"), self.assertRaises(PresetError):
            self.lab._put_back(con, {"citadel_hide_replay_hud": "0", "citadel_hud_visible": "1"})
        self.assertEqual([a.args[0] for a in con.ask.call_args_list], ["citadel_hide_replay_hud 0", "citadel_hud_visible 1"])
        close.assert_called_once_with(con)


class Recovery(Fixture):
    def test_switch_account_blocks_save_and_measure(self):
        users = self.dir / "Steam/config/loginusers.vdf"
        users.parent.mkdir()
        other = self.dir / pretend.VIDEO_FILE.replace("userdata/1/", "userdata/2/")
        other.parent.mkdir(parents=True)
        other.write_bytes(pretend.VIDEO)
        users.write_text(f'"{video.FIRST_ACCOUNT + 2}"\n{{\n"MostRecent" "1"\n}}')
        with self.assertRaisesRegex(PresetError, "Steam account"):
            self.lab.save(["resolution"])
        with self.assertRaisesRegex(PresetError, "Steam account"):
            self.lab.measure("neon", [["resolution"]])
        self.same()
        self.assertEqual(other.read_bytes(), pretend.VIDEO)

    def test_switch_between_trials_stops_before_next_swap(self):
        def switch(*args):
            users = self.dir / "Steam/config/loginusers.vdf"
            users.parent.mkdir()
            users.write_text(f'"{video.FIRST_ACCOUNT + 2}"\n{{\n"MostRecent" "1"\n}}')
            return {"ms": 8}
        with patch.object(self.lab, "_in_game", side_effect=switch) as run:
            self.lab.measure("neon", [["resolution"]])
            self.lab.worker.join(5)
        self.assertEqual(run.call_count, 1)
        self.assertIn("Steam account", self.lab.message)
        self.same()

    def interrupt(self):
        with patch.object(store, "remove", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.lab.save(["resolution"])
        self.assertTrue(self.store.saving.exists())

    def test_interrupted_save_recovers_recorded_account_after_newer_edit(self):
        self.interrupt()
        self.edit({SHADOW: "1"})
        other = self.dir / pretend.VIDEO_FILE.replace("userdata/1/", "userdata/2/")
        other.parent.mkdir(parents=True)
        other.write_bytes(pretend.VIDEO)
        store.Store(self.mod, self.store.state, other).restore()
        self.assertEqual(self.video.read_bytes(), video.change(pretend.VIDEO, {SHADOW: "1"}))
        self.assertEqual(other.read_bytes(), pretend.VIDEO)
        self.assertFalse(self.store.saving.exists())

    def test_save_journal_retained_until_game_cannot_flush(self):
        self.interrupt()
        late = self.video.read_bytes()
        with patch.object(game, "running_apps", return_value={game.APP_ID}), self.assertRaises(PresetError):
            self.store.restore()
        self.assertTrue(self.store.saving.exists())
        self.video.write_bytes(late + b"// late write\n")
        self.store.restore()
        self.assertEqual(video.read(self.video.read_bytes()), video.read(pretend.VIDEO))
        self.assertFalse(self.store.saving.exists())

    def test_missing_video_does_not_discard_pending_save(self):
        self.interrupt()
        late = self.video.read_bytes()
        self.video.unlink()
        with self.assertRaises(PresetError):
            self.store.restore()
        self.assertTrue(self.store.saving.exists())
        self.video.write_bytes(late)
        self.store.restore()
        self.same()

    def test_swap_preserves_external_edits_even_on_a_changed_key(self):
        with patch.object(self.store, "restore"), self.store.swap(b"trial", FULL):
            pass
        self.edit({SHADOW: "1", SCALE: "0.8"})
        self.store.restore()
        self.assertEqual(self.video.read_bytes(), video.change(pretend.VIDEO, {SHADOW: "1", SCALE: "0.8"}))

    def test_partial_undo_restores_only_owned_keys(self):
        self.lab.save(["resolution"])
        self.edit({SCALE: "0.8"})
        self.assertEqual(self.store.saved(), [])
        self.assertTrue(self.lab.status().get("partialVideo"))
        self.lab.save([])
        self.assertEqual(self.video.read_bytes(), video.change(pretend.VIDEO, {SCALE: "0.8"}))

    def test_missing_key_blocks_partial_measure_and_save(self):
        self.video.write_bytes(b'"setting.mat_viewportscale" "0.67"\n')
        before = self.video.read_bytes()
        item = next(x for x in self.lab.status()["settings"] if x["id"] == "resolution")
        self.assertTrue(item.get("unavailable"))
        for op in (lambda: self.lab.save(["resolution"]), lambda: self.lab.measure("neon", [["resolution"]])):
            with self.assertRaisesRegex(PresetError, MODE):
                op()
        self.assertEqual(self.store.saved(), [])
        self.assertEqual(self.video.read_bytes(), before)

    def test_old_partial_record_never_expands_into_an_external_edit(self):
        self.store.save([], [], {"resolution": FULL, "scale": {SCALE: "0.5"}})
        self.edit({SCALE: "0.8"})
        self.assertEqual(self.store.saved(), [])
        self.lab.save([*self.store.saved(), "fog"])
        self.assertEqual(video.read(self.video.read_bytes())[SCALE], "0.8")

    def test_overridden_record_cannot_resurrect_on_unrelated_save(self):
        self.store.save([], [], {"ultrashadows": {SHADOW: "3"}, "video/" + SHADOW + "=1": {SHADOW: "1"}})
        self.assertNotIn("ultrashadows", self.store.saved())
        self.edit({SHADOW: "0"})
        self.lab.save([*self.store.saved(), "fog"])
        self.assertEqual(video.read(self.video.read_bytes())[SHADOW], "0")


class Measurement(Fixture):
    def test_protocol_separates_old_baselines_with_and_without_video(self):
        current = self.lab.results_dir()
        current.mkdir(parents=True)  # even when the new folder already exists
        for settings in ("", video.picture_settings(pretend.VIDEO)):
            path = current.parent / self.lab._key(settings)
            path.mkdir(exist_ok=True)
            (path / "results.json").write_text('{"neon":{"base":{"ms":2,"picture":"old.png"}}}')
        self.lab.recover()
        self.assertNotIn("base", self.lab.results().get("neon", {}))
        self.assertEqual(len(self.lab.status().get("history", [])), 2)
        rows = self.measure([["fog"]], [8, 9])
        self.assertEqual(rows["fog"]["baseline"]["ms"], 8)

    def test_original_baseline_survives_group_remeasurement(self):
        old = self.measure([["fog"]], [8, 9])["base"]
        new = self.measure([["grass"], ["contact"]], [12, 13, 14, 15], True)
        self.assertEqual(new["fog"].get("baseline"), old)
        self.assertEqual(new["grass"]["baseline"], new["base"])
        self.assertEqual(new["base"]["ms"], 12)

    def test_exact_threshold_is_measured(self):
        rows = self.measure([["grass"], ["fog"]], [7.9, 8.1, 8.3, 8.4], True)
        self.assertEqual(rows["grass"]["ms"], 8.3)

    def test_large_speedup_is_not_classified_as_noise(self):
        rows = self.measure([["grass"], ["fog"]], [9, 8, 8.3, 8.4], True)
        self.assertEqual(rows["fog"]["ms"], 8.4)

    def test_group_clip_keeps_original_rate_after_group_is_retested(self):
        self.measure([["grass"], ["fog"]], [8, 8.1, None, None], True)
        rows = self.measure([["grass", "fog"]], [12])
        self.assertEqual(rows["grass"].get("groupMs"), 8.1)
        self.assertNotIn("ms", rows["grass"])

    def test_subset_cannot_overwrite_its_own_group(self):
        pair = ["grass", "fog"]
        rows = self.measure([pair, ["fog"]], [8, 8.1, 9], True)
        self.assertEqual(rows[trial_name(pair)]["ms"], 8.1)
        self.assertNotIn("group", rows[trial_name(pair)])

    def test_overlapping_trials_skip_the_group_shortcut(self):
        rows = self.measure([["grass", "fog"], ["fog", "contact"]], [8, 8.1, 8.3], True)
        self.assertEqual(rows["contact+fog"]["ms"], 8.3)
        self.assertEqual(rows["fog+grass"]["ms"], 8.1)

    def test_group_stops_on_configuration_change(self):
        original = self.lab.results_dir()
        def change(*args):
            self.edit({SHADOW: "1"})
            return {"ms": 8}
        with patch.object(self.lab, "_in_game", side_effect=change) as run:
            self.lab.measure("neon", [["grass"], ["fog"]], True)
            self.lab.worker.join(5)
        self.assertEqual(run.call_count, 1)
        self.assertIn("changed", self.lab.message)
        self.assertTrue((original / "results.json").exists())
        self.assertFalse(self.lab.results_dir().exists())

    def test_cancel_during_finalization_never_publishes_result(self):
        def cancel(*args):
            self.lab.cancel.set()
            return {"ms": 8}
        with patch.object(self.lab, "_in_game", side_effect=cancel):
            self.lab.measure("neon", [["fog"]])
            self.lab.worker.join(5)
        self.assertIn("cancelled", self.lab.message)
        self.assertEqual(self.lab.results(), {})

    def test_companion_value_requires_matching_measurement(self):
        mode, scale = f"video/{MODE}=4", f"video/{SCALE}=0.5"
        self.measure([[mode, scale]], [8, 9])
        with self.assertRaisesRegex(PresetError, "Measure"):
            self.lab.save([mode])
        self.lab.save([scale, mode])
        self.assertEqual(video.read(self.video.read_bytes())[SCALE], "0.5")
        with self.assertRaisesRegex(PresetError, "Measure"):
            self.lab.save([mode])

    def test_direct_conflicts_rejected_before_measure_or_save(self):
        for ids in (["ConVars/r_texture_pool_size=900", "ConVars/r_texture_pool_size=1600"],
                    ["ultrashadows", f"video/{SHADOW}=1"], ["fog", "ConVars/fog_enable=1"]):
            with self.subTest(ids), self.assertRaisesRegex(PresetError, "overlap"):
                self.lab.measure("neon", [ids])
            with self.assertRaisesRegex(PresetError, "overlap"):
                self.lab.save(ids)
        self.same()

    def test_no_preset_rejects_ineffective_lift_but_allows_stock_edit(self):
        stock = b'"GameInfo"\n{\nConVars\n{\n}\n}\n'
        self.gameinfo.write_bytes(stock)
        with self.assertRaises(PresetError):
            self.lab.save(["fog"])
        with self.assertRaises(PresetError):
            self.store.save(["fog"], ["fog_enable"])
        choice = "ConVars/r_texture_pool_size=900"
        self.measure([[choice]], [8, 9])
        self.lab.save([choice])
        self.assertIn(b'r_texture_pool_size "900"', self.gameinfo.read_bytes())
        self.lab.save([])
        self.assertEqual(self.gameinfo.read_bytes(), stock)

    def test_catalog_rejects_mixed_case_and_out_of_range_values(self):
        source = pretend.GAMEINFO.replace(b"fps_max", b"FPS_MAX").replace(SHADOW.encode(), b"R_Citadel_Shadow_Quality")
        catalog = Catalog(self.lab.words, source, pretend.VIDEO)
        for bad in ("ConVars/FPS_MAX=20", "ConVars/R_Citadel_Shadow_Quality=1", "video/mat_viewportscale=1.00004",
                    "video/mat_viewportscale=0.00156", "SceneSystem/VolumetricFog=oops", f"video/{MODE}=7777"):
            with self.subTest(bad):
                self.assertIsNone(catalog.look(bad))
        self.assertIsNotNone(catalog.look("video/mat_viewportscale=0.001563"))


class FollowUp(Fixture):
    def test_stale_client_cannot_remove_fog_or_overwrite_scale(self):
        self.lab.save(["resolution", "fog"])
        version = self.lab.status().get("saveVersion")
        self.assertIsInstance(version, str)
        self.edit({SCALE: "0.8"})
        changed = self.video.read_bytes(), self.gameinfo.read_bytes()
        with self.assertRaises(PresetError):
            self.lab.save(["resolution"], version)
        self.assertEqual((self.video.read_bytes(), self.gameinfo.read_bytes()), changed)
        self.assertNotEqual(self.lab.status()["saveVersion"], version)
        self.assertIn("fog", self.store.saved())

    def test_legacy_losing_id_cannot_authorize_an_unmeasured_value(self):
        key = "ConVars/r_texture_pool_size"
        winner, loser = key + "=900", key + "=1600"
        self.store.save([winner, loser], [], values={key: "900"})
        with self.assertRaisesRegex(PresetError, "Measure"):
            self.lab.save([loser])
        self.assertIn(b'r_texture_pool_size "900"', self.gameinfo.read_bytes())
        self.lab.save([winner])
        self.assertEqual(self.store.saved(), [winner])

    def test_same_video_on_other_account_cannot_authorize_save(self):
        pick = f"video/{SCALE}=0.5"
        self.measure([[pick]], [8, 9])
        other = self.dir / pretend.VIDEO_FILE.replace("userdata/1/", "userdata/2/")
        other.parent.mkdir(parents=True)
        other.write_bytes(self.video.read_bytes())
        users = self.dir / "Steam/config/loginusers.vdf"
        users.parent.mkdir()
        users.write_text(f'"{video.FIRST_ACCOUNT + 2}"\n{{\n"MostRecent" "1"\n}}')
        second = Lab(CONFIG, self.install, self.store.state)
        with self.assertRaisesRegex(PresetError, "Measure"):
            second.save([pick])
        self.assertNotEqual(second.results_dir(), self.lab.results_dir())
        self.assertEqual(second.results(), {})
        self.assertEqual(other.read_bytes(), pretend.VIDEO)

    def test_already_full_video_does_not_create_ownership(self):
        self.edit(FULL)
        before = self.video.read_bytes()
        with self.assertRaises(PresetError):
            self.lab.save(["resolution"])
        self.assertEqual(before, self.video.read_bytes())
        self.assertFalse(self.store.video_record.exists())
        self.assertEqual(self.store.saved(), [])

    def test_unchanged_companion_does_not_become_owned(self):
        self.edit({SCALE: "1"})
        self.lab.save(["resolution"])
        self.assertEqual(self.store.saved(), ["resolution"])
        record = json.loads(self.store.video_record.read_text())
        self.assertNotIn(SCALE, record["old"])
        self.assertNotIn(SCALE, record["looks"]["resolution"])
        self.edit({SCALE: "0.9"})
        self.assertEqual(self.store.saved(), [])
        self.lab.save([])
        self.assertEqual(video.read(self.video.read_bytes())[SCALE], "0.9")

    def test_sub_four_decimal_edit_survives_undo(self):
        self.lab.save(["resolution"])
        self.video.write_bytes(self.video.read_bytes().replace(b'"1.0"', b'"0.99996"'))
        self.assertEqual(video.read(self.video.read_bytes())[SCALE], "0.99996")
        self.lab.save([])
        self.assertEqual(video.read(self.video.read_bytes())[SCALE], "0.99996")
        self.assertTrue(video.same("0.670000", "0.67"))
        self.assertTrue(video.same("true", "1.0"))

    def test_cancel_while_reading_results_does_not_publish(self):
        read = self.lab._read_results
        def cancel_on_read(folder):
            result = read(folder)
            if self.lab.job:
                self.lab.cancel.set()
            return result
        with patch.object(self.lab, "_read_results", side_effect=cancel_on_read), \
                patch.object(self.lab, "_in_game", return_value={"ms": 8}):
            self.lab.measure("neon", [])
            self.lab.worker.join(5)
        self.assertFalse(self.lab.worker.is_alive())
        self.assertIn("cancelled", self.lab.message)
        self.assertEqual(self.lab.results(), {})

    def test_stuck_worker_has_bounded_shutdown_and_keeps_journal(self):
        worker = self.lab.worker = Mock()
        worker.is_alive.return_value = True
        self.store.journal.parent.mkdir()
        self.store.journal.write_text("{}")
        try:
            with self.assertRaises(TimeoutError):
                self.lab.stop()
            self.assertTrue(self.store.journal.exists())
            self.assertTrue(self.lab.cancel.is_set())
            self.assertGreater(worker.join.call_args.args[0], 0)
        finally:
            self.lab.worker = None

    def test_unscoped_paired_cache_is_history_only(self):
        raw = self.video.read_bytes()
        def rounded(v):
            try:
                return f"{float({'true': 1, 'false': 0}.get(v, v)):.4f}"
            except ValueError:
                return v
        settings = sorted((k, rounded(v)) for k, v in video.read(raw).items()
                          if k.startswith(("r_", "mat_", "defaultres")))
        menu = sorted((k, rounded(v)) for k, v in video.read(raw, menu_only=True).items())
        key = self.lab._key(repr(settings) + repr(menu), "hud-both-paired-v1")
        folder = self.store.state / "results" / key
        folder.mkdir(parents=True)
        pick = f"video/{SCALE}=0.5"
        row = {"ms": 7, "picture": "old.png", "assignments": {pick: {SCALE: "0.5"}}}
        (folder / "results.json").write_text(json.dumps({"neon": {pick: row}}))
        self.assertEqual(self.lab.results(), {})
        self.assertIn((key, "old.png"), [(r["folder"], r["picture"]) for r in self.lab.status()["history"]])
        with self.assertRaisesRegex(PresetError, "Measure"):
            self.lab.save([pick])

    def test_account_change_without_video_invalidates_gameinfo_permission(self):
        self.video.unlink()
        users = self.dir / "Steam/config/loginusers.vdf"
        users.parent.mkdir()
        def switch(number):
            users.write_text(f'"{video.FIRST_ACCOUNT + number}"\n{{\n"MostRecent" "1"\n}}')
        switch(1)
        first = Lab(CONFIG, self.install, self.store.state)
        switch(2)
        with self.assertRaisesRegex(PresetError, "Steam account"):
            first.save(["fog"])
        self.assertNotEqual(first.results_dir(), Lab(CONFIG, self.install, self.store.state).results_dir())
