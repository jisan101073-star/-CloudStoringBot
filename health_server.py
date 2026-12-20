"""Small HTTP health endpoint for Render Web Service deployments."""
from __future__ import annotations

import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def start_health_server():
    raw_port = os.getenv("PORT", "").strip()
    if not raw_port:
        return None
    port = int(raw_port)
    log = logging.getLogger("cloudstoringbot.health")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path not in {"/", "/health"}:
                body, status = b"Not found\n", 404
            else:
                body, status = b"CloudStoringBot process is alive\n", 200
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            log.debug("Health HTTP: " + fmt, *args)

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True, name="cloudbot-health").start()
    log.info("Health endpoint listening on port %s", port)
    return server
