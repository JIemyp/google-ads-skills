import os
import sys
from types import SimpleNamespace

import grpc
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from google.ads.googleads.errors import GoogleAdsException  # noqa: E402
from google.ads.googleads.v26.enums.types import (ad_group_ad_status, ad_group_criterion_status,  # noqa: E402
                                                  ad_group_status, budget_period, campaign_status,
                                                  keyword_match_type, shared_set_type)
from google.ads.googleads.v26.errors.types.errors import ErrorCode, GoogleAdsError, GoogleAdsFailure  # noqa: E402

CID = "1234567890"
SA_JSON = '{"type": "service_account", "client_email": "fake@fake.iam.gserviceaccount.com", "private_key": "FAKE-KEY"}'
FAKE_ENV = {  # OAuth route; obviously fake values, never real credentials
    "GREESPI_ADS_DEVELOPER_TOKEN": "dev-token-FAKE",
    "GREESPI_ADS_OAUTH_CLIENT_ID": "client-id-FAKE",
    "GREESPI_ADS_OAUTH_CLIENT_SECRET": "client-secret-FAKE",
    "GREESPI_ADS_REFRESH_TOKEN": "refresh-FAKE",
    "GOOGLE_ADS_CUSTOMER_ID": "123-456-7890",
}

# Real SDK enums, as an SDK row carries them (proto-plus enums, not strings).
CAMPAIGN_STATUS = campaign_status.CampaignStatusEnum.CampaignStatus
AD_GROUP_STATUS = ad_group_status.AdGroupStatusEnum.AdGroupStatus
CRITERION_STATUS = ad_group_criterion_status.AdGroupCriterionStatusEnum.AdGroupCriterionStatus
AD_STATUS = ad_group_ad_status.AdGroupAdStatusEnum.AdGroupAdStatus
MATCH = keyword_match_type.KeywordMatchTypeEnum.KeywordMatchType
PERIOD = budget_period.BudgetPeriodEnum.BudgetPeriod
SHARED_TYPE = shared_set_type.SharedSetTypeEnum.SharedSetType


def nested(d):
    """{'campaign.id': 1, 'campaign.status': enum} -> SimpleNamespace row like an SDK row."""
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


class FakeRpcError(grpc.RpcError, grpc.Call):
    """What the SDK attaches to a GoogleAdsException: a gRPC call with a status code."""

    def __init__(self, status):
        self._status = status

    def code(self):
        return self._status

    def details(self):
        return "fake"


def ads_exception(field, enum_value, status=grpc.StatusCode.INVALID_ARGUMENT, message="fake failure",
                  request_id="req-1"):
    """A REAL GoogleAdsException carrying a real GoogleAdsFailure, e.g.
    ads_exception('authorization_error', AuthorizationError.ACTION_NOT_PERMITTED)."""
    err = GoogleAdsError(message=message, error_code=ErrorCode(**{field: enum_value}))
    failure = GoogleAdsFailure(errors=[err], request_id=request_id)
    rpc = FakeRpcError(status)
    return GoogleAdsException(error=rpc, call=rpc, failure=failure, request_id=request_id)


