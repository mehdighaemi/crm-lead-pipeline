# Loom demo script — 90 seconds (English, to be recorded by Mehdi)

> Script only — no recording exists yet. Record screen + face cam,
> show the demo terminal and the architecture diagram. Say the honest
> status line out loud; do not skip it.

**0:00–0:10 — Hook.**
"This is my CRM Lead Pipeline. Every inbound lead ends in exactly one
outcome — accepted, duplicate-updated, queued for a human, rejected,
or in the dead-letter queue. Nothing silently disappears."
*(Show cover / architecture diagram.)*

**0:10–0:30 — Live local demo.**
"Here is the runnable reference with mock HubSpot, Airtable and Slack."
*(Run `python3 -m app.run_demo`.)*
"A hot lead — budget, timeline, urgency — created as contact and deal,
mirrored to Airtable, Slack alert fired. Same person again with
different email casing and phone format: updated, not duplicated, no
second alert. A vague lead: queued for a human instead of guessed.
Garbage input: rejected with error codes."

**0:30–0:55 — The engineering.**
"Three things employers ask about. One: duplicates — search before
create, and if HubSpot still returns 409, we update that record.
Two: the LLM — it must return a strict JSON schema; off-contract
output is discarded, a deterministic fallback runs, and confidence is
capped so a human reviews it. Three: failure — 429 and 5xx retry with
backoff, CRM down goes to a DLQ with the full payload, and replay is
idempotent."

**0:55–1:15 — Evidence.**
"Sixty-eight local tests pass, including failure injection and a
240-lead load test. The n8n Code-node JavaScript is executed directly,
31 cases, and a verifier runs 227 checks on the workflow JSON."
*(Show test-report.md + workflow files.)*

**1:15–1:30 — Honest close.**
"Honest status: this is a reference implementation, contract-tested locally, not yet
live on a real HubSpot. Step one of a paid trial is importing it into
your n8n, connecting your accounts, and running these same cases live
together. If that sounds useful, I would love to do it."
