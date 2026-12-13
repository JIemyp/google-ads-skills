import json

import pytest

import gads_common as C
import gads_editor as E
import gads_mutate as M
from conftest import CID, FAKE_ENV, SA_JSON, FakeGA, nested


# ------------------------------------------------------------------ env / config
def test_config_resolves_and_normalizes_customer_id():
    cfg, cid, route, sa = C.build_config(dict(FAKE_ENV))
    assert cid == CID and route == "oauth" and sa is None
    assert cfg["use_proto_plus"] is True
    assert cfg["developer_token"] == "dev-token-FAKE"
    assert "login_customer_id" not in cfg and "version" not in cfg  # direct access, no pinned API version


def test_config_optional_login_customer_id():
    cfg, *_ = C.build_config({**FAKE_ENV, "GREESPI_ADS_LOGIN_CUSTOMER_ID": "999-888-7777"})
    assert cfg["login_customer_id"] == "9998887777"


def test_config_missing_names_only_no_values():
    env = dict(FAKE_ENV)
    del env["GREESPI_ADS_REFRESH_TOKEN"]
    with pytest.raises(C.ConfigError) as e:
        C.build_config(env)
    assert "GREESPI_ADS_REFRESH_TOKEN" in str(e.value)
    assert "FAKE" not in str(e.value)


def test_env_status_reports_names_not_values():
    st = C.env_status({"GREESPI_ADS_DEVELOPER_TOKEN": "secret"})
    assert st["GREESPI_ADS_DEVELOPER_TOKEN"] is True
    assert st["GREESPI_ADS_REFRESH_TOKEN"] is False
    assert "secret" not in json.dumps(st)


def test_client_builds_from_env(monkeypatch):
    client, cid = C.make_client(dict(FAKE_ENV))
    assert cid == CID
    assert client.get_type("MutateOperation") is not None  # types need no network; services would open a channel


# ------------------------------------------------------------------ errors / backoff
class RateErr(Exception):
    def __str__(self):
        return "RESOURCE_EXHAUSTED: too many requests"


def test_backoff_retries_on_resource_exhausted_then_succeeds():
    calls, sleeps = [], []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise RateErr()
        return "ok"

    assert C.with_backoff(fn, max_retries=5, sleep=sleeps.append, rng=lambda: 0.0) == "ok"
    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]  # exponential, jitter floor 0.5


def test_backoff_gives_up_after_max_retries():
    sleeps = []
    with pytest.raises(RateErr):
        C.with_backoff(lambda: (_ for _ in ()).throw(RateErr()), max_retries=2, sleep=sleeps.append)
    assert len(sleeps) == 2


def test_backoff_does_not_retry_other_errors():
    n = []

    def fn():
        n.append(1)
        raise ValueError("boom")

    with pytest.raises(ValueError):
        C.with_backoff(fn, sleep=lambda s: None)
    assert len(n) == 1


@pytest.mark.parametrize("text,needle", [
    ("invalid_grant: Token has been expired or revoked", "Production"),
    ("DEVELOPER_TOKEN_NOT_APPROVED", "access level"),
    ("USER_PERMISSION_DENIED", "GREESPI_ADS_LOGIN_CUSTOMER_ID"),
])
def test_explain_error_maps_common_causes(text, needle):
    assert needle in C.explain_error(Exception(text))


def test_planner_batches_save_partial_results_on_failure(tmp_path, capsys):
    import gads
    out = tmp_path / "ideas.csv"
    calls = []

    def call(batch):
        calls.append(batch)
        if len(calls) == 2:
            raise ValueError("fatal")
        return [batch[0]]

    code = gads.run_planner_batches([["a"], ["b"]], call, lambda r: {"keyword": r}, str(out), "csv", 0, 1,
                                    sleep=lambda s: None)
    assert code == 2
    assert "a" in out.read_text()  # first batch survived


# ------------------------------------------------------------------ GAQL helpers
def test_run_query_flattens_rows_and_honours_limit():
    ga = FakeGA(lambda q: [{"campaign.id": i, "campaign.name": f"c{i}"} for i in range(5)])
    rows, truncated = C.run_query(ga, CID, "SELECT campaign.id, campaign.name FROM campaign", limit_rows=3)
    assert len(rows) == 3 and truncated
    assert rows[0] == {"campaign.id": 0, "campaign.name": "c0"}


