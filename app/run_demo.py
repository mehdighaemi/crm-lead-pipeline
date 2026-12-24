"""Runnable local demo: mocks + pipeline + 6 fixture submissions.

    python3 -m app.run_demo

Shows accepted-hot (+Slack), duplicate-updated, queued-for-human,
rejected, email-shape intake and the daily report. All data fictional,
all endpoints local mocks — not live.
"""
import json
import pathlib

from .server import build_local_stack

FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "leads.json"


def main():
    mock, pipeline, _ = build_local_stack()
    try:
        leads = json.loads(FIXTURES.read_text())
        for i, lead in enumerate(leads, 1):
            status, body = pipeline.submit(lead, correlation_id=f"demo-{i}")
            print(f"{i}. HTTP {status} {json.dumps(body, ensure_ascii=False)}")
        print("\nSlack hot-lead alerts (mock):")
        for m in mock.state.slack_messages:
            print("  ", m["channel"], m["text"])
        print("\nCRM state (mock): "
              f"{len(mock.state.contacts)} contacts, {len(mock.state.deals)} deals, "
              f"{len(mock.state.records)} Airtable records, "
              f"{len(pipeline.human_queue)} human-queue items, "
              f"{len(pipeline.dlq)} DLQ items")
        print("\nDaily report:")
        print(json.dumps(pipeline.report(), indent=2))
    finally:
        mock.stop()


if __name__ == "__main__":
    main()
