"""Ad group final URL suffix (owner 16.12: readable group code in utm_content, suffix at ad group level).
1) ad_group_create carries an optional final_url_suffix (campaign_build and changes plans);
2) ad_group_final_url_suffix changes the suffix of an EXISTING ad group in a `changes` plan.
Offline: the real SDK builds the MutateOperation, a fake GoogleAdsService answers the GAQL."""
import json

import pytest

import gads_common as C
import gads_mutate as M
from conftest import CID, FakeGA
from test_build import AG, CAMP, World

OLD = ("utm_source=google&utm_medium=cpc&utm_campaign=us-brand&utm_id={campaignid}&utm_content={adgroupid}"
       "&utm_term={keyword}&matchtype={matchtype}&device={device}&network={network}")
NEW = ("utm_source=google&utm_medium=cpc&utm_campaign=us-brand&utm_content=brand-official&utm_adgroup={adgroupid}"
       "&utm_id={campaignid}&utm_term={keyword}&matchtype={matchtype}&device={device}&network={network}")
OP = {"kind": "ad_group_final_url_suffix", "ad_group_id": "203521361432", "final_url_suffix": NEW}


def write(tmp_path, ops, name="plan.json", **extra):
    p = tmp_path / name
    p.write_text(json.dumps({"description": "t", "operations": ops, **extra}))
    return str(p)


def quiet(_):
    pass


# ------------------------------------------------------------------ ad_group_final_url_suffix (existing group)
class Group:
    def __init__(self):
        self.found = True
        self.status = "PAUSED"
        self.suffix = OLD
        self.name = "Brand - Official"
        self.cpc = 1_000_000

    def respond(self, q):
        if "FROM customer" in q:
            return [{"customer.currency_code": "UAH"}]
        if "ad_group.final_url_suffix" in q and "FROM ad_group WHERE ad_group.id = 203521361432" in q and self.found:
            return [{"ad_group.id": 203521361432, "ad_group.name": self.name, "ad_group.status": self.status,
                     "ad_group.final_url_suffix": self.suffix, "campaign.id": 24638035331,
                     "campaign.name": "US | Brand"}]
        if "FROM ad_group" in q:
            return []
        raise AssertionError("unexpected query: " + q)

    def apply(self, ops):
        for mo in ops:
            sub = mo.ad_group_operation
            assert list(sub.update_mask.paths) == ["final_url_suffix"]
            self.suffix = sub.update.final_url_suffix


@pytest.fixture
def group():
    return Group()


@pytest.fixture
def gctx(client, group):
    return M.Ctx(client, FakeGA(group.respond), CID, sleep=lambda s: None)


def test_preview_shows_live_before_after_undo_and_runs_validate_only(gctx, tmp_path):
    out = []
    h = M.preview(gctx, write(tmp_path, [OP]), out=out.append)
    text = "\n".join(out)
    assert OLD in text and NEW in text                         # BEFORE read live, AFTER from the plan
    assert "set final URL suffix back to " + OLD in text       # UNDO
    assert "US | Brand" in text and "Brand - Official" in text
    assert "Google validate_only: OK" in text and f"planHash: {h}" in text
    assert "overrides the campaign suffix" in text and "auto-tagging (gclid) is not affected" in text
    calls = gctx.ga.mutate_calls
    assert len(calls) == 1 and calls[0]["validate_only"] is True and calls[0]["partial_failure"] is False
    mo = calls[0]["ops"][0]
    assert type(mo).pb(mo).WhichOneof("operation") == "ad_group_operation"
    upd = mo.ad_group_operation.update
    assert upd.resource_name == f"customers/{CID}/adGroups/203521361432"
    assert upd.final_url_suffix == NEW
    # only the suffix is in the mask: status, bids, name, targeting are not touched
    assert list(mo.ad_group_operation.update_mask.paths) == ["final_url_suffix"]
    assert not upd.status and not upd.name and not upd.cpc_bid_micros
    prev = json.loads((tmp_path / "plan.preview.json").read_text())
    assert prev["before"] == [{"found": True, "name": "Brand - Official", "status": "PAUSED",
                               "campaign": "US | Brand", "final_url_suffix": OLD}]


