"""Tests for the review fixes: real SDK exceptions and enums, auth failures, STATE UNKNOWN, plan errors,
logging, backoff, duplicates, enable impact, planner and editor details."""
import json
import logging
import math
import os
import subprocess
import sys
from types import SimpleNamespace

import grpc
import pytest
from google.api_core import exceptions as core_exc
from google.auth import exceptions as auth_exc
from google.ads.googleads.v26.enums.types.keyword_plan_competition_level import KeywordPlanCompetitionLevelEnum
from google.ads.googleads.v26.errors.types.authorization_error import AuthorizationErrorEnum
from google.ads.googleads.v26.errors.types.internal_error import InternalErrorEnum
from google.ads.googleads.v26.errors.types.quota_error import QuotaErrorEnum
from google.ads.googleads.v26.errors.types.request_error import RequestErrorEnum

import google.ads.googleads.client as gclient

ORIG_GET_CREDENTIALS = gclient.oauth2.get_credentials  # captured before the autouse fixture stubs it

import gads
import gads_common as C
import gads_editor as E
import gads_mutate as M
from conftest import (CAMPAIGN_STATUS, CID, CRITERION_STATUS, FAKE_ENV, MATCH, PERIOD, SA_JSON, FakeGA,
                      ads_exception)

AUTH = AuthorizationErrorEnum.AuthorizationError
QUOTA = QuotaErrorEnum.QuotaError
INTERNAL = InternalErrorEnum.InternalError


class ClientProxy:
    """Real client for types/enums, fake services."""

    def __init__(self, real, services):
        self._real, self._services = real, services

    def get_service(self, name):
        return self._services[name]

    def __getattr__(self, item):
        return getattr(self._real, item)


@pytest.fixture
def cli(monkeypatch, client, state, ctx):
    """gads.main() with a fake client whose GoogleAdsService is ctx.ga; returns the proxy."""
    proxy = ClientProxy(client, {"GoogleAdsService": ctx.ga})
    monkeypatch.setattr(C, "make_client", lambda env=None: (proxy, CID))
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    return proxy


def write_plan(tmp_path, ops, name="plan.json", **extra):
    p = tmp_path / name
    p.write_text(json.dumps({"description": "t", "operations": ops, **extra}))
    return str(p)


STATUS_PAUSE = {"kind": "campaign_status", "campaign_id": "11", "status": "PAUSED"}
STATUS_ENABLE = {"kind": "campaign_status", "campaign_id": "11", "status": "ENABLED"}
BUDGET_OP = {"kind": "campaign_budget_amount", "campaign_id": "11", "amount": 60}


def noprint(_):
    pass


# ------------------------------------------------------------------ 1. client construction is inside error handling
def real_credentials(monkeypatch):
    monkeypatch.setattr(gclient.oauth2, "get_credentials", ORIG_GET_CREDENTIALS)
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)


def patch_refresh(monkeypatch, exc):
    import google.oauth2.credentials as oc

    def refresh(self, request):
        raise exc
    monkeypatch.setattr(oc.Credentials, "refresh", refresh)


@pytest.mark.parametrize("argv", [["check"], ["query", "SELECT customer.id FROM customer"],
                                  ["keyword-ideas", "--seed", "desk lamps"], ["keyword-metrics", "--seed", "desk lamps"]])
def test_refresh_error_invalid_grant_is_explained_not_a_traceback(monkeypatch, capsys, argv):
    real_credentials(monkeypatch)  # the real credentials factory runs; only the network refresh raises
    patch_refresh(monkeypatch, auth_exc.RefreshError("invalid_grant: Token has been expired or revoked.",
                                                     {"error": "invalid_grant"}))
    code = gads.main(argv)
    cap = capsys.readouterr()
    text = cap.out + cap.err
    assert code == 2
    assert "invalid_grant" in text and "re-authorize" in text
    assert "Traceback" not in text
    if argv == ["check"]:
        assert "NOT READY" in text


def test_refresh_error_for_mutate_preview_and_execute(monkeypatch, capsys, tmp_path):
    real_credentials(monkeypatch)
    patch_refresh(monkeypatch, auth_exc.RefreshError("invalid_grant: Bad Request"))
    plan = write_plan(tmp_path, [STATUS_PAUSE])
    assert gads.main(["mutate", plan]) == 2
    assert gads.main(["mutate", plan, "--execute", "--approved-hash", "x"]) == 2
    err = capsys.readouterr().err
    assert "AUTH ERROR" in err and "Traceback" not in err