class FakeGA:
    """Fake GoogleAdsService. `responder(query)` returns a list of dicts keyed by dotted field."""

    def __init__(self, responder):
        self.responder = responder
        self.mutate_calls = []
        self.search_calls = []
        self.search_timeouts = []
        self.fail_mutate = None      # exception raised by the executing (not validate_only) mutate
        self.on_mutate = None        # callback(ops) run when an executing mutate succeeds
        self.resources = []          # resource names the response reports

    def search(self, customer_id, query, timeout=None):
        self.search_calls.append(query)
        self.search_timeouts.append(timeout)
        return [nested(r) for r in self.responder(query)]

    def mutate(self, request=None, *, customer_id=None, mutate_operations=None, timeout=None):
        # Same shape as the real GoogleAdsServiceClient.mutate: partial_failure and
        # validate_only exist only on the request, never as keyword arguments.
        assert request is not None and customer_id is None and mutate_operations is None
        ops = request["mutate_operations"]
        validate = request.get("validate_only", False)
        self.mutate_calls.append(dict(n=len(ops), partial_failure=request.get("partial_failure"),
                                      validate_only=validate, ops=ops, timeout=timeout))
        if not validate:
            if self.fail_mutate is not None:
                raise self.fail_mutate
            if self.on_mutate:
                self.on_mutate(ops)
        results = [SimpleNamespace(ad_group_criterion_result=SimpleNamespace(resource_name=r)) for r in self.resources]
        return SimpleNamespace(mutate_operation_responses=results)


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
    """Mutable fake account state, answering the GAQL the CLI sends, with real enum values.
    Keyword text is stored in any case the test chooses; GAQL equality on text is NOT emulated, so a CLI that
    filtered text in GAQL would find nothing here."""

    def __init__(self):
        self.campaign_status = CAMPAIGN_STATUS.ENABLED
        self.budget = 50_000_000
        self.period = PERIOD.DAILY
        self.shared_budget = False
        self.ad_group_status = AD_GROUP_STATUS.ENABLED
        self.keywords = []        # ad group 5: dicts id, text, match, status, bid
        self.neg_ad_group = []    # ad group negatives
        self.neg_campaign = []    # campaign 11 negatives
        self.neg_shared = []      # shared set 7 negatives (no status)
        self.next_id = 900

    def kw(self, text, match=MATCH.EXACT, status=CRITERION_STATUS.ENABLED, bid=0, store="keywords"):
        self.next_id += 1
        getattr(self, store).append(dict(id=self.next_id, text=text, match=match, status=status, bid=bid))
        return self.next_id

    @staticmethod
    def _crit(rows, res, bid, status):
        out = []
        for k in rows:
            r = {f"{res}.criterion_id": k["id"], f"{res}.keyword.text": k["text"], f"{res}.keyword.match_type": k["match"]}
            if status:
                if k["status"] == CRITERION_STATUS.REMOVED:
                    continue                       # the CLI asked for status != 'REMOVED'
                r[f"{res}.status"] = k["status"]
            if bid:
                r[f"{res}.cpc_bid_micros"] = k["bid"]
            out.append(r)
        return out

    def respond(self, q):
        if "FROM customer" in q:
            return [{"customer.currency_code": "USD", "customer.descriptive_name": "Acct", "customer.time_zone": "UTC",
                     "customer.manager": False, "customer.test_account": False}]
        if "FROM campaign WHERE campaign.id" in q and "campaign_budget" in q:
            return [{"campaign.id": 11, "campaign.name": "Search - Brand", "campaign.status": self.campaign_status,
                     "campaign_budget.resource_name": "customers/1234567890/campaignBudgets/9",
                     "campaign_budget.amount_micros": self.budget, "campaign_budget.period": self.period,
                     "campaign_budget.explicitly_shared": self.shared_budget,
                     "campaign_budget.reference_count": 2 if self.shared_budget else 1}]
        if "FROM campaign WHERE campaign.id" in q:
            return [{"campaign.id": 11, "campaign.name": "Search - Brand", "campaign.status": self.campaign_status}]
        if "FROM ad_group WHERE" in q:
            return [{"ad_group.id": 5, "ad_group.name": "Core", "ad_group.status": self.ad_group_status,
                     "campaign.id": 11}]
        if "FROM ad_group_criterion" in q and "criterion_id =" in q:
            k = next((k for k in self.keywords if f"criterion_id = {k['id']}" in q), None)
            if not k:
                return []
            return [{"ad_group.id": 5, "campaign.id": 11, "ad_group_criterion.criterion_id": k["id"],
                     "ad_group_criterion.keyword.text": k["text"], "ad_group_criterion.keyword.match_type": k["match"],
                     "ad_group_criterion.status": k["status"], "ad_group_criterion.cpc_bid_micros": k["bid"]}]
        if "FROM ad_group_criterion" in q:
            rows = self.neg_ad_group if "negative = TRUE" in q else self.keywords
            return self._crit(rows, "ad_group_criterion", True, True)
        if "FROM campaign_criterion" in q:
            return self._crit(self.neg_campaign, "campaign_criterion", False, True)
        if "FROM shared_set WHERE" in q:
            return [{"shared_set.id": 7, "shared_set.name": "Negatives", "shared_set.type": SHARED_TYPE.NEGATIVE_KEYWORDS}]
        if "FROM shared_criterion" in q:
            return self._crit(self.neg_shared, "shared_criterion", False, False)
        if "FROM ad_group_ad" in q:
            return [{"ad_group.id": 5, "campaign.id": 11, "ad_group_ad.ad.id": 77, "ad_group_ad.status": AD_STATUS.PAUSED}]
        raise AssertionError("unexpected query: " + q)

    def apply(self, ops):
        """Apply executing mutate operations to the state (campaign status/budget, keyword creates)."""
        for mo in ops:
            kind = type(mo).pb(mo).WhichOneof("operation")
            sub = getattr(mo, kind)
            if kind == "campaign_operation":
                self.campaign_status = CAMPAIGN_STATUS(sub.update.status)
            elif kind == "campaign_budget_operation":
                self.budget = sub.update.amount_micros
            elif kind == "ad_group_criterion_operation" and sub.create.keyword.text:
                c = sub.create
                self.kw(c.keyword.text, MATCH(c.keyword.match_type), CRITERION_STATUS(c.status), c.cpc_bid_micros,
                        store="neg_ad_group" if c.negative else "keywords")


@pytest.fixture
def state():
    return State()


@pytest.fixture
def ctx(client, state):
    import gads_mutate as M
    ga = FakeGA(state.respond)
    return M.Ctx(client, ga, CID, sleep=lambda s: None)