def test_render_csv_json_table():
    rows = [{"a": 1, "b": "x,y"}]
    assert C.render(rows, "csv").splitlines() == ["a,b", '1,"x,y"']
    assert json.loads(C.render(rows, "json")) == rows
    assert "a" in C.render(rows, "table")


# ------------------------------------------------------------------ mutate
def plan_file(tmp_path, ops, **extra):
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"description": "t", "operations": ops, **extra}))
    return str(p)


BUDGET_OP = {"kind": "campaign_budget_amount", "campaign_id": "11", "amount": 60}
STATUS_OP = {"kind": "campaign_status", "campaign_id": "11", "status": "PAUSED"}


def test_preview_writes_hash_validates_and_lists_everything(ctx, tmp_path, state):
    out = []
    path = plan_file(tmp_path, [BUDGET_OP, STATUS_OP])
    h = M.preview(ctx, path, out=out.append)
    text = "\n".join(out)
    assert "BEFORE" in text and "AFTER" in text and "UNDO" in text
    assert "50.00" in text and "60.00" in text
    assert "+304.00" in text  # (60-50) * 30.4
    assert "others" not in text
    assert ctx.ga.mutate_calls[0]["validate_only"] is True
    prev = json.loads((tmp_path / "plan.preview.json").read_text())
    assert prev["planHash"] == h and len(h) == 64
    assert prev["before"][0]["amount_micros"] == 50_000_000
    assert state.budget == 50_000_000  # preview changed nothing


def test_execute_with_matching_hash_one_batch_partial_failure_off_and_undo(ctx, tmp_path, state):
    path = plan_file(tmp_path, [BUDGET_OP, STATUS_OP])
    h = M.preview(ctx, path, out=lambda s: None)
    ctx.ga.mutate_calls.clear()

    real_mutate = ctx.ga.mutate

    def mutate(**kw):
        resp = real_mutate(**kw)
        state.budget, state.campaign_status = 60_000_000, "PAUSED"  # the account applies the change
        return resp

    ctx.ga.mutate = mutate
    out = []
    ok = M.execute(ctx, path, h, out=out.append)
    assert ok
    assert len(ctx.ga.mutate_calls) == 1
    call = ctx.ga.mutate_calls[0]
    assert call["partial_failure"] is False and call["validate_only"] is False and call["n"] == 2
    assert "verified" in "\n".join(out)
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert {"kind": "campaign_budget_amount", "campaign_id": "11", "amount": 50.0} in undo["operations"]
    assert {"kind": "campaign_status", "campaign_id": "11", "status": "ENABLED"} in undo["operations"]


def test_execute_refuses_on_drift(ctx, tmp_path, state):
    path = plan_file(tmp_path, [BUDGET_OP])
    h = M.preview(ctx, path, out=lambda s: None)
    state.budget = 55_000_000  # someone changed the budget after the preview
    with pytest.raises(C.RefusedError) as e:
        M.execute(ctx, path, h, out=lambda s: None)
    assert "operation 1" in str(e.value)
    assert [c for c in ctx.ga.mutate_calls if not c["validate_only"]] == []


def test_execute_refuses_edited_plan(ctx, tmp_path):
    path = plan_file(tmp_path, [BUDGET_OP])
    h = M.preview(ctx, path, out=lambda s: None)
    edited = dict(BUDGET_OP, amount=600)
    plan_file(tmp_path, [edited])
    with pytest.raises(C.RefusedError) as e:
        M.execute(ctx, path, h, out=lambda s: None)
    assert "edited" in str(e.value)


def test_execute_requires_hash(ctx, tmp_path):
    path = plan_file(tmp_path, [BUDGET_OP])
    with pytest.raises(C.RefusedError):
        M.execute(ctx, path, None, out=lambda s: None)


def test_shared_budget_is_refused(ctx, tmp_path, state):
    state.shared_budget = True
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, plan_file(tmp_path, [BUDGET_OP]), out=lambda s: None)
    assert "shared" in str(e.value)


def test_creates_must_be_paused(ctx, tmp_path):
    op = {"kind": "keyword_add", "ad_group_id": "5", "text": "oat bars", "match_type": "EXACT", "status": "ENABLED"}
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, plan_file(tmp_path, [op]), out=lambda s: None)
    assert "PAUSED" in str(e.value)


