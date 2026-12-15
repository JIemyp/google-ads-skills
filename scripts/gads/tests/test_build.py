"""New write kinds (owner decision 15.12): campaign build with temp resource names in one atomic request,
ad groups, responsive search ads, bidding, renames, conversion goals, audiences, and the owner-only enable plan.
Offline: the real SDK builds every MutateOperation, a fake GoogleAdsService answers the GAQL."""
import json

import pytest

import gads_common as C
import gads_mutate as M
from conftest import CID, PERIOD, State


class World(State):
    """State plus the rows the new kinds read. Values are plain strings, as `plain()` turns SDK enums into names."""

    def __init__(self):
        super().__init__()
        self.taken_names = set()          # campaign / ad group / budget names that already exist
        self.bidding = {"campaign.bidding_strategy_type": "TARGET_SPEND",
                        "campaign.target_spend.cpc_bid_ceiling_micros": 2_000_000}
        self.portfolio = ""
        self.restrictions = [{"targeting_dimension": "AGE_RANGE", "bid_only": True}]
        self.audiences = []               # user list resource names on ad group 5
        self.primary = True
        self.biddable = True
        self.goal_level = "CUSTOMER"
        self.audience_crit = {"type": "USER_LIST", "status": "PAUSED"}
        self.created = {}                 # resource name -> row returned by read-back
        self.criteria_counts = {"LOCATION": 0, "LANGUAGE": 0}

    def respond(self, q):
        if "resource_name = '" in q:
            rn = q.split("resource_name = '")[1].split("'")[0]
            return [self.created[rn]] if rn in self.created else []
        if "FROM campaign_criterion" in q and "IN (LOCATION, LANGUAGE)" in q:
            return ([{"campaign_criterion.type": "LOCATION", "campaign_criterion.negative": False}]
                    * self.criteria_counts["LOCATION"]
                    + [{"campaign_criterion.type": "LANGUAGE", "campaign_criterion.negative": False}]
                    * self.criteria_counts["LANGUAGE"])
        for f in ("campaign.name = '", "campaign_budget.name = '", "ad_group.name = '"):
            if f in q:
                name = q.split(f)[1].split("'")[0]
                res = f.split(".")[0]
                return [{f"{res}.id": 99}] if name in self.taken_names else []
        if "bidding_strategy_type" in q:
            return [{"campaign.id": 11, "campaign.name": "Search - Brand", "campaign.status": "PAUSED",
                     "campaign.bidding_strategy": self.portfolio,
                     "campaign.target_spend.cpc_bid_ceiling_micros": 0,
                     "campaign.maximize_conversions.target_cpa_micros": 0,
                     "campaign.maximize_conversion_value.target_roas": 0.0,
                     "campaign.target_cpa.target_cpa_micros": 0, "campaign.target_roas.target_roas": 0.0,
                     **self.bidding}]
        if "targeting_setting" in q:
            ent = "campaign" if "FROM campaign" in q else "ad_group"
            return [{f"{ent}.id": 11, f"{ent}.name": "X", f"{ent}.targeting_setting.target_restrictions": self.restrictions}]
        if "type = USER_LIST" in q:
            return [{"ad_group_criterion.criterion_id": 1, "ad_group_criterion.user_list.user_list": a}
                    for a in self.audiences]
        if "ad_group_criterion.type, ad_group_criterion.status" in q:
            return [{"ad_group.id": 5, "campaign.id": 11, "ad_group_criterion.criterion_id": 31,
                     "ad_group_criterion.type": self.audience_crit["type"],
                     "ad_group_criterion.status": self.audience_crit["status"]}]
        if "FROM conversion_action" in q:
            return [{"conversion_action.id": 44, "conversion_action.name": "Purchase", "conversion_action.category":
                     "PURCHASE", "conversion_action.origin": "WEBSITE", "conversion_action.status": "ENABLED",
                     "conversion_action.primary_for_goal": self.primary}]
        if "FROM customer_conversion_goal" in q or "FROM campaign_conversion_goal" in q:
            res = "customer_conversion_goal" if "customer_conversion_goal" in q else "campaign_conversion_goal"
            return [{f"{res}.category": "PURCHASE", f"{res}.origin": "WEBSITE", f"{res}.biddable": self.biddable},
                    {f"{res}.category": "SIGNUP", f"{res}.origin": "WEBSITE", f"{res}.biddable": False}]
        if "FROM conversion_goal_campaign_config" in q:
            return [{"conversion_goal_campaign_config.goal_config_level": self.goal_level, "campaign.name": "Search - Brand"}]
        return super().respond(q)


@pytest.fixture
def world():
    return World()