def test_undo_restores_old_suffix_and_is_itself_a_valid_plan(gctx, tmp_path):
    M.preview(gctx, write(tmp_path, [OP]), out=quiet)
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    undo = M.undo_plan({"operations": [OP]}, before)
    assert undo["operations"] == [{"kind": "ad_group_final_url_suffix", "ad_group_id": "203521361432",
                                   "final_url_suffix": OLD}]
    assert undo["manual_steps"] == []
    M.validate_plan(undo)


def test_empty_before_gives_clearing_undo_and_clear_is_sent(gctx, tmp_path, group):
    group.suffix = ""
    out = []
    M.preview(gctx, write(tmp_path, [OP]), out=out.append)
    assert "(empty)" in "\n".join(out)
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    u = M.undo_plan({"operations": [OP]}, before)["operations"][0]
    assert u["final_url_suffix"] == ""
    M.preview(gctx, write(tmp_path, [u], "clear.json"), out=quiet)
    mo = gctx.ga.mutate_calls[-1]["ops"][0]
    assert list(mo.ad_group_operation.update_mask.paths) == ["final_url_suffix"]
    assert mo.ad_group_operation.update.final_url_suffix == ""


def test_execute_reads_back_suffix_and_status(gctx, tmp_path, group):
    path = write(tmp_path, [OP])
    h = M.preview(gctx, path, out=quiet)
    gctx.ga.on_mutate = group.apply
    gctx.ga.resources = [f"customers/{CID}/adGroups/203521361432"]
    out = []
    assert M.execute(gctx, path, h, out=out.append) is True
    real = [c for c in gctx.ga.mutate_calls if not c["validate_only"]]
    assert len(real) == 1 and real[0]["n"] == 1
    text = "\n".join(out)
    assert "verified" in text and "MISMATCH" not in text and "(status PAUSED)" in text
    assert group.suffix == NEW and group.status == "PAUSED" and group.name == "Brand - Official"
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["state"] == "applied" and undo["operations"][0]["final_url_suffix"] == OLD
    assert undo["created_resources"] == []


def test_execute_flags_mismatch_when_suffix_not_applied_or_status_moved(gctx, tmp_path, group):
    path = write(tmp_path, [OP])
    h = M.preview(gctx, path, out=quiet)
    gctx.ga.on_mutate = lambda ops: None              # Google says OK, but the suffix did not change
    out = []
    assert M.execute(gctx, path, h, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)
    group.suffix = OLD
    path2 = write(tmp_path, [OP], "p2.json")
    h2 = M.preview(gctx, path2, out=quiet)

    def moved(ops):
        group.apply(ops)
        group.status = "ENABLED"
    gctx.ga.on_mutate = moved
    out = []
    assert M.execute(gctx, path2, h2, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)


def test_execute_refused_when_live_suffix_changed_after_preview(gctx, tmp_path, group):
    path = write(tmp_path, [OP])
    h = M.preview(gctx, path, out=quiet)
    group.suffix = "utm_source=other"
    with pytest.raises(C.RefusedError, match="approved hash does not match"):
        M.execute(gctx, path, h, out=quiet)
    assert [c for c in gctx.ga.mutate_calls if not c["validate_only"]] == []


def test_missing_ad_group_is_refused(gctx, tmp_path, group):
    group.found = False
    with pytest.raises(C.RefusedError, match="not found"):
        M.preview(gctx, write(tmp_path, [OP]), out=quiet)
    assert gctx.ga.mutate_calls == []


@pytest.mark.parametrize("bad", ["?utm_source=google", "&utm_source=google", "utm_source=google ads",
                                 "utm_source=google\tx", "utm_source=a\nb", None, 5])
def test_suffix_rules_match_campaign_create(bad):
    with pytest.raises(C.PlanError, match="final_url_suffix"):
        M.validate_plan({"operations": [dict(OP, final_url_suffix=bad)]})


@pytest.mark.parametrize("op", [{"kind": "ad_group_final_url_suffix", "ad_group_id": "203521361432"},
                                {"kind": "ad_group_final_url_suffix", "final_url_suffix": NEW},
                                dict(OP, ad_group_id="Brand - Official"),
                                dict(OP, status="PAUSED"),
                                dict(OP, cpc_bid=1.0),
                                dict(OP, campaign_id="24638035331")])
