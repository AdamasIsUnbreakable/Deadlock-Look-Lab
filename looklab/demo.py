"""Drive a replay through the console."""
import re
import time

WHERE = re.compile(r"Currently playing (\d+) of (\d+) ticks")
LANDED = re.compile(r"Demo Skipping finished at tick (\d+)")
# Captures the average and the 95th percentile frame time
BENCH = re.compile(r"\d+ frames [\d.]+ seconds [\d.]+ fps \(\s*([\d.]+) ms/f\) [\d.]+ fps variability, "
                   r"P5/50/95 frame time [\d.]+/[\d.]+/([\d.]+) ms")


def where(con):
    m = WHERE.search(con.ask("demo_goto", settle=0.4))
    return (int(m.group(1)), int(m.group(2))) if m else None


def tick_now(con):
    """(clock time, tick), with the clock read halfway between question and answer. None when there is no answer."""
    mark, asked = con.mark(), time.time()
    con.send("demo_goto")
    m = con.wait_for(WHERE, mark, 3)
    return ((asked + time.time()) / 2, int(m[1])) if m else None


def load(con, name, timeout=180):
    """Play replays/<name>.dem and wait until it is really moving. Returns the number of ticks."""
    con.send(f"playdemo replays/{name}")
    end, last = time.monotonic() + timeout, None
    while time.monotonic() < end:
        now = where(con)
        if now and last and now[1] > 0 and now[0] > last[0]:
            return now[1]
        last = now or last
        con.sleep(1.5)
    return None


def pause_at(con, tick, timeout=60):
    """Jump to `tick` and hold there. Returns True when the replay stands still.

    The game's own pause argument does not hold the replay, so this pauses as soon as the jump is over."""
    mark = con.mark()
    con.send(f"demo_gototick {int(tick)}")
    if not con.wait_for(LANDED, mark, timeout):
        return False
    con.send("demo_pause")
    con.sleep(0.5)
    one, two = where(con), where(con)
    return one is not None and one == two


def benchmark(con, name, start, end, timeout=420):
    """Valve's own timedemo between two ticks. Returns {"ms", "p95_ms"}, or None."""
    for command in (f"timedemo_start {int(start)}", f"timedemo_end {int(end)}"):
        con.ask(command, settle=0.2)
    mark = con.mark()
    con.send(f"timedemo replays/{name}")
    m = con.wait_for(BENCH, mark, timeout)
    if not m:
        return None
    return {"ms": float(m[1]), "p95_ms": float(m[2])}


def hold(con, tick):
    """Stand still at `tick`, looking at one player from behind. Returns True when the replay really stopped."""
    pause_at(con, max(1, tick - 1500))
    for command in ("spec_autodirector 0", "spec_player 1", "spec_chase"):
        con.ask(command, settle=0.2)
    con.send("demo_resume")
    con.sleep(3)
    held = pause_at(con, tick)
    con.sleep(4)
    return held
