#!/usr/bin/env python3
"""Read-only operations dashboard independent of the monitored PMS."""

import argparse
import base64
import binascii
from functools import partial
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import time

from ops_state import SIGNALS
from ops_watch import config


HERE = Path(__file__).resolve().parent
SIGNAL_NAMES = {"local": "PMS", "public": "Dış erişim", "jobs": "Zamanlanmış işler",
                "backup": "Yedekleme"}


def auth_scope(header, accounts):
    try:
        scheme, encoded = header.split(" ", 1)
        if scheme.lower() != "basic" or len(encoded) > 512:
            return None
        username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
    except (ValueError, binascii.Error):
        return None
    record = accounts.get(username, {})
    digest = hashlib.sha256(password.encode()).hexdigest()
    if hmac.compare_digest(record.get("digest", "0" * 64), digest):
        return record.get("site")
    return None


def snapshot(settings, scope):
    file = Path(settings["state"])
    data = json.loads(file.read_text()) if file.exists() else {"current": {}, "history": [], "checks": {}}
    allowed = settings["sites"] if scope == "*" else {scope: settings["sites"][scope]}
    key = "founder_at" if scope == "*" else "hotel_at"
    rows = []
    for event in (*data["current"].values(), *data["history"]):
        if event["site"] not in allowed or (scope == "*" and not event[key]):
            continue
        rows.append({
            "id": event["id"], "site": allowed[event["site"]]["name"], "title": SIGNALS[event["kind"]],
            "detail": event["detail"], "started": event["started"], "resolved": event.get("resolved"),
            "alert_at": event[key], "escalation": event.get("escalation") if scope == "*" else None,
        })
    rows.sort(key=lambda event: (bool(event["resolved"]), -event["started"]))
    return {"role": "Kurucu" if scope == "*" else "Tesis yönetimi", "updated": data.get("updated"),
            "stale": time.time() - (data.get("updated") or 0) > max(settings.get("interval", 15) * 4, 60),
            "sites": [{"name": site["name"], "checks": [
                       {"name": SIGNAL_NAMES[kind], **data["checks"].get(f"{slug}:{kind}", {})}
                       for kind in SIGNALS if kind in site]} for slug, site in allowed.items()],
            "events": rows[:100]}


class Panel(BaseHTTPRequestHandler):
    def __init__(self, *args, settings, **kwargs):
        self.settings = settings
        super().__init__(*args, **kwargs)

    def respond(self, code, payload=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(code)
        if code == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="Syroce Operasyon", charset="UTF-8"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Authorization")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        port = self.settings["port"]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", *self.settings.get("https_hosts", [])}
        if self.headers.get("Host") not in allowed:
            self.respond(403)
            return
        scope = auth_scope(self.headers.get("Authorization", ""), self.settings["accounts"])
        if scope is None:
            self.respond(401)
            return
        if self.path == "/api/status":
            try:
                payload = json.dumps(snapshot(self.settings, scope), ensure_ascii=False).encode()
            except (OSError, ValueError, KeyError):
                self.respond(503)
                return
            self.respond(200, payload, "application/json; charset=utf-8")
            return
        assets = {"/": ("ops_panel.html", "text/html"), "/panel.css": ("ops_panel.css", "text/css"),
                  "/panel.js": ("ops_panel.js", "application/javascript")}
        if self.path in assets:
            name, content_type = assets[self.path]
            self.respond(200, (HERE / name).read_bytes(), content_type + "; charset=utf-8")
        else:
            self.respond(404)

    def log_message(self, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    settings = config(parser.parse_args().config)
    with ThreadingHTTPServer(("127.0.0.1", settings["port"]), partial(Panel, settings=settings)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
