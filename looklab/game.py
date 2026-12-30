"""Find, launch and close Deadlock. Only ever launches it with -insecure."""
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from .vconsole import Cancelled, VConsole

APP_ID = "1422450"
OPTIONS = ["-insecure", "-novid", "-vconsole"]


def processes(proc=Path("/proc")):
    for p in proc.iterdir():
        if p.name.isdigit():
            try:
                args = (p / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
            except OSError:
                continue
            if args and args[0]:
                yield int(p.name), args


def running_apps(procs=None):
    """Steam app ids of running games."""
    ids = set()
    for _pid, args in (procs if procs is not None else processes()):
        # Whole arguments only, so a shell or editor that merely mentions these names does not count.
        for one, two in zip(args, args[1:]):
            if one == "SteamLaunch" and re.fullmatch(r"AppId=\d+", two):
                ids.add(two[6:])
        if any(re.search(r"(^|[\\/])deadlock\.exe$", a, re.I) for a in args):
            ids.add(APP_ID)
    return ids


def client_processes():
    return [(pid, a) for pid, a in processes()
            if re.search(r"win64[\\/]+deadlock\.exe$", a[0], re.I)]


def firewall_on(conf=Path("/etc/ufw/ufw.conf")):
    """The game's console has no password while a test runs, so a firewall has to keep other computers out."""
    try:
        return bool(re.search(r"^ENABLED=yes", conf.read_text(), re.M))
    except OSError:
        return False


def no_monitor(drm=Path("/sys/class/drm")):
    """True only when the PC is sure that no monitor is connected. One that is turned off can count as that."""
    states = [f.read_text().strip() for f in drm.glob("card*-*/status") if "Writeback" not in f.parent.name]
    return bool(states) and all(state == "disconnected" for state in states)


def nothing_open():
    if running_apps():
        raise RuntimeError("A Steam game is open. Close it, then try again.")


def launch(cancel, log=None, timeout=240):
    """Start Deadlock with -insecure through Steam and return a connected console."""
    nothing_open()
    if cancel.is_set():
        raise Cancelled
    launcher = subprocess.Popen(["steam", "-applaunch", APP_ID, *OPTIONS],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    # Steam can outlive the game. Reap the launcher without blocking cancellation.
    threading.Thread(target=launcher.wait, daemon=True).start()
    end = time.monotonic() + timeout
    while True:
        if cancel.is_set() or time.monotonic() > end:
            if not wait_and_stop():
                raise RuntimeError("Deadlock hadn't closed when Look Lab stopped waiting. If it's open or still opens, "
                                   "close it yourself. Your config is back to how it was.")
            if cancel.is_set():
                raise Cancelled
            raise RuntimeError("Deadlock didn't start in time, so Look Lab closed it.")
        clients = client_processes()
        if any("-insecure" not in a for _pid, a in clients):
            raise RuntimeError("Deadlock opened in its normal mode, so Look Lab left it alone.")
        if clients:
            try:
                return VConsole(log=log, cancel=cancel)
            except OSError:
                pass
        time.sleep(0.5)


def stop_offline_clients(how=signal.SIGTERM):
    """Stop a game that was started with Look Lab's own options. Returns True when there was one."""
    found = [pid for pid, args in client_processes() if all(option in args for option in OPTIONS)]
    for pid in found:
        try:
            os.kill(pid, how)
        except ProcessLookupError:
            pass
    return bool(found)


def wait_and_stop(timeout=45):
    """Close a game that is still starting. Steam can take a while to open it, so wait for it to show up first.
    Returns True once it has been open and is gone."""
    end, seen = time.monotonic() + timeout, False
    while time.monotonic() < end:
        how = signal.SIGTERM if end - time.monotonic() > 10 else signal.SIGKILL
        seen = stop_offline_clients(how) or APP_ID in running_apps() or seen
        if seen and APP_ID not in running_apps():
            return True
        time.sleep(0.5)
    return False


def close(con, timeout=60):
    """Ask the game to quit. Returns True once it is gone."""
    try:
        con.send("quit")
    except OSError:
        pass
    for grace, how in ((timeout, None), (20, signal.SIGTERM), (10, signal.SIGKILL)):
        if how:
            stop_offline_clients(how)
        end = time.monotonic() + grace
        while time.monotonic() < end:
            if APP_ID not in running_apps():
                con.close()
                return True
            time.sleep(0.5)
    con.close()
    return False
