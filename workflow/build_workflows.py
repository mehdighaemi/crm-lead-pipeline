"""Generate the four n8n workflow JSON files (live import not yet tested).

    python3 workflow/build_workflows.py

Code-node JavaScript mirrors app/core.py rules and is executed for real
by tests/run_code_nodes.js. All credentials are REPLACE_ME placeholders;
no secret is ever written into the JSON. Not yet imported into a live
n8n (none on the build machine) — import is step one of a paid trial.
"""
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent

VALIDATE_JS = r"""
// Validate & normalize one inbound lead (form/webhook or email shape).
// Mirrors app/core.py intake_to_lead — keep the two in sync.
const DIGITS = {};
for (let i = 0; i < 10; i++) {
  DIGITS[String.fromCodePoint(0x06F0 + i)] = String(i);
  DIGITS[String.fromCodePoint(0x0660 + i)] = String(i);
  DIGITS[String.fromCodePoint(0x0966 + i)] = String(i);
  DIGITS[String.fromCodePoint(0xFF10 + i)] = String(i);
}
const asciiDigits = s => [...s].map(c => DIGITS[c] ?? c).join('');
const clean = (v, max) => String(v ?? '').normalize('NFC')
  .replace(/[\u200B\u200D\u200E\u200F\u202A-\u202E\u2066-\u2069\uFEFF]/g, '')
  .replace(/\s+/g, ' ').trim().slice(0, max);
function validEmail(email) {
  if (!email || email.length > 254 || /[^\x00-\x7F]/.test(email)) return false;
  const [local, domain] = email.split('@');
  if (!local || local.length > 64 || !domain) return false;
  if (local.startsWith('.') || local.endsWith('.') || local.includes('..')) return false;
  const labels = domain.split('.');
  if (labels.length < 2 || !/^[A-Za-z]{2,}$/.test(labels.at(-1))) return false;
  if (labels.some(l => !l || l.startsWith('-') || l.endsWith('-'))) return false;
  return /^[A-Za-z0-9.!#$%&'*+\/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/.test(email);
}
function normalizePhone(raw) {
  if (raw === null || raw === undefined || raw === '') return null;
  let s = asciiDigits(String(raw)).trim();
  if (/[A-Za-z]/.test(s)) return null;
  s = s.replace(/[\s\-()./]/g, '');
  if (s.startsWith('00')) s = '+' + s.slice(2);
  if (!s.startsWith('+')) return /^\d{7,15}$/.test(s) ? s : null; // never guess a country
  const d = s.slice(1);
  return /^\d{7,15}$/.test(d) && !d.startsWith('0') ? '+' + d : null;
}
const out = [];
for (const item of $input.all()) {
  let p = { ...((item.json.body && typeof item.json.body === 'object') ? item.json.body : item.json) };
  if (p.from && !p.email) {  // email shape -> lead shape
    const m = String(p.from).match(/[\w.+-]+@[\w-]+\.[\w.-]+/);
    p.email = m ? m[0] : '';
    const namePart = String(p.from).replace(/<[^>]*>/g, '').trim().replace(/^"|"$/g, '');
    p.name = p.name ?? (namePart && !namePart.includes('@') ? namePart : '');
    p.message = p.message ?? clean(`${p.subject ?? ''} — ${p.body ?? ''}`, 4000);
    p.source = p.source ?? 'email';
  }
  const errors = [];
  for (const f of ['name','email','phone','company','message','source','budget'])
    if (p[f] !== undefined && p[f] !== null && !['string','number'].includes(typeof p[f]))
      errors.push('invalid_type_' + f);
  if (clean(p.website, 200)) errors.push('spam_honeypot');
  const name = clean(p.name, 120), email = clean(p.email, 254).toLowerCase();
  const company = clean(p.company, 160), message = clean(p.message, 4000);
  const source = clean(p.source, 60) || 'webhook';
  const budgetRaw = clean(p.budget, 60);
  const phone = normalizePhone(p.phone);
  if (!errors.length) {
    if (!name) errors.push('missing_name'); else if (name.length < 2) errors.push('invalid_name_length');
    if (!email) errors.push('missing_email'); else if (!validEmail(email)) errors.push('invalid_email');
    if (p.phone === undefined || p.phone === null || p.phone === '') errors.push('missing_phone');
    else if (!phone) errors.push('invalid_phone');
    if (!message) errors.push('missing_message'); else if (message.length < 10) errors.push('message_too_short');
    if ((message.match(/https?:\/\/|www\./gi) || []).length > 2) errors.push('spam_like_too_many_links');
  }
  out.push({ json: { valid: errors.length === 0, errors,
    lead: { name, email, phone, company, message, source, budget_raw: budgetRaw } } });
}
return out;
"""

