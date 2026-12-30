# Look Lab

Shows what each graphics setting in your Grimoire performance preset looks like in Deadlock when it's turned back on,
and what it costs in frame time on this PC. The ones you keep are saved to Grimoire.

**Status, 29 December 2026:** tried once with the real game (build 6965) on one PC. Measuring, clips, Cancel, saving and
undoing worked. Of the 8 settings only fog visibly changed anything, and no cost was clearly bigger than the noise.

Open it with `python3 look_lab.py`, or with `Look Lab.desktop` once you've put the real path to `look_lab.py` in it. It needs Linux, Steam, Python 3.10 or newer, xdotool,
ImageMagick, ffmpeg and zstd. There are no Python packages to install.

## Where to change things

| To change | Open |
|---|---|
| Which settings there are, their names and descriptions, the scenes, the FPS marks | `settings.json` |
| Names, groups and values of the settings on the All settings page | `all-settings.json` |
| What the All settings page looks like | `ui/all.js` |
| Colours, fonts, sizes, spacing | `ui/style.css` (colours and fonts are at the top) |
| The longer sentences | `ui/text.js` |
| What is on each page and what the buttons do | `ui/app.js` (one function per page) |
| How long the clips are and how sharp | `clip` in `settings.json` |
| How a clip is recorded | `looklab/clip.py` |
| What one test does in the game | `looklab/lab.py`, from `_trial` down |
| How Deadlock's video settings are changed | `looklab/video.py` |
| Which settings can be changed, and what a chosen value does | `looklab/catalog.py` |
| How gameinfo.gi and Grimoire's notes are changed | `looklab/preset.py` (reading), `looklab/store.py` (writing) |

`python3 tests/pretend.py page` opens the whole tool with a pretend Deadlock, to work on the page without the game.
`python3 -m unittest discover -s tests` runs the tests, also without the game (about a minute; close Deadlock first).

`ui/` only talks to the rest through the addresses in `looklab/server.py`, so the page can be replaced without touching
the part that runs the game.

## How it works

- Every setting in `settings.json` lists lines of gameinfo.gi. Turning it on undoes Grimoire's change to those lines.
- A setting can also have a `video` part: values for Deadlock's own video settings (`video.txt` in Steam's userdata
  folder). Those win over the same settings in gameinfo.gi. They are swapped and put back the same way.
- The All settings page lists every line Grimoire's preset sets, everything in the video settings that changes the
  picture, and the settings named in `all-settings.json`. A chosen value joins the list on the Compare page and is tested
  like the rest. It can only be saved after one test, so you know Deadlock opens with it.
- `all-settings.json` was made from [DumpSource2](https://github.com/ValveResourceFormat/DumpSource2)'s list of the
  settings in Deadlock of 25 December 2026. `game` is the game's own value. `ignored` marks settings that do nothing:
  `gone` from the game, or `locked`, which means a config can't change them. Update it by hand when the game changes.
- Look Lab also works without a Grimoire preset. It then writes its own lines in gameinfo.gi, which a game update wipes.
- A test swaps gameinfo.gi, opens Deadlock with `-insecure` (no matchmaking), pauses a replay, takes a picture, records
  a clip and runs Valve's benchmark twice. Without a clip the first run is faster, so then it runs once more and the first
  one doesn't count. When the two differ by more than `runsApartMs` in `settings.json`, it runs once more and counts the
  two that are closest. If those are too far apart as well, or too far behind the fastest run, the result gets
  `disturbed` and the page offers to measure again. Then it closes the game and puts gameinfo.gi and video.txt back. If
  the PC dies halfway, the next start puts them back. If something else changed gameinfo.gi in the meantime (a game
  update, Grimoire), that newer file stays and the old one is kept next to the results. video.txt always goes back whole,
  because the game writes it too.
- Measuring all settings starts with a fresh test of the old config and one of all of them together. If the group costs
  less than `tooSmallMs` in `settings.json`, each setting only gets a picture and a clip, at the frame rate of the group.
  A setting that makes the game faster could then hide one that makes it slower. "Measure it alone" shows its own cost.
- A clip is recorded while the replay plays 4 times slower, before the benchmark. ffmpeg then speeds it up and gives it
  the average frame rate the benchmark measured, so recording can't change the numbers or the clip's frame rate. If
  recording fails, the test still counts and `results.json` says why under `clipProblem`.
- Saving makes the same line changes for good and adds them to Grimoire's own notes (`grimoire-performance.json`), the
  way Grimoire records edits made by hand. Tried with Grimoire's own code: they survive applying the preset again and a
  game update that wipes gameinfo.gi.
- Results are in `~/.local/share/looklab`. They count for one config, set of video settings, game version and replay, and start over when any
  of those change. `console.log` there can hold player names, so don't share it.

## Good to know

- Deadlock's console (port 29000) has no password and listens on the whole network during a test. Look Lab refuses to
  test when ufw is off. It can't check ufw's rules. Other programs on this PC can still connect.
- The game doesn't say whether it used a setting. If a setting costs nothing and changes nothing in the picture, the
  game may be ignoring it.
- Because clips are recorded in slow motion, upscalers and motion blur look cleaner in them than in a real match.
- Pictures and clips can show player names and IDs above heads and a match number, so look at them before you share them.
- When the game updates, the replay stops working. Look Lab then offers to download a new public match replay.

## License

The code is under the MIT license (`LICENSE`). Two things in here are not:

- The pictures in `ui/scenes` show Deadlock, and the game's art belongs to Valve.
- The Sofia Sans fonts in `ui/fonts` are under the SIL Open Font License (`ui/fonts/OFL.txt`).
