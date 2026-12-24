"""HTTP clients for HubSpot / Airtable / Slack shaped APIs.

Written against the real public API contracts (endpoints, payload
shapes, status semantics) so the same code points at the live APIs by
changing base URL + token. In this sample every call goes to a local
mock server (app/mocks.py) — **not live-tested** against real accounts.

Retry policy (shared): 429 and 5xx and network errors retry with
exponential backoff + jitter, honoring Retry-After; 401/403/400/404
never retry; 409 is surfaced as a conflict for the caller to resolve
(search-then-update), never blindly retried into a duplicate.
Every mutating call carries an Idempotency-Key derived from the lead
dedupe key + operation, so a retry after a lost response is safe.
"""
from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request


class ApiError(Exception):
    def __init__(self, status: int, body, retryable: bool):
        super().__init__(f"API error {status}: {str(body)[:200]}")
        self.status, self.body, self.retryable = status, body, retryable


class ConflictError(ApiError):
    """409 — caller must search and update instead of creating again."""


class HttpClient:
    def __init__(self, base_url: str, token: str, max_attempts: int = 4,
                 base_delay: float = 0.2, sleep=time.sleep, rng=None,
                 timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.sleep = sleep
        self.rng = rng or random.Random()
        self.timeout = timeout
        self.attempts_log: list[dict] = []  # for tests/audit

    def request(self, method: str, path: str, body=None,
                idempotency_key: str | None = None) -> dict:
        last_exc = None
        for attempt in range(1, self.max_attempts + 1):
            headers = {"Authorization": f"Bearer {self.token}",
                       "Content-Type": "application/json"}
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(self.base_url + path, data=data,
                                         headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read() or b"{}")
                    self.attempts_log.append(
                        {"method": method, "path": path, "attempt": attempt,
                         "status": resp.status})
                    return payload
            except urllib.error.HTTPError as e:
                raw = e.read()
                try:
                    payload = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    payload = {"raw": raw.decode("utf-8", "replace")[:200]}
                self.attempts_log.append(
                    {"method": method, "path": path, "attempt": attempt,
                     "status": e.code})
                if e.code == 409:
                    raise ConflictError(409, payload, retryable=False)
                retryable = e.code == 429 or e.code >= 500
                if not retryable or attempt == self.max_attempts:
                    raise ApiError(e.code, payload, retryable=retryable)
                delay = self._delay(attempt, e.headers.get("Retry-After"))
                self.sleep(delay)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                self.attempts_log.append(
                    {"method": method, "path": path, "attempt": attempt,
                     "status": "network_error"})
                last_exc = e
                if attempt == self.max_attempts:
                    raise ApiError(0, {"error": str(e)}, retryable=True)
                self.sleep(self._delay(attempt, None))
        raise ApiError(0, {"error": str(last_exc)}, retryable=True)  # unreachable

    def _delay(self, attempt: int, retry_after) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 30.0)
            except ValueError:
                pass
        return self.base_delay * (2 ** (attempt - 1)) + self.rng.uniform(0, self.base_delay)


class HubSpotClient:
    """HubSpot CRM v3 shapes: /crm/v3/objects/{contacts,deals}[/search|/{id}]"""

    def __init__(self, http: HttpClient):
        self.http = http

    def search_contact(self, email: str) -> dict | None:
        body = {"filterGroups": [{"filters": [
            {"propertyName": "email", "operator": "EQ", "value": email}]}],
            "properties": ["email", "phone", "firstname", "company",
                           "lead_score", "lead_tier"], "limit": 1}
        res = self.http.request("POST", "/crm/v3/objects/contacts/search", body)
        results = res.get("results", [])
        return results[0] if results else None

    def search_contact_by_phone(self, phone: str) -> dict | None:
        body = {"filterGroups": [{"filters": [
            {"propertyName": "phone", "operator": "EQ", "value": phone}]}],
            "properties": ["email", "phone"], "limit": 1}
        res = self.http.request("POST", "/crm/v3/objects/contacts/search", body)
        results = res.get("results", [])
        return results[0] if results else None

    def create_contact(self, properties: dict, idem: str) -> dict:
        return self.http.request("POST", "/crm/v3/objects/contacts",
                                 {"properties": properties}, idem)

    def update_contact(self, contact_id: str, properties: dict, idem: str) -> dict:
        return self.http.request("PATCH", f"/crm/v3/objects/contacts/{contact_id}",
                                 {"properties": properties}, idem)

    def search_deal(self, dedupe_key: str) -> dict | None:
        body = {"filterGroups": [{"filters": [
            {"propertyName": "dedupe_key", "operator": "EQ", "value": dedupe_key}]}],
            "properties": ["dealname", "amount", "dealstage", "dedupe_key"],
            "limit": 1}
        res = self.http.request("POST", "/crm/v3/objects/deals/search", body)
        results = res.get("results", [])
        return results[0] if results else None

    def create_deal(self, properties: dict, contact_id: str, idem: str) -> dict:
        body = {"properties": properties,
                "associations": [{"to": {"id": contact_id},
                                  "types": [{"associationCategory": "HUBSPOT_DEFINED",
                                             "associationTypeId": 4}]}]}
        return self.http.request("POST", "/crm/v3/objects/deals", body, idem)

    def update_deal(self, deal_id: str, properties: dict, idem: str) -> dict:
        return self.http.request("PATCH", f"/crm/v3/objects/deals/{deal_id}",
                                 {"properties": properties}, idem)


class AirtableClient:
    """Airtable REST shapes: /v0/{baseId}/{table} with records[] payloads."""

    def __init__(self, http: HttpClient, base_id: str = "appMOCKBASE",
                 table: str = "Leads"):
        self.http, self.base_id, self.table = http, base_id, table

    def find_by_dedupe(self, dedupe_key: str) -> dict | None:
        from urllib.parse import quote
        formula = quote(f"{{dedupe_key}}='{dedupe_key}'")
        res = self.http.request(
            "GET", f"/v0/{self.base_id}/{self.table}?filterByFormula={formula}&maxRecords=1")
        records = res.get("records", [])
        return records[0] if records else None

    def create_record(self, fields: dict, idem: str) -> dict:
        return self.http.request(
            "POST", f"/v0/{self.base_id}/{self.table}",
            {"records": [{"fields": fields}], "typecast": True}, idem)

    def update_record(self, record_id: str, fields: dict, idem: str) -> dict:
        return self.http.request(
            "PATCH", f"/v0/{self.base_id}/{self.table}",
            {"records": [{"id": record_id, "fields": fields}], "typecast": True}, idem)


class SlackClient:
    """Slack Web API shape: POST /api/chat.postMessage, {ok, ts} / {ok:false,error}."""

    def __init__(self, http: HttpClient, channel: str = "#sales-hot-leads"):
        self.http, self.channel = http, channel

    def post_hot_lead(self, text: str, idem: str) -> dict:
        res = self.http.request("POST", "/api/chat.postMessage",
                                {"channel": self.channel, "text": text,
                                 "unfurl_links": False}, idem)
        if not res.get("ok"):
            raise ApiError(200, res, retryable=res.get("error") == "ratelimited")
        return res