def test_network_failure_while_building_client_is_plain(monkeypatch, capsys):
    real_credentials(monkeypatch)
    patch_refresh(monkeypatch, auth_exc.TransportError("connection reset"))
    assert gads.main(["check"]) == 2
    out = capsys.readouterr()
    assert "NOT READY" in out.err and "Network problem" in out.err and "Traceback" not in out.err + out.out


def test_bad_service_account_key_is_plain_exit_2(monkeypatch, capsys):
    monkeypatch.setattr(gclient.oauth2, "get_credentials", ORIG_GET_CREDENTIALS)
    monkeypatch.setenv("AGENCY_ADS_SERVICE_ACCOUNT_JSON", SA_JSON)  # real parser rejects the FAKE-KEY private key
    monkeypatch.setenv("AGENCY_ADS_DEVELOPER_TOKEN", "dev-token-FAKE")
    monkeypatch.setenv("GOOGLE_ADS_CUSTOMER_ID", "123-456-7890")
    assert gads.main(["check"]) == 2
    err = capsys.readouterr().err
    assert "NOT READY" in err and "malformed" in err and "Traceback" not in err and "FAKE-KEY" not in err


def test_missing_env_is_config_exit_1(monkeypatch, capsys):
    for n in C.all_env_names():
        monkeypatch.delenv(n, raising=False)
    assert gads.main(["query", "SELECT customer.id FROM customer"]) == 1
    assert "CONFIG" in capsys.readouterr().err


def test_explain_error_recognises_refresh_error_text():
    msg = C.explain_error(auth_exc.RefreshError("invalid_grant: Bad Request", {"error": "invalid_grant"}))
    assert "invalid_grant" in msg and "re-authorize" in msg


def test_check_prints_manager_and_test_account(monkeypatch, capsys, ctx, state, cli):
    cli._services["CustomerService"] = SimpleNamespace(
        list_accessible_customers=lambda timeout=None: SimpleNamespace(resource_names=["customers/1"]))
    orig = state.respond
    state.respond = lambda q: [dict(orig(q)[0], **{"customer.manager": True, "customer.test_account": True})]
    ctx.ga.responder = state.respond
    assert gads.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "manager account: True | test account: True" in out and "MANAGER" in out and "TEST account" in out
    assert "1234567890" not in out and "...7890" in out
    assert "customer.manager" in ctx.ga.search_calls[0] and "customer.test_account" in ctx.ga.search_calls[0]
    assert C.CHECK_QUERY if hasattr(C, "CHECK_QUERY") else gads.CHECK_QUERY


# ------------------------------------------------------------------ 2. ambiguous execute -> STATE UNKNOWN
def approved(ctx, path):
    h = M.preview(ctx, path, out=noprint)
    ctx.ga.mutate_calls.clear()
    return h


AMBIGUOUS = [
    TimeoutError("timed out"),
    core_exc.DeadlineExceeded("deadline"),
    ConnectionResetError("reset"),
    RuntimeError("something unexpected"),
    ads_exception("internal_error", INTERNAL.TRANSIENT_ERROR, status=grpc.StatusCode.UNAVAILABLE),
    ads_exception("internal_error", INTERNAL.DEADLINE_EXCEEDED, status=grpc.StatusCode.DEADLINE_EXCEEDED),
]


@pytest.mark.parametrize("exc", AMBIGUOUS, ids=lambda e: type(e).__name__)
def test_ambiguous_mutate_failure_is_state_unknown_exit_4_never_retried(cli, ctx, tmp_path, capsys, exc):
    path = write_plan(tmp_path, [STATUS_PAUSE])
    h = approved(ctx, path)
    ctx.ga.fail_mutate = exc
    code = gads.main(["mutate", path, "--execute", "--approved-hash", h])
    out = capsys.readouterr().out
    assert code == C.EXIT_STATE_UNKNOWN == 4
    assert "STATE UNKNOWN" in out and "MAY HAVE BEEN APPLIED" in out and "gads query" in out
    assert len([c for c in ctx.ga.mutate_calls if not c["validate_only"]]) == 1  # never retried
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["state"] == "UNKNOWN" and undo["enable_operations"] and "reason" in undo