def test_keyword_add_builds_paused_create(ctx, tmp_path):
    op = {"kind": "keyword_add", "ad_group_id": "5", "text": "oat bars", "match_type": "EXACT", "cpc_bid": 0.5}
    M.preview(ctx, plan_file(tmp_path, [op]), out=lambda s: None)
    built = ctx.ga.mutate_calls[0]["ops"][0].ad_group_criterion_operation.create
    assert built.status.name == "PAUSED"
    assert built.keyword.text == "oat bars" and built.cpc_bid_micros == 500_000


def test_operation_limit_25(ctx, tmp_path):
    ops = [dict(STATUS_OP) for _ in range(26)]
    with pytest.raises(C.RefusedError) as e:
        M.preview(ctx, plan_file(tmp_path, ops), out=lambda s: None)
    assert "25" in str(e.value)
    ok = [dict(STATUS_OP) for _ in range(25)]
    M.validate_plan({"operations": ok})  # exactly 25 is fine


def test_unsupported_kind_and_other_customer_refused(ctx, tmp_path):
    with pytest.raises(C.RefusedError):
        M.validate_plan({"operations": [{"kind": "campaign_remove", "campaign_id": "1"}]})
    with pytest.raises(C.RefusedError):
        M.validate_plan({"customer_id": "999-999-9999", "operations": [STATUS_OP]}, CID)


def test_remove_status_not_allowed():
    with pytest.raises(C.RefusedError):
        M.validate_plan({"operations": [{"kind": "campaign_status", "campaign_id": "1", "status": "REMOVED"}]})


# ------------------------------------------------------------------ editor-csv
def rsa(**kw):
    base = {"campaign": "C", "ad_group": "G", "final_url": "https://example.com",
            "headlines": ["One", "Two", "Three"], "descriptions": ["Desc one", "Desc two"]}
    base.update(kw)
    return base


def test_rsa_length_validation_lists_each_problem():
    data = {"rsa_ads": [rsa(headlines=["x" * 31, "b", "c"], descriptions=["d" * 91, "ok"]),
                        rsa(headlines=["a"] * 16)]}
    sections, errors = E.convert(data)
    assert not sections["rsa_ads"]
    joined = "\n".join(errors)
    assert "rsa_ads[1]: headline 1 is 31 characters" in joined
    assert "rsa_ads[1]: description 1 is 91 characters" in joined
    assert "rsa_ads[2]" in joined and "16" in joined


def test_rsa_valid_max_sizes_ok():
    heads = [f"Headline number {i:02d}" for i in range(15)]
    descs = [("d" * 90)[:89] + str(i) for i in range(4)]
    sections, errors = E.convert({"rsa_ads": [rsa(headlines=heads, descriptions=descs)]})
    assert errors == []
    row = sections["rsa_ads"][0]
    assert row["Headline 15"] == heads[14] and row["Description 4"] == descs[3] and row["Status"] == "Paused"


def test_editor_csv_headers_and_negative_criterion_types():
    data = {"keywords": [{"campaign": "C", "ad_group": "G", "text": "oat bars", "match_type": "EXACT"}],
            "negatives": [{"campaign": "C", "ad_group": "G", "text": "jobs", "match_type": "PHRASE"},
                          {"campaign": "C", "text": "free", "match_type": "EXACT"}],
            "rsa_ads": [rsa()]}
    sections, errors = E.convert(data)
    assert errors == []
    kw = E.to_csv("keywords", sections["keywords"]).splitlines()
    assert kw[0] == "Campaign,Ad Group,Keyword,Criterion Type,Status,Max CPC,Final URL"
    assert kw[1].startswith("C,G,oat bars,Exact,Paused")
    ng = E.to_csv("negatives", sections["negatives"]).splitlines()
    assert ng[0] == "Campaign,Ad Group,Keyword,Criterion Type"
    assert ng[1] == "C,G,jobs,Negative Phrase" and ng[2] == "C,,free,Campaign Negative Exact"
    ad = E.to_csv("rsa_ads", sections["rsa_ads"]).splitlines()[0].split(",")
    assert ad[:7] == ["Campaign", "Ad Group", "Ad type", "Status", "Final URL", "Path 1", "Path 2"]
    assert ad[7] == "Headline 1" and ad[21] == "Headline 15" and ad[-1] == "Description 4"


