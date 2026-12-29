#!/usr/bin/env python3
"""Open Look Lab in the browser."""
import json
import signal
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from looklab import server
from looklab.lab import Lab

PORT = 8377
URL = f"http://127.0.0.1:{PORT}/"


def already_open():
    try:
        with urllib.request.urlopen(URL + "api/state", timeout=3) as r:
            return json.load(r).get("app") == "looklab"
    except (OSError, ValueError):
        return False


def interrupt(*_):
    raise KeyboardInterrupt


def main():
    lab = Lab(json.loads((Path(__file__).resolve().parent / "settings.json").read_text()))
    try:
        page = server.make(lab, PORT)
    except OSError:  # the icon was clicked twice, or Look Lab is still open
        for _ in range(10):
            if already_open():
                webbrowser.open(URL)
                return
            time.sleep(0.5)
        sys.exit(f"Another program is using port {PORT}, so Look Lab can't open.")
    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # Ctrl+C, logging out, closing the terminal
    for s in stops:
        signal.signal(s, interrupt)
    try:
        if "--no-browser" not in sys.argv:
            webbrowser.open(URL)
        page.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for s in stops:
            signal.signal(s, signal.SIG_IGN)
        lab.stop()


if __name__ == "__main__":
    main()
