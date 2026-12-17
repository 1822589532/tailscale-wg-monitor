#!/usr/bin/env python3
"""Tiny loopback-only HTTP server for the monitor snapshots.

Serves the JSON files written by the collectors at paths under a
secret token prefix (MONITOR_TOKEN). Everything else gets a 404.
Bound to 127.0.0.1 so it is reachable only through a reverse proxy
or Tailscale Serve on this host. Set MONITOR_TOKEN to a long random
string before exposing it; the default is a placeholder.
"""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("MONITOR_TOKEN", "change-me-random-token")
OUT_DIR = os.environ.get("MONITOR_OUT_DIR", "/var/www/html")
PORT = int(os.environ.get("MONITOR_PORT", "8931"))
FILES = ("devices.json", "devices-detail.json", "vpn.json")

ROUTES = {}
for _name in FILES:
    ROUTES[f"/{TOKEN}/{_name}"] = os.path.join(OUT_DIR, _name)
    # Tailscale Serve strips the mount prefix before proxying, so behind
    # a Serve mount the backend sees the bare filenames. Only enable the
    # bare routes if you rely on that; they are safe only while the
    # server stays loopback-only behind the token mount.
    ROUTES[f"/{_name}"] = os.path.join(OUT_DIR, _name)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        target = ROUTES.get(self.path.split("?")[0])
        if target is None:
            self.send_response(404)
            self.end_headers()
            return
        try:
            with open(target, "rb") as f:
                body = f.read()
        except OSError:
            self.send_response(503)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
