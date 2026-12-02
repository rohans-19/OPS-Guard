"""Minimal frontend, API and SQLite health chain for the kind lab."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sqlite3
from urllib.request import urlopen


ROLE = os.environ["FIXTURE_ROLE"]
DATABASE = Path("/tmp/fixture.sqlite3")
MODE = Path("/settings/mode")
SENTINEL = b"opsguard-seeded-checkout"
UPSTREAM = {"frontend": "http://checkout-api:8080/health", "api": "http://storage:8080/health"}


def seed():
    with closing(sqlite3.connect(DATABASE)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS fixture (id INTEGER PRIMARY KEY, value BLOB NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO fixture VALUES (1, ?)", (SENTINEL,))


def storage_health():
    with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)) as conn:
        record = conn.execute("SELECT value FROM fixture WHERE id = 1").fetchone()
    return record is not None and record[0] == SENTINEL


def healthy():
    if ROLE == "storage":
        return storage_health()
    if ROLE == "api" and MODE.read_text(encoding="utf-8").strip() not in {"enabled", "active"}:
        return False
    with urlopen(UPSTREAM[ROLE], timeout=2) as response:
        return response.status == 200 and response.read(len(SENTINEL) + 1) == SENTINEL


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/ready":
            self.reply(200, b"ready")
        elif self.path == "/health":
            try:
                ok = healthy()
            except (OSError, sqlite3.Error):
                ok = False
            self.reply(200 if ok else 503, SENTINEL if ok else b"dependency unhealthy")
        else:
            self.reply(404, b"unknown endpoint")

    def reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if ROLE == "storage":
        seed()
    elif ROLE not in UPSTREAM:
        raise ValueError("unknown fixture role")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
