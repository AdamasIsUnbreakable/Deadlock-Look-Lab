"""A pretend Deadlock, so everything can be tested without opening the real one.

make(folder) builds a small copy of the game folder and puts stand-ins for steam, xdotool, import, ffmpeg, ffprobe
and nvidia-smi in folder/bin. The stand-in game speaks the real console protocol, and its frame times depend on the
gameinfo.gi it was started with.

To work on the page without Deadlock, run `python3 tests/pretend.py page` and open the address it prints.
"""
import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GAMEINFO = (
    '"GameInfo"\r\n{\r\n\tRenderSystem\r\n\t{\r\n\t\t"MinStreamingPoolSizeMB"\t"500" // grimoire-perf was "1024"\r\n\t}\r\n'
    '\tSceneSystem\r\n\t{\r\n\t\tSparseShadowTrees "0" // grimoire-perf added\r\n'
    '\t\tVolumetricFog "0" // keep {this} // grimoire-perf was 1\r\n\t}\r\n'
    '\tConVars\r\n\t{\t \r\n\t\t// ==== Grimoire Performance Config BEGIN (preset=eskay vabc @abc123) ====\r\n'
    '\t\tr_citadel_shadow_quality   "0" // grimoire-perf added\r\n\t\tr_ssao "0" // grimoire-perf added\r\n'
    '\t\tr_grass_quality "0" // grimoire-perf added\r\n\t\tsc_clutter_enable "false" // grimoire-perf added\r\n'
    '\t\tfog_enable "false" // grimoire-perf added\r\n\t\tr_drawropes "false" // grimoire-perf added\r\n'
    '\t\tr_texture_pool_size "256" // grimoire-perf added\r\n\t\tfps_max "400" // grimoire-perf was "0"\r\n'
    '\t\t// ==== Grimoire Performance Config END ====\r\n\t\tr_ssao_mine "0"\r\n\t}\r\n}\r\n').encode()
VIDEO = b'"video.cfg"\n{\n\t"Version"\t\t"15"\n\t"setting.defaultres"\t\t"2560"\n\t"setting.r_citadel_upscaling"\t\t"4"\n' \
    b'\t"setting.r_citadel_dlss_settings_mode"\t\t"3"\n\t"setting.mat_viewportscale"\t\t"0.670000"\n' \
    b'\t"setting.r_dlss_preset"\t\t"6"\n\t"setting.r_texture_stream_mip_bias"\t\t"1"\n' \
    b'\t"setting.r_citadel_shadow_quality"\t\t"2"\n\t"setting.r_citadel_ssao_quality"\t\t"2"\n}\n'
# What each line costs once it is out of the way
COSTS = {"r_citadel_shadow_quality": .62, "r_ssao": .48, "r_grass_quality": .31, "sc_clutter_enable": .27,
         "fog_enable": .22, "r_drawropes": .05, "r_texture_pool_size": .04}
COMMANDS = {
    "steam": 'exec -a "Z:\\\\game\\\\bin\\\\win64\\\\deadlock.exe" {python} {me} play {folder} "$@"',
    "xdotool": "echo 42",
    "import": 'for f in "$@"; do :; done; exec {python} {me} picture {folder} "$f"',
    "ffmpeg": 'exec {python} {me} ffmpeg {folder} "$@"',
    "ffprobe": 'for f in "$@"; do :; done; exec cat "$f"',  # the pretend recording is a list of frame times
    "nvidia-smi": "while :; do echo '63, 5120'; sleep 1; done",
}


GAME = "Steam/steamapps/common/Deadlock/game"
VIDEO_FILE = "Steam/userdata/1/1422450/local/cfg/video.txt"