def test_read_back_failure_after_success_is_state_unknown_with_created_resources(cli, ctx, tmp_path, state, capsys):
    op = {"kind": "keyword_add", "ad_group_id": "5", "text": "desk lamps", "match_type": "EXACT", "cpc_bid": 0.5}
    path = write_plan(tmp_path, [op])
    h = approved(ctx, path)
    ctx.ga.resources = ["customers/1234567890/adGroupCriteria/5~901"]
    boom = []

    def after_mutate(ops):
        state.apply(ops)
        boom.append(1)

    ctx.ga.on_mutate = after_mutate
    orig = ctx.ga.responder

    def flaky(q):
        if boom:
            raise ConnectionResetError("read-back down")
        return orig(q)
    ctx.ga.responder = flaky
    code = gads.main(["mutate", path, "--execute", "--approved-hash", h])
    out = capsys.readouterr().out
    assert code == 4 and "STATE UNKNOWN" in out and "read-back failed" in out
    assert "1234567890" not in out and "...7890" in out  # masked in our own output
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["created_resources"] == ["customers/1234567890/adGroupCriteria/5~901"]  # file keeps the real name


@pytest.mark.parametrize("exc", [
    ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED, status=grpc.StatusCode.PERMISSION_DENIED),
    ads_exception("request_error", RequestErrorEnum.RequestError.INVALID_CUSTOMER_ID),
])
def test_definite_rejection_is_not_state_unknown(cli, ctx, tmp_path, capsys, exc):
    path = write_plan(tmp_path, [STATUS_PAUSE])
    h = approved(ctx, path)
    ctx.ga.fail_mutate = exc
    code = gads.main(["mutate", path, "--execute", "--approved-hash", h])
    cap = capsys.readouterr()
    assert code == 2 and "STATE UNKNOWN" not in cap.out and "nothing was changed" in cap.out
    assert "API ERROR" in cap.err
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["state"].startswith("NOT APPLIED") and undo["request_id"] == "req-1"


def test_timeouts_are_explicit_on_reads_and_mutates(ctx, tmp_path, state):
    path = write_plan(tmp_path, [STATUS_PAUSE])
    h = M.preview(ctx, path, out=noprint)
    M.execute(ctx, path, h, out=noprint)
    assert all(t == C.READ_TIMEOUT for t in ctx.ga.search_timeouts)
    assert all(c["timeout"] == C.MUTATE_TIMEOUT for c in ctx.ga.mutate_calls)


def test_successful_execute_records_state_and_resources(ctx, tmp_path, state):
    path = write_plan(tmp_path, [STATUS_PAUSE])
    h = approved(ctx, path)
    ctx.ga.on_mutate = state.apply
    assert M.execute(ctx, path, h, out=noprint)
    assert json.loads((tmp_path / "plan.undo.json").read_text())["state"] == "applied"


# ------------------------------------------------------------------ 3. plan errors
def test_missing_plan_file_is_plan_error_exit_3(monkeypatch, capsys, tmp_path):
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    assert gads.main(["mutate", str(tmp_path / "nope.json")]) == 3
    err = capsys.readouterr().err
    assert "PLAN ERROR" in err and "API ERROR" not in err


def test_invalid_json_and_bad_shape_are_plan_errors(monkeypatch, capsys, tmp_path):
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert gads.main(["mutate", str(bad), "--execute", "--approved-hash", "x"]) == 3
    bad.write_text('{"operations": [{"kind": "campaign_status", "campaign_id": "x", "status": "PAUSED"}]}')
    assert gads.main(["mutate", str(bad)]) == 3
    err = capsys.readouterr().err
    assert err.count("PLAN ERROR") == 2 and "API ERROR" not in err


def test_drift_is_refused_not_plan_error(cli, ctx, tmp_path, state, capsys):
    path = write_plan(tmp_path, [BUDGET_OP])
    h = approved(ctx, path)
    state.budget = 55_000_000
    assert gads.main(["mutate", path, "--execute", "--approved-hash", h]) == 3
    err = capsys.readouterr().err
    assert "REFUSED" in err and "PLAN ERROR" not in err and err.count("REFUSED") == 1


# ------------------------------------------------------------------ 4. SDK logging silenced, own output masked
def test_sdk_logging_is_silent_by_default_and_on_with_verbose(capsys):
    lg = logging.getLogger("google.ads.googleads.client")
    C.silence_sdk_logging(False)
    lg.warning("Request failed customers/1234567890 payload")
    lg.info("full request 1234567890")
    assert capsys.readouterr().err == ""
    C.silence_sdk_logging(True)
    lg.info("verbose line customers/1234567890")
    assert "verbose line" in capsys.readouterr().err
    C.silence_sdk_logging(False)


def test_main_silences_sdk_logging(monkeypatch, capsys, tmp_path):
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    gads.main(["mutate", str(tmp_path / "missing.json")])
    capsys.readouterr()
    logging.getLogger("google.ads.googleads.client").warning("leak 1234567890")
    assert capsys.readouterr().err == ""