def test_shape_is_enforced(op):
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [op]})


def test_only_in_changes_plans():
    M.validate_plan({"operations": [OP]})
    M.validate_plan({"plan_kind": "changes", "operations": [OP]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"plan_kind": "enable", "operations": [OP]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, OP]})


# ------------------------------------------------------------------ ad_group_create with final_url_suffix
AG_SUF = dict(AG, final_url_suffix=NEW)


@pytest.fixture
def world():
    return World()


@pytest.fixture
def wctx(client, world):
    return M.Ctx(client, FakeGA(world.respond), CID, sleep=lambda s: None)


def test_build_with_group_suffix_sends_it_in_validate_only(wctx, tmp_path):
    out = []
    h = M.preview(wctx, write(tmp_path, [CAMP, AG_SUF], plan_kind="campaign_build"), out=out.append)
    call = wctx.ga.mutate_calls[0]
    assert call["validate_only"] is True and len(wctx.ga.mutate_calls) == 1
    ags = [mo.ad_group_operation.create for mo in call["ops"]
           if type(mo).pb(mo).WhichOneof("operation") == "ad_group_operation"]
    assert len(ags) == 1
    ag = ags[0]
    assert ag.final_url_suffix == NEW and ag.status.name == "PAUSED" and ag.cpc_bid_micros == 1_200_000
    camps = [mo.campaign_operation.create for mo in call["ops"]
             if type(mo).pb(mo).WhichOneof("operation") == "campaign_operation"]
    assert camps[0].final_url_suffix == CAMP["final_url_suffix"]   # the campaign suffix is kept as given
    text = "\n".join(out)
    assert "Google validate_only: OK" in text and f"planHash: {h}" in text
    assert "final URL suffix " + NEW in text


def test_build_without_group_suffix_sends_none(wctx, tmp_path):
    M.preview(wctx, write(tmp_path, [CAMP, AG], plan_kind="campaign_build"), out=quiet)
    ag = [mo.ad_group_operation.create for mo in wctx.ga.mutate_calls[0]["ops"]
          if type(mo).pb(mo).WhichOneof("operation") == "ad_group_operation"][0]
    assert ag.final_url_suffix == ""


def _ag_existing(**kw):
    return dict({"kind": "ad_group_create", "ref": "g9", "campaign_id": "11", "name": "Brand - Official",
                 "final_url_suffix": NEW}, **kw)


def test_ad_group_create_reads_back_the_suffix(wctx, tmp_path, world):
    rn = f"customers/{CID}/adGroups/701"
    path = write(tmp_path, [_ag_existing()])
    h = M.preview(wctx, path, out=quiet)
    wctx.ga.resources = [rn]

    def applied(ops):
        world.created[rn] = {"ad_group.name": "Brand - Official", "ad_group.status": "PAUSED",
                             "ad_group.type": "SEARCH_STANDARD", "ad_group.cpc_bid_micros": 0,
                             "ad_group.final_url_suffix": NEW}
    wctx.ga.on_mutate = applied
    out = []
    assert M.execute(wctx, path, h, out=out.append) is True
    assert "verified" in "\n".join(out) and "MISMATCH" not in "\n".join(out)


def test_ad_group_create_suffix_mismatch_is_reported(wctx, tmp_path, world):
    rn = f"customers/{CID}/adGroups/701"
    path = write(tmp_path, [_ag_existing()])
    h = M.preview(wctx, path, out=quiet)
    wctx.ga.resources = [rn]

    def applied(ops):
        world.created[rn] = {"ad_group.name": "Brand - Official", "ad_group.status": "PAUSED",
                             "ad_group.type": "SEARCH_STANDARD", "ad_group.cpc_bid_micros": 0,
                             "ad_group.final_url_suffix": ""}
    wctx.ga.on_mutate = applied
    out = []
    assert M.execute(wctx, path, h, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)


@pytest.mark.parametrize("bad", ["?utm_source=google", "&utm_source=google", "utm_source=google ads",
                                 "utm_source=a\nb", "", None, 5])
def test_ad_group_create_suffix_rules(bad):
    with pytest.raises(C.PlanError, match="final_url_suffix"):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [CAMP, dict(AG, final_url_suffix=bad)]})