def make(folder, port=29000):
    mod = folder / GAME / "citadel"
    (mod / "replays").mkdir(parents=True)
    (mod / "gameinfo.gi").write_bytes(GAMEINFO)
    (mod / "grimoire-performance.json").write_text('{"presetId":"eskay","version":"abc","contentHash":"old"}')
    (mod / "steam.inf").write_text("ClientVersion=6965\n")
    (mod / "replays" / "looklab_probe.dem").write_bytes(b"PBDEMS2 citadel_v6965 ")
    (folder / VIDEO_FILE).parent.mkdir(parents=True)
    (folder / VIDEO_FILE).write_bytes(VIDEO)
    (folder / "bin").mkdir()
    (folder / "port").write_text(str(port))
    names = {"python": sys.executable, "me": Path(__file__).resolve(), "folder": folder}
    names = {k: shlex.quote(str(v)) for k, v in names.items()}  # "Look Lab" has a space
    for name, body in COMMANDS.items():
        path = folder / "bin" / name
        path.write_text("#!/bin/bash\n" + body.format(**names) + "\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return folder / GAME


def play(folder, args):
    assert "-insecure" in args
    from looklab import vconsole
    lines = (folder / GAME / "citadel/gameinfo.gi").read_text().split("\n")
    active = {line.split()[0] for line in lines if line.strip() and not line.strip().startswith("//")}
    frame = 7.9 + sum(cost for name, cost in COSTS.items() if name not in active)
    settings = folder / VIDEO_FILE
    frame += 1.4 * (b'dlss_settings_mode"\t\t"4"' in settings.read_bytes())
    settings.write_bytes(settings.read_bytes() + b"// written by the game\n")
    (folder / "playing").write_text(json.dumps(sorted(set(COSTS) - active)))
    values, at, step, moving, ran, warm = {"fps_max": "240", "citadel_hud_visible": "true"}, 100, 7, True, 0, False
    speed = float(os.environ.get("PRETEND_RUN", "0.05"))
    server = socket.create_server(("127.0.0.1", int((folder / "port").read_text())))
    console, _ = server.accept()
    with console, console.makefile("rb") as f:
        while head := f.read(vconsole.HEADER.size):
            command = f.read(vconsole.HEADER.unpack(head)[2] - vconsole.HEADER.size).rstrip(b"\0").decode()
            word, _, rest = command.partition(" ")
            with (folder / "commands").open("a") as log:
                log.write(command + "\n")
            said = []
            if word == "quit":
                return
            if word == "die":
                os._exit(1)
            if word == "demo_goto":
                at += step if moving else 0
                said = [f"  Currently playing {at} of 122522 ticks. Minutes:1.00 File:x"]
            elif word == "demo_gototick":
                at, moving = int(rest), True
                said = [f"Demo Skipping finished at tick {at}"]
            elif word in ("demo_pause", "demo_resume"):
                moving = word == "demo_resume"
            elif word == "demo_timescale":
                warm = warm or float(rest) != 1
                step = 7 if float(rest) == 1 else 40  # so recording a clip doesn't take 20 seconds
            elif word == "timedemo":
                time.sleep(speed)
                ran += 1
                n = frame * (0.93 if ran == 1 and not warm else 1)
                if (folder / "busy").exists():  # extra ms for each run, when something else keeps the PC busy
                    n += (json.loads((folder / "busy").read_text()) + [0] * ran)[ran - 1]
                said = [f"1919 frames {n * 1.919:.3f} seconds {1000 / n:.2f} fps ( {n:.2f} ms/f) 12.345 fps variability, "
                        f"P5/50/95 frame time 6.9/{n:.1f}/{n * 1.33:.1f} ms"]
            elif rest:
                values[word] = rest
            elif word in values:
                said = [f"{word} = {values[word]}"]
            for text in said:
                console.sendall(vconsole.encode(b"PRNT", b"\0\0\0\7" + b"\0" * 24 + text.encode() + b"\n\0"))


def picture(folder, target):
    """A drawing when Pillow is there, or else any file."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return Path(target).write_bytes(b"png")
    image = Image.open(ROOT / "ui/scenes/neon.jpg").resize((2560, 1440))
    ImageDraw.Draw(image).text((900, 600), "\n".join(json.loads((folder / "playing").read_text())) or "old config",
                               fill="yellow", font_size=90)
    image.save(target)


def ffmpeg(folder, args):
    """Records nothing, but writes the times of many frames (the pretend replay runs too fast for 60 a second). The finished clip is a real one when PRETEND_CLIPS is set."""
    target = Path(args[-1])
    if "x11grab" in args:
        started = time.time()
        sys.stdin.buffer.read(1)
        target.write_text("".join(f"{started + n / 2000:.6f}\n" for n in range(60000)))
    elif "trim" in " ".join(args):
        real = os.environ.get("PRETEND_CLIPS")
        if not real:
            return target.write_bytes(b"0123456789")
        subprocess.run([real, "-y", "-v", "error", "-loop", "1", "-framerate", "120", "-i", ROOT / "ui/scenes/neon.jpg", "-t", "5",
                        "-vf", "scale=1800:-2,crop=1280:720:x='260+250*sin(t*1.2566)':y=100,format=yuv420p",
                        "-c:v", "libx264", "-preset", "ultrafast", target], check=True)


def page(port=8378):
    """The whole tool on the pretend game, with the waiting cut short."""
    import tempfile
    from looklab import game, server, vconsole
    from looklab.lab import Lab
    folder = Path(tempfile.mkdtemp())
    install = make(folder, 29010)
    os.environ["PRETEND_CLIPS"] = shutil.which("ffmpeg") or ""
    os.environ["PATH"] = f"{folder / 'bin'}:{os.environ['PATH']}"
    vconsole.PORT = 29010
    game.firewall_on = lambda: True
    vconsole.VConsole.sleep = lambda con, s: (con.check(), time.sleep(min(s, .06)))
    vconsole.VConsole.wait_quiet = lambda con, *_: con.check()
    config = json.loads((ROOT / "settings.json").read_text())
    print(f"http://127.0.0.1:{port}/", flush=True)
    server.make(Lab(config, install, folder / "state"), port).serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "page":
        sys.exit(page())
    if sys.argv[1] == "play":
        play(Path(sys.argv[2]), sys.argv[3:])
    elif sys.argv[1] == "ffmpeg":
        ffmpeg(Path(sys.argv[2]), sys.argv[3:])
    else:
        picture(Path(sys.argv[2]), sys.argv[3])