CLASSIFY_JS = r"""
// Classify: validate the LLM output against the contract schema; on any
// violation (or LLM node failure) use the deterministic fallback and cap
// confidence so a human reviews it. Mirrors app/core.py.
const INTENTS = ['buy','demo','support','partnership','spam','other'];
const SIZES = ['1-10','11-50','51-200','201+','unknown'];
function validateLlm(o) {
  if (!o || typeof o !== 'object' || Array.isArray(o)) return null;
  if (!INTENTS.includes(o.intent)) return null;
  if (!(o.budget_usd === null || (typeof o.budget_usd === 'number' && o.budget_usd >= 0 && o.budget_usd <= 1e7))) return null;
  if (!(o.timeline_days === null || (Number.isInteger(o.timeline_days) && o.timeline_days >= 0 && o.timeline_days <= 3650))) return null;
  if (!SIZES.includes(o.company_size)) return null;
  if (!Number.isInteger(o.score) || o.score < 0 || o.score > 100) return null;
  if (typeof o.confidence !== 'number' || o.confidence < 0 || o.confidence > 1) return null;
  if (!Array.isArray(o.reasons) || !o.reasons.every(r => typeof r === 'string' && r.length <= 120)) return null;
  return { intent: o.intent, budget_usd: o.budget_usd, timeline_days: o.timeline_days,
           company_size: o.company_size, score: o.score, confidence: o.confidence,
           reasons: o.reasons.slice(0, 6) };
}
function fallback(lead) {
  const text = `${lead.message} ${lead.budget_raw}`.toLowerCase();
  let intent = 'other', score = 20; const reasons = [];
  if (/\b(buy|purchase|pricing|price|quote|budget|pay|contract|sign up|get started)\b/.test(text)) { intent = 'buy'; score += 30; reasons.push('buying language'); }
  else if (/\b(demo|trial|walkthrough|see it|show me)\b/.test(text)) { intent = 'demo'; score += 22; reasons.push('demo request'); }
  else if (/\b(partner|resell|agency|white.?label)\b/.test(text)) { intent = 'partnership'; score += 15; reasons.push('partnership language'); }
  else if (/\b(broken|error|help|support|not working|bug)\b/.test(text)) { intent = 'support'; score += 5; reasons.push('support language'); }
  let budget = null;
  const bm = lead.budget_raw.match(/\$?\s*(\d[\d,]*)\s*(k|usd|dollars?)?\b/i)
    || (text.includes('$') || text.includes('budget') ? text.match(/\$?\s*(\d[\d,]*)\s*(k|usd|dollars?)?\b/i) : null);
  if (bm) { budget = parseInt(bm[1].replace(/,/g, ''), 10); if ((bm[2] || '').toLowerCase() === 'k') budget *= 1000;
    score += budget >= 5000 ? 25 : budget >= 1000 ? 15 : 5; reasons.push(`budget stated $${budget}`); }
  let timeline = null;
  const tm = text.match(/(\d+)\s*(day|week|month)s?\b/);
  if (tm) { timeline = parseInt(tm[1], 10) * { day: 1, week: 7, month: 30 }[tm[2]];
    score += timeline <= 14 ? 15 : timeline <= 60 ? 8 : 2; reasons.push(`timeline ${timeline}d`); }
  if (/\b(urgent|asap|immediately|this week)\b/.test(text)) { score += 10; reasons.push('urgency'); }
  if (lead.company) { score += 5; reasons.push('company named'); }
  let size = 'unknown';
  const sm = text.match(/(\d+)\s*(employees|people|staff|team members)/);
  if (sm) { const n = parseInt(sm[1], 10); size = n <= 10 ? '1-10' : n <= 50 ? '11-50' : n <= 200 ? '51-200' : '201+'; }
  const signals = (budget !== null) + (timeline !== null) + (intent !== 'other');
  const confidence = [0.35, 0.55, 0.75, 0.9][signals];
  return { intent, budget_usd: budget, timeline_days: timeline, company_size: size,
           score: Math.max(0, Math.min(100, score)), confidence,
           reasons: reasons.length ? reasons : ['no strong signals'] };
}
const crypto = require('crypto');
const neutralize = s => { if (!s) return s; let o = s.replace(/</g, '‹').replace(/>/g, '›');
  return '=+-@|%'.includes(o[0]) ? "'" + o : o; };
const out = [];
for (const item of $input.all()) {
  const lead = item.json.lead ?? $('Validate & Normalize').item.json.lead;
  const llmRaw = item.json.llm_output ?? (item.json.intent ? item.json : null);
  let cls = validateLlm(llmRaw), origin = 'llm';
  if (!cls) { cls = fallback(lead); origin = 'fallback';
    if (llmRaw !== null && llmRaw !== undefined) {
      cls.confidence = Math.min(cls.confidence, 0.65);
      cls.reasons.push('llm output off-contract; fallback used'); } }
  const tier = cls.score >= 75 ? 'hot' : cls.score >= 45 ? 'warm' : 'cold';
  let humanReason = null;
  if (cls.intent === 'spam') humanReason = 'intent_spam_review';
  else if (cls.confidence < 0.70) humanReason = 'low_confidence';
  else if (cls.score >= 70 && cls.score < 75 && cls.budget_usd === null) humanReason = 'borderline_hot_no_budget';
  const dedupeKey = crypto.createHash('sha256').update(`${lead.email}|${lead.phone}`).digest('hex');
  const [first, ...rest] = lead.name.split(' ');
  out.push({ json: { lead, classification: cls, tier, origin, human_reason: humanReason,
    dedupe_key: dedupeKey, lead_id: 'lead_' + dedupeKey.slice(0, 12),
    contact_properties: { firstname: neutralize(first), lastname: neutralize(rest.join(' ')),
      email: lead.email, phone: lead.phone, company: neutralize(lead.company),
      lead_score: cls.score, lead_tier: tier, lead_intent: cls.intent,
      lead_source: lead.source, dedupe_key: dedupeKey, message: neutralize(lead.message) },
    deal_properties: { dealname: neutralize(`${lead.company || lead.name} — ${cls.intent} lead`),
      amount: cls.budget_usd ?? 0,
      dealstage: tier === 'hot' ? 'qualifiedtobuy' : 'appointmentscheduled',
      pipeline: 'default', dedupe_key: dedupeKey, lead_score: cls.score, lead_tier: tier } } });
}
return out;
"""