def test_mask_text_and_preview_never_print_the_full_customer_id(ctx, tmp_path):
    C.register_customer(CID)
    assert "1234567890" not in C.mask_text("customers/1234567890/campaigns/5 and 123-456-7890 and 1234567890")
    assert "...7890" in C.mask_text("customers/1234567890/campaigns/5")
    out = []
    M.preview(ctx, write_plan(tmp_path, [STATUS_PAUSE]), out=out.append)
    assert "1234567890" not in "\n".join(out) and "customer ...7890" in "\n".join(out)


def test_api_error_text_is_masked(monkeypatch, capsys, ctx, cli):
    C.register_customer(CID)
    ctx.ga.responder = lambda q: (_ for _ in ()).throw(RuntimeError("bad thing for customers/1234567890"))
    assert gads.main(["query", "SELECT campaign.id FROM campaign"]) == 2
    assert "1234567890" not in capsys.readouterr().err


# ------------------------------------------------------------------ 5. backoff and error mapping
def test_quota_errors_split_transient_from_permanent():
    rate = ads_exception("quota_error", QUOTA.RESOURCE_TEMPORARILY_EXHAUSTED, status=grpc.StatusCode.RESOURCE_EXHAUSTED)
    per_min = ads_exception("quota_error", QUOTA.RESOURCE_EXHAUSTED, status=grpc.StatusCode.RESOURCE_EXHAUSTED,
                            message="Too many requests. Retry in 20 seconds.")
    daily = ads_exception("quota_error", QUOTA.RESOURCE_EXHAUSTED, status=grpc.StatusCode.RESOURCE_EXHAUSTED,
                          message="Daily operations quota exceeded")
    prohibited = ads_exception("quota_error", QUOTA.ACCESS_PROHIBITED, status=grpc.StatusCode.PERMISSION_DENIED)
    long_term = ads_exception("quota_error", QUOTA.EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION,
                              status=grpc.StatusCode.RESOURCE_EXHAUSTED)
    notperm = ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED, status=grpc.StatusCode.PERMISSION_DENIED)
    unavailable = ads_exception("internal_error", INTERNAL.TRANSIENT_ERROR, status=grpc.StatusCode.UNAVAILABLE)
    deadline = ads_exception("internal_error", INTERNAL.DEADLINE_EXCEEDED, status=grpc.StatusCode.DEADLINE_EXCEEDED)
    assert C.is_transient(rate) and C.is_transient(per_min) and C.is_transient(unavailable)
    assert not C.is_transient(daily) and not C.is_transient(prohibited) and not C.is_transient(long_term)
    assert not C.is_transient(notperm)
    assert C.is_transient(deadline, reads=True) and not C.is_transient(deadline, reads=False)


def test_backoff_retries_real_transient_errors_only():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ads_exception("quota_error", QUOTA.RESOURCE_TEMPORARILY_EXHAUSTED,
                                status=grpc.StatusCode.RESOURCE_EXHAUSTED)
        return "ok"

    assert C.with_backoff(flaky, sleep=lambda s: None) == "ok" and len(calls) == 3
    for exc in (ads_exception("quota_error", QUOTA.ACCESS_PROHIBITED, status=grpc.StatusCode.PERMISSION_DENIED),
                ads_exception("quota_error", QUOTA.EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION)):
        n = []

        def fail(e=exc):
            n.append(1)
            raise e
        with pytest.raises(type(exc)):
            C.with_backoff(fail, sleep=lambda s: None)
        assert len(n) == 1


def test_deadline_is_retried_for_reads_not_for_writes():
    n = []

    def dl():
        n.append(1)
        raise ads_exception("internal_error", INTERNAL.DEADLINE_EXCEEDED, status=grpc.StatusCode.DEADLINE_EXCEEDED)

    with pytest.raises(Exception):
        C.with_backoff(dl, max_retries=2, sleep=lambda s: None, reads=True)
    assert len(n) == 3
    n.clear()
    with pytest.raises(Exception):
        C.with_backoff(dl, max_retries=2, sleep=lambda s: None, reads=False)
    assert len(n) == 1


def test_suspended_account_has_its_own_message():
    plain_ = C.explain_error(ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED))
    susp = C.explain_error(ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED_FOR_SUSPENDED_ACCOUNT))
    assert "read-only" in plain_ and "Standard" in plain_ and "suspended" not in plain_
    assert "suspended" in susp and "Standard" not in susp and "read-only" not in susp


