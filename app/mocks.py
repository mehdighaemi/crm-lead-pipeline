"""Local mock servers built to the documented HubSpot / Airtable / Slack contracts.

Each mock enforces the behaviors the pipeline depends on:
- bearer-token auth -> 401 on a wrong/missing token
- search-before-create semantics; creating a contact with an existing
  email -> 409 (like HubSpot's CONTACT_EXISTS), never a silent duplicate
- Idempotency-Key replay: same key + same body returns the first
  response; same key + different body -> 409
- failure injection: queued status codes per route (429 with
  Retry-After, 5xx, ...) consumed one per request
These are test doubles for local evidence only — **not** the live APIs.
"""
from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockState:
    def __init__(self, token: str):
        self.token = token
        self.contacts: dict[str, dict] = {}
        self.deals: dict[str, dict] = {}
        self.records: dict[str, dict] = {}
        self.slack_messages: list[dict] = []
        self.idempotency: dict[str, tuple[str, int, dict]] = {}
        self.failures: dict[str, list[int]] = {}  # route prefix -> statuses
        self.request_log: list[dict] = []
        self.lock = threading.Lock()
        self._seq = 0

    def next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq:06d}"

    def inject(self, route_prefix: str, statuses: list[int]):
        with self.lock:
            self.failures.setdefault(route_prefix, []).extend(statuses)


def _handler(state: MockState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep test output clean
            pass

        def _send(self, status: int, obj: dict, extra_headers=None):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _handle(self, method: str):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._send(400, {"status": "error", "message": "invalid json"})
            with state.lock:
                state.request_log.append({"method": method, "path": path})
                # failure injection first (simulates outage/rate limit)
                for prefix, queue in state.failures.items():
                    if path.startswith(prefix) and queue:
                        status = queue.pop(0)
                        headers = {"Retry-After": "0"} if status == 429 else {}
                        return self._send(status, {"status": "error",
                                                   "message": f"injected {status}"},
                                          headers)
                if self.headers.get("Authorization") != f"Bearer {state.token}":
                    return self._send(401, {"status": "error",
                                            "category": "INVALID_AUTHENTICATION",
                                            "message": "bad token"})
                # idempotency replay for mutations
                idem = self.headers.get("Idempotency-Key")
                if idem and method in ("POST", "PATCH") and "/search" not in path:
                    seen = state.idempotency.get(idem)
                    if seen:
                        seen_body, seen_status, seen_resp = seen
                        if seen_body != raw.decode():
                            return self._send(409, {"status": "error",
                                                    "message": "idempotency key reuse with different body"})
                        return self._send(seen_status, seen_resp)
                status, resp = self._route(method, path, parsed, body)
                if idem and method in ("POST", "PATCH") and "/search" not in path \
                        and status < 300:
                    state.idempotency[idem] = (raw.decode(), status, resp)
                return self._send(status, resp)

        def _route(self, method, path, parsed, body):
            # ---- HubSpot contacts/deals
            if path == "/crm/v3/objects/contacts/search" and method == "POST":
                f = body["filterGroups"][0]["filters"][0]
                hits = [c for c in state.contacts.values()
                        if str(c["properties"].get(f["propertyName"], "")) == str(f["value"])]
                return 200, {"total": len(hits), "results": hits[:1]}
            if path == "/crm/v3/objects/contacts" and method == "POST":
                props = body.get("properties", {})
                if not props.get("email"):
                    return 400, {"status": "error", "message": "email required"}
                for c in state.contacts.values():
                    if c["properties"].get("email") == props["email"]:
                        return 409, {"status": "error", "category": "CONFLICT",
                                     "message": "Contact already exists",
                                     "existing_id": c["id"]}
                cid = state.next_id("contact")
                state.contacts[cid] = {"id": cid, "properties": dict(props)}
                return 201, state.contacts[cid]
            if path.startswith("/crm/v3/objects/contacts/") and method == "PATCH":
                cid = path.rsplit("/", 1)[-1]
                if cid not in state.contacts:
                    return 404, {"status": "error", "message": "not found"}
                state.contacts[cid]["properties"].update(body.get("properties", {}))
                return 200, state.contacts[cid]
            if path == "/crm/v3/objects/deals/search" and method == "POST":
                f = body["filterGroups"][0]["filters"][0]
                hits = [d for d in state.deals.values()
                        if str(d["properties"].get(f["propertyName"], "")) == str(f["value"])]
                return 200, {"total": len(hits), "results": hits[:1]}
            if path == "/crm/v3/objects/deals" and method == "POST":
                props = body.get("properties", {})
                for d in state.deals.values():
                    if d["properties"].get("dedupe_key") == props.get("dedupe_key"):
                        return 409, {"status": "error", "category": "CONFLICT",
                                     "message": "Deal already exists",
                                     "existing_id": d["id"]}
                did = state.next_id("deal")
                state.deals[did] = {"id": did, "properties": dict(props),
                                    "associations": body.get("associations", [])}
                return 201, state.deals[did]
            if path.startswith("/crm/v3/objects/deals/") and method == "PATCH":
                did = path.rsplit("/", 1)[-1]
                if did not in state.deals:
                    return 404, {"status": "error", "message": "not found"}
                state.deals[did]["properties"].update(body.get("properties", {}))
                return 200, state.deals[did]
            # ---- Airtable
            if path.startswith("/v0/"):
                if method == "GET":
                    qs = urllib.parse.parse_qs(parsed.query)
                    formula = (qs.get("filterByFormula") or [""])[0]
                    hits = [r for r in state.records.values()
                            if r["fields"].get("dedupe_key", "") in formula]
                    return 200, {"records": hits[:1]}
                if method == "POST":
                    out = []
                    for rec in body.get("records", []):
                        rid = state.next_id("rec")
                        state.records[rid] = {"id": rid, "fields": dict(rec["fields"])}
                        out.append(state.records[rid])
                    return 200, {"records": out}
                if method == "PATCH":
                    out = []
                    for rec in body.get("records", []):
                        if rec["id"] not in state.records:
                            return 404, {"error": {"type": "NOT_FOUND"}}
                        state.records[rec["id"]]["fields"].update(rec["fields"])
                        out.append(state.records[rec["id"]])
                    return 200, {"records": out}
            # ---- Slack
            if path == "/api/chat.postMessage" and method == "POST":
                if not body.get("channel") or not body.get("text"):
                    return 200, {"ok": False, "error": "invalid_arguments"}
                state.slack_messages.append(dict(body))
                return 200, {"ok": True, "ts": f"1700000000.{len(state.slack_messages):06d}",
                             "channel": body["channel"]}
            return 404, {"status": "error", "message": f"no mock route {method} {path}"}

        do_GET = lambda s: s._handle("GET")
        do_POST = lambda s: s._handle("POST")
        do_PATCH = lambda s: s._handle("PATCH")

    return Handler


class MockServer:
    def __init__(self, token: str = "mock-token-REPLACE_ME"):
        self.state = MockState(token)
        self.token = token
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self.state))
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "MockServer":
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
