"""campaign_final_url_suffix: change the final URL suffix of an EXISTING campaign in a `changes` plan.
Offline: the real SDK builds the MutateOperation, a fake GoogleAdsService answers the GAQL."""
import json

import pytest

import gads_common as C
import gads_mutate as M
from conftest import CID, FakeGA

OLD = "utm_source=google&utm_medium=cpc&utm_campaign={campaignid}&utm_content={adgroupid}&utm_term={keyword}"
NEW = ("utm_source=google&utm_medium=cpc&utm_campaign=us-brand&utm_id={campaignid}&utm_content={adgroupid}"
       "&utm_term={keyword}&matchtype={matchtype}&device={device}&network={network}")
OP = {"kind": "campaign_final_url_suffix", "campaign_id": "24638035331", "final_url_suffix": NEW}


class Camp:
    def __init__(self):
        self.found = True
        self.status = "PAUSED"
        self.suffix = OLD
        self.name = "US | Brand"

    def respond(self, q):
        if "FROM customer" in q:
            return [{"customer.currency_code": "UAH"}]
        if "campaign.final_url_suffix FROM campaign WHERE campaign.id = 24638035331" in q and self.found:
            return [{"campaign.id": 24638035331, "campaign.name": self.name, "campaign.status": self.status,
                     "campaign.final_url_suffix": self.suffix}]
        if "FROM campaign" in q:
            return []
        raise AssertionError("unexpected query: " + q)

    def apply(self, ops):
        for mo in ops:
            sub = mo.campaign_operation
            assert list(sub.update_mask.paths) == ["final_url_suffix"]
            self.suffix = sub.update.final_url_suffix


@pytest.fixture
def camp():
    return Camp()


@pytest.fixture
def sctx(client, camp):
    return M.Ctx(client, FakeGA(camp.respond), CID, sleep=lambda s: None)


def write(tmp_path, ops, name="plan.json", **extra):
    p = tmp_path / name
    p.write_text(json.dumps({"description": "t", "operations": ops, **extra}))
    return str(p)


def quiet(_):
    pass


def test_preview_shows_live_before_after_undo_and_runs_validate_only(sctx, tmp_path, camp):
    out = []
    h = M.preview(sctx, write(tmp_path, [OP]), out=out.append)
    text = "\n".join(out)
    assert OLD in text and NEW in text                        # BEFORE read live, AFTER from the plan
    assert "set final URL suffix back to " + OLD in text      # UNDO
    assert "Google validate_only: OK" in text and f"planHash: {h}" in text
    assert "auto-tagging (gclid) is not affected" in text
    calls = sctx.ga.mutate_calls
    assert len(calls) == 1 and calls[0]["validate_only"] is True and calls[0]["partial_failure"] is False
    mo = calls[0]["ops"][0]
    assert type(mo).pb(mo).WhichOneof("operation") == "campaign_operation"
    upd = mo.campaign_operation.update
    assert upd.resource_name == f"customers/{CID}/campaigns/24638035331"
    assert upd.final_url_suffix == NEW
    # only the suffix is in the mask: status, budget, bidding, targeting are not touched
    assert list(mo.campaign_operation.update_mask.paths) == ["final_url_suffix"]
    assert not upd.status
    prev = json.loads((tmp_path / "plan.preview.json").read_text())
    assert prev["before"] == [{"found": True, "name": "US | Brand", "status": "PAUSED", "final_url_suffix": OLD}]


def test_undo_restores_old_suffix_and_is_itself_a_valid_plan(sctx, tmp_path):
    M.preview(sctx, write(tmp_path, [OP]), out=quiet)
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    undo = M.undo_plan({"operations": [OP]}, before)
    assert undo["operations"] == [{"kind": "campaign_final_url_suffix", "campaign_id": "24638035331",
                                   "final_url_suffix": OLD}]
    assert undo["manual_steps"] == []
    M.validate_plan(undo)


def test_empty_before_gives_clearing_undo_and_clear_is_sent(sctx, tmp_path, camp):
    camp.suffix = ""
    out = []
    M.preview(sctx, write(tmp_path, [OP]), out=out.append)
    assert "(empty)" in "\n".join(out)
    before = json.loads((tmp_path / "plan.preview.json").read_text())["before"]
    u = M.undo_plan({"operations": [OP]}, before)["operations"][0]
    assert u["final_url_suffix"] == ""
    M.preview(sctx, write(tmp_path, [u], "clear.json"), out=quiet)
    mo = sctx.ga.mutate_calls[-1]["ops"][0]
    assert list(mo.campaign_operation.update_mask.paths) == ["final_url_suffix"]
    assert mo.campaign_operation.update.final_url_suffix == ""


