"""Local webhook server for the reference implementation.

POST /webhook/lead   (header X-Webhook-Secret, optional Idempotency-Key,
                      optional X-Correlation-Id) -> one explicit outcome
GET  /report         daily-report JSON
GET  /health         liveness + queue depths

In production the secret header is set by a backend proxy in front of
the public form (browsers must never hold it); here it is a local demo
value, never a real secret.
"""
from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .clients import AirtableClient, HttpClient, HubSpotClient, SlackClient
from .mocks import MockServer
from .pipeline import Pipeline

MAX_BODY = 64 * 1024


def build_local_stack(webhook_secret: str = "local-demo-secret-REPLACE_ME"):
    """Mocks + clients + pipeline wired together (all local, no accounts)."""
    mock = MockServer().start()
    http = HttpClient(mock.base_url, mock.token, base_delay=0.01)
    pipeline = Pipeline(HubSpotClient(http), AirtableClient(http), SlackClient(http))
    return mock, pipeline, webhook_secret


def make_server(pipeline: Pipeline, webhook_secret: str, port: int = 0):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, status, obj):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/webhook/lead":
                return self._send(404, {"status": "not_found"})
            if not hmac.compare_digest(self.headers.get("X-Webhook-Secret", ""),
                                       webhook_secret):
                return self._send(401, {"status": "unauthorized"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, {"status": "rejected",
                                        "errors": ["invalid_content_length"]})
            if length < 0:
                return self._send(400, {"status": "rejected",
                                        "errors": ["invalid_content_length"]})
            if length > MAX_BODY:
                self.rfile.read(min(length, MAX_BODY + 1))
                return self._send(413, {"status": "rejected",
                                        "errors": ["payload_too_large"]})
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._send(400, {"status": "rejected",
                                        "errors": ["invalid_json"]})
            status, body = pipeline.submit(
                payload,
                correlation_id=self.headers.get("X-Correlation-Id"),
                idempotency_key=self.headers.get("Idempotency-Key"))
            return self._send(status, body)

        def do_GET(self):
            if self.path == "/report":
                return self._send(200, pipeline.report())
            if self.path == "/health":
                r = pipeline.report()
                return self._send(200, {"ok": True, "dlq_depth": r["dlq_depth"],
                                        "human_queue_depth": r["human_queue_depth"]})
            return self._send(404, {"status": "not_found"})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server