def test_explain_error_for_real_quota_and_permission_codes():
    assert "Retrying will not help" in C.explain_error(ads_exception("quota_error", QUOTA.ACCESS_PROHIBITED))
    assert "Narrow" in C.explain_error(
        ads_exception("quota_error", QUOTA.EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION))
    assert "daily quota" in C.explain_error(
        ads_exception("quota_error", QUOTA.RESOURCE_EXHAUSTED, message="Daily limit reached"))
    assert "per-minute" in C.explain_error(ads_exception("quota_error", QUOTA.RESOURCE_TEMPORARILY_EXHAUSTED))
    assert "USER_PERMISSION_DENIED" in C.explain_error(
        ads_exception("authorization_error", AUTH.USER_PERMISSION_DENIED))


def test_error_codes_read_real_failures():
    exc = ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED)
    assert C.error_codes(exc) == {"ACTION_NOT_PERMITTED"}
    assert C.rejected_by_google(exc)
    assert not C.rejected_by_google(TimeoutError("x"))
    assert not C.rejected_by_google(ads_exception("internal_error", INTERNAL.INTERNAL_ERROR))


# ------------------------------------------------------------------ 6. budget period
def test_budget_query_selects_period_and_non_daily_is_refused(ctx, tmp_path, state):
    path = write_plan(tmp_path, [BUDGET_OP])
    M.preview(ctx, path, out=noprint)
    assert any("campaign_budget.period" in q for q in ctx.ga.search_calls)
    state.period = PERIOD.CUSTOM_PERIOD
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, path, out=noprint)
    assert "CUSTOM_PERIOD" in str(e.value) and "DAILY" in str(e.value)


# ------------------------------------------------------------------ 7. keyword duplicates, case-insensitive, in Python
KW = {"kind": "keyword_add", "ad_group_id": "5", "text": "desk lamps", "match_type": "EXACT", "cpc_bid": 0.5}


def test_keyword_duplicate_ignores_case_and_spacing(ctx, tmp_path, state):
    state.kw("Desk   LAMPS", MATCH.EXACT, CRITERION_STATUS.PAUSED)
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, write_plan(tmp_path, [KW]), out=noprint)
    assert "already exists" in str(e.value)
    assert not any("keyword.text =" in q for q in ctx.ga.search_calls)  # no lowercase equality in GAQL
    assert any("ad_group_criterion.status != 'REMOVED'" in q for q in ctx.ga.search_calls)


def test_keyword_other_match_type_and_removed_do_not_block(ctx, tmp_path, state):
    state.kw("desk lamps", MATCH.PHRASE)
    state.kw("desk lamps", MATCH.EXACT, CRITERION_STATUS.REMOVED)
    M.preview(ctx, write_plan(tmp_path, [KW]), out=noprint)


def test_keyword_add_read_back_verifies_existence_paused_and_bid(ctx, tmp_path, state):
    path = write_plan(tmp_path, [KW])
    h = approved(ctx, path)
    ctx.ga.on_mutate = state.apply
    out = []
    assert M.execute(ctx, path, h, out=out.append)
    text = "\n".join(out)
    assert "verified" in text and "present PAUSED cpc 0.50" in text


def test_keyword_add_read_back_detects_wrong_status_and_bid(ctx, tmp_path, state):
    path = write_plan(tmp_path, [KW])
    h = approved(ctx, path)

    def wrong(ops):
        state.kw("DESK LAMPS", MATCH.EXACT, CRITERION_STATUS.ENABLED, 900_000)  # stored in another case, enabled, other bid
    ctx.ga.on_mutate = wrong
    out = []
    assert M.execute(ctx, path, h, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)


def test_keyword_add_read_back_detects_missing(ctx, tmp_path, state):
    path = write_plan(tmp_path, [KW])
    h = approved(ctx, path)
    out = []
    assert M.execute(ctx, path, h, out=out.append) is False  # nothing applied by the fake
    assert "MISSING" in "\n".join(out)


NEG_AG = {"kind": "negative_keyword_add", "level": "ad_group", "ad_group_id": "5", "text": "free", "match_type": "PHRASE"}
NEG_CAMP = {"kind": "negative_keyword_add", "level": "campaign", "campaign_id": "11", "text": "free", "match_type": "PHRASE"}
NEG_SHARED = {"kind": "shared_negative_add", "shared_set_id": "7", "text": "free", "match_type": "PHRASE"}