@pytest.fixture
def wctx(client, world):
    from conftest import FakeGA
    return M.Ctx(client, FakeGA(world.respond), CID, sleep=lambda s: None)


def write(tmp_path, ops, name="plan.json", **extra):
    p = tmp_path / name
    p.write_text(json.dumps({"description": "t", "operations": ops, **extra}))
    return str(p)


def quiet(_):
    pass


CAMP = {"kind": "campaign_create", "ref": "c1", "name": "Search - Spirulina - US", "daily_budget": 20,
        "bidding_strategy": "MAXIMIZE_CLICKS", "cpc_cap": 1.5, "search_partners": False, "display_network": False,
        "locations": [2840], "excluded_locations": ["geoTargetConstants/2630"], "languages": [1000],
        "eu_political_ads": False, "final_url_suffix": "utm_source=google&utm_medium=cpc",
        "start_date": "2027-01-05", "end_date": "2027-03-31"}
AG = {"kind": "ad_group_create", "ref": "g1", "campaign_ref": "c1", "name": "Spirulina tablets", "cpc_bid": 1.2}
KW_REF = {"kind": "keyword_add", "ad_group_ref": "g1", "text": "spirulina tablets", "match_type": "PHRASE"}
NEG_REF = {"kind": "negative_keyword_add", "level": "campaign", "campaign_ref": "c1", "text": "free",
           "match_type": "BROAD"}
RSA = {"kind": "rsa_create", "ad_group_ref": "g1", "final_url": "https://greespi.com/spirulina",
       "headlines": ["Organic Spirulina", {"text": "Spirulina Tablets", "pin": "HEADLINE_1"}, "Free Shipping"],
       "descriptions": ["Clean spirulina, lab tested.", "Order today."], "path1": "spirulina", "path2": "tablets"}
AUD_REF = {"kind": "audience_add", "level": "ad_group", "ad_group_ref": "g1", "audience_type": "user_list",
           "audience_id": "777"}
BUILD = [CAMP, AG, KW_REF, NEG_REF, RSA, AUD_REF]


def ops_of(call):
    return [(type(mo).pb(mo).WhichOneof("operation"), mo) for mo in call["ops"]]


# ------------------------------------------------------------------ campaign build: preview
def test_build_preview_one_atomic_validate_only_with_linked_temp_names(wctx, tmp_path, world):
    out = []
    h = M.preview(wctx, write(tmp_path, BUILD, plan_kind="campaign_build"), out=out.append)
    assert len(wctx.ga.mutate_calls) == 1
    call = wctx.ga.mutate_calls[0]
    assert call["validate_only"] is True and call["partial_failure"] is False
    kinds = [k for k, _ in ops_of(call)]
    # budget, campaign, 1 location + 1 excluded location, 1 language, ad group, keyword, negative, ad, audience
    assert kinds == ["campaign_budget_operation", "campaign_operation", "campaign_criterion_operation",
                     "campaign_criterion_operation", "campaign_criterion_operation", "ad_group_operation",
                     "ad_group_criterion_operation", "campaign_criterion_operation", "ad_group_ad_operation",
                     "ad_group_criterion_operation"]
    mos = [mo for _, mo in ops_of(call)]
    budget, camp = mos[0].campaign_budget_operation.create, mos[1].campaign_operation.create
    assert budget.resource_name == f"customers/{CID}/campaignBudgets/-1" and budget.amount_micros == 20_000_000
    assert budget.explicitly_shared is False
    assert camp.resource_name == f"customers/{CID}/campaigns/-2" and camp.campaign_budget == budget.resource_name
    assert camp.status.name == "PAUSED" and camp.advertising_channel_type.name == "SEARCH"
    assert camp.target_spend.cpc_bid_ceiling_micros == 1_500_000
    ns = camp.network_settings
    assert ns.target_google_search and not ns.target_search_network and not ns.target_content_network
    assert camp.geo_target_type_setting.positive_geo_target_type.name == "PRESENCE"
    assert camp.contains_eu_political_advertising.name == "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"
    assert camp.final_url_suffix == "utm_source=google&utm_medium=cpc"
    assert camp.start_date_time == "2027-01-05 00:00:00" and camp.end_date_time == "2027-03-31 23:59:59"
    loc, excl, lang = (mos[i].campaign_criterion_operation.create for i in (2, 3, 4))
    assert loc.campaign == camp.resource_name and loc.location.geo_target_constant == "geoTargetConstants/2840"
    assert excl.negative is True and excl.location.geo_target_constant == "geoTargetConstants/2630"
    assert lang.language.language_constant == "languageConstants/1000"
    ag = mos[5].ad_group_operation.create
    assert ag.resource_name == f"customers/{CID}/adGroups/-3" and ag.campaign == camp.resource_name
    assert ag.status.name == "PAUSED" and ag.type_.name == "SEARCH_STANDARD" and ag.cpc_bid_micros == 1_200_000
    kw = mos[6].ad_group_criterion_operation.create
    assert kw.ad_group == ag.resource_name and kw.status.name == "PAUSED" and kw.keyword.text == "spirulina tablets"
    neg = mos[7].campaign_criterion_operation.create
    assert neg.campaign == camp.resource_name and neg.negative and neg.keyword.text == "free"
    ad = mos[8].ad_group_ad_operation.create
    assert ad.ad_group == ag.resource_name and ad.status.name == "PAUSED"
    assert [t.text for t in ad.ad.responsive_search_ad.headlines][:2] == ["Organic Spirulina", "Spirulina Tablets"]
    assert ad.ad.responsive_search_ad.headlines[1].pinned_field.name == "HEADLINE_1"
    assert ad.ad.final_urls == ["https://greespi.com/spirulina"] and ad.ad.responsive_search_ad.path2 == "tablets"
    aud = mos[9].ad_group_criterion_operation.create
    assert aud.user_list.user_list == f"customers/{CID}/userLists/777" and aud.status.name == "PAUSED"
    text = "\n".join(out)
    assert "CAMPAIGN BUILD PLAN" in text and "1 ad groups" in text and "10 API operations in ONE atomic request" in text
    assert f"up to {M.BUILD_MAX_OPS}" in text and "PAUSED and spends nothing" in text
    assert "608.00 USD a month" in text  # 20 x 30.4
    assert "Maximize clicks, CPC cap 1.50" in text and "EU political ads: no" in text
    assert "new ad group (ref g1)" in text
    prev = json.loads((tmp_path / "plan.preview.json").read_text())
    assert prev["planHash"] == h and prev["planKind"] == "campaign_build" and prev["apiOperations"] == 10


