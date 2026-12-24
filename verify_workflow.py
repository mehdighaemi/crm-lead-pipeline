"""Static verifier for the n8n workflow JSON files.

    python3 verify_workflow.py

Checks connection integrity, credential placeholders (no secrets),
retry/error wiring, search-before-create ordering, DLQ branch wiring,
disabled replay node, and Code-node JS syntax (via node --check when
available). Local evidence only — not a live n8n import.
"""
import json
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent
FILES = ["01-crm-lead-main.json", "02-error-dlq.json",
         "03-ops-daily-report.json", "04-human-approval.json"]
SECRET_PATTERNS = [r"sk-[A-Za-z0-9]{20,}", r"xox[bap]-[A-Za-z0-9-]+",
                   r"pat-[A-Za-z0-9-]+", r"Bearer [A-Za-z0-9._-]{16,}"]

checks = passed = 0
failures = []


def check(name, cond):
    global checks, passed
    checks += 1
    if cond:
        passed += 1
    else:
        failures.append(name)


def main() -> int:
    workflows = {}
    for fname in FILES:
        raw = (ROOT / "workflow" / fname).read_text()
        wf = json.loads(raw)
        workflows[fname] = wf
        check(f"{fname} parses with nodes+connections",
              bool(wf.get("nodes")) and isinstance(wf.get("connections"), dict))
        for pat in SECRET_PATTERNS:
            check(f"{fname} no secret pattern {pat}", not re.search(pat, raw))
        names = [n["name"] for n in wf["nodes"]]
        check(f"{fname} node names unique", len(names) == len(set(names)))
        for src, conn in wf["connections"].items():
            check(f"{fname} conn src exists: {src}", src in names)
            for branch in conn.get("main", []):
                for edge in branch:
                    check(f"{fname} conn dst exists: {edge['node']}",
                          edge["node"] in names)
        for n in wf["nodes"]:
            creds = json.dumps(n.get("credentials", {}))
            if creds != "{}":
                check(f"{fname} {n['name']} credential is REPLACE_ME",
                      "REPLACE_ME" in creds)
            if n["type"] == "n8n-nodes-base.httpRequest":
                check(f"{fname} {n['name']} retryOnFail", n.get("retryOnFail") is True)
                check(f"{fname} {n['name']} has onError policy",
                      n.get("onError") in ("continueErrorOutput",
                                           "continueRegularOutput"))
            if n["type"] == "n8n-nodes-base.code":
                js = n["parameters"]["jsCode"]
                check(f"{fname} {n['name']} js non-trivial", len(js) > 200)
                with tempfile.NamedTemporaryFile("w", suffix=".js",
                                                 delete=False) as f:
                    f.write("async function _x($input,$,require){\n" + js + "\n}")
                    tmp = f.name
                proc = subprocess.run(["node", "--check", tmp],
                                      capture_output=True, text=True)
                check(f"{fname} {n['name']} js syntax", proc.returncode == 0)

    main_wf = workflows["01-crm-lead-main.json"]
    names = [n["name"] for n in main_wf["nodes"]]
    blob = json.dumps(main_wf)
    check("main has webhook with header auth",
          any(n["type"] == "n8n-nodes-base.webhook"
              and n["parameters"].get("authentication") == "headerAuth"
              for n in main_wf["nodes"]))
    check("main search-before-create contact",
          names.index("HubSpot Search Contact") < names.index("HubSpot Create Contact"))
    check("main phone search before create",
          names.index("HubSpot Search Contact By Phone") < names.index("HubSpot Create Contact"))
    check("main deal association wired", "associationTypeId" in blob)
    check("main search-before-create deal",
          names.index("HubSpot Search Deal") < names.index("HubSpot Create Deal"))
    check("main error workflow wired",
          "errorWorkflow" in main_wf.get("settings", {}))
    conns = main_wf["connections"]
    for src in ("HubSpot Create Contact", "HubSpot Create Deal",
                "Airtable Mirror Upsert"):
        branches = conns.get(src, {}).get("main", [])
        check(f"main {src} error output -> DLQ",
              len(branches) > 1 and any(e["node"] == "Shape DLQ Row"
                                        for e in branches[1]))
    for needle in ("api.hubapi.com/crm/v3/objects/contacts/search",
                   "api.hubapi.com/crm/v3/objects/deals",
                   "api.airtable.com/v0/", "slack.com/api/chat.postMessage",
                   "Idempotency-Key", "performUpsert", "fieldsToMergeOn"):
        check(f"main contains {needle}", needle in blob)

    err_wf = workflows["02-error-dlq.json"]
    replay = next(n for n in err_wf["nodes"] if n["name"] == "Replay To Main Webhook")
    check("replay node ships disabled", replay.get("disabled") is True)
    check("error trigger present",
          any(n["type"] == "n8n-nodes-base.errorTrigger" for n in err_wf["nodes"]))

    print(f"verify_workflow: {passed}/{checks} checks pass")
    for f in failures:
        print("FAIL", f)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