@pytest.mark.parametrize("op,store", [(NEG_AG, "neg_ad_group"), (NEG_CAMP, "neg_campaign"), (NEG_SHARED, "neg_shared")])
def test_negative_duplicate_checks_ignore_case_and_removed(ctx, tmp_path, state, op, store):
    state.kw("FREE", MATCH.PHRASE, CRITERION_STATUS.ENABLED, store=store)
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, write_plan(tmp_path, [op]), out=noprint)
    assert "already" in str(e.value)
    assert not any("keyword.text =" in q for q in ctx.ga.search_calls)


@pytest.mark.parametrize("op,store", [(NEG_AG, "neg_ad_group"), (NEG_CAMP, "neg_campaign")])
def test_removed_negatives_are_not_duplicates(ctx, tmp_path, state, op, store):
    state.kw("free", MATCH.PHRASE, CRITERION_STATUS.REMOVED, store=store)
    M.preview(ctx, write_plan(tmp_path, [op]), out=noprint)
    neg_queries = [q for q in ctx.ga.search_calls if "negative = TRUE" in q]
    assert neg_queries and all("status != 'REMOVED'" in q for q in neg_queries)


# ------------------------------------------------------------------ 9. plan keys
def test_unknown_keys_per_kind_are_refused():
    with pytest.raises(C.PlanError) as e:
        M.validate_plan({"operations": [dict(STATUS_PAUSE, amount=5)]})
    assert "amount" in str(e.value)
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(KW, criterion_id="1")]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(BUDGET_OP, status="PAUSED")]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(NEG_AG, status="PAUSED")]})


def test_fields_of_the_other_level_are_refused_and_used_id_is_shown(ctx, tmp_path):
    with pytest.raises(C.PlanError) as e:
        M.validate_plan({"operations": [dict(NEG_CAMP, ad_group_id="5")]})
    assert "ad_group_id" in str(e.value) and "campaign_id" in str(e.value)
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(NEG_AG, campaign_id="11")]})
    out = []
    M.preview(ctx, write_plan(tmp_path, [NEG_CAMP]), out=out.append)
    assert "campaign 11" in "\n".join(out)
    undo = json.loads(json.dumps(M.undo_plan({"operations": [NEG_CAMP], "description": "x"}, [{"found": False}])))
    assert "campaign 11" in undo["manual_steps"][0]
    M.validate_plan({"operations": [NEG_AG, NEG_CAMP, NEG_SHARED, KW]})


# ------------------------------------------------------------------ 10. enable shows budget and is hashed
def test_campaign_enable_preview_shows_daily_budget_and_monthly_max(ctx, tmp_path, state):
    state.campaign_status = CAMPAIGN_STATUS.PAUSED
    out = []
    path = write_plan(tmp_path, [STATUS_ENABLE], plan_kind="enable")
    M.preview(ctx, path, out=out.append)
    text = "\n".join(out)
    assert "ENABLE impact" in text and "daily budget 50.00" in text and "1520.00" in text  # 50 x 30.4
    assert "Max monthly spend unlocked" in text and "USD" in text
    prev = json.loads((tmp_path / "plan.preview.json").read_text())
    assert prev["maxMonthlySpendUnlocked"] == 1520.0
    assert prev["before"][0]["enable_impact"]["daily_budget_micros"] == 50_000_000


def test_budget_change_between_preview_and_execute_is_drift_for_enable(ctx, tmp_path, state):
    state.campaign_status = CAMPAIGN_STATUS.PAUSED
    path = write_plan(tmp_path, [STATUS_ENABLE], plan_kind="enable")
    h = M.preview(ctx, path, out=noprint)
    state.budget = 500_000_000  # budget raised after the owner approved
    with pytest.raises(C.RefusedError) as e:
        M.execute(ctx, path, h, out=noprint)
    assert "daily_budget_micros" in str(e.value)
    assert [c for c in ctx.ga.mutate_calls if not c["validate_only"]] == []


def test_pause_has_no_enable_impact_and_other_enables_show_it(ctx, tmp_path, state):
    out = []
    M.preview(ctx, write_plan(tmp_path, [STATUS_PAUSE]), out=out.append)
    assert "ENABLE impact" not in "\n".join(out)
    kid = state.kw("desk lamps", MATCH.EXACT, CRITERION_STATUS.PAUSED)
    ops = [{"kind": "ad_group_status", "ad_group_id": "5", "status": "ENABLED"},
           {"kind": "keyword_status", "ad_group_id": "5", "criterion_id": str(kid), "status": "ENABLED"},
           {"kind": "ad_status", "ad_group_id": "5", "ad_id": "77", "status": "ENABLED"}]
    out = []
    M.preview(ctx, write_plan(tmp_path, ops, "p2.json", plan_kind="enable"), out=out.append)
    text = "\n".join(out)
    assert text.count("ENABLE impact") == 1  # one campaign, counted once
    assert "daily budget 50.00" in text and "1520.00" in text


