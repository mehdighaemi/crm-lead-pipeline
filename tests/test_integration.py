import json
import unittest
import urllib.request

from app.server import make_server
from tests.helpers import HOT_LEAD, VAGUE_LEAD, WARM_LEAD, lead_variant, make_stack


class StackCase(unittest.TestCase):
    def setUp(self):
        self.mock, self.pipeline, self.http = make_stack()

    def tearDown(self):
        self.mock.stop()


class TestPipelineFlow(StackCase):
    def test_hot_lead_end_to_end(self):
        status, body = self.pipeline.submit(HOT_LEAD)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "accepted")
        self.assertEqual(body["tier"], "hot")
        self.assertEqual(len(self.mock.state.contacts), 1)
        self.assertEqual(len(self.mock.state.deals), 1)
        self.assertEqual(len(self.mock.state.records), 1)
        self.assertEqual(len(self.mock.state.slack_messages), 1)
        deal = next(iter(self.mock.state.deals.values()))
        self.assertEqual(deal["properties"]["amount"], 8000)
        self.assertEqual(deal["associations"][0]["to"]["id"], body["contact_id"])

    def test_warm_lead_no_slack(self):
        status, body = self.pipeline.submit(WARM_LEAD)
        self.assertEqual(body["tier"], "warm")
        self.assertEqual(len(self.mock.state.slack_messages), 0)

    def test_duplicate_updates_not_creates(self):
        self.pipeline.submit(HOT_LEAD)
        status, body = self.pipeline.submit(
            lead_variant(HOT_LEAD, email="SARA@acme.example",
                         phone="00989125550101", budget="$9,500"))
        self.assertEqual(body["status"], "duplicate_updated")
        self.assertEqual(len(self.mock.state.contacts), 1)
        self.assertEqual(len(self.mock.state.deals), 1)
        self.assertEqual(len(self.mock.state.records), 1)
        deal = next(iter(self.mock.state.deals.values()))
        self.assertEqual(deal["properties"]["amount"], 9500)
        # no second hot alert for a duplicate
        self.assertEqual(len(self.mock.state.slack_messages), 1)

    def test_duplicate_by_phone_different_email(self):
        self.pipeline.submit(HOT_LEAD)
        status, body = self.pipeline.submit(
            lead_variant(HOT_LEAD, email="sara.personal@acme.example"))
        self.assertEqual(body["status"], "duplicate_updated")
        self.assertEqual(len(self.mock.state.contacts), 1)

    def test_vague_lead_queued_then_approved(self):
        status, body = self.pipeline.submit(VAGUE_LEAD)
        self.assertEqual(status, 202)
        self.assertEqual(body["reason"], "low_confidence")
        self.assertEqual(len(self.mock.state.contacts), 0)
        status, body2 = self.pipeline.resolve_human(body["queue_id"], "approve")
        self.assertEqual(status, 200)
        self.assertEqual(body2["status"], "accepted")
        self.assertEqual(len(self.mock.state.contacts), 1)

    def test_human_reject(self):
        _, body = self.pipeline.submit(VAGUE_LEAD)
        status, body2 = self.pipeline.resolve_human(body["queue_id"], "reject")
        self.assertEqual(body2["status"], "human_rejected")
        self.assertEqual(len(self.mock.state.contacts), 0)
        # resolving twice is a 404, not a silent second write
        status, _ = self.pipeline.resolve_human(body["queue_id"], "approve")
        self.assertEqual(status, 404)

    def test_human_edit_classification(self):
        _, body = self.pipeline.submit(VAGUE_LEAD)
        edited = {"intent": "demo", "budget_usd": 3000, "timeline_days": 21,
                  "company_size": "1-10", "score": 60, "confidence": 1.0,
                  "reasons": ["human verified by phone"]}
        status, body2 = self.pipeline.resolve_human(body["queue_id"], "edit", edited)
        self.assertEqual(status, 200)
        self.assertEqual(body2["tier"], "warm")

    def test_human_edit_invalid_rejected(self):
        _, body = self.pipeline.submit(VAGUE_LEAD)
        status, body2 = self.pipeline.resolve_human(
            body["queue_id"], "edit", {"intent": "nope"})
        self.assertEqual(status, 400)

    def test_idempotency_replay_and_conflict(self):
        s1, b1 = self.pipeline.submit(HOT_LEAD, idempotency_key="key-12345678")
        s2, b2 = self.pipeline.submit(HOT_LEAD, idempotency_key="key-12345678")
        self.assertTrue(b2.get("replayed"))
        self.assertEqual(b1["contact_id"], b2["contact_id"])
        self.assertEqual(len(self.mock.state.contacts), 1)
        s3, b3 = self.pipeline.submit(WARM_LEAD, idempotency_key="key-12345678")
        self.assertEqual(s3, 409)

    def test_bad_idempotency_key(self):
        status, body = self.pipeline.submit(HOT_LEAD, idempotency_key="short")
        self.assertEqual(status, 400)
        self.assertIn("invalid_idempotency_key", body["errors"])

    def test_correlation_id_sanitized(self):
        _, body = self.pipeline.submit(HOT_LEAD, correlation_id="bad id\ninjected")
        self.assertTrue(body["correlation_id"].startswith("corr_"))
        _, body = self.pipeline.submit(WARM_LEAD, correlation_id="my-corr.1")
        self.assertEqual(body["correlation_id"], "my-corr.1")

    def test_injection_fields_stored_inert(self):
        evil = lead_variant(
            HOT_LEAD, company="=HYPERLINK('http://evil.example')",
            message="We want to buy now, budget $8,000, start in 7 days urgent. "
                    "<script>alert(1)</script>")
        status, body = self.pipeline.submit(evil)
        self.assertEqual(status, 200)
        contact = next(iter(self.mock.state.contacts.values()))
        self.assertTrue(contact["properties"]["company"].startswith("'="))
        self.assertNotIn("<script>", contact["properties"]["message"])

    def test_report_counts(self):
        self.pipeline.submit(HOT_LEAD)
        self.pipeline.submit(HOT_LEAD)
        self.pipeline.submit(VAGUE_LEAD)
        self.pipeline.submit({"bogus": True})
        r = self.pipeline.report()
        self.assertEqual(r["total_leads"], 4)
        self.assertEqual(r["by_outcome"]["accepted"], 1)
        self.assertEqual(r["by_outcome"]["duplicate_updated"], 1)
        self.assertEqual(r["by_outcome"]["queued_human"], 1)
        self.assertEqual(r["human_queue_depth"], 1)

    def test_logs_redacted(self):
        self.pipeline.submit(HOT_LEAD)
        blob = json.dumps(self.pipeline.logs)
        self.assertNotIn("sara@acme.example", blob)
        self.assertNotIn("+989125550101", blob)


class TestWebhookServer(StackCase):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.pipeline, "test-secret")
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        super().tearDown()

    def _post(self, payload, headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/webhook/lead",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_unauthorized_without_secret(self):
        status, _ = self._post(HOT_LEAD)
        self.assertEqual(status, 401)

    def test_authorized_round_trip(self):
        status, body = self._post(HOT_LEAD, {"X-Webhook-Secret": "test-secret"})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "accepted")

    def test_health_and_report_endpoints(self):
        for path in ("/health", "/report"):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
                self.assertEqual(r.status, 200)


if __name__ == "__main__":
    unittest.main()
