"""Pipeline orchestration: intake -> validate -> classify (LLM contract
with deterministic fallback) -> human queue if ambiguous -> search-before
-create dedupe -> HubSpot contact+deal -> Airtable mirror -> Slack hot
alert -> structured log / DLQ / daily report.

Every submission ends in exactly one explicit outcome. Nothing is
silently dropped: CRM failure after retries lands in the DLQ with the
full payload for replay; ambiguous classification lands in the human
queue; invalid input is rejected with stable error codes.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

from . import core
from .clients import (AirtableClient, ApiError, ConflictError, HubSpotClient,
                      SlackClient)

CORRELATION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class Pipeline:
    def __init__(self, hubspot: HubSpotClient, airtable: AirtableClient,
                 slack: SlackClient, llm_fn=None, clock=time.time):
        self.hubspot, self.airtable, self.slack = hubspot, airtable, slack
        # llm_fn(lead, prompt) -> raw model output (dict or JSON string).
        # Default: deterministic mock standing in for the model locally.
        self.llm_fn = llm_fn or (lambda lead, prompt: core.deterministic_extract(lead))
        self.clock = clock
        self.lock = threading.Lock()
        self._idem_lock = threading.Lock()
        self.idempotency: dict[str, tuple[str, dict]] = {}
        self.human_queue: list[dict] = []
        self.dlq: list[dict] = []
        self.events: list[dict] = []
        self.logs: list[dict] = []

    # ------------------------------------------------------------------ log
    def _log(self, correlation_id, event, **fields):
        entry = {"ts": self.clock(), "correlation_id": correlation_id,
                 "event": event, **core.redact(fields)}
        self.logs.append(entry)
        return entry

    # --------------------------------------------------------------- intake
    def submit(self, payload, correlation_id: str | None = None,
               idempotency_key: str | None = None) -> tuple[int, dict]:
        cid = correlation_id if correlation_id and CORRELATION_RE.match(correlation_id) \
            else "corr_" + uuid.uuid4().hex[:16]
        if idempotency_key is not None and not (8 <= len(idempotency_key) <= 128):
            return 400, {"status": "rejected", "errors": ["invalid_idempotency_key"],
                         "correlation_id": cid}
        lead, errors = core.intake_to_lead(payload)
        if lead is None:
            self._log(cid, "rejected", errors=errors)
            self.events.append({"outcome": "rejected", "source": None, "tier": None})
            return 400, {"status": "rejected", "errors": errors, "correlation_id": cid}
        if idempotency_key:
            # hold the key lock across check+process+store so concurrent
            # same-key submissions cannot both process
            with self._idem_lock:
                seen = self.idempotency.get(idempotency_key)
                if seen:
                    seen_hash, seen_result = seen
                    if seen_hash != lead.payload_hash():
                        return 409, {"status": "conflict",
                                     "errors": ["idempotency_key_reuse"],
                                     "correlation_id": cid}
                    return seen_result[0], {**seen_result[1], "replayed": True}
                result = self._process(lead, cid)
                self.idempotency[idempotency_key] = (lead.payload_hash(), result)
                return result
        return self._process(lead, cid)

    def _classify(self, lead, cid) -> tuple[dict, str]:
        """LLM contract with deterministic fallback. Returns (cls, origin)."""
        try:
            raw = self.llm_fn(lead, core.LLM_PROMPT)
            if isinstance(raw, str):
                raw = json.loads(raw)
        except json.JSONDecodeError:
            # model answered but off-contract (prose/markdown) -> same
            # distrust as a schema violation: fallback + human review
            self._log(cid, "llm_off_contract_fallback", errors=["llm_not_json"])
            fb = core.deterministic_extract(lead)
            fb["confidence"] = min(fb["confidence"], 0.65)
            fb["reasons"] = fb["reasons"] + ["llm output not JSON; fallback used"]
            return fb, "fallback_llm_off_contract"
        except Exception as exc:  # model down -> deterministic fallback routes
            self._log(cid, "llm_unavailable_fallback", error=type(exc).__name__)
            return core.deterministic_extract(lead), "fallback_llm_unavailable"
        cls, errs = core.validate_llm_output(raw)
        if cls is None:
            self._log(cid, "llm_off_contract_fallback", errors=errs)
            fb = core.deterministic_extract(lead)
            # off-contract model output lowers trust: cap confidence so a
            # human sees it unless fallback signals are unambiguous
            fb["confidence"] = min(fb["confidence"], 0.65)
            fb["reasons"] = fb["reasons"] + ["llm output off-contract; fallback used"]
            return fb, "fallback_llm_off_contract"
        return cls, "llm"

    def _process(self, lead, cid, approved_cls: dict | None = None) -> tuple[int, dict]:
        cls, origin = (approved_cls, "human_approved") if approved_cls \
            else self._classify(lead, cid)
        tier = core.tier_of(cls["score"])
        self._log(cid, "classified", lead_id=lead.lead_id, intent=cls["intent"],
                  score=cls["score"], tier=tier, confidence=cls["confidence"],
                  origin=origin, email_masked=core.mask_email(lead.email))
        reason = None if approved_cls else core.needs_human(cls)
        if reason:
            item = {"queue_id": "hq_" + uuid.uuid4().hex[:12], "reason": reason,
                    "lead": lead.as_dict(), "classification": cls, "tier": tier,
                    "correlation_id": cid, "status": "pending",
                    "queued_at": self.clock()}
            with self.lock:
                self.human_queue.append(item)
            self.events.append({"outcome": "queued_human", "source": lead.source,
                                "tier": tier})
            return 202, {"status": "queued_human", "queue_id": item["queue_id"],
                         "reason": reason, "lead_id": lead.lead_id,
                         "correlation_id": cid}
        return self._write_crm(lead, cls, tier, cid)

    # ------------------------------------------------------------------ CRM
    def _write_crm(self, lead, cls, tier, cid) -> tuple[int, dict]:
        first, _, last = lead.name.partition(" ")
        contact_props = {
            "firstname": core.neutralize_crm_text(first),
            "lastname": core.neutralize_crm_text(last),
            "email": lead.email, "phone": lead.phone,
            "company": core.neutralize_crm_text(lead.company),
            "lead_score": cls["score"], "lead_tier": tier,
            "lead_intent": cls["intent"], "lead_source": lead.source,
            "dedupe_key": lead.dedupe_key,
            "message": core.neutralize_crm_text(lead.message),
        }
        try:
            existing = self.hubspot.search_contact(lead.email) \
                or self.hubspot.search_contact_by_phone(lead.phone)
            duplicate = existing is not None
            if existing:
                contact = self.hubspot.update_contact(
                    existing["id"], contact_props, f"{lead.dedupe_key}:contact-update")
            else:
                try:
                    contact = self.hubspot.create_contact(
                        contact_props, f"{lead.dedupe_key}:contact-create")
                except ConflictError as e:
                    # lost a create race: someone created it between search
                    # and create -> update that record, never duplicate
                    existing_id = (e.body or {}).get("existing_id")
                    if not existing_id:
                        raise
                    duplicate = True
                    contact = self.hubspot.update_contact(
                        existing_id, contact_props, f"{lead.dedupe_key}:contact-update")
            deal_props = {
                "dealname": core.neutralize_crm_text(
                    f"{lead.company or lead.name} — {cls['intent']} lead"),
                "amount": cls["budget_usd"] or 0,
                "dealstage": "qualifiedtobuy" if tier == "hot" else "appointmentscheduled",
                "pipeline": "default", "dedupe_key": lead.dedupe_key,
                "lead_score": cls["score"], "lead_tier": tier,
            }
            deal = self.hubspot.search_deal(lead.dedupe_key)
            if deal:
                deal = self.hubspot.update_deal(
                    deal["id"], deal_props, f"{lead.dedupe_key}:deal-update")
            else:
                try:
                    deal = self.hubspot.create_deal(
                        deal_props, contact["id"], f"{lead.dedupe_key}:deal-create")
                except ConflictError as e:
                    existing_id = (e.body or {}).get("existing_id")
                    if not existing_id:
                        raise
                    deal = self.hubspot.update_deal(
                        existing_id, deal_props, f"{lead.dedupe_key}:deal-update")
            # Airtable mirror (search-before-create on dedupe_key)
            fields = {"name": contact_props["firstname"] + " " + contact_props["lastname"],
                      "email": lead.email, "phone": lead.phone,
                      "company": contact_props["company"], "score": cls["score"],
                      "tier": tier, "intent": cls["intent"], "source": lead.source,
                      "dedupe_key": lead.dedupe_key,
                      "hubspot_contact_id": contact["id"], "hubspot_deal_id": deal["id"]}
            record = self.airtable.find_by_dedupe(lead.dedupe_key)
            if record:
                record = self.airtable.update_record(
                    record["id"], fields, f"{lead.dedupe_key}:airtable-update")["records"][0]
            else:
                record = self.airtable.create_record(
                    fields, f"{lead.dedupe_key}:airtable-create")["records"][0]
        except ApiError as e:
            return self._to_dlq(lead, cls, tier, cid, e)
        # Slack hot alert: failure must not lose the lead (already in CRM)
        warning = None
        if tier == "hot" and not duplicate:
            text = (f":fire: Hot lead score {cls['score']}/100 — "
                    f"{core.neutralize_crm_text(lead.company or lead.name)} "
                    f"({core.mask_email(lead.email)}), intent {cls['intent']}, "
                    f"budget ${cls['budget_usd'] or '?'}, "
                    f"timeline {cls['timeline_days'] or '?'}d, source {lead.source}, "
                    f"corr {cid}")
            try:
                self.slack.post_hot_lead(text, f"{lead.dedupe_key}:slack-hot")
            except ApiError as e:
                warning = "slack_alert_failed"
                self._log(cid, "slack_failed", status=e.status)
                with self.lock:
                    self.dlq.append({"dlq_id": "dlq_" + uuid.uuid4().hex[:12],
                                     "kind": "slack_alert", "lead": lead.as_dict(),
                                     "classification": cls, "error_status": e.status,
                                     "correlation_id": cid, "status": "queued",
                                     "queued_at": self.clock()})
        outcome = "duplicate_updated" if duplicate else "accepted"
        self.events.append({"outcome": outcome, "source": lead.source, "tier": tier})
        self._log(cid, outcome, lead_id=lead.lead_id, tier=tier,
                  contact_id=contact["id"], deal_id=deal["id"])
        body = {"status": outcome, "lead_id": lead.lead_id, "tier": tier,
                "score": cls["score"], "contact_id": contact["id"],
                "deal_id": deal["id"], "airtable_record_id": record["id"],
                "correlation_id": cid}
        if warning:
            body["warning"] = warning
        return 200, body

    def _to_dlq(self, lead, cls, tier, cid, err: ApiError) -> tuple[int, dict]:
        item = {"dlq_id": "dlq_" + uuid.uuid4().hex[:12], "kind": "crm_write",
                "lead": lead.as_dict(), "classification": cls,
                "error_status": err.status, "error": str(err.body)[:300],
                "correlation_id": cid, "status": "queued",
                "queued_at": self.clock(), "attempts": 0}
        with self.lock:
            self.dlq.append(item)
        self.events.append({"outcome": "service_unavailable", "source": lead.source,
                            "tier": tier})
        self._log(cid, "dlq_queued", dlq_id=item["dlq_id"], status=err.status)
        return 503, {"status": "service_unavailable", "retryable": err.retryable,
                     "dlq_id": item["dlq_id"], "lead_id": lead.lead_id,
                     "correlation_id": cid}

    # ----------------------------------------------------------- human queue
    def resolve_human(self, queue_id: str, action: str,
                      edited_cls: dict | None = None) -> tuple[int, dict]:
        with self.lock:
            item = next((q for q in self.human_queue
                         if q["queue_id"] == queue_id and q["status"] == "pending"),
                        None)
            if item is None:
                return 404, {"status": "not_found"}
            item["status"] = {"approve": "approved", "edit": "edited",
                              "reject": "rejected"}.get(action, "pending")
            if item["status"] == "pending":
                return 400, {"status": "rejected", "errors": ["invalid_action"]}
        if action == "reject":
            self.events.append({"outcome": "human_rejected",
                                "source": item["lead"]["source"], "tier": item["tier"]})
            return 200, {"status": "human_rejected", "queue_id": queue_id}
        cls = item["classification"]
        if action == "edit":
            if not edited_cls:
                return 400, {"status": "rejected", "errors": ["missing_edited_classification"]}
            cls, errs = core.validate_llm_output(edited_cls)
            if cls is None:
                return 400, {"status": "rejected", "errors": errs}
        lead = core.Lead(name=item["lead"]["name"], email=item["lead"]["email"],
                         phone=item["lead"]["phone"], company=item["lead"]["company"],
                         message=item["lead"]["message"], source=item["lead"]["source"],
                         budget_raw=item["lead"].get("budget_raw", ""))
        return self._process(lead, item["correlation_id"], approved_cls=cls)

    # ------------------------------------------------------------------ DLQ
    def replay_dlq(self, max_items: int = 50) -> dict:
        replayed = failed = 0
        with self.lock:
            pending = [d for d in self.dlq if d["status"] == "queued"][:max_items]
        for item in pending:
            if item["kind"] != "crm_write":
                continue
            lead = core.Lead(name=item["lead"]["name"], email=item["lead"]["email"],
                             phone=item["lead"]["phone"], company=item["lead"]["company"],
                             message=item["lead"]["message"],
                             source=item["lead"]["source"],
                             budget_raw=item["lead"].get("budget_raw", ""))
            cls = item["classification"]
            status, _ = self._write_crm(lead, cls, core.tier_of(cls["score"]),
                                        item["correlation_id"])
            item["attempts"] += 1
            if status == 200:
                item["status"] = "done"
                replayed += 1
            else:
                failed += 1
                # _write_crm queued a fresh DLQ row; mark this one superseded
                item["status"] = "superseded"
        return {"replayed": replayed, "failed": failed,
                "dlq_depth": sum(1 for d in self.dlq if d["status"] == "queued")}

    def report(self) -> dict:
        return core.daily_report(
            self.events,
            dlq_depth=sum(1 for d in self.dlq if d["status"] == "queued"),
            queue_depth=sum(1 for q in self.human_queue if q["status"] == "pending"))