def test_build_execute_one_request_and_read_back_by_returned_names(wctx, tmp_path, world):
    path = write(tmp_path, BUILD, plan_kind="campaign_build")
    h = M.preview(wctx, path, out=quiet)
    names = [f"customers/{CID}/campaignBudgets/501", f"customers/{CID}/campaigns/601"] + \
            [f"customers/{CID}/campaignCriteria/601~{n}" for n in (1, 2, 3)] + \
            [f"customers/{CID}/adGroups/701", f"customers/{CID}/adGroupCriteria/701~801",
             f"customers/{CID}/campaignCriteria/601~900", f"customers/{CID}/adGroupAds/701~901",
             f"customers/{CID}/adGroupCriteria/701~802"]
    wctx.ga.resources = names

    def applied(ops):
        world.criteria_counts = {"LOCATION": 2, "LANGUAGE": 1}
        world.created.update({
            names[1]: {"campaign.id": 601, "campaign.name": CAMP["name"], "campaign.status": "PAUSED",
                       "campaign.advertising_channel_type": "SEARCH", "campaign.bidding_strategy_type": "TARGET_SPEND",
                       "campaign.bidding_strategy": "", "campaign.target_spend.cpc_bid_ceiling_micros": 1_500_000,
                       "campaign.maximize_conversions.target_cpa_micros": 0,
                       "campaign.maximize_conversion_value.target_roas": 0.0,
                       "campaign.target_cpa.target_cpa_micros": 0, "campaign.target_roas.target_roas": 0.0,
                       "campaign.network_settings.target_google_search": True,
                       "campaign.network_settings.target_search_network": False,
                       "campaign.network_settings.target_content_network": False,
                       "campaign.geo_target_type_setting.positive_geo_target_type": "PRESENCE",
                       "campaign.contains_eu_political_advertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
                       "campaign.final_url_suffix": CAMP["final_url_suffix"], "campaign.start_date_time": "",
                       "campaign.end_date_time": "", "campaign_budget.amount_micros": 20_000_000,
                       "campaign_budget.explicitly_shared": False},
            names[5]: {"ad_group.name": AG["name"], "ad_group.status": "PAUSED", "ad_group.type": "SEARCH_STANDARD",
                       "ad_group.cpc_bid_micros": 1_200_000},
            names[6]: {"ad_group_criterion.criterion_id": 801, "ad_group_criterion.keyword.text": "spirulina tablets",
                       "ad_group_criterion.status": "PAUSED", "ad_group_criterion.cpc_bid_micros": 0},
            names[7]: {"campaign_criterion.criterion_id": 900, "campaign_criterion.keyword.text": "free"},
            names[8]: {"ad_group_ad.status": "PAUSED", "ad_group_ad.ad.type": "RESPONSIVE_SEARCH_AD",
                       "ad_group_ad.ad.final_urls": [RSA["final_url"]],
                       "ad_group_ad.policy_summary.approval_status": "UNKNOWN"},
            names[9]: {"ad_group_criterion.criterion_id": 802, "ad_group_criterion.status": "PAUSED"},
        })

    wctx.ga.on_mutate = applied
    out = []
    assert M.execute(wctx, path, h, out=out.append) is True
    real = [c for c in wctx.ga.mutate_calls if not c["validate_only"]]
    assert len(real) == 1 and real[0]["n"] == 10 and real[0]["partial_failure"] is False
    text = "\n".join(out)
    assert text.count("verified") == 6 and "MISMATCH" not in text
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["state"] == "applied" and undo["operations"] == []
    assert set(undo["created_resources"]) == set(names)
    assert any("never removes" in m for m in undo["manual_steps"])


