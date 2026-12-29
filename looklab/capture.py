"""Take a picture of the game's window, and of nothing else on the desktop."""
import subprocess
from pathlib import Path

WINDOW_CLASS = "steam_app_1422450"


def game_window():
    """The X11 window id of the game, found by its Steam class, or None."""
    out = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", f"^{WINDOW_CLASS}$"],
                         capture_output=True, text=True).stdout.split()
    return out[-1] if out else None


def by_window(target, timeout=20):
    """Copy only the game's window. Never falls back to the active window or the desktop."""
    window = game_window()
    if not window:
        return False
    done = subprocess.run(["import", "-window", window, str(target)], timeout=timeout, capture_output=True)
    return done.returncode == 0 and Path(target).exists()
