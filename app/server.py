"""Local-only, unauthenticated health endpoint scaffold: no ticket/write API.
Do not use this server as the final application or expose beyond loopback in DEV.
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/health/live", "/health/ready", "/version"):
            payload = {"status": "ok", "mode": "scaffold", "production_ready": False}
            if self.path == "/health/ready":
                payload.update({"status": "not_ready", "reason": "bootstrap_no_business_dependencies"})
            if self.path == "/version":
                payload["version"] = "0.1.0-dev"
            body = json.dumps(payload).encode("utf-8")
            self.send_response(503 if self.path == "/health/ready" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404, "Not found")

    def do_POST(self):
        self.send_error(405, "Scaffold accepts no mutations")


if __name__ == "__main__":
    if os.getenv("APP_ENV") != "development":
        raise SystemExit("Refusing to start: scaffold is development-only")
    port = int(os.getenv("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
