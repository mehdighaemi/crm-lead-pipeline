"""Shared test fixtures: fresh local stack per test class."""
import copy

from app.clients import AirtableClient, HttpClient, HubSpotClient, SlackClient
from app.mocks import MockServer
from app.pipeline import Pipeline

HOT_LEAD = {"name": "Sara Ahmadi", "email": "sara@acme.example",
            "phone": "+98 912 555 0101", "company": "Acme Logistics",
            "source": "website-form", "budget": "$8,000",
            "message": "We want to buy for our 40 employees team. Budget "
                       "approved, start within 7 days, urgent."}
WARM_LEAD = {"name": "Omar Haddad", "email": "omar@delta.example",
             "phone": "+971 50 555 0177", "company": "Delta Retail",
             "source": "webhook", "budget": "$1,200",
             "message": "Interested in pricing for a small pilot, maybe next month."}
VAGUE_LEAD = {"name": "John Miller", "email": "john@beta.example",
              "phone": "+1 415 555 0132", "company": "Beta Studio",
              "source": "webhook", "budget": "",
              "message": "Hi, I wanted to ask a general question about what you do."}


def make_stack(llm_fn=None, token=None):
    mock = MockServer().start()
    http = HttpClient(mock.base_url, token or mock.token, base_delay=0.001)
    pipeline = Pipeline(HubSpotClient(http), AirtableClient(http),
                        SlackClient(http), llm_fn=llm_fn)
    return mock, pipeline, http


def lead_variant(base, **over):
    out = copy.deepcopy(base)
    out.update(over)
    return out
