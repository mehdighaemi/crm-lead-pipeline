# Make / Zapier transfer map

> ⚠️ **Not live-tested.** This is a rebuild map from the n8n reference
> design, written from the platforms' documented module/action shapes.
> No Make scenario or Zap was built or run for this sample. Treat every
> step as "verify in the builder" during a paid trial.

## Concept mapping

| Pipeline stage | n8n (this sample) | Make | Zapier |
|---|---|---|---|
| Intake | Webhook node, header auth | Custom webhook module + header check in a filter/router | Webhooks by Zapier (Catch Hook) + Filter step for the secret header |
| Validate/clean | Code node (JS) | Tools → Set variables + text functions; complex rules need a custom JS/function step or an HTTP call to a small validator | Formatter steps + Code by Zapier (JS) for the full rule set |
| LLM classify | HTTP node + validator Code node | HTTP module to LLM API, then JSON parse + router on confidence | Webhooks POST to LLM API, then Paths on confidence |
| Human queue | Airtable row + 202 | Airtable Create Record in `HumanQueue`, scenario ends; approval via Airtable interface/button webhook back in | Airtable Create Record; approval Zap triggered by record update |
| Dedupe search | HubSpot search API (HTTP) | HubSpot "Search CRM Objects" module or HTTP module | HubSpot "Find Contact" action (search by email) |
| Create/update | HubSpot create/PATCH + 409 handling | Router: if found → Update, else → Create; error handler route on 409 → update | Paths: if found → Update Contact, else → Create Contact |
| Deal | Search by `dedupe_key`, create with association | HubSpot modules / HTTP for custom property search | HubSpot Find/Create Deal; custom-property search may need a Webhooks step |
| Airtable mirror | `performUpsert` merge on `dedupe_key` | Airtable Search → router Create/Update | Airtable Find Record → Paths Create/Update |
| Slack hot alert | chat.postMessage HTTP | Slack "Create a Message" module, filter tier=hot and new | Slack "Send Channel Message", Paths filter |
| Retry/backoff | Node retry + client policy | Module error handlers: retry with sleep; respect `Retry-After` manually | Built-in task retry is limited; use Delay + replay Zap for 429/5xx |
| DLQ | Airtable `DLQ` table + replay scenario | Error handler route → Airtable Create Record; scheduled replay scenario | Error Zap / Storage + scheduled replay Zap |
| Daily report | Schedule + aggregate Code node | Scheduled scenario + Airtable list + aggregator | Schedule trigger + digest step |

## Where the platforms will hurt (honest notes)

- **Code parity:** the validation/classification rules are real code.
  Make has no general JS step (functions are limited); Zapier Code
  steps are time/Size-limited. Expect either a small hosted validator
  endpoint or accepting a reduced rule set — decide with the client.
- **409 race:** both platforms make the search→create race wider
  (slower steps). Keep the 409→update error route; do not drop it.
- **Idempotency keys:** neither platform sets custom headers on native
  CRM modules; use HTTP/Webhooks modules where the key matters, or
  accept dedupe-key upsert as the safety net.
- **Response to caller:** Make webhooks can respond; Zapier Catch Hook
  cannot return a rich synchronous outcome — the form gets a generic
  ack and outcomes live in Airtable/logs instead.
- **Cost shape:** per-operation/task pricing makes the search+update
  branches and replay loops a budget line; count operations per lead
  (≈8–12) before promising a plan tier.

## Rebuild order for a paid trial

1. Intake + validate + outcome logging (prove the front door).
2. HubSpot search→create/update contact only (prove dedupe live).
3. Deal + Airtable mirror + Slack hot alert.
4. LLM classify + human queue branch.
5. DLQ error routes + replay; daily report last.
