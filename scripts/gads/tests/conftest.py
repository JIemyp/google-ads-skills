import os
import re
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CID = "1234567890"
SA_JSON = '{"type": "service_account", "client_email": "fake@fake.iam.gserviceaccount.com", "private_key": "FAKE-KEY"}'
FAKE_ENV = {  # OAuth route; obviously fake values, never real credentials
    "GREESPI_ADS_DEVELOPER_TOKEN": "dev-token-FAKE",
    "GREESPI_ADS_OAUTH_CLIENT_ID": "client-id-FAKE",
    "GREESPI_ADS_OAUTH_CLIENT_SECRET": "client-secret-FAKE",
    "GREESPI_ADS_REFRESH_TOKEN": "refresh-FAKE",
    "GOOGLE_ADS_CUSTOMER_ID": "123-456-7890",
}


def nested(d):
    """{'campaign.id': 1, 'campaign.status': 'ENABLED'} -> SimpleNamespace row like an SDK row."""
    root = SimpleNamespace()
    for path, val in d.items():
        obj = root
        parts = path.split(".")
        for p in parts[:-1]:
            if not hasattr(obj, p):
                setattr(obj, p, SimpleNamespace())
            obj = getattr(obj, p)
        setattr(obj, parts[-1], val)
    return root


class FakeGA:
    """Fake GoogleAdsService. `responder(query)` returns a list of dicts keyed by dotted field."""

    def __init__(self, responder):
        self.responder = responder
        self.mutate_calls = []
        self.search_calls = []

    def search(self, customer_id, query):
        self.search_calls.append(query)
        return [nested(r) for r in self.responder(query)]

    def mutate(self, request=None, *, customer_id=None, mutate_operations=None):
        # Same shape as the real GoogleAdsServiceClient.mutate: partial_failure and
        # validate_only exist only on the request, never as keyword arguments.
        assert request is not None and customer_id is None and mutate_operations is None
        ops = request["mutate_operations"]
        self.mutate_calls.append(dict(n=len(ops), partial_failure=request.get("partial_failure"),
                                      validate_only=request.get("validate_only", False), ops=ops))
        return SimpleNamespace(mutate_operation_responses=[])


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """GoogleAdsClient refreshes OAuth credentials at construction: block that, tests are offline."""
    from google.auth.credentials import AnonymousCredentials
    import google.ads.googleads.client as gclient
    monkeypatch.setattr(gclient.oauth2, "get_credentials", lambda cfg: AnonymousCredentials())


@pytest.fixture
def client():
    from google.ads.googleads.client import GoogleAdsClient
    return GoogleAdsClient.load_from_dict({
        "developer_token": "x", "client_id": "x", "client_secret": "x", "refresh_token": "x",
        "use_proto_plus": True})


class State:
    """Mutable fake account state so before/after reads change after a mutate."""

    def __init__(self):
        self.campaign_status = "ENABLED"
        self.budget = 50_000_000
        self.shared_budget = False

    def respond(self, q):
        if "FROM customer" in q:
            return [{"customer.currency_code": "USD"}]
        if "FROM campaign WHERE campaign.id" in q and "campaign_budget" in q:
            return [{"campaign.id": 11, "campaign.name": "Search - Brand", "campaign_budget.resource_name": "customers/1/campaignBudgets/9",
                     "campaign_budget.amount_micros": self.budget, "campaign_budget.explicitly_shared": self.shared_budget,
                     "campaign_budget.reference_count": 2 if self.shared_budget else 1}]
        if "FROM campaign WHERE campaign.id" in q:
            return [{"campaign.id": 11, "campaign.name": "Search - Brand", "campaign.status": self.campaign_status}]
        if "FROM ad_group WHERE" in q:
            return [{"ad_group.id": 5, "ad_group.name": "Core", "ad_group.status": "ENABLED"}]
        if "FROM ad_group_criterion" in q:
            return []
        raise AssertionError("unexpected query: " + q)


@pytest.fixture
def state():
    return State()


@pytest.fixture
def ctx(client, state):
    import gads_mutate as M
    ga = FakeGA(state.respond)
    return M.Ctx(client, ga, CID, sleep=lambda s: None)
