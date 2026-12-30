"""The page's server. Only this PC can reach it, and other websites open in the browser are turned away."""
import json
import mimetypes
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .preset import PresetError

UI = Path(__file__).resolve().parents[1] / "ui"
IDLE = 15 * 60  # stop when no page has asked for anything this long


def make(lab, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def allowed(self):
            port = self.server.server_port
            # Browsers send Sec-Fetch-Site by themselves: "none" for a typed address, "same-origin" for Look Lab's own page
            return (self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")
                    and self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin"))

        def answer(self, body, kind="application/json", code=200, cache="no-cache", content_range=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("Accept-Ranges", "bytes")
            if content_range:
                self.send_header("Content-Range", content_range)
            self.end_headers()
            self.wfile.write(data)

        def file(self, root, name, cache="no-cache"):
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                return self.answer({"error": "Not found"}, code=404)
            data, kind = path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            # Browsers ask for clips in parts, and can't jump back to the start without this
            part = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            first, last = (int(part[1]), min(int(part[2] or len(data)), len(data) - 1)) if part else (0, -1)
            if first > last:  # no range, or one that makes no sense
                return self.answer(data, kind, cache=cache)
            self.answer(data[first:last + 1], kind, 206, cache, f"bytes {first}-{last}/{len(data)}")

        def do_GET(self):
            if not self.allowed():
                return self.answer({"error": "Not allowed"}, code=403)
            self.server.last = time.monotonic()
            path = self.path.split("?")[0]
            if path == "/api/state":
                self.answer({"app": "looklab", **lab.status()})
            elif path == "/api/all":
                try:
                    self.answer({"groups": lab.words["groups"], "list": lab.words["list"], "settings": lab.catalog().all()})
                except (PresetError, OSError) as e:
                    self.answer({"error": str(e)}, code=409)
            elif path.startswith("/pictures/") and path.endswith((".png", ".mp4")):
                self.file(lab.state / "results", path[len("/pictures/"):], "max-age=86400")  # each picture and clip has its own name
            else:
                self.file(UI, path.lstrip("/") or "index.html")

        def do_POST(self):
            # A page from another site cannot send this header without asking first, and nothing here says yes.
            if not self.allowed() or self.headers.get("X-Look-Lab") != "1":
                return self.answer({"error": "Not allowed"}, code=403)
            self.server.last = time.monotonic()
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self.path == "/api/measure":
                    lab.measure(body["scene"], body["trials"], body.get("group") is True)
                elif self.path == "/api/cancel":
                    lab.request_cancel()
                elif self.path == "/api/pick":
                    lab.pick(body["id"], body["wanted"])
                elif self.path == "/api/save":
                    if not isinstance(body.get("saveVersion"), str):
                        raise PresetError("Refresh the page before saving.")
                    lab.save(body["ids"], body["saveVersion"])
                elif self.path == "/api/replay":
                    lab.new_replay()
                elif self.path == "/api/quit":
                    if lab.job:
                        raise PresetError("Cancel the test first.")
                    threading.Thread(target=self.server.shutdown).start()
                    return self.answer({})
                else:
                    return self.answer({"error": "Not found"}, code=404)
                self.answer(lab.status())
            except (PresetError, OSError) as e:
                self.answer({"error": str(e)}, code=409)
            except (KeyError, TypeError, ValueError):
                self.answer({"error": "Look Lab didn't understand that."}, code=400)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)  # fails when another Look Lab has the port
    lab.recover()  # so only now is it certain that no other one is testing
    server.daemon_threads = True
    server.last = time.monotonic()

    def watch():
        while time.monotonic() - server.last < IDLE or lab.job:
            time.sleep(5)
        server.shutdown()
    threading.Thread(target=watch, daemon=True).start()
    return server