DECIDE_JS = r"""
// Decide create vs update from the HubSpot search result (search-before-create).
const out = [];
for (const item of $input.all()) {
  const results = item.json.results ?? [];
  out.push({ json: { ...item.json, existing_contact_id: results[0]?.id ?? null,
                     duplicate: results.length > 0 } });
}
return out;
"""

SLACK_JS = r"""
// Build the hot-lead Slack text: masked email, no raw message/PII dump.
const out = [];
for (const item of $input.all()) {
  const src = item.json.lead ? item.json : $('Classify & Route').item.json;
  const { lead, classification: cls } = src;
  const masked = lead.email.replace(/^(.).*@/, '$1***@');
  out.push({ json: { ...src, slack_text:
    `:fire: Hot lead score ${cls.score}/100 — ${lead.company || lead.name} (${masked}), ` +
    `intent ${cls.intent}, budget $${cls.budget_usd ?? '?'}, timeline ${cls.timeline_days ?? '?'}d, ` +
    `source ${lead.source}` } });
}
return out;
"""

DLQ_JS = r"""
// Shape a DLQ row from a failed CRM write. Payload is kept whole for replay;
// the error is truncated and never includes credentials.
const out = [];
for (const item of $input.all()) {
  let src = item.json;
  if (!src.lead) { try { src = { ...$('Classify & Route').item.json, error: item.json.error }; } catch (e) {} }
  out.push({ json: { dlq_row: {
    kind: 'crm_write', status: 'queued', attempts: 0,
    lead_json: JSON.stringify(src.lead ?? {}),
    classification_json: JSON.stringify(src.classification ?? {}),
    dedupe_key: src.dedupe_key ?? '',
    error: String(src.error?.message ?? src.error ?? 'unknown').slice(0, 300),
    queued_at: new Date().toISOString() } } });
}
return out;
"""

REPORT_JS = r"""
// Aggregate the daily report from lead rows (outcome/tier/source counts).
const rows = $input.all().flatMap(i => Array.isArray(i.json.records)
  ? i.json.records.map(r => r.fields ?? r) : [i.json.fields ?? i.json]);
const count = key => rows.reduce((acc, r) => {
  const v = r[key]; if (v) acc[v] = (acc[v] ?? 0) + 1; return acc; }, {});
const byTier = count('tier');
return [{ json: { total_leads: rows.length, by_outcome: count('outcome'),
  by_tier: byTier, by_source: count('source'),
  hot_rate: rows.length ? Math.round((byTier.hot ?? 0) / rows.length * 1000) / 1000 : 0 } }];
"""