def test_build_read_back_mismatch_is_reported(wctx, tmp_path, world):
    path = write(tmp_path, [CAMP], plan_kind="campaign_build")
    h = M.preview(wctx, path, out=quiet)
    wctx.ga.resources = ["", f"customers/{CID}/campaigns/601"]  # Google created it, but read-back finds nothing
    out = []
    assert M.execute(wctx, path, h, out=out.append) is False
    assert "MISMATCH" in "\n".join(out) and "MISSING" in "\n".join(out)


# ------------------------------------------------------------------ campaign build: bounds and refusals
def test_build_plan_shape_is_enforced():
    with pytest.raises(C.PlanError, match="campaign_build"):
        M.validate_plan({"operations": [CAMP]})
    with pytest.raises(C.PlanError, match="exactly one campaign_create"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [AG]})
    with pytest.raises(C.PlanError, match="exactly one campaign_create"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, dict(CAMP, ref="c2", name="Other")]})
    existing = {"kind": "campaign_status", "campaign_id": "11", "status": "PAUSED"}
    with pytest.raises(C.PlanError, match="only the new campaign's tree"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, existing]})
    with pytest.raises(C.PlanError, match="only the new campaign's tree"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, dict(AG, campaign_ref=None,
                                                                                   campaign_id="11")]})
    with pytest.raises(C.PlanError, match="plan_kind must be one of"):
        M.validate_plan({"plan_kind": "everything", "operations": [CAMP]})


def test_build_limit_is_200_and_plain_limit_stays_25():
    kws = [dict(KW_REF, text=f"spirulina {i}") for i in range(198)]
    M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, AG] + kws})  # exactly 200
    with pytest.raises(C.PlanError, match="limit for one campaign tree is 200"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, AG] + kws + [dict(KW_REF, text="x")]})
    with pytest.raises(C.PlanError, match="the limit is 25"):
        M.validate_plan({"operations": [dict(AG, campaign_ref=None, campaign_id="11")] + [
            dict(KW_REF, text=f"k {i}") for i in range(25)]})


def test_refs_must_be_defined_earlier_unique_and_of_the_right_entity():
    with pytest.raises(C.PlanError, match="not a ad group created earlier"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, KW_REF, AG]})
    with pytest.raises(C.PlanError, match="defined twice"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, AG, dict(AG, name="Other")]})
    with pytest.raises(C.PlanError, match="not a ad group created earlier"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, AG, dict(KW_REF, ad_group_ref="c1")]})
    with pytest.raises(C.PlanError, match="repeats under the same new parent"):
        M.validate_plan({"plan_kind": "campaign_build",
                         "operations": [CAMP, AG, KW_REF, dict(KW_REF, text="Spirulina  TABLETS")]})
    with pytest.raises(C.PlanError, match="exactly one of 'ad_group_id'"):
        M.validate_plan({"operations": [dict(KW_REF, ad_group_id="5")]})


@pytest.mark.parametrize("op", [dict(CAMP, status="ENABLED"), dict(AG, status="ENABLED"),
                                dict(RSA, status="ENABLED"), dict(AUD_REF, status="ENABLED")])