def test_execute_reads_back_suffix_and_status(sctx, tmp_path, camp):
    path = write(tmp_path, [OP])
    h = M.preview(sctx, path, out=quiet)
    sctx.ga.on_mutate = camp.apply
    sctx.ga.resources = [f"customers/{CID}/campaigns/24638035331"]
    out = []
    assert M.execute(sctx, path, h, out=out.append) is True
    real = [c for c in sctx.ga.mutate_calls if not c["validate_only"]]
    assert len(real) == 1 and real[0]["n"] == 1
    text = "\n".join(out)
    assert "verified" in text and "MISMATCH" not in text and "(status PAUSED)" in text
    assert camp.suffix == NEW and camp.status == "PAUSED"
    undo = json.loads((tmp_path / "plan.undo.json").read_text())
    assert undo["state"] == "applied" and undo["operations"][0]["final_url_suffix"] == OLD
    assert undo["created_resources"] == []


def test_execute_flags_mismatch_when_suffix_not_applied_or_status_moved(sctx, tmp_path, camp):
    path = write(tmp_path, [OP])
    h = M.preview(sctx, path, out=quiet)
    sctx.ga.on_mutate = lambda ops: None              # Google says OK, but the suffix did not change
    out = []
    assert M.execute(sctx, path, h, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)
    camp.suffix = OLD
    path2 = write(tmp_path, [OP], "p2.json")
    h2 = M.preview(sctx, path2, out=quiet)

    def moved(ops):
        camp.apply(ops)
        camp.status = "ENABLED"
    sctx.ga.on_mutate = moved
    out = []
    assert M.execute(sctx, path2, h2, out=out.append) is False
    assert "MISMATCH" in "\n".join(out)


def test_execute_refused_when_live_suffix_changed_after_preview(sctx, tmp_path, camp):
    path = write(tmp_path, [OP])
    h = M.preview(sctx, path, out=quiet)
    camp.suffix = "utm_source=other"
    with pytest.raises(C.RefusedError, match="approved hash does not match"):
        M.execute(sctx, path, h, out=quiet)
    assert [c for c in sctx.ga.mutate_calls if not c["validate_only"]] == []


def test_missing_campaign_is_refused(sctx, tmp_path, camp):
    camp.found = False
    with pytest.raises(C.RefusedError, match="not found"):
        M.preview(sctx, write(tmp_path, [OP]), out=quiet)
    assert sctx.ga.mutate_calls == []


@pytest.mark.parametrize("bad", ["?utm_source=google", "&utm_source=google", "utm_source=google ads",
                                 "utm_source=google\tx", "utm_source=a\nb", None, 5])
def test_suffix_rules_match_campaign_create(bad):
    with pytest.raises(C.PlanError, match="final_url_suffix"):
        M.validate_plan({"operations": [dict(OP, final_url_suffix=bad)]})


@pytest.mark.parametrize("op", [{"kind": "campaign_final_url_suffix", "campaign_id": "24638035331"},
                                {"kind": "campaign_final_url_suffix", "final_url_suffix": NEW},
                                dict(OP, campaign_id="US | Brand"),
                                dict(OP, status="PAUSED"),
                                dict(OP, name="x")])
def test_shape_is_enforced(op):
    with pytest.raises(C.PlanError):
        M.validate_plan({"operations": [op]})


def test_only_in_changes_plans():
    M.validate_plan({"operations": [OP]})
    M.validate_plan({"plan_kind": "changes", "operations": [OP]})
    with pytest.raises(C.PlanError):
        M.validate_plan({"plan_kind": "enable", "operations": [OP]})
    camp = {"kind": "campaign_create", "ref": "c1", "name": "X", "daily_budget": 10, "bidding_strategy": "MAXIMIZE_CLICKS",
            "search_partners": False, "display_network": False, "locations": [2840], "languages": [1000],
            "eu_political_ads": False}
    with pytest.raises(C.PlanError):
        M.validate_plan({"plan_kind": "campaign_build", "operations": [camp, OP]})
