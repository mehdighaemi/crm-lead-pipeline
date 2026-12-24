# SOP — CRM Lead Pipeline (one page)

**Purpose:** every inbound lead (form/webhook/email) is classified,
deduplicated and written to HubSpot + Airtable, hot leads alert Slack,
ambiguous leads wait for a human, failures land in a DLQ. Reference implementation;
contract-tested locally, not live-tested.

## Daily (5 min)
1. Read the Slack daily report: total, outcome/tier/source counts, hot rate.
2. Clear the human queue (`HumanQueue`, status=pending): approve, edit
   classification, or reject. Oldest first; nothing should sit >1 business day.
3. Check DLQ depth: queued rows should replay automatically every
   15 min once enabled; investigate any row older than 1 hour or `dead`.

## When something breaks
| Symptom | Likely cause | Action |
|---|---|---|
| 503s + DLQ growing | HubSpot/Airtable outage or revoked token | Check provider status + credential; rows replay after recovery — do not hand-create contacts meanwhile (duplicates) |
| 401 in error log | Token revoked/expired | Rotate credential in n8n, replay DLQ, verify one row marks done |
| Hot leads not alerting | Slack token/channel | Lead is safe in CRM; alert is in DLQ as `slack_alert`; fix channel/token, replay |
| Everything queues for human | LLM endpoint down/off-contract | Check LLM node output vs `docs/prompts.md` schema; fallback is protecting you meanwhile |
| Duplicate contacts appear | Dedupe key mismatch (new email+phone) | Merge in HubSpot; check whether phone-format normalization needs a default country code |

## Rules that must not be "simplified" away
- Search before create; 409 means update, never create again.
- LLM output always passes the schema validator; no direct-to-CRM path.
- Secrets only in n8n credentials / proxy, never in nodes or sheets.
- Replay node stays disabled until one manual replay is verified.
- Thresholds (confidence 0.70, hot 75) change only with a week of
  queue/outcome data, recorded here with date + reason.

## Escalation
Pipeline owner → check error workflow log (`Errors` table) + correlation
ID in structured logs before touching nodes. Any change to validation,
schema or thresholds ships with a test run (`python3 -m tests.run_all`,
`node tests/run_code_nodes.js`, `python3 verify_workflow.py`) attached.