def test_every_create_is_paused_only(op):
    parents = {"campaign_create": [], "ad_group_create": [CAMP]}.get(op["kind"], [CAMP, AG])
    with pytest.raises(C.PlanError, match="PAUSED"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": parents + [op]})


@pytest.mark.parametrize("change,needle", [
    ({"search_partners": None}, "search_partners"), ({"eu_political_ads": "no"}, "eu_political_ads"),
    ({"locations": []}, "locations"), ({"languages": ["en"]}, "languages"),
    ({"excluded_locations": [2840]}, "both targeted and excluded"), ({"final_url_suffix": "?utm=1"}, "suffix"),
    ({"start_date": "2027-02-30"}, "real date"), ({"end_date": "2026-12-31"}, "before start_date"),
    ({"bidding_strategy": "TARGET_CPA", "cpc_cap": None}, "needs 'target_cpa'"), ({"target_roas": 3}, "does not belong"),
    ({"daily_budget": 0}, "daily_budget"), ({"name": " lead"}, "spaces"), ({"location_targeting": "INTEREST"}, "location_targeting"),
])
def test_campaign_create_validation(change, needle):
    op = {k: v for k, v in {**CAMP, **change}.items() if v is not None}
    with pytest.raises(C.PlanError, match=needle):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [op]})


def test_existing_names_are_refused_before_any_write(wctx, tmp_path, world):
    world.taken_names = {CAMP["name"]}
    with pytest.raises(C.RefusedError, match="already exists"):
        M.preview(wctx, write(tmp_path, [CAMP], plan_kind="campaign_build"), out=quiet)
    world.taken_names = {"Search - Spirulina - US budget"}
    with pytest.raises(C.RefusedError, match="budget named"):
        M.preview(wctx, write(tmp_path, [CAMP], plan_kind="campaign_build"), out=quiet)
    assert wctx.ga.mutate_calls == []


def test_ad_group_and_rsa_into_existing_campaign_in_a_changes_plan(wctx, tmp_path, world):
    ag = dict(AG, campaign_ref=None, campaign_id="11")
    ag = {k: v for k, v in ag.items() if v is not None}
    out = []
    M.preview(wctx, write(tmp_path, [ag, KW_REF, RSA]), out=out.append)
    mos = [mo for _, mo in ops_of(wctx.ga.mutate_calls[0])]
    assert mos[0].ad_group_operation.create.campaign == f"customers/{CID}/campaigns/11"
    assert mos[1].ad_group_criterion_operation.create.ad_group == f"customers/{CID}/adGroups/-1"
    assert "campaign 11 Search - Brand" in "\n".join(out)
    world.taken_names = {AG["name"]}
    with pytest.raises(C.RefusedError, match="already exists in campaign 11"):
        M.preview(wctx, write(tmp_path, [ag], "p2.json"), out=quiet)


@pytest.mark.parametrize("change,needle", [
    ({"headlines": ["a", "b"]}, "3 to 15"), ({"headlines": ["x" * 31, "b", "c"]}, "31 characters"),
    ({"descriptions": ["only one"]}, "2 to 4"), ({"headlines": ["a", "A", "c"]}, "repeats"),
    ({"headlines": [{"text": "a", "pin": "HEADLINE_4"}, "b", "c"]}, "pin"), ({"path1": "x" * 16}, "path1"),
    ({"final_url": "greespi.com"}, "final_url"), ({"path1": None}, "'path2' needs 'path1'"),
])
def test_rsa_validation(change, needle):
    op = {k: v for k, v in {**RSA, "ad_group_ref": None, "ad_group_id": "5", **change}.items() if v is not None}
    with pytest.raises(C.PlanError, match=needle):
        M.validate_plan({"operations": [op]})


# ------------------------------------------------------------------ bidding
@pytest.mark.parametrize("fields,oneof,mask,value", [
    ({"bidding_strategy": "MAXIMIZE_CLICKS", "cpc_cap": 0.8}, "target_spend", "target_spend.cpc_bid_ceiling_micros",
     ("cpc_bid_ceiling_micros", 800_000)),
    ({"bidding_strategy": "MAXIMIZE_CLICKS"}, "target_spend", "target_spend.cpc_bid_ceiling_micros", None),
    ({"bidding_strategy": "MAXIMIZE_CONVERSIONS"}, "maximize_conversions", "maximize_conversions.target_cpa_micros", None),
    ({"bidding_strategy": "TARGET_CPA", "target_cpa": 25}, "maximize_conversions",
     "maximize_conversions.target_cpa_micros", ("target_cpa_micros", 25_000_000)),
    ({"bidding_strategy": "TARGET_ROAS", "target_roas": 3.5}, "maximize_conversion_value",
     "maximize_conversion_value.target_roas", ("target_roas", 3.5)),
    ({"bidding_strategy": "MAXIMIZE_CONVERSION_VALUE"}, "maximize_conversion_value",
     "maximize_conversion_value.target_roas", None),
    ({"bidding_strategy": "MANUAL_CPC"}, "manual_cpc", "manual_cpc.enhanced_cpc_enabled", None),
])
def test_campaign_bidding_sets_one_strategy_with_explicit_mask(wctx, tmp_path, fields, oneof, mask, value):
    op = {"kind": "campaign_bidding", "campaign_id": "11", **fields}
    M.preview(wctx, write(tmp_path, [op]), out=quiet)
    mo = wctx.ga.mutate_calls[0]["ops"][0]
    upd = mo.campaign_operation.update
    assert type(upd).pb(upd).WhichOneof("campaign_bidding_strategy") == oneof
    assert list(mo.campaign_operation.update_mask.paths) == [mask]
    assert upd.resource_name == f"customers/{CID}/campaigns/11"
    sub = type(upd).pb(upd)
    if value:
        assert getattr(getattr(sub, oneof), value[0]) == value[1]
    if oneof == "target_spend" and not value:
        assert not sub.target_spend.HasField("cpc_bid_ceiling_micros")  # no cap = cleared, never an explicit 0


