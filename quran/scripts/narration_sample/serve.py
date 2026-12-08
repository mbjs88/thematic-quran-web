"""
Serve out/ over HTTP so the harness can load its audio.

    python3 scripts/narration_sample/serve.py [port]

Opening out/index.html straight off disk mostly works, but some browsers
refuse the relative <audio> loads from a file:// page. Serving it sidesteps
that entirely.

Why this is not just SimpleHTTPRequestHandler: that handler ignores the Range
header and always answers 200 with the whole file. A browser will still PLAY
such a response, but it will not SEEK in it -- assigning to currentTime
silently snaps back. The harness is built on seeking (click an ayah to jump,
switch variant without losing your place), so Range support is mandatory, not
an optimisation.
"""

import functools
import http.server
import os
import re
import socketserver
import sys

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")

RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class RangeHandler(http.server.SimpleHTTPRequestHandler):
    """SimpleHTTPRequestHandler plus single-range byte serving."""

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        # The harness is regenerated often; a cached index.html hides changes.
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        rng = self.headers.get("Range")
        if not rng:
            return super().send_head()

        m = RANGE_RE.match(rng.strip())
        if not m:
            self.send_error(400, "malformed Range")
            return None

        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None

        first, last = m.group(1), m.group(2)
        if first == "":
            # bytes=-N  ->  the final N bytes
            if last == "":
                fh.close()
                self.send_error(400, "malformed Range")
                return None
            length = min(int(last), size)
            start = size - length
            end = size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
            end = min(end, size - 1)

        if start >= size or start > end:
            fh.close()
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None

        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        fh.seek(start)
        return _Slice(fh, end - start + 1)


class _Slice:
    """A read-only window onto an open file, so copyfile() stops at `remaining`."""

    def __init__(self, fh, remaining):
        self._fh = fh
        self._remaining = remaining

    def read(self, n=-1):
        if self._remaining <= 0:
            return b""
        if n is None or n < 0 or n > self._remaining:
            n = self._remaining
        chunk = self._fh.read(n)
        self._remaining -= len(chunk)
        return chunk

    def close(self):
        self._fh.close()


class Server(socketserver.ThreadingTCPServer):
    # Threaded: a browser holds the audio connection open while it streams,
    # which would block every other request on a single-threaded server.
    daemon_threads = True
    allow_reuse_address = True


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8777
    if not os.path.isdir(OUT):
        print("no out/ directory yet - run build.py control first")
        return 1
    os.chdir(OUT)
    handler = functools.partial(RangeHandler, directory=OUT)
    with Server(("127.0.0.1", port), handler) as httpd:
        print("narration sample harness: http://127.0.0.1:%d/" % port)
        sys.stdout.flush()
        httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
