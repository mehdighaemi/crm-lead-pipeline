# CRM Lead Pipeline — inbound leads into HubSpot + Airtable, without duplicates

![Cover](docs/cover.png)

![Demo preview](docs/demo.gif)

**▶ [Watch the CRM Lead Pipeline demo video](docs/demo.mp4)** · [Portfolio](https://mehdighaemi.github.io/#projects)

**Every inbound lead ends in exactly one explicit outcome** — accepted,
duplicate-updated, queued for a human, rejected with error codes, or in
the DLQ for replay. Form/webhook/email leads are validated and cleaned,
classified by an LLM under a strict JSON contract (with a deterministic
fallback when the model goes off-contract), deduplicated by
search-before-create, written as a HubSpot contact + deal, mirrored to
Airtable, and hot leads alert Slack. Ambiguous leads wait for a human
instead of being silently auto-routed.

![Architecture](docs/architecture.png)

| | |
|---|---|
| **What this is** | A production-style reference implementation: **4 n8n workflow JSON files (live import not yet tested)** (main intake 30 nodes, error+DLQ 8, ops daily report 4, human approval 7), a **runnable local reference implementation** (Python standard library only) with HubSpot/Airtable/Slack contract doubles built to the documented API contracts, architecture diagram (SVG+PNG), cover, Make/Zapier transfer map, SOP, and a 90-second Loom demo script. |
| **Evidence (executed)** | **68/68 local tests pass** — 32 unit, 17 integration, 16 failure-mode, 3 light-load/concurrency (240 unique leads, 20 concurrent, 0 errors, ~63 req/s in the local test environment in the recorded run; `test-report.md` regenerates every run and is the source of truth — load numbers are machine-dependent). The n8n Code-node JavaScript is executed directly (outside n8n): **31/31 cases**. `verify_workflow.py`: **227 static checks pass** (connection integrity, REPLACE_ME credentials, retry/error wiring, search-before-create ordering, DLQ branch, JS syntax). |
| **Verification status** | No client, no production traffic, no business results. **Not imported into a live n8n and not live-tested with real HubSpot/Airtable/Slack/LLM accounts** — neither n8n nor Docker was available on the build machine, so everything above is contract-tested logic against local servers built to the documented contracts. Live import on your accounts is step one of a paid trial. All credentials are `REPLACE_ME` placeholders; sample data is fictional. |
| **Paid trial** | I connect this to your form/inbox, your HubSpot and Airtable, and your Slack channel; confirm field mapping, dedupe rules and score thresholds; then run live submissions (new, duplicate, invalid, injection-looking, ambiguous, CRM-down drill) so you see real outcomes before any ongoing commitment. |

## Architecture

```
Form/webhook/email ─► Validate+clean ─► LLM classify (schema contract)
                                            │ off-contract ─► deterministic fallback
                                            ▼
                                      Ambiguous? ──yes──► Human queue (approve/edit/reject)
                                            │ no
                                            ▼
                              Search before create (email → phone)
                                            ▼
                        HubSpot contact+deal ─► Airtable mirror ─► Slack (hot, new only)
Ops: retry backoff+jitter · Retry-After · DLQ+replay · error workflow · daily report · structured logs
```

| Workflow | File | Role |
|---|---|---|
| 01 Main intake | `workflow/01-crm-lead-main.json` | Header-auth webhook → validate → LLM HTTP call → classify/route Code node → human queue branch or HubSpot search→create/update contact→search→create/update deal → Airtable upsert → Slack hot alert → explicit HTTP outcome. CRM write failures take the error output into a DLQ row + 503. |
| 02 Error + DLQ | `workflow/02-error-dlq.json` | Error Trigger → log row + Slack ops alert. DLQ replay branch (15-min schedule, backoff planner) ships with the replay HTTP node **disabled** until the main webhook URL + secret are configured and one replay is verified. |
| 03 Ops | `workflow/03-ops-daily-report.json` | Daily 09:00 UTC report (outcome/tier/source counts, hot rate) to Slack. |
| 04 Human approval | `workflow/04-human-approval.json` | Header-auth approval webhook: approve replays the stored lead into the main intake and marks the queue row approved; reject marks it rejected. Invalid actions never reach the CRM. |

The reference implementation in `app/` mirrors the same contract
(outcomes, error codes, dedupe key, classification schema, thresholds)
so the logic is executable and testable without any account. Known
divergences are listed under Limitations.

```bash
python3 -m app.run_demo        # contract doubles + 6 fixture submissions + report
python3 -m tests.run_all       # 68 tests + report (test-report.md/.json)
python3 verify_workflow.py     # 227 static checks on the workflow JSON
node tests/run_code_nodes.js   # executes the real n8n Code-node JS (31 cases)
python3 workflow/build_workflows.py   # regenerate workflow JSON
python3 docs/build_assets.py          # regenerate diagram + cover
```

## Outcomes — one explicit answer per lead

| Outcome | HTTP | CRM | Slack | Notes |
|---|---|---|---|---|
| Accepted | 200 | Contact + deal created, Airtable row | Hot only | `{status, lead_id, tier, score, contact_id, deal_id}` |
| Duplicate updated | 200 | Existing contact/deal/row updated | No second alert | Same email or phone; budget/score refreshed |
| Queued for human | 202 | Nothing yet | No | `reason`: `low_confidence` / `borderline_hot_no_budget` / `intent_spam_review` |
| Rejected | 400 | Nothing | No | Stable error codes (`invalid_email`, `spam_honeypot`, …) |
| Idempotency conflict | 409 | Nothing new | No | Same `Idempotency-Key`, different payload |
| Unauthorized | 401 | Nothing | No | Missing/wrong webhook secret header |
| Payload too large | 413 | Nothing | No | Reference server caps body at 64 KB |
| Service unavailable | 503 | DLQ row with full payload | Ops path | `retryable` flag; replay after recovery, idempotent |

## Validation, classification, dedupe

- **Phone, international-first:** separators stripped, `00` → `+`,
  Persian/Arabic-Indic/Devanagari/fullwidth digits converted, 7–15
  digits. No country is ever guessed (`0912…` ≠ `+98912…`) unless a
  default country code is configured for a single-country form.
- **Email:** lowercased, shape-checked (ASCII, ≤254 chars, local ≤64,
  no dot/hyphen-edge tricks). Plus-tags and Gmail dots are not folded.
- **Injection safety:** text is NFC-normalized, bidi/zero-width spoofing
  characters stripped (ZWNJ preserved); CRM-bound fields neutralize
  formula injection (`=HYPERLINK…` stored inert) and script tags.
  Prompt-injection text in a lead cannot force a hot score — the
  fallback is rule-based and the LLM output must pass the schema.
- **LLM contract:** prompt + JSON schema in `docs/prompts.md`. Output
  is validated field-by-field; anything off-contract is rejected
  wholesale, the deterministic extractor runs instead, and confidence
  is capped so a human reviews it. If the model is simply down, the
  fallback routes on its own signals. No model accuracy is claimed —
  the contract double/fallback is transparent keyword+number rules, and the
  schema is the contract a live Claude/OpenAI node must satisfy.
- **Scoring:** intent, stated budget, timeline, urgency, company,
  team size → score 0–100, tier hot ≥75 / warm ≥45 / cold. Budget and
  timeline are never invented when unstated.
- **Dedupe:** `dedupe_key = SHA-256(normalized_email | normalized_phone)`.
  Search by email, then phone, before any create; a create that still
  hits HubSpot's 409 (lost race) updates the existing record instead
  of duplicating. Deal and Airtable row key on the same `dedupe_key`
  (Airtable `performUpsert` in n8n). **Race note, stated plainly:**
  search-then-create cannot fully close a simultaneous-submit window
  in HubSpot; the 409-as-update path plus idempotency keys make the
  outcome converge to one contact/deal, which the concurrent-duplicate
  test verifies locally (10 simultaneous identical leads → 1 contact,
  1 deal). For a hard guarantee at volume, put a unique-key store in
  front (the reference implementation's in-process lock shows the shape).

## API contracts (contract double-built to documented shapes)

- **HubSpot CRM v3:** `POST /crm/v3/objects/contacts/search`,
  `POST|PATCH /crm/v3/objects/contacts[/{id}]`, same for `deals`
  (deal created with a contact association, typeId 4).
- **Airtable REST:** `GET|POST|PATCH /v0/{baseId}/{table}` with
  `records[]` payloads, `filterByFormula` lookup, `performUpsert`
  merge on `dedupe_key` in the n8n path.
- **Slack Web API:** `POST /api/chat.postMessage`, `{ok, ts}` /
  `{ok:false, error}` handling; hot-lead text masks the email.
- **Errors:** 401/403/400/404 never retry; 409 surfaces as conflict →
  update path; 429 and 5xx and network errors retry with exponential
  backoff + jitter, honoring `Retry-After` (capped). Every mutating
  call carries an `Idempotency-Key` derived from the dedupe key +
  operation. Note honestly: that header is honored by the contract doubles
  and by providers/proxies that support it; HubSpot/Airtable do not
  document it, so live retry safety rests on search-before-create,
  409-as-update and dedupe-key upsert — the header is belt-and-braces,
  not the mechanism. Failure
  injection in the contract doubles proves each branch (see `tests/test_failure.py`).
- **Logs:** structured JSON with `correlation_id`; email/phone/message
  redacted, email masked in alerts. A caller correlation ID is honored
  only if it matches `^[A-Za-z0-9._-]{1,64}$`.

## Live activation checklist (with the employer's accounts)

1. Import the four workflows into your n8n; set workflow 02 as the
   Error Workflow for 01/03/04 (01 and 04 ship with a
   `REPLACE_ME_ERROR_WORKFLOW_ID` placeholder to replace).
2. Create credentials (never paste secrets into nodes): webhook header
   secret, HubSpot private-app token, Airtable token, Slack bot token,
   LLM API key. Replace every `REPLACE_ME`.
3. HubSpot: create custom properties `lead_score`, `lead_tier`,
   `lead_intent`, `lead_source`, `dedupe_key` (contacts + deals);
   confirm pipeline/stage names (`qualifiedtobuy`, `appointmentscheduled`).
4. Airtable: base with `Leads`, `HumanQueue`, `DLQ`, `Errors` tables;
   confirm field names match the node payloads.
5. Point the LLM HTTP node at your provider; make it return the schema
   in `docs/prompts.md` (structured output / JSON mode). Keep the
   classify Code node as the validator — do not bypass it.
6. Put a small backend proxy in front of the public form to add the
   secret header, captcha and rate limiting (browsers never hold the
   secret). For email intake, forward the inbox to the webhook or add
   an email trigger that emits the same shape.
7. Test live, in order: hot lead, duplicate, vague lead (queue),
   invalid, injection-looking fields, wrong secret, then a CRM-down
   drill (revoke token → expect DLQ + 503 → restore → replay).
8. Only then enable the DLQ replay node in workflow 02, after one
   manual replay marks its row done.
9. Tune thresholds with real leads: confidence 0.70, hot 75, warm 45
   are starting points, not truths.

## Limitations (stated, not hidden)

- **Not live-tested.** n8n import, real HubSpot/Airtable/Slack/LLM
  behavior (rate-limit shapes, property validation, association
  rules) are contract doubles built to the documented contracts, not observed live behavior.
- The local classifier is a transparent rule-based stand-in; it proves
  the contract and routing, not model quality. No accuracy number is
  claimed for any live model.
- Reference-implementation state (queues/DLQ/logs) is in-process and
  unbounded; the n8n path persists rows in Airtable. Slack has no
  idempotency key, so a retry after a lost Slack response can double-
  post the hot alert (the lead itself is never duplicated).
- Slack alert failure after a successful CRM write returns 200 with
  `warning: slack_alert_failed` and a DLQ row — the lead is never lost
  to an alert failure, but the alert itself needs the DLQ replay path.
- Anti-spam is a basic layer (honeypot, link count, length caps);
  captcha + edge rate limiting belong at the proxy.
- Make/Zapier equivalents are a transfer map (`docs/make-zapier-transfer.md`),
  explicitly **not live-tested** on those platforms.

## Files

```
app/            core.py (validation/classification contract) · clients.py (retry/idempotency)
                contract doubles.py (HubSpot/Airtable/Slack contract servers) · pipeline.py · server.py · run_demo.py
workflow/       01 main · 02 error+DLQ · 03 ops · 04 human approval · build_workflows.py (generator)
tests/          unit · integration · failure · load · run_all.py · run_code_nodes.js
docs/           architecture.svg/.png · cover.png · prompts.md · make-zapier-transfer.md
                loom-script-90s.md · sop-one-page.md · ops-runbook.md · build_assets.py
fixtures/       leads.json (fictional)
verify_workflow.py · test-report.md/.json · prompt-log.md
.env.example · .gitignore · .github/workflows/tests.yml (CI, not yet run on GitHub)
```