REPLAY_PLAN_JS = r"""
// DLQ replay planner: exponential backoff + deterministic jitter per row,
// max 5 attempts, then 'dead' for a human. Mirrors the reference policy.
const rows = $input.all().flatMap(i => Array.isArray(i.json.records)
  ? i.json.records.map(r => ({ record_id: r.id, ...(r.fields ?? {}) }))
  : [i.json]);
const out = [];
for (const row of rows) {
  const attempts = row.attempts ?? 0;
  const ageMin = (Date.now() - Date.parse(row.queued_at ?? 0)) / 60000;
  const waitMin = Math.min(60, 2 ** attempts) + ((row.dedupe_key ?? '').charCodeAt(0) % 3);
  const action = attempts >= 5 ? 'dead' : ageMin >= waitMin ? 'replay' : 'wait';
  out.push({ json: { ...row, replay_action: action, wait_minutes: waitMin } });
}
return out;
"""

CAPTURE_JS = r"""
// Capture the HubSpot contact id + duplicate verdict for downstream nodes
// (deal association, Slack gate, outcome) regardless of create/update path.
const out = [];
for (const item of $input.all()) {
  const src = $('Classify & Route').item.json;
  let duplicate = false;
  try { duplicate = !!$('Decide Create Or Update').item.json.duplicate; } catch (e) {}
  try { duplicate = duplicate || !!$('Decide By Phone').item.json.duplicate; } catch (e) {}
  out.push({ json: { ...src, contact_id: item.json.id, duplicate } });
}
return out;
"""

APPROVAL_JS = r"""
// Parse a human-approval action for a queued lead. Only approve/reject
// with a queue record id and the stored lead JSON may proceed.
const out = [];
for (const item of $input.all()) {
  const b = item.json.body ?? item.json;
  const action = b.action;
  let lead = null;
  try { lead = JSON.parse(b.lead_json ?? 'null'); } catch (e) {}
  const valid = ['approve', 'reject'].includes(action) && !!b.queue_record_id
    && (action === 'reject' || (lead && lead.email));
  out.push({ json: { valid, action, queue_record_id: b.queue_record_id ?? null, lead } });
}
return out;
"""

ERROR_FORMAT_JS = r"""
// Format an n8n error-workflow payload into a log row + alert text.
const out = [];
for (const item of $input.all()) {
  const e = item.json;
  const workflow = e.workflow?.name ?? 'unknown workflow';
  const node = e.execution?.lastNodeExecuted ?? 'unknown node';
  const message = String(e.execution?.error?.message ?? 'unknown error').slice(0, 300);
  out.push({ json: { error_row: { workflow, node, message, status: 'dead',
      at: new Date().toISOString() },
    alert_text: `:warning: CRM pipeline error in ${workflow} at ${node}: ${message}` } });
}
return out;
"""


def node(name, type_, x, y, params=None, **extra):
    n = {"parameters": params or {}, "id": name.lower().replace(" ", "-"),
         "name": name, "type": type_, "typeVersion": extra.pop("typeVersion", 1),
         "position": [x, y]}
    n.update(extra)
    return n


def code(name, x, y, js):
    return node(name, "n8n-nodes-base.code", x, y,
                {"mode": "runOnceForAllItems", "jsCode": js.strip()},
                typeVersion=2)


def http(name, x, y, method, url, body_expr=None, cred="HubSpot (REPLACE_ME)",
         on_error="continueErrorOutput"):
    params = {"method": method, "url": url, "authentication": "genericCredentialType",
              "genericAuthType": "httpHeaderAuth", "sendHeaders": True,
              "headerParameters": {"parameters": [
                  {"name": "Idempotency-Key", "value": "={{ $json.dedupe_key }}"}]},
              "options": {"timeout": 10000}}
    if body_expr:
        params.update({"sendBody": True, "contentType": "json",
                       "jsonBody": body_expr})
    return node(name, "n8n-nodes-base.httpRequest", x, y, params, typeVersion=4.2,
                credentials={"httpHeaderAuth": {"id": "REPLACE_ME", "name": cred}},
                retryOnFail=True, maxTries=4, waitBetweenTries=2000,
                onError=on_error)