def test_editor_rejects_enabled_and_bad_match_per_row():
    data = {"keywords": [{"campaign": "C", "ad_group": "G", "text": "a", "match_type": "EXACT", "status": "Enabled"},
                         {"campaign": "C", "ad_group": "", "text": "b", "match_type": "LOOSE"}]}
    _, errors = E.convert(data)
    assert any(e.startswith("keywords[1]") and "Paused" in e for e in errors)
    assert any(e.startswith("keywords[2]") and "ad_group" in e for e in errors)
    assert any(e.startswith("keywords[2]") and "match_type" in e for e in errors)


# ------------------------------------------------------------------ auth route
SA_ENV = {"GREESPI_ADS_SERVICE_ACCOUNT_JSON": SA_JSON, "GREESPI_ADS_DEVELOPER_TOKEN": "dev-token-FAKE",
          "GOOGLE_ADS_CUSTOMER_ID": "123-456-7890"}


def test_route_service_account_wins_when_present():
    assert C.pick_route({**FAKE_ENV, **SA_ENV}) == "service_account"  # even with OAuth names set
    assert C.pick_route(FAKE_ENV) == "oauth"
    cfg, cid, route, sa = C.build_config(SA_ENV)  # SA route needs no OAuth names
    assert route == "service_account" and sa == SA_JSON and "refresh_token" not in cfg


def test_sa_route_missing_names_and_bad_json():
    with pytest.raises(C.ConfigError) as e:
        C.build_config({"GREESPI_ADS_SERVICE_ACCOUNT_JSON": SA_JSON})
    assert "GREESPI_ADS_DEVELOPER_TOKEN" in str(e.value)
    with pytest.raises(C.ConfigError) as e:
        C.build_config({**SA_ENV, "GREESPI_ADS_SERVICE_ACCOUNT_JSON": "/path/to/key.json"})
    assert "key.json" not in str(e.value)


def test_sa_temp_file_is_0600_passed_and_deleted(monkeypatch):
    import os
    import stat
    import google.ads.googleads.client as gclient
    seen = {}

    def fake_load(cfg):
        path = cfg["json_key_file_path"]
        seen["path"] = path
        seen["mode"] = stat.S_IMODE(os.stat(path).st_mode)
        seen["content"] = open(path).read()
        return object()

    monkeypatch.setattr(gclient.GoogleAdsClient, "load_from_dict", staticmethod(fake_load))
    C.make_client(dict(SA_ENV))
    assert seen["mode"] == 0o600 and seen["content"] == SA_JSON
    assert not os.path.exists(seen["path"])


def test_sa_temp_file_deleted_even_when_client_fails(monkeypatch):
    import os
    import google.ads.googleads.client as gclient
    seen = {}

    def boom(cfg):
        seen["path"] = cfg["json_key_file_path"]
        raise RuntimeError("load failed")

    monkeypatch.setattr(gclient.GoogleAdsClient, "load_from_dict", staticmethod(boom))
    with pytest.raises(RuntimeError):
        C.make_client(dict(SA_ENV))
    assert not os.path.exists(seen["path"])


def test_oauth_route_uses_no_key_file(monkeypatch):
    import google.ads.googleads.client as gclient
    seen = {}
    monkeypatch.setattr(gclient.GoogleAdsClient, "load_from_dict",
                        staticmethod(lambda cfg: seen.update(cfg) or object()))
    C.make_client(dict(FAKE_ENV))
    assert "json_key_file_path" not in seen and seen["refresh_token"] == "refresh-FAKE"


def test_explorer_access_error_maps_to_basic_access():
    msg = C.explain_error(Exception("DEVELOPER_TOKEN_NOT_APPROVED: not allowed for use with Explorer access"))
    assert "Basic access" in msg


def test_action_not_permitted_is_explained():
    import gads_common as C
    msg = C.explain_error(Exception("authorization_error: ACTION_NOT_PERMITTED"))
    assert msg.startswith("ACTION_NOT_PERMITTED") and "Standard" in msg


def test_company_login_customer_id_is_ignored():
    # GR-26M-159: the company-wide GOOGLE_ADS_LOGIN_CUSTOMER_ID is present in every run;
    # it must not switch the direct service-account route to manager access.
    cfg, *_ = C.build_config({**FAKE_ENV, "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "999-888-7777"})
    assert "login_customer_id" not in cfg
