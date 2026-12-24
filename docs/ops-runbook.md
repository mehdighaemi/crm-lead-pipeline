# Ops runbook — CRM Lead Pipeline

Reference implementation, contract-tested locally; not live-tested. Use after the README
live activation checklist on the client's own accounts.

## Daily (5 min)
1. Read the Slack daily report (workflow 03): totals by outcome/tier/source.
2. Clear the human queue oldest-first; nothing pending >1 business day.
3. Check DLQ depth: queued rows replay every 15 min once enabled;
   investigate `dead` rows and anything queued >1 hour.

## Alerts and first response
| Signal | First check | Action |
|---|---|---|
| DLQ growing / 503s | HubSpot/Airtable status + token validity | Fix credential/outage, then replay; do not hand-create contacts (duplicates) |
| 401 in error log | Revoked/expired token | Rotate in n8n credential store, replay DLQ, verify one row marks done |
| Hot leads not alerting | Slack token/channel | Lead is safe in CRM; fix Slack, replay the `slack_alert` DLQ row |
| Duplicate contacts reported | Dedupe key inputs (email/phone change?) | Merge in HubSpot manually, note the variant, consider a unique-key store |
| Human queue stale | Approver availability | Reassign; ambiguous leads never auto-route |

## Replay safety
- Replay is idempotent (search-before-create + dedupe key); replaying a
  row twice must not create a second contact/deal — verify on one row
  before enabling the scheduled replay node.
- Never edit a DLQ payload to "fix" a lead silently; correct it in the
  CRM and record the change.

## Credential rotation
Rotate webhook secret, HubSpot/Airtable/Slack tokens and LLM key in the
n8n credential store only; never paste secrets into nodes or this repo.
After rotation, send one test lead and one duplicate before resuming.