def if_node(name, x, y, expr):
    return node(name, "n8n-nodes-base.if", x, y,
                {"conditions": {"options": {"caseSensitive": True, "typeValidation": "loose"},
                                "conditions": [{"leftValue": expr, "rightValue": True,
                                                "operator": {"type": "boolean",
                                                             "operation": "true"}}],
                                "combinator": "and"}}, typeVersion=2)


def respond(name, x, y, code_expr, body_expr):
    return node(name, "n8n-nodes-base.respondToWebhook", x, y,
                {"respondWith": "json", "responseBody": body_expr,
                 "options": {"responseCode": code_expr}}, typeVersion=1.1)


def connect(conns, src, dst, src_index=0):
    conns.setdefault(src, {"main": []})
    while len(conns[src]["main"]) <= src_index:
        conns[src]["main"].append([])
    conns[src]["main"][src_index].append(
        {"node": dst, "type": "main", "index": 0})


def main_workflow():
    nodes, conns = [], {}
    nodes.append(node("Lead Webhook", "n8n-nodes-base.webhook", 0, 0,
                      {"httpMethod": "POST", "path": "lead-intake",
                       "authentication": "headerAuth",
                       "responseMode": "responseNode", "options": {}},
                      typeVersion=2,
                      credentials={"httpHeaderAuth": {"id": "REPLACE_ME",
                                   "name": "Lead webhook secret (REPLACE_ME)"}}))
    nodes.append(code("Validate & Normalize", 220, 0, VALIDATE_JS))
    nodes.append(if_node("Valid?", 440, 0, "={{ $json.valid }}"))
    nodes.append(respond("Respond 400", 660, 220, 400,
                         "={{ JSON.stringify({status:'rejected', errors:$json.errors}) }}"))
    # Live LLM call (Claude/OpenAI-compatible endpoint); failure or
    # off-contract output is handled by the classify Code node fallback.
    nodes.append(http("LLM Classify (live endpoint)", 660, -120, "POST",
                      "https://REPLACE_ME-llm-endpoint.example/v1/classify",
                      body_expr="={{ JSON.stringify({lead:$json.lead}) }}",
                      cred="LLM API key (REPLACE_ME)", on_error="continueRegularOutput"))
    nodes.append(code("Classify & Route", 880, -120, CLASSIFY_JS))
    nodes.append(if_node("Needs Human?", 1100, -120,
                         "={{ $json.human_reason !== null }}"))
    nodes.append(http("Queue For Human (Airtable)", 1320, 60, "POST",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/HumanQueue",
                      body_expr="={{ JSON.stringify({records:[{fields:{lead_json:JSON.stringify($json.lead),classification_json:JSON.stringify($json.classification),reason:$json.human_reason,status:'pending',dedupe_key:$json.dedupe_key}}]}) }}",
                      cred="Airtable token (REPLACE_ME)"))
    nodes.append(respond("Respond 202 Queued", 1540, 60, 202,
                         "={{ JSON.stringify({status:'queued_human', reason:$('Classify & Route').item.json.human_reason, lead_id:$('Classify & Route').item.json.lead_id}) }}"))
    nodes.append(http("HubSpot Search Contact", 1320, -260, "POST",
                      "https://api.hubapi.com/crm/v3/objects/contacts/search",
                      body_expr="={{ JSON.stringify({filterGroups:[{filters:[{propertyName:'email',operator:'EQ',value:$json.lead.email}]}],properties:['email','phone','lead_score','lead_tier'],limit:1}) }}"))
    nodes.append(code("Decide Create Or Update", 1540, -260, DECIDE_JS))
    nodes.append(if_node("Contact Exists?", 1760, -260, "={{ $json.duplicate }}"))
    nodes.append(http("HubSpot Search Contact By Phone", 1980, -500, "POST",
                      "https://api.hubapi.com/crm/v3/objects/contacts/search",
                      body_expr="={{ JSON.stringify({filterGroups:[{filters:[{propertyName:'phone',operator:'EQ',value:$('Classify & Route').item.json.lead.phone}]}],properties:['email','phone'],limit:1}) }}"))
    nodes.append(code("Decide By Phone", 2200, -500, DECIDE_JS))
    nodes.append(if_node("Contact Exists By Phone?", 2420, -500, "={{ $json.duplicate }}"))
    nodes.append(http("HubSpot Create Contact", 2640, -620, "POST",
                      "https://api.hubapi.com/crm/v3/objects/contacts",
                      body_expr="={{ JSON.stringify({properties:$('Classify & Route').item.json.contact_properties}) }}"))
    nodes.append(http("HubSpot Update Contact", 2640, -260, "PATCH",
                      "=https://api.hubapi.com/crm/v3/objects/contacts/{{ $json.existing_contact_id }}",
                      body_expr="={{ JSON.stringify({properties:$('Classify & Route').item.json.contact_properties}) }}"))
    nodes.append(code("Capture Contact Id", 2860, -380, CAPTURE_JS))
    nodes.append(http("HubSpot Search Deal", 3080, -380, "POST",
                      "https://api.hubapi.com/crm/v3/objects/deals/search",
                      body_expr="={{ JSON.stringify({filterGroups:[{filters:[{propertyName:'dedupe_key',operator:'EQ',value:$('Classify & Route').item.json.dedupe_key}]}],properties:['dealname','amount','dealstage','dedupe_key'],limit:1}) }}"))
    nodes.append(if_node("Deal Exists?", 3300, -380,
                         "={{ ($json.results ?? []).length > 0 }}"))
    nodes.append(http("HubSpot Create Deal", 3520, -500, "POST",
                      "https://api.hubapi.com/crm/v3/objects/deals",
                      body_expr="={{ JSON.stringify({properties:$('Classify & Route').item.json.deal_properties,associations:[{to:{id:$('Capture Contact Id').item.json.contact_id},types:[{associationCategory:'HUBSPOT_DEFINED',associationTypeId:4}]}]}) }}"))
    nodes.append(http("HubSpot Update Deal", 3520, -260, "PATCH",
                      "=https://api.hubapi.com/crm/v3/objects/deals/{{ $json.results[0].id }}",
                      body_expr="={{ JSON.stringify({properties:$('Classify & Route').item.json.deal_properties,associations:[{to:{id:$('Capture Contact Id').item.json.contact_id},types:[{associationCategory:'HUBSPOT_DEFINED',associationTypeId:4}]}]}) }}"))
    nodes.append(http("Airtable Mirror Upsert", 3740, -380, "PATCH",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/Leads",
                      body_expr="={{ JSON.stringify({performUpsert:{fieldsToMergeOn:['dedupe_key']},records:[{fields:{email:$('Classify & Route').item.json.lead.email,phone:$('Classify & Route').item.json.lead.phone,tier:$('Classify & Route').item.json.tier,score:$('Classify & Route').item.json.classification.score,intent:$('Classify & Route').item.json.classification.intent,source:$('Classify & Route').item.json.lead.source,dedupe_key:$('Classify & Route').item.json.dedupe_key}}],typecast:true}) }}",
                      cred="Airtable token (REPLACE_ME)"))
    nodes.append(code("Build Slack Alert", 3960, -380, SLACK_JS))
    nodes.append(if_node("Hot And New?", 4180, -380,
                         "={{ $('Classify & Route').item.json.tier === 'hot' && !$('Capture Contact Id').item.json.duplicate }}"))
    nodes.append(http("Slack Hot Lead Alert", 4400, -500, "POST",
                      "https://slack.com/api/chat.postMessage",
                      body_expr="={{ JSON.stringify({channel:'#sales-hot-leads',text:$json.slack_text,unfurl_links:false}) }}",
                      cred="Slack bot token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(respond("Respond 200", 4620, -380, 200,
                         "={{ JSON.stringify({status:$('Capture Contact Id').item.json.duplicate ? 'duplicate_updated' : 'accepted', lead_id:$('Classify & Route').item.json.lead_id, tier:$('Classify & Route').item.json.tier, score:$('Classify & Route').item.json.classification.score}) }}"))
    nodes.append(code("Shape DLQ Row", 2200, 220, DLQ_JS))
    nodes.append(http("Write DLQ (Airtable)", 2420, 220, "POST",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/DLQ",
                      body_expr="={{ JSON.stringify({records:[{fields:$json.dlq_row}]}) }}",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(respond("Respond 503 DLQ", 2640, 220, 503,
                         "={{ JSON.stringify({status:'service_unavailable', retryable:true}) }}"))

    connect(conns, "Lead Webhook", "Validate & Normalize")
    connect(conns, "Validate & Normalize", "Valid?")
    connect(conns, "Valid?", "LLM Classify (live endpoint)", 0)
    connect(conns, "Valid?", "Respond 400", 1)
    connect(conns, "LLM Classify (live endpoint)", "Classify & Route")
    connect(conns, "Classify & Route", "Needs Human?")
    connect(conns, "Needs Human?", "Queue For Human (Airtable)", 0)
    connect(conns, "Queue For Human (Airtable)", "Respond 202 Queued")
    connect(conns, "Needs Human?", "HubSpot Search Contact", 1)
    connect(conns, "HubSpot Search Contact", "Decide Create Or Update")
    connect(conns, "Decide Create Or Update", "Contact Exists?")
    connect(conns, "Contact Exists?", "HubSpot Update Contact", 0)
    connect(conns, "Contact Exists?", "HubSpot Search Contact By Phone", 1)
    connect(conns, "HubSpot Search Contact By Phone", "Decide By Phone")
    connect(conns, "Decide By Phone", "Contact Exists By Phone?")
    connect(conns, "Contact Exists By Phone?", "HubSpot Update Contact", 0)
    connect(conns, "Contact Exists By Phone?", "HubSpot Create Contact", 1)
    connect(conns, "HubSpot Create Contact", "Capture Contact Id")
    connect(conns, "HubSpot Update Contact", "Capture Contact Id")
    connect(conns, "Capture Contact Id", "HubSpot Search Deal")
    connect(conns, "HubSpot Search Deal", "Deal Exists?")
    connect(conns, "Deal Exists?", "HubSpot Update Deal", 0)
    connect(conns, "Deal Exists?", "HubSpot Create Deal", 1)
    connect(conns, "HubSpot Create Deal", "Airtable Mirror Upsert")
    connect(conns, "HubSpot Update Deal", "Airtable Mirror Upsert")
    connect(conns, "Airtable Mirror Upsert", "Build Slack Alert")
    connect(conns, "Build Slack Alert", "Hot And New?")
    connect(conns, "Hot And New?", "Slack Hot Lead Alert", 0)
    connect(conns, "Slack Hot Lead Alert", "Respond 200")
    connect(conns, "Hot And New?", "Respond 200", 1)
    # error outputs (index 1) of CRM writes -> DLQ branch
    for src in ("HubSpot Search Contact", "HubSpot Search Contact By Phone",
                "HubSpot Create Contact",
                "HubSpot Update Contact", "HubSpot Search Deal",
                "HubSpot Create Deal", "HubSpot Update Deal",
                "Airtable Mirror Upsert", "Queue For Human (Airtable)"):
        connect(conns, src, "Shape DLQ Row", 1)
    connect(conns, "Shape DLQ Row", "Write DLQ (Airtable)")
    connect(conns, "Write DLQ (Airtable)", "Respond 503 DLQ")
    return {"name": "CRM Lead Pipeline — 01 Main Intake", "nodes": nodes,
            "connections": conns,
            "settings": {"errorWorkflow": "REPLACE_ME_ERROR_WORKFLOW_ID",
                         "timezone": "UTC"},
            "meta": {"templateCredsSetupCompleted": False}}


def error_workflow():
    nodes, conns = [], {}
    nodes.append(node("Error Trigger", "n8n-nodes-base.errorTrigger", 0, 0, {},
                      typeVersion=1))
    nodes.append(code("Format Error", 220, 0, ERROR_FORMAT_JS))
    nodes.append(http("Log Error (Airtable)", 440, 0, "POST",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/Errors",
                      body_expr="={{ JSON.stringify({records:[{fields:$json.error_row}]}) }}",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(http("Slack Ops Alert", 660, 0, "POST",
                      "https://slack.com/api/chat.postMessage",
                      body_expr="={{ JSON.stringify({channel:'#ops-alerts',text:$('Format Error').item.json.alert_text}) }}",
                      cred="Slack bot token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(node("DLQ Replay Schedule", "n8n-nodes-base.scheduleTrigger",
                      0, 300, {"rule": {"interval": [{"field": "minutes",
                                                      "minutesInterval": 15}]}},
                      typeVersion=1.2))
    nodes.append(http("List Queued DLQ", 220, 300, "GET",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/DLQ?filterByFormula=%7Bstatus%7D%3D%27queued%27",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(code("Replay Planner", 440, 300, REPLAY_PLAN_JS))
    replay = http("Replay To Main Webhook", 660, 300, "POST",
                  "https://REPLACE_ME-n8n.example/webhook/lead-intake",
                  body_expr="={{ $json.lead_json }}",
                  cred="Lead webhook secret (REPLACE_ME)",
                  on_error="continueRegularOutput")
    replay["disabled"] = True  # enable only after main webhook URL is set + verified
    nodes.append(replay)
    connect(conns, "Error Trigger", "Format Error")
    connect(conns, "Format Error", "Log Error (Airtable)")
    connect(conns, "Log Error (Airtable)", "Slack Ops Alert")
    connect(conns, "DLQ Replay Schedule", "List Queued DLQ")
    connect(conns, "List Queued DLQ", "Replay Planner")
    connect(conns, "Replay Planner", "Replay To Main Webhook")
    return {"name": "CRM Lead Pipeline — 02 Error + DLQ", "nodes": nodes,
            "connections": conns, "settings": {"timezone": "UTC"}}


def ops_workflow():
    nodes, conns = [], {}
    nodes.append(node("Daily Schedule", "n8n-nodes-base.scheduleTrigger", 0, 0,
                      {"rule": {"interval": [{"field": "cronExpression",
                                              "expression": "0 9 * * *"}]}},
                      typeVersion=1.2))
    nodes.append(http("List Leads (Airtable)", 220, 0, "GET",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/Leads",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(code("Aggregate Daily Report", 440, 0, REPORT_JS))
    nodes.append(http("Slack Daily Report", 660, 0, "POST",
                      "https://slack.com/api/chat.postMessage",
                      body_expr="={{ JSON.stringify({channel:'#sales-ops',text:'Daily lead report: '+JSON.stringify($json)}) }}",
                      cred="Slack bot token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    connect(conns, "Daily Schedule", "List Leads (Airtable)")
    connect(conns, "List Leads (Airtable)", "Aggregate Daily Report")
    connect(conns, "Aggregate Daily Report", "Slack Daily Report")
    return {"name": "CRM Lead Pipeline — 03 Ops Daily Report", "nodes": nodes,
            "connections": conns, "settings": {"timezone": "UTC"}}


def approval_workflow():
    nodes, conns = [], {}
    nodes.append(node("Approval Webhook", "n8n-nodes-base.webhook", 0, 0,
                      {"httpMethod": "POST", "path": "human-approval",
                       "authentication": "headerAuth",
                       "responseMode": "responseNode", "options": {}},
                      typeVersion=2,
                      credentials={"httpHeaderAuth": {"id": "REPLACE_ME",
                                   "name": "Approval webhook secret (REPLACE_ME)"}}))
    nodes.append(code("Parse Approval", 220, 0, APPROVAL_JS))
    nodes.append(if_node("Approved?", 440, 0,
                         "={{ $json.valid && $json.action === 'approve' }}"))
    nodes.append(http("Replay Approved Lead", 660, -120, "POST",
                      "https://REPLACE_ME-n8n.example/webhook/lead-intake",
                      body_expr="={{ JSON.stringify($json.lead) }}",
                      cred="Lead webhook secret (REPLACE_ME)"))
    nodes.append(http("Mark Queue Approved", 880, -120, "PATCH",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/HumanQueue",
                      body_expr="={{ JSON.stringify({records:[{id:$('Parse Approval').item.json.queue_record_id,fields:{status:'approved'}}]}) }}",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(http("Mark Queue Rejected", 660, 140, "PATCH",
                      "https://api.airtable.com/v0/REPLACE_ME_BASE/HumanQueue",
                      body_expr="={{ JSON.stringify({records:[{id:$json.queue_record_id,fields:{status:'rejected'}}]}) }}",
                      cred="Airtable token (REPLACE_ME)",
                      on_error="continueRegularOutput"))
    nodes.append(respond("Respond Approval", 1100, 0, 200,
                         "={{ JSON.stringify({status:'approval_processed'}) }}"))
    connect(conns, "Approval Webhook", "Parse Approval")
    connect(conns, "Parse Approval", "Approved?")
    connect(conns, "Approved?", "Replay Approved Lead", 0)
    connect(conns, "Replay Approved Lead", "Mark Queue Approved")
    connect(conns, "Mark Queue Approved", "Respond Approval")
    connect(conns, "Approved?", "Mark Queue Rejected", 1)
    connect(conns, "Mark Queue Rejected", "Respond Approval")
    return {"name": "CRM Lead Pipeline — 04 Human Approval", "nodes": nodes,
            "connections": conns,
            "settings": {"errorWorkflow": "REPLACE_ME_ERROR_WORKFLOW_ID",
                         "timezone": "UTC"}}


if __name__ == "__main__":
    for fname, wf in [("01-crm-lead-main.json", main_workflow()),
                      ("02-error-dlq.json", error_workflow()),
                      ("03-ops-daily-report.json", ops_workflow()),
                      ("04-human-approval.json", approval_workflow())]:
        (HERE / fname).write_text(json.dumps(wf, indent=2, ensure_ascii=False))
        print(fname, len(wf["nodes"]), "nodes")
