"""Record a few seconds of the replay from the game's window.

Recording at full speed would slow the game down and show the wrong frame rate. So the replay runs in slow motion
while it is recorded, and the clip is sped up again afterwards. Then it gets exactly as many frames per second as the
benchmark measured. Clips of the same scene cover the same ticks, so two of them can play side by side.
"""
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import capture, demo

TICKS_PER_SECOND = 64


def encoder():
    """ffmpeg options for the graphics card's encoder when it works, or else the processor's."""
    test = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=640x360:duration=0.1",
                           "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True, timeout=30)
    if test.returncode == 0:
        return lambda quality: ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
    return lambda quality: ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(quality)]


class Recorder:
    """ffmpeg copying one window. Each frame keeps the clock time it was taken at.
    It stops by itself after `longest` seconds, so it can't fill the disk if Look Lab dies."""

    def __init__(self, target, rate, encode, longest):
        window = capture.game_window()
        if not window:
            raise RuntimeError("The Deadlock window wasn't found.")
        self.target = Path(target)
        self.target.unlink(missing_ok=True)  # never mistake an old recording for this one
        self.said = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            ["ffmpeg", "-y", "-v", "error", "-copyts", "-f", "x11grab", "-draw_mouse", "0", "-framerate", str(rate),
             "-t", str(longest), "-window_id", window, "-i", "",
             "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-fps_mode", "passthrough", *encode(16), str(target)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.said)

    def running(self):
        return self.proc.poll() is None

    def stop(self):
        """Returns what went wrong, or "" when there is a recording."""
        early = not self.running()
        try:
            self.proc.communicate(b"q", timeout=15)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()
            self.proc.wait()
        with self.said:
            self.said.seek(0)
            said = self.said.read().decode("utf-8", "replace").strip()[-200:]
        if early or not self.target.exists() or not self.target.stat().st_size:
            return f"The recording stopped by itself. {said}".strip()
        return ""


def clock(samples):
    """(clock time of tick 0, ticks per second) from [(clock time, tick)], as the straight line through them."""
    n = len(samples)
    if n < 3:
        raise RuntimeError("The replay didn't play long enough.")
    t0 = samples[0][0]  # clock times are huge, so work with small ones
    mean_t, mean_k = sum(t - t0 for t, _ in samples) / n, sum(k for _, k in samples) / n
    spread = sum((t - t0 - mean_t) ** 2 for t, _ in samples)
    speed = sum((t - t0 - mean_t) * (k - mean_k) for t, k in samples) / spread if spread else 0
    if speed <= 0:
        raise RuntimeError("The replay didn't move.")
    return t0 + mean_t - mean_k / speed, speed


def record(con, tick, seconds, slow, rate, raw):
    """Play `seconds` from `tick`, `slow` times slower, into `raw`. The replay has to be paused at `tick`.
    Returns what cut() needs: {"start", "speed", "encode"}."""
    encode = encoder()
    end, samples = tick + seconds * TICKS_PER_SECOND, []
    longest = seconds * slow * 2 + 20
    recorder = Recorder(raw, rate, encode, longest + 30)
    try:
        con.sleep(1.5)
        con.ask(f"demo_timescale {1 / slow}", settle=0.2)
        con.send("demo_resume")
        limit = time.monotonic() + longest
        while time.monotonic() < limit and recorder.running():
            con.sleep(0.5)
            now = demo.tick_now(con)
            if now and now[1] > tick + 8:
                samples.append(now)
            if now and now[1] > end + 16:
                break
        con.send("demo_pause")
    finally:
        problem = recorder.stop()
        try:
            con.send("demo_timescale 1")
        except OSError:
            pass  # Deadlock is gone. The next command says so, or the error that got us here does
    if problem:
        raise RuntimeError(problem)
    if not samples or samples[-1][1] < end:
        raise RuntimeError("The clip wasn't recorded.")
    zero, speed = clock(samples)
    return {"start": zero + tick / speed, "speed": speed / TICKS_PER_SECOND, "encode": encode}


def cut(raw, target, timing, seconds, fps, height):
    """Make the finished clip: normal speed, `fps` frames a second, from the exact start.
    Returns its real frame rate, which is lower when the recording has too few frames for `fps`."""
    start, speed, encode = timing["start"], timing["speed"], timing["encode"]
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(raw)],
                           capture_output=True, text=True, timeout=60)
    times = [float(t) for t in re.findall(r"\d+\.\d+", probe.stdout)]
    fps = min(fps, sum(start <= t < start + seconds / speed for t in times) / seconds)
    if fps < 1:
        raise RuntimeError("The recording is empty.")
    filters = (f"trim=start={start - 0.5:.6f}:end={start + (seconds + 0.5) / speed:.6f},"
               f"setpts=(PTS*TB-{start:.6f})*{speed:.8f}/TB,fps={fps:.3f}:start_time=0,"
               f"scale=-2:min({height}\\,ih):flags=lanczos,format=yuv420p")
    done = subprocess.run(["ffmpeg", "-y", "-v", "error", "-copyts", "-i", str(raw), "-vf", filters, "-an",
                           "-t", str(seconds), *encode(21), "-g", str(round(fps / 2)), "-movflags", "+faststart", str(target)],
                          capture_output=True, text=True, timeout=300)
    if done.returncode or not Path(target).exists():
        raise RuntimeError(f"The clip couldn't be made: {done.stderr.strip()[-200:]}")
    return fps