def test_campaign_bidding_preview_undo_learning_note_and_portfolio_refusal(wctx, tmp_path, world):
    op = {"kind": "campaign_bidding", "campaign_id": "11", "bidding_strategy": "TARGET_CPA", "target_cpa": 30}
    out = []
    M.preview(wctx, write(tmp_path, [op]), out=out.append)
    text = "\n".join(out)
    assert "Maximize clicks, CPC cap 2.00" in text and "Maximize conversions with target CPA 30.00" in text
    assert "restart learning" in text
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    undo = M.undo_plan({"operations": [op]}, before)
    assert undo["operations"] == [{"kind": "campaign_bidding", "campaign_id": "11",
                                   "bidding_strategy": "MAXIMIZE_CLICKS", "cpc_cap": 2.0}]
    M.validate_plan(undo)  # the undo is itself a valid plan
    world.portfolio = f"customers/{CID}/biddingStrategies/5"
    with pytest.raises(C.RefusedError, match="portfolio"):
        M.preview(wctx, write(tmp_path, [op], "p2.json"), out=quiet)


def test_read_bidding_normalizes_both_target_forms():
    assert M.read_bidding({"campaign.bidding_strategy_type": "MAXIMIZE_CONVERSIONS",
                           "campaign.maximize_conversions.target_cpa_micros": 25_000_000}) == \
        M.read_bidding({"campaign.bidding_strategy_type": "TARGET_CPA",
                        "campaign.target_cpa.target_cpa_micros": 25_000_000}) == \
        M.want_bidding({"bidding_strategy": "TARGET_CPA", "target_cpa": 25})
    assert M.read_bidding({"campaign.bidding_strategy_type": "TARGET_IMPRESSION_SHARE"})["unsupported"]


# ------------------------------------------------------------------ enable plan (owner-only)
ENABLE_CAMP = {"kind": "campaign_status", "campaign_id": "11", "status": "ENABLED"}


@pytest.mark.parametrize("op", [ENABLE_CAMP, {"kind": "ad_group_status", "ad_group_id": "5", "status": "ENABLED"},
                                {"kind": "keyword_status", "ad_group_id": "5", "criterion_id": "1", "status": "ENABLED"},
                                {"kind": "ad_status", "ad_group_id": "5", "ad_id": "77", "status": "ENABLED"},
                                {"kind": "audience_status", "ad_group_id": "5", "criterion_id": "31", "status": "ENABLED"}])
def test_enabled_is_refused_outside_an_enable_plan(op):
    for pk in (None, "changes", "campaign_build"):
        plan = {"operations": [op]} if pk is None else {"plan_kind": pk, "operations": [op]}
        with pytest.raises(C.PlanError, match="owner-only|campaign_create"):
            M.validate_plan(plan)
    M.validate_plan({"plan_kind": "enable", "operations": [op]})


def test_enable_plan_is_never_mixed():
    for other in ({"kind": "campaign_status", "campaign_id": "11", "status": "PAUSED"},
                  {"kind": "campaign_budget_amount", "campaign_id": "11", "amount": 60}, CAMP):
        with pytest.raises(C.PlanError, match="only status ENABLED"):
            M.validate_plan({"plan_kind": "enable", "operations": [ENABLE_CAMP, other]})


def test_enable_plan_preview_states_monthly_maximum_and_owner_command(wctx, tmp_path, world):
    out = []
    h = M.preview(wctx, write(tmp_path, [ENABLE_CAMP], plan_kind="enable"), out=out.append)
    text = "\n".join(out)
    assert "ENABLE PLAN" in text and "owner's explicit command" in text
    assert "Max monthly spend unlocked by the enables in this plan: 1520.00 USD" in text
    assert f"planHash: {h}" in text
    # same operation, other plan kind -> different hash: an approval of one is not an approval of the other
    assert M.plan_hash(CID, {"plan_kind": "enable", "operations": [ENABLE_CAMP]}, []) != \
        M.plan_hash(CID, {"operations": [ENABLE_CAMP]}, [])


