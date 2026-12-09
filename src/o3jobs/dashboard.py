"""Loopback-only, read-only dashboard."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from . import context, store


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Restrict Host as well as bind address, including for DNS rebinding requests.
        if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return
        if self.path == "/":
            body = files("o3jobs").joinpath("dashboard.html").read_bytes()
            mime = "text/html; charset=utf-8"
        elif self.path == "/api/jobs":
            since = (datetime.now(UTC) - timedelta(days=31)).isoformat()
            try:
                jobs = store.read(since=since)
                context.display_titles(jobs)
                body = json.dumps(jobs).encode()
            except (sqlite3.Error, OSError, ValueError):
                self.send_error(503, "Job store unavailable")
                return
            mime = "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def serve(port):
    if not 0 <= port <= 65535:
        raise ValueError("Use a port between 0 and 65535.")
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"o3jobs dashboard: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
