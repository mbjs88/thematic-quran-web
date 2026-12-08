"""
Serve the repo root with Range support, for the prototype.

The site seeks audio, and SimpleHTTPRequestHandler answers 200 with the whole
file however the request was framed -- browsers will play that but silently
refuse to seek in it. The narration harness hit exactly that and it cost an
afternoon, so the prototype gets the Range-capable handler from the start.
"""
import functools
import http.server
import json
import os
import socketserver
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
from narration_sample.serve import RangeHandler  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# The split picker posts the decisions here rather than making the user carry
# JSON back by hand. One fixed destination, chosen here and never taken from
# the request, so a POST can only ever write this file.
SAVE_TO = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "narration_sample", "out", "_splits", "decisions.json")


class PickerHandler(RangeHandler):

    def do_POST(self):
        if self.path.rstrip("/") != "/_splits/save":
            self.send_error(404, "no such endpoint")
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1 << 20:
            self.send_error(413, "too large")
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            self.send_error(400, "bad JSON: %s" % exc)
            return
        os.makedirs(os.path.dirname(SAVE_TO), exist_ok=True)
        with open(SAVE_TO, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1, ensure_ascii=False)
        body = json.dumps({"saved": SAVE_TO}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        if self.command == "POST":
            sys.stderr.write("saved split decisions\n")


class Threaded(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8780
    os.chdir(ROOT)
    handler = functools.partial(PickerHandler, directory=ROOT)
    with Threaded(("127.0.0.1", port), handler) as httpd:
        print("serving %s on http://127.0.0.1:%d/prototype.html" % (ROOT, port))
        print("  split picker: http://127.0.0.1:%d"
              "/scripts/narration_sample/splitpicker.html" % port)
        sys.stdout.flush()
        httpd.serve_forever()


if __name__ == "__main__":
    main()