def test_enable_plan_refused_when_the_maximum_cannot_be_stated(wctx, tmp_path, world):
    world.period = PERIOD.CUSTOM_PERIOD
    with pytest.raises(C.RefusedError, match="monthly maximum cannot be stated"):
        M.preview(wctx, write(tmp_path, [ENABLE_CAMP], plan_kind="enable"), out=quiet)
    assert wctx.ga.mutate_calls == []


def test_audience_status_only_for_audience_criteria(wctx, tmp_path, world):
    op = {"kind": "audience_status", "ad_group_id": "5", "criterion_id": "31", "status": "ENABLED"}
    out = []
    M.preview(wctx, write(tmp_path, [op], plan_kind="enable"), out=out.append)
    mo = wctx.ga.mutate_calls[0]["ops"][0]
    assert list(mo.ad_group_criterion_operation.update_mask.paths) == ["status"]
    assert "ENABLE impact" in "\n".join(out)
    world.audience_crit["type"] = "KEYWORD"
    with pytest.raises(C.RefusedError, match="not an audience"):
        M.preview(wctx, write(tmp_path, [op], "p2.json", plan_kind="enable"), out=quiet)


# ------------------------------------------------------------------ rename
def test_rename_mask_undo_and_taken_name(wctx, tmp_path, world):
    op = {"kind": "rename", "entity": "campaign", "campaign_id": "11", "name": "Search - Brand - US"}
    out = []
    M.preview(wctx, write(tmp_path, [op]), out=out.append)
    mo = wctx.ga.mutate_calls[0]["ops"][0]
    assert mo.campaign_operation.update.name == "Search - Brand - US"
    assert list(mo.campaign_operation.update_mask.paths) == ["name"]
    assert "Search - Brand" in "\n".join(out)
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    assert M.undo_plan({"operations": [op]}, before)["operations"][0]["name"] == "Search - Brand"
    ag = {"kind": "rename", "entity": "ad_group", "ad_group_id": "5", "name": "Core 2"}
    M.preview(wctx, write(tmp_path, [ag], "p2.json"), out=quiet)
    assert wctx.ga.mutate_calls[-1]["ops"][0].ad_group_operation.update.resource_name == f"customers/{CID}/adGroups/5"
    world.taken_names = {"Core 2"}
    with pytest.raises(C.RefusedError, match="already used"):
        M.preview(wctx, write(tmp_path, [ag], "p3.json"), out=quiet)
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [dict(op, ad_group_id="5")]})


# ------------------------------------------------------------------ conversion goals
def test_conversion_action_primary_false_is_sent_not_dropped(wctx, tmp_path, world):
    op = {"kind": "conversion_action_primary", "conversion_action_id": "44", "primary": False}
    out = []
    M.preview(wctx, write(tmp_path, [op]), out=out.append)
    mo = wctx.ga.mutate_calls[0]["ops"][0]
    assert mo.conversion_action_operation.update.resource_name == f"customers/{CID}/conversionActions/44"
    assert list(mo.conversion_action_operation.update_mask.paths) == ["primary_for_goal"]
    text = "\n".join(out)
    assert "primary" in text and "secondary" in text and "Smart Bidding" in text
    with pytest.raises(C.PlanError, match="true or false"):
        M.validate_plan({"operations": [dict(op, primary="no")]})


def test_account_and_campaign_goal_resources_and_undo(wctx, tmp_path, world):
    acc = {"kind": "account_goal_biddable", "category": "purchase", "origin": "WEBSITE", "biddable": False}
    camp = {"kind": "campaign_goal_biddable", "campaign_id": "11", "category": "PURCHASE", "origin": "WEBSITE",
            "biddable": False}
    lvl = {"kind": "campaign_goal_level", "campaign_id": "11", "level": "CAMPAIGN"}
    M.preview(wctx, write(tmp_path, [acc, camp, lvl]), out=quiet)
    a, c, lv = wctx.ga.mutate_calls[0]["ops"]
    assert a.customer_conversion_goal_operation.update.resource_name == \
        f"customers/{CID}/customerConversionGoals/PURCHASE~WEBSITE"
    assert c.campaign_conversion_goal_operation.update.resource_name == \
        f"customers/{CID}/campaignConversionGoals/11~PURCHASE~WEBSITE"
    assert list(a.customer_conversion_goal_operation.update_mask.paths) == ["biddable"]
    assert lv.conversion_goal_campaign_config_operation.update.goal_config_level.name == "CAMPAIGN"
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    undo = M.undo_plan({"operations": [acc, camp, lvl]}, before)
    assert [o.get("biddable", o.get("level")) for o in undo["operations"]] == [True, True, "CUSTOMER"]
    with pytest.raises(C.PlanError, match="category"):
        M.validate_plan({"operations": [dict(acc, category="SALES")]})
    with pytest.raises(C.RefusedError, match="not found"):
        M.preview(wctx, write(tmp_path, [dict(acc, category="CONTACT")], "p2.json"), out=quiet)