# ------------------------------------------------------------------ 11. nan / inf
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "nan", "inf", "-inf", "Infinity"])
def test_positive_rejects_nan_and_inf(bad):
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(BUDGET_OP, amount=bad)]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(KW, cpc_bid=bad)]})


@pytest.mark.parametrize("bad", ["nan", "inf", float("nan")])
def test_editor_rejects_nan_inf_max_cpc(bad):
    _, errors = E.convert({"keywords": [{"campaign": "C", "ad_group": "G", "text": "a", "match_type": "EXACT",
                                         "max_cpc": bad}]})
    assert any("max_cpc" in e for e in errors)


# ------------------------------------------------------------------ 12. planner
def comp(name):
    return KeywordPlanCompetitionLevelEnum.KeywordPlanCompetitionLevel[name]


def idea(text):
    m = SimpleNamespace(avg_monthly_searches=100, competition=comp("LOW"), competition_index=10,
                        low_top_of_page_bid_micros=1_000_000, high_top_of_page_bid_micros=2_000_000)
    return SimpleNamespace(text=text, keyword_idea_metrics=m, keyword_metrics=m)


class FakePlanner:
    def __init__(self, overlap=False):
        self.requests, self.overlap = [], overlap

    def generate_keyword_ideas(self, request=None, timeout=None):
        self.requests.append(request)
        kws = list(request.keyword_seed.keywords)
        out = [idea(k) for k in kws]
        return out + ([idea("Shared Idea")] if self.overlap else []) + ([idea("shared idea")] if self.overlap else [])

    def generate_keyword_historical_metrics(self, request=None, timeout=None):
        self.requests.append(request)
        return SimpleNamespace(results=[idea(k) for k in request.keywords])


@pytest.fixture
def planner(monkeypatch, client):
    p = FakePlanner(overlap=True)
    proxy = ClientProxy(client, {"KeywordPlanIdeaService": p})
    monkeypatch.setattr(C, "make_client", lambda env=None: (proxy, CID))
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)
    return p


def test_ideas_batches_of_20_and_dedupes_across_batches(planner, tmp_path):
    seeds = tmp_path / "seeds.txt"
    seeds.write_text("\n".join(f"seed {i}" for i in range(45)))
    out = tmp_path / "ideas.csv"
    assert gads.main(["keyword-ideas", "--seeds-file", str(seeds), "--batch-size", "500", "--sleep", "0",
                      "--out", str(out)]) == 0
    assert [len(r.keyword_seed.keywords) for r in planner.requests] == [20, 20, 5]
    lines = out.read_text().splitlines()
    assert len(lines) == 1 + 45 + 1  # header + seeds + ONE "shared idea" (case-insensitive) despite 3 batches


def test_metrics_default_batch_is_1000_and_configurable(planner, tmp_path):
    seeds = tmp_path / "seeds.txt"
    seeds.write_text("\n".join(f"kw {i}" for i in range(2500)))
    assert gads.main(["keyword-metrics", "--seeds-file", str(seeds), "--sleep", "0", "--out", str(tmp_path / "m.csv")]) == 0
    assert [len(r.keywords) for r in planner.requests] == [1000, 1000, 500]
    planner.requests.clear()
    assert gads.main(["keyword-metrics", "--seeds-file", str(seeds), "--batch-size", "2000", "--sleep", "0",
                      "--out", str(tmp_path / "m2.csv")]) == 0
    assert [len(r.keywords) for r in planner.requests] == [2000, 500]


@pytest.mark.parametrize("given", ["2840", "geoTargetConstants/2840"])
def test_geo_and_language_accept_with_or_without_prefix(planner, capsys, tmp_path, given):
    lang = given.replace("geoTargetConstants/2840", "languageConstants/1000").replace("2840", "1000")
    assert gads.main(["keyword-ideas", "--seed", "desk lamps", "--geo", given, "--language", lang, "--sleep", "0",
                      "--out", str(tmp_path / "i.csv")]) == 0
    req = planner.requests[0]
    assert list(req.geo_target_constants) == ["geoTargetConstants/2840"] and req.language == "languageConstants/1000"
    assert "language = languageConstants/1000" in capsys.readouterr().err