# ------------------------------------------------------------------ audiences
def test_audience_add_existing_ad_group_and_duplicate(wctx, tmp_path, world):
    op = {"kind": "audience_add", "level": "ad_group", "ad_group_id": "5", "audience_type": "user_interest",
          "audience_id": "80432"}
    M.preview(wctx, write(tmp_path, [op]), out=quiet)
    c = wctx.ga.mutate_calls[0]["ops"][0].ad_group_criterion_operation.create
    assert c.user_interest.user_interest_category == f"customers/{CID}/userInterests/80432"
    assert c.status.name == "PAUSED" and c.ad_group == f"customers/{CID}/adGroups/5"
    world.audiences = [f"customers/{CID}/userLists/777"]
    dup = {"kind": "audience_add", "level": "ad_group", "ad_group_id": "5", "audience_type": "user_list",
           "audience_id": "777"}
    with pytest.raises(C.RefusedError, match="already on this ad_group"):
        M.preview(wctx, write(tmp_path, [dup], "p2.json"), out=quiet)


def test_audience_mode_replaces_only_the_audience_dimension(wctx, tmp_path, world):
    op = {"kind": "audience_mode", "level": "campaign", "campaign_id": "11", "mode": "TARGETING"}
    out = []
    M.preview(wctx, write(tmp_path, [op]), out=out.append)
    mo = wctx.ga.mutate_calls[0]["ops"][0]
    rs = [(r.targeting_dimension.name, r.bid_only) for r in mo.campaign_operation.update.targeting_setting.target_restrictions]
    assert rs == [("AGE_RANGE", True), ("AUDIENCE", False)]
    assert list(mo.campaign_operation.update_mask.paths) == ["targeting_setting.target_restrictions"]
    text = "\n".join(out)
    assert "not set" in text and "narrows" in text
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    assert M.undo_plan({"operations": [op]}, before)["manual_steps"]  # was not set: undo is by hand
    world.restrictions = [{"targeting_dimension": "AUDIENCE", "bid_only": False}]
    M.preview(wctx, write(tmp_path, [dict(op, mode="OBSERVATION")], "p2.json"), out=quiet)
    before = json.loads((tmp_path / "p2.preview.json").read_text())["before"]
    assert M.undo_plan({"operations": [dict(op, mode="OBSERVATION")]}, before)["operations"][0]["mode"] == "TARGETING"


def test_build_can_set_audience_mode_at_create(wctx, tmp_path):
    M.preview(wctx, write(tmp_path, [dict(CAMP, audience_mode="OBSERVATION"), dict(AG, audience_mode="TARGETING")],
                          plan_kind="campaign_build"), out=quiet)
    mos = wctx.ga.mutate_calls[0]["ops"]
    camp = mos[1].campaign_operation.create
    ag = mos[5].ad_group_operation.create
    assert [(r.targeting_dimension.name, r.bid_only) for r in camp.targeting_setting.target_restrictions] == [("AUDIENCE", True)]
    assert [(r.targeting_dimension.name, r.bid_only) for r in ag.targeting_setting.target_restrictions] == [("AUDIENCE", False)]


# ------------------------------------------------------------------ old plans still work
def test_old_plan_without_plan_kind_is_a_changes_plan(wctx, tmp_path):
    ops = [{"kind": "campaign_budget_amount", "campaign_id": "11", "amount": 60},
           {"kind": "keyword_add", "ad_group_id": "5", "text": "oat bars", "match_type": "EXACT"}]
    out = []
    M.preview(wctx, write(tmp_path, ops), out=out.append)
    text = "\n".join(out)
    assert "CAMPAIGN BUILD" not in text and "ENABLE PLAN" not in text and "+304.00" in text


def test_sample_build_file_is_a_valid_campaign_build(wctx, tmp_path):
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples",
                        "campaign-build-sample.json")
    plan = M.load_plan(path)
    assert M.plan_kind(plan) == "campaign_build"
    out = []
    M.preview(wctx, write(tmp_path, plan["operations"], plan_kind="campaign_build"), out=out.append)
    assert "CAMPAIGN BUILD PLAN" in "\n".join(out) and wctx.ga.mutate_calls[0]["validate_only"] is True