def test_no_language_says_all_languages_and_bad_ids_are_config_errors(planner, capsys, tmp_path):
    assert gads.main(["keyword-metrics", "--seed", "desk lamps", "--out", str(tmp_path / "x.csv")]) == 0
    assert "ALL LANGUAGES" in capsys.readouterr().err
    assert gads.main(["keyword-metrics", "--seed", "a", "--geo", "usa"]) == 1
    assert "CONFIG" in capsys.readouterr().err


def test_quota_wording_in_help_and_errors(capsys):
    for sub in ("keyword-ideas", "keyword-metrics"):
        with pytest.raises(SystemExit):
            gads.main([sub, "--help"])
        text = " ".join(capsys.readouterr().out.split())
        assert "NOT allowed at Explorer access" in text and "Basic" in text and "15,000" in text and "2,880" in text
    assert "not available at Explorer level at all" in C.explain_error(Exception("not allowed for use with Explorer access"))


# ------------------------------------------------------------------ 13. editor
def test_keyword_more_than_10_words_is_refused():
    row = {"campaign": "C", "ad_group": "G", "match_type": "EXACT"}
    _, errors = E.convert({"keywords": [dict(row, text=" ".join(["w"] * 10)), dict(row, text=" ".join(["w"] * 11))]})
    assert len(errors) == 1 and errors[0].startswith("keywords[2]") and "10 words" in errors[0]


def test_wide_characters_count_double_for_rsa_limits():
    base = {"campaign": "C", "ad_group": "G", "final_url": "https://example.com", "descriptions": ["d1", "d2"]}
    ok = dict(base, headlines=["日" * 15, "b", "c"])          # 15 wide chars = 30
    bad = dict(base, headlines=["日" * 16, "b", "c"], path1="日" * 8)  # 32 > 30; path 16 > 15
    sections, errors = E.convert({"rsa_ads": [ok]})
    assert errors == [] and sections["rsa_ads"]
    _, errors = E.convert({"rsa_ads": [bad]})
    joined = "\n".join(errors)
    assert "headline 1 is 32 characters" in joined and "path1" in joined
    assert E.width("abc") == 3 and E.width("日本a") == 5 and E.width("ＡＢ") == 4  # fullwidth latin counts 2


# ------------------------------------------------------------------ 14. wrapper through symlinks
def test_wrapper_resolves_symlinks(tmp_path):
    real = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gads")
    link = tmp_path / "bin" / "gads-link"
    link.parent.mkdir()
    link.symlink_to(real)
    link2 = tmp_path / "gads-link2"
    link2.symlink_to(link)  # a chain of links
    for entry in (link, link2):
        r = subprocess.run([str(entry), "--help"], capture_output=True, text=True,
                           env={**os.environ, "GADS_PYTHON": sys.executable})
        assert r.returncode == 0 and "usage: gads" in r.stdout, r.stderr


# ------------------------------------------------------------------ 15. realistic rows
def test_run_query_converts_real_enums_and_micros():
    rows = [{"campaign.id": 11, "campaign.status": CAMPAIGN_STATUS.PAUSED, "campaign_budget.period": PERIOD.DAILY,
             "ad_group_criterion.keyword.match_type": MATCH.PHRASE, "metrics.cost_micros": 12_500_000}]
    out, _ = C.run_query(FakeGA(lambda q: rows), CID, "SELECT campaign.id, campaign.status, campaign_budget.period, "
                         "ad_group_criterion.keyword.match_type, metrics.cost_micros FROM campaign")
    assert out[0]["campaign.status"] == "PAUSED" and out[0]["campaign_budget.period"] == "DAILY"
    assert out[0]["ad_group_criterion.keyword.match_type"] == "PHRASE" and out[0]["metrics.cost_micros"] == 12_500_000


def test_query_failure_with_real_exception_goes_through_error_mapping(cli, ctx, capsys):
    ctx.ga.responder = lambda q: (_ for _ in ()).throw(
        ads_exception("authorization_error", AUTH.ACTION_NOT_PERMITTED, grpc.StatusCode.PERMISSION_DENIED))
    assert gads.main(["query", "SELECT campaign.id FROM campaign"]) == 2
    err = capsys.readouterr().err
    assert "API ERROR" in err and "read-only" in err
    assert len(ctx.ga.search_calls) == 1  # permission errors are not retried


def test_nan_is_not_json_valid_for_amounts_in_a_real_plan_file(tmp_path):
    p = tmp_path / "p.json"
    p.write_text('{"operations": [{"kind": "campaign_budget_amount", "campaign_id": "11", "amount": NaN}]}')
    with pytest.raises(C.PlanError):
        M.load_plan(str(p))
    assert math.isnan(float("nan"))
