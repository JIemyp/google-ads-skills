"""Safe write workflow: PREVIEW (default) then EXECUTE with an approved hash.

Plan file (JSON): {"description": "...", "plan_kind": "changes|campaign_build|enable", "operations": [...]}
plan_kind (absent = "changes"):
  changes         at most 25 operations of the kinds below; nothing may become ENABLED
  campaign_build  ONE new Search campaign tree: campaign_create first, then only creates that hang off its refs
                  (ad groups, keywords, negatives, RSAs, audiences); at most 200 operations; one atomic request
  enable          only *_status operations with status ENABLED (never mixed with anything else). Starts spending:
                  executed ONLY on the owner's explicit command; the preview states the monthly maximum (daily x 30.4)
Everything new is created PAUSED. Removals are not supported (pause instead). Shared budgets and portfolio bid
strategies are refused. Money fields (`amount`, `cpc_bid`, `daily_budget`, `cpc_cap`, `target_cpa`) are in account
currency units, never micros; `target_roas` is a ratio (3.5 = 350%).
Refs: campaign_create / ad_group_create carry "ref"; later creates name the parent by campaign_ref / ad_group_ref
instead of campaign_id / ad_group_id (temporary resource names inside the one request).
Supported kinds:
  campaign_status        campaign_id, status (PAUSED; ENABLED only in an enable plan)
  campaign_budget_amount campaign_id, amount            (refused for shared budgets)
  ad_group_status        ad_group_id, status
  keyword_add            ad_group_id|ad_group_ref, text, match_type, [cpc_bid], [status=PAUSED only]
  keyword_status         ad_group_id, criterion_id, status
  keyword_cpc_bid        ad_group_id, criterion_id, cpc_bid
  negative_keyword_add   level (ad_group|campaign), ad_group_id|ad_group_ref|campaign_id|campaign_ref, text, match_type
  shared_negative_add    shared_set_id, text, match_type
  ad_status              ad_group_id, ad_id, status
  audience_status        ad_group_id, criterion_id, status          (audience criteria of an ad group)
  campaign_create        ref, name, daily_budget, bidding_strategy (+cpc_cap|target_cpa|target_roas), search_partners,
                         display_network, locations, [excluded_locations], [location_targeting=PRESENCE|
                         PRESENCE_OR_INTEREST], languages, eu_political_ads, [final_url_suffix], [start_date],
                         [end_date], [audience_mode]                 (campaign_build plans only)
  ad_group_create        ref, name, campaign_id|campaign_ref, [cpc_bid], [audience_mode], [final_url_suffix]
  rsa_create             ad_group_id|ad_group_ref, final_url, headlines (3-15, text or {text, pin}),
                         descriptions (2-4), [path1], [path2]
  audience_add           level (ad_group|campaign), <level>_id|<level>_ref, audience_type (user_list|user_interest|
                         custom_audience), audience_id
  audience_mode          level, <level>_id, mode (OBSERVATION|TARGETING)
  campaign_bidding       campaign_id, bidding_strategy (MAXIMIZE_CLICKS [cpc_cap] | MAXIMIZE_CONVERSIONS |
                         TARGET_CPA target_cpa | MAXIMIZE_CONVERSION_VALUE | TARGET_ROAS target_roas | MANUAL_CPC)
  rename                 entity (campaign|ad_group), <entity>_id, name
  campaign_final_url_suffix  campaign_id, final_url_suffix (part after '?', no '?' or spaces; "" clears it)
  ad_group_final_url_suffix  ad_group_id, final_url_suffix (same rule; a group suffix overrides the campaign one)
  conversion_action_primary  conversion_action_id, primary (true = primary, false = secondary)
  account_goal_biddable  category, origin, biddable           (account default goals)
  campaign_goal_biddable campaign_id, category, origin, biddable
  campaign_goal_level    campaign_id, level (CUSTOMER = account default goals | CAMPAIGN = campaign-specific goals)
"""
import hashlib
import json
import math
import os

from gads_common import (MUTATE_TIMEOUT, PlanError, RefusedError, StateUnknownError, gaql_escape, mask_id,
                         mask_text, rejected_by_google, run_query, table, with_backoff)

MAX_OPS = 25
MONTH_DAYS = 30.4
STATUSES = ("PAUSED", "ENABLED")
MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")


class Ctx:
    """Everything a handler needs. `ga` is the GoogleAdsService."""

    def __init__(self, client, ga, customer_id, sleep=None):
        self.client, self.ga, self.cid = client, ga, customer_id
        self.sleep = sleep
        self.refs, self.next_temp, self.spans = {}, -1, []

    def q(self, gaql):
        kw = {"sleep": self.sleep} if self.sleep else {}
        rows, _ = run_query(self.ga, self.cid, gaql, **kw)
        return rows


def micros(amount):
    return int(round(float(amount) * 1_000_000))


def money(m):
    return "-" if m is None else f"{m / 1_000_000:.2f}"


def _require(op, *keys):
    for k in keys:
        if op.get(k) in (None, ""):
            raise PlanError(f"{op.get('kind')}: missing field '{k}'")


def _id(op, key):
    v = str(op[key])
    if not v.isdigit():
        raise PlanError(f"{op['kind']}: '{key}' must be digits, got {v!r}")
    return v


def _status(op, key="status"):
    s = str(op.get(key, "")).upper()
    if s not in STATUSES:
        raise PlanError(f"{op['kind']}: status must be PAUSED or ENABLED, got {op.get(key)!r} (REMOVED is not supported)")
    return s


def _match(op):
    m = str(op.get("match_type", "")).upper()
    if m not in MATCH_TYPES:
        raise PlanError(f"{op['kind']}: match_type must be one of {MATCH_TYPES}")
    return m


def _positive(op, key):
    try:
        v = float(op[key])
    except (TypeError, ValueError):
        raise PlanError(f"{op['kind']}: '{key}' must be a number in currency units")
    if not math.isfinite(v):
        raise PlanError(f"{op['kind']}: '{key}' must be a finite number (nan and inf are refused)")
    if v <= 0:
        raise PlanError(f"{op['kind']}: '{key}' must be > 0")
    return v


def norm_text(text):
    """Keyword text as Google compares it for duplicates here: whitespace collapsed, case ignored."""
    return " ".join(str(text).split()).casefold()


KEYWORD_SCOPES = {  # scope -> (resource, parent filter field, has status, has cpc bid)
    "ad_group": ("ad_group_criterion", "ad_group.id", True, True),
    "campaign": ("campaign_criterion", "campaign.id", True, False),
    "shared_set": ("shared_criterion", "shared_set.id", False, False),
}


def keyword_rows(ctx, scope, parent_id, negative):
    """All live keyword criteria of an ad group / campaign / shared set. Text and match type are compared in
    Python (not in GAQL), so stored case or spacing never hides a duplicate."""
    res, parent_field, has_status, has_bid = KEYWORD_SCOPES[scope]
    fields = [f"{res}.criterion_id", f"{res}.keyword.text", f"{res}.keyword.match_type"]
    if has_status:
        fields.append(f"{res}.status")
    if has_bid:
        fields.append(f"{res}.cpc_bid_micros")
    where = [f"{parent_field} = {parent_id}", f"{res}.type = KEYWORD"]
    if scope != "shared_set":
        where.append(f"{res}.negative = {'TRUE' if negative else 'FALSE'}")
    if has_status:
        where.append(f"{res}.status != 'REMOVED'")
    rows = ctx.q(f"SELECT {', '.join(fields)} FROM {res} WHERE " + " AND ".join(where))
    return [{"criterion_id": str(r[f"{res}.criterion_id"]), "text": r[f"{res}.keyword.text"],
             "match_type": r[f"{res}.keyword.match_type"],
             "status": r.get(f"{res}.status"), "cpc_bid_micros": r.get(f"{res}.cpc_bid_micros")} for r in rows]


def find_keyword(rows, text, match_type):
    want = norm_text(text)
    for r in rows:
        if norm_text(r["text"]) == want and r["match_type"] == match_type:
            return r
    return None


Q_CAMPAIGN_BUDGET = ("SELECT campaign.id, campaign.name, campaign.status, campaign_budget.resource_name, "
                     "campaign_budget.amount_micros, campaign_budget.period, campaign_budget.explicitly_shared, "
                     "campaign_budget.reference_count FROM campaign WHERE campaign.id = {id}")


def campaign_budget(ctx, campaign_id):
    rows = ctx.q(Q_CAMPAIGN_BUDGET.format(id=campaign_id))
    if not rows:
        return {"found": False}
    r = rows[0]
    return {"found": True, "name": r["campaign.name"], "status": r["campaign.status"],
            "budget_resource": r["campaign_budget.resource_name"],
            "amount_micros": int(r["campaign_budget.amount_micros"]),
            "period": r["campaign_budget.period"],
            "shared": bool(r["campaign_budget.explicitly_shared"]),
            "reference_count": int(r["campaign_budget.reference_count"])}


def enable_impact(ctx, campaign_id):
    """What switching something ON can spend: the campaign's daily budget. Part of `before`, so it is in the hash."""
    b = campaign_budget(ctx, campaign_id)
    if not b["found"]:
        return {"campaign_id": str(campaign_id), "found": False}
    return {"campaign_id": str(campaign_id), "found": True, "campaign_name": b["name"],
            "campaign_status": b["status"], "daily_budget_micros": b["amount_micros"],
            "budget_period": b["period"], "budget_shared": b["shared"]}


def _field_mask(client, update, mask_target):
    from google.api_core import protobuf_helpers
    client.copy_from(mask_target, protobuf_helpers.field_mask(None, update._pb))


# ---------------------------------------------------------------------------
# Handlers. Each returns normalized dicts so the hash is deterministic.
#   allowed(op) -> set of keys the operation may carry (besides "kind"); anything else is a PlanError
#   validate(op) -> None (raises PlanError)
#   read(ctx, op) -> before dict (must contain "found")
#   build(ctx, op, before) -> MutateOperation
#   expected(op) -> dict that must be contained in the read-back
#   describe(op, before) -> (entity, field, before_text, after_text)
#   undo(op, before) -> (undo_op | None, manual_step | None)
# ---------------------------------------------------------------------------
def _status_handler(entity_kind, id_key, query, res_fmt, op_field, enum_name, label, campaign_of):
    def validate(op):
        _require(op, id_key, "status")
        _id(op, id_key)
        _status(op)

    def read(ctx, op):
        rows = ctx.q(query.format(id=_id(op, id_key)))
        if not rows:
            return {"found": False}
        r = rows[0]
        b = {"found": True, "name": r[f"{label}.name"] if f"{label}.name" in r else None,
             "status": r[f"{label}.status"]}
        if _status(op) == "ENABLED":
            b["enable_impact"] = enable_impact(ctx, campaign_of(op, r))
        return b

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        sub = getattr(mo, op_field)
        sub.update.resource_name = res_fmt.format(cid=ctx.cid, id=_id(op, id_key))
        sub.update.status = getattr(ctx.client.enums, enum_name)[_status(op)]
        _field_mask(ctx.client, sub.update, sub.update_mask)
        return mo

    def describe(op, before):
        return (f"{entity_kind} {op[id_key]} {before.get('name') or ''}".strip(), "status",
                before["status"], _status(op))

    def undo(op, before):
        u = dict(op)
        u["status"] = before["status"]
        return u, None

    return dict(allowed=lambda op: {id_key, "status"}, validate=validate, read=read, build=build,
                expected=lambda op: {"status": _status(op)}, describe=describe, undo=undo)


def _h_budget():
    def validate(op):
        _require(op, "campaign_id", "amount")
        _id(op, "campaign_id")
        _positive(op, "amount")

    def read(ctx, op):
        b = campaign_budget(ctx, _id(op, "campaign_id"))
        if not b["found"]:
            return {"found": False}
        if b["period"] != "DAILY":
            raise RefusedError(f"campaign {op['campaign_id']}: the budget period is {b['period']}, not DAILY. "
                               "This CLI changes only DAILY budgets (its amount means a daily amount); change it by hand")
        return {"found": True, "name": b["name"], "budget_resource": b["budget_resource"],
                "amount_micros": b["amount_micros"], "period": b["period"], "shared": b["shared"],
                "reference_count": b["reference_count"]}

    def build(ctx, op, before):
        if before.get("shared") or before.get("reference_count", 1) > 1:
            raise RefusedError(f"campaign {op['campaign_id']}: budget is shared with other campaigns; changing it moves all of them")
        mo = ctx.client.get_type("MutateOperation")
        b = mo.campaign_budget_operation
        b.update.resource_name = before["budget_resource"]
        b.update.amount_micros = micros(op["amount"])
        _field_mask(ctx.client, b.update, b.update_mask)
        return mo

    def describe(op, before):
        return (f"campaign {op['campaign_id']} {before.get('name') or ''}".strip(), "daily budget",
                money(before["amount_micros"]), f"{float(op['amount']):.2f}")

    def undo(op, before):
        u = dict(op)
        u["amount"] = before["amount_micros"] / 1_000_000
        return u, None

    return dict(allowed=lambda op: {"campaign_id", "amount"}, validate=validate, read=read, build=build,
                expected=lambda op: {"amount_micros": micros(op["amount"])}, describe=describe, undo=undo)


def _h_keyword_existing(kind, mutate_field):
    q = ("SELECT ad_group.id, campaign.id, ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, "
         "ad_group_criterion.keyword.match_type, ad_group_criterion.status, ad_group_criterion.cpc_bid_micros "
         "FROM ad_group_criterion WHERE ad_group.id = {ag} AND ad_group_criterion.criterion_id = {cr} "
         "AND ad_group_criterion.type = KEYWORD")

    def validate(op):
        _require(op, "ad_group_id", "criterion_id")
        _id(op, "ad_group_id"); _id(op, "criterion_id")
        if kind == "keyword_status":
            _require(op, "status"); _status(op)
        else:
            _require(op, "cpc_bid"); _positive(op, "cpc_bid")

    def read(ctx, op):
        rows = ctx.q(q.format(ag=_id(op, "ad_group_id"), cr=_id(op, "criterion_id")))
        if not rows:
            return {"found": False}
        r = rows[0]
        b = {"found": True, "text": r["ad_group_criterion.keyword.text"],
             "match_type": r["ad_group_criterion.keyword.match_type"],
             "status": r["ad_group_criterion.status"],
             "cpc_bid_micros": r["ad_group_criterion.cpc_bid_micros"]}
        if kind == "keyword_status" and _status(op) == "ENABLED":
            b["enable_impact"] = enable_impact(ctx, r["campaign.id"])
        return b

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        o = mo.ad_group_criterion_operation
        o.update.resource_name = f"customers/{ctx.cid}/adGroupCriteria/{_id(op, 'ad_group_id')}~{_id(op, 'criterion_id')}"
        if kind == "keyword_status":
            o.update.status = ctx.client.enums.AdGroupCriterionStatusEnum[_status(op)]
        else:
            o.update.cpc_bid_micros = micros(op["cpc_bid"])
        _field_mask(ctx.client, o.update, o.update_mask)
        return mo

    def expected(op):
        return {"status": _status(op)} if kind == "keyword_status" else {"cpc_bid_micros": micros(op["cpc_bid"])}

    def describe(op, before):
        ent = f"keyword [{before.get('match_type')}] {before.get('text')} (ad group {op['ad_group_id']}, id {op['criterion_id']})"
        if kind == "keyword_status":
            return ent, "status", before["status"], _status(op)
        return ent, "cpc bid", money(before["cpc_bid_micros"]), f"{float(op['cpc_bid']):.2f}"

    def undo(op, before):
        u = dict(op)
        if kind == "keyword_status":
            u["status"] = before["status"]
        elif before["cpc_bid_micros"]:
            u["cpc_bid"] = before["cpc_bid_micros"] / 1_000_000
        else:
            return None, f"cpc bid of keyword {op['criterion_id']} was unset before; clear it by hand (API cannot restore 'unset')"
        return u, None

    keys = {"ad_group_id", "criterion_id", "status" if kind == "keyword_status" else "cpc_bid"}
    return dict(allowed=lambda op: keys, validate=validate, read=read, build=build, expected=expected,
                describe=describe, undo=undo)


def _criterion_readback(res, with_status):
    """Read back a created criterion by the resource name Google returned (used when its parent was created in
    the same plan, so the parent id was not known at preview)."""
    def readback(ctx, op, rn):
        st = f", {res}.status, {res}.cpc_bid_micros" if with_status else ""
        rows = ctx.q(f"SELECT {res}.criterion_id, {res}.keyword.text{st} FROM {res} WHERE {res}.resource_name = '%s'"
                     % gaql_escape(rn)) if rn else []
        if not rows:
            return {"found": False}
        r = rows[0]
        return {"found": True, "status": r.get(f"{res}.status"), "cpc_bid_micros": r.get(f"{res}.cpc_bid_micros")}
    return readback


def _h_keyword_add():
    def validate(op):
        _require(op, "text", "match_type")
        _parent(op, "ad_group"); _match(op)
        st = str(op.get("status", "PAUSED")).upper()
        if st != "PAUSED":
            raise PlanError(f"keyword_add: new keywords must be created PAUSED, got {op.get('status')!r}")
        if "cpc_bid" in op:
            _positive(op, "cpc_bid")

    def read(ctx, op):
        if _parent(op, "ad_group")[0] == "ref":  # the ad group is created earlier in this plan: nothing to read
            return {"found": False, "ad_group_found": True, "ad_group": None, "ad_group_status": "PAUSED (new)"}
        ag = ctx.q("SELECT ad_group.id, ad_group.name, ad_group.status FROM ad_group WHERE ad_group.id = %s" % _id(op, "ad_group_id"))
        if not ag:
            return {"found": False, "ad_group_found": False}
        hit = find_keyword(keyword_rows(ctx, "ad_group", _id(op, "ad_group_id"), False), op["text"], _match(op))
        b = {"found": bool(hit), "ad_group_found": True, "ad_group": ag[0]["ad_group.name"],
             "ad_group_status": ag[0]["ad_group.status"]}
        if hit:
            b.update(criterion_id=hit["criterion_id"], status=hit["status"], cpc_bid_micros=hit["cpc_bid_micros"])
        return b

    def build(ctx, op, before):
        if not before.get("ad_group_found"):
            raise RefusedError(f"keyword_add: ad group {op['ad_group_id']} not found")
        if before["found"]:
            raise RefusedError(f"keyword_add: '{op['text']}' [{_match(op)}] already exists in ad group {op['ad_group_id']} "
                               "(compared ignoring case and extra spaces)")
        mo = ctx.client.get_type("MutateOperation")
        c = mo.ad_group_criterion_operation.create
        c.ad_group = _parent_resource(ctx, op, "ad_group")
        c.status = ctx.client.enums.AdGroupCriterionStatusEnum.PAUSED
        c.keyword.text = op["text"]
        c.keyword.match_type = ctx.client.enums.KeywordMatchTypeEnum[_match(op)]
        if "cpc_bid" in op:
            c.cpc_bid_micros = micros(op["cpc_bid"])
        return mo

    def expected(op):
        exp = {"found": True, "status": "PAUSED"}
        if "cpc_bid" in op:
            exp["cpc_bid_micros"] = micros(op["cpc_bid"])
        return exp

    def describe(op, before):
        bid = f" cpc {float(op['cpc_bid']):.2f}" if "cpc_bid" in op else ""
        return (_parent_label(op, "ad_group", {"parent": before.get("ad_group")}), "keyword",
                "(absent)", f"[{_match(op)}] {op['text']} PAUSED{bid}")

    def undo(op, before):
        where = op.get("ad_group_id") or f"(new, ref {op.get('ad_group_ref')})"
        return None, f"remove keyword [{_match(op)}] '{op['text']}' from ad group {where} (it was created PAUSED; the API plan format has no remove)"

    def shown(op, after):
        if not after.get("found"):
            return "MISSING"
        return f"present {after.get('status')}" + (f" cpc {money(after.get('cpc_bid_micros'))}" if "cpc_bid" in op else "")

    return dict(allowed=lambda op: {"ad_group_id", "ad_group_ref", "text", "match_type", "cpc_bid", "status"},
                validate=validate, read=read, build=build, expected=expected, describe=describe, undo=undo,
                shown=shown, readback=_criterion_readback("ad_group_criterion", True))


def _h_negative_add():
    def pid(op):
        ent = op["level"]
        return op.get(f"{ent}_id") or f"(new, ref {op.get(ent + '_ref')})"

    def allowed(op):
        ent = "ad_group" if op.get("level") == "ad_group" else "campaign"
        return {"level", "text", "match_type", f"{ent}_id", f"{ent}_ref"}

    def validate(op):
        _require(op, "level", "text", "match_type")
        _match(op)
        if op["level"] not in ("ad_group", "campaign"):
            raise PlanError("negative_keyword_add: level must be ad_group or campaign")
        _parent(op, op["level"])

    def read(ctx, op):
        if _parent(op, op["level"])[0] == "ref":
            return {"found": False, "parent_found": True, "parent": None}
        if op["level"] == "ad_group":
            parent = ctx.q("SELECT ad_group.id, ad_group.name FROM ad_group WHERE ad_group.id = %s" % _id(op, "ad_group_id"))
            rows = keyword_rows(ctx, "ad_group", _id(op, "ad_group_id"), True) if parent else []
            ent = "ad_group.name"
        else:
            parent = ctx.q("SELECT campaign.id, campaign.name FROM campaign WHERE campaign.id = %s" % _id(op, "campaign_id"))
            rows = keyword_rows(ctx, "campaign", _id(op, "campaign_id"), True) if parent else []
            ent = "campaign.name"
        if not parent:
            return {"found": False, "parent_found": False}
        return {"found": bool(find_keyword(rows, op["text"], _match(op))), "parent_found": True, "parent": parent[0][ent]}

    def build(ctx, op, before):
        if not before.get("parent_found"):
            raise RefusedError(f"negative_keyword_add: {op['level']} not found")
        if before["found"]:
            raise RefusedError(f"negative_keyword_add: '{op['text']}' [{_match(op)}] already exists at {op['level']} level")
        mo = ctx.client.get_type("MutateOperation")
        if op["level"] == "ad_group":
            c = mo.ad_group_criterion_operation.create
            c.ad_group = _parent_resource(ctx, op, "ad_group")
        else:
            c = mo.campaign_criterion_operation.create
            c.campaign = _parent_resource(ctx, op, "campaign")
        c.negative = True
        c.keyword.text = op["text"]
        c.keyword.match_type = ctx.client.enums.KeywordMatchTypeEnum[_match(op)]
        return mo

    def describe(op, before):
        return (f"{op['level']} {pid(op)} {before.get('parent') or ''}".strip(), "negative keyword",
                "(absent)", f"[{_match(op)}] {op['text']}")

    def undo(op, before):
        return None, f"remove negative [{_match(op)}] '{op['text']}' from {op['level']} {pid(op)}"

    def readback(ctx, op, rn):
        return _criterion_readback("ad_group_criterion" if op["level"] == "ad_group" else "campaign_criterion",
                                   False)(ctx, op, rn)

    return dict(allowed=allowed, validate=validate, read=read, build=build, expected=lambda op: {"found": True},
                describe=describe, undo=undo, readback=readback)


def _h_shared_negative():
    def validate(op):
        _require(op, "shared_set_id", "text", "match_type")
        _id(op, "shared_set_id"); _match(op)

    def read(ctx, op):
        ss = ctx.q("SELECT shared_set.id, shared_set.name, shared_set.type FROM shared_set WHERE shared_set.id = %s"
                   % _id(op, "shared_set_id"))
        if not ss:
            return {"found": False, "parent_found": False}
        if ss[0]["shared_set.type"] != "NEGATIVE_KEYWORDS":
            raise RefusedError(f"shared set {op['shared_set_id']} is not a negative keyword list")
        rows = keyword_rows(ctx, "shared_set", _id(op, "shared_set_id"), True)
        return {"found": bool(find_keyword(rows, op["text"], _match(op))), "parent_found": True,
                "parent": ss[0]["shared_set.name"]}

    def build(ctx, op, before):
        if not before.get("parent_found"):
            raise RefusedError(f"shared_negative_add: shared set {op['shared_set_id']} not found")
        if before["found"]:
            raise RefusedError(f"shared_negative_add: '{op['text']}' [{_match(op)}] already in list {op['shared_set_id']}")
        mo = ctx.client.get_type("MutateOperation")
        c = mo.shared_criterion_operation.create
        c.shared_set = f"customers/{ctx.cid}/sharedSets/{_id(op, 'shared_set_id')}"
        c.keyword.text = op["text"]
        c.keyword.match_type = ctx.client.enums.KeywordMatchTypeEnum[_match(op)]
        return mo

    def describe(op, before):
        return (f"shared list {op['shared_set_id']} {before.get('parent') or ''}".strip(), "negative keyword",
                "(absent)", f"[{_match(op)}] {op['text']}")

    def undo(op, before):
        return None, f"remove [{_match(op)}] '{op['text']}' from shared negative list {op['shared_set_id']}"

    return dict(allowed=lambda op: {"shared_set_id", "text", "match_type"}, validate=validate, read=read,
                build=build, expected=lambda op: {"found": True}, describe=describe, undo=undo)


def _h_ad_status():
    q = ("SELECT ad_group.id, campaign.id, ad_group_ad.ad.id, ad_group_ad.status FROM ad_group_ad "
         "WHERE ad_group.id = {ag} AND ad_group_ad.ad.id = {ad}")

    def validate(op):
        _require(op, "ad_group_id", "ad_id", "status")
        _id(op, "ad_group_id"); _id(op, "ad_id"); _status(op)

    def read(ctx, op):
        rows = ctx.q(q.format(ag=_id(op, "ad_group_id"), ad=_id(op, "ad_id")))
        if not rows:
            return {"found": False}
        b = {"found": True, "status": rows[0]["ad_group_ad.status"]}
        if _status(op) == "ENABLED":
            b["enable_impact"] = enable_impact(ctx, rows[0]["campaign.id"])
        return b

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        o = mo.ad_group_ad_operation
        o.update.resource_name = f"customers/{ctx.cid}/adGroupAds/{_id(op, 'ad_group_id')}~{_id(op, 'ad_id')}"
        o.update.status = ctx.client.enums.AdGroupAdStatusEnum[_status(op)]
        _field_mask(ctx.client, o.update, o.update_mask)
        return mo

    def describe(op, before):
        return f"ad {op['ad_id']} (ad group {op['ad_group_id']})", "status", before["status"], _status(op)

    def undo(op, before):
        u = dict(op); u["status"] = before["status"]
        return u, None

    return dict(allowed=lambda op: {"ad_group_id", "ad_id", "status"}, validate=validate, read=read, build=build,
                expected=lambda op: {"status": _status(op)}, describe=describe, undo=undo)


# ---------------------------------------------------------------------------
# New entities (owner decision 15.12): campaign build, ad groups, responsive search ads, bidding, renames,
# conversion goals, audiences. Creates are always PAUSED. A create may name its parent by a `*_ref` defined by an
# earlier create in the same plan; refs become temporary resource names (negative ids) inside the ONE atomic
# GoogleAdsService.Mutate, so a whole campaign tree is created or nothing is.
# ---------------------------------------------------------------------------
BIDDING = ("MAXIMIZE_CLICKS", "MAXIMIZE_CONVERSIONS", "TARGET_CPA", "MAXIMIZE_CONVERSION_VALUE", "TARGET_ROAS",
           "MANUAL_CPC")
BIDDING_LABEL = {"MAXIMIZE_CLICKS": "Maximize clicks", "MAXIMIZE_CONVERSIONS": "Maximize conversions",
                 "TARGET_CPA": "Maximize conversions with target CPA",
                 "MAXIMIZE_CONVERSION_VALUE": "Maximize conversion value",
                 "TARGET_ROAS": "Maximize conversion value with target ROAS", "MANUAL_CPC": "Manual CPC"}
BIDDING_KEYS = {"bidding_strategy", "cpc_cap", "target_cpa", "target_roas"}
AUDIENCE_MODES = ("OBSERVATION", "TARGETING")
AUDIENCE_TYPES = {  # plan value -> (criterion field, its resource field, collection, GAQL criterion type)
    "user_list": ("user_list", "user_list", "userLists", "USER_LIST"),
    "user_interest": ("user_interest", "user_interest_category", "userInterests", "USER_INTEREST"),
    "custom_audience": ("custom_audience", "custom_audience", "customAudiences", "CUSTOM_AUDIENCE"),
}
HEADLINE_PINS = ("HEADLINE_1", "HEADLINE_2", "HEADLINE_3")
DESCRIPTION_PINS = ("DESCRIPTION_1", "DESCRIPTION_2")
MAX_LOCATIONS = 100
DATE_RE = r"^\d{4}-\d{2}-\d{2}$"


def _bool(op, key):
    if not isinstance(op.get(key), bool):
        raise PlanError(f"{op['kind']}: '{key}' must be true or false (no default is assumed)")
    return op[key]


def _choice(op, key, allowed, default=None):
    v = op.get(key, default)
    v = str(v).upper() if v is not None else None
    if v not in allowed:
        raise PlanError(f"{op['kind']}: '{key}' must be one of {', '.join(allowed)}, got {op.get(key)!r}")
    return v


def _const_ids(op, key, prefix, required):
    vals = op.get(key)
    if vals is None and not required:
        return []
    if not isinstance(vals, list) or (required and not vals):
        raise PlanError(f"{op['kind']}: '{key}' must be a non-empty list of numeric ids")
    out = []
    for v in vals:
        s = str(v).strip()
        if s.lower().startswith(prefix.lower() + "/"):
            s = s[len(prefix) + 1:]
        if isinstance(v, bool) or not s.isdigit():
            raise PlanError(f"{op['kind']}: '{key}' entries must be numeric ids ({prefix}/<id> or <id>), got {v!r}")
        out.append(f"{prefix}/{s}")
    if len(set(out)) != len(out):
        raise PlanError(f"{op['kind']}: '{key}' has duplicates")
    return out


def _name(op, key="name", limit=255):
    n = op.get(key)
    if not isinstance(n, str) or not n.strip():
        raise PlanError(f"{op['kind']}: '{key}' is required")
    if n != n.strip() or "  " in n:
        raise PlanError(f"{op['kind']}: '{key}' must not have leading, trailing or double spaces")
    if len(n) > limit:
        raise PlanError(f"{op['kind']}: '{key}' is longer than {limit} characters")
    return n


def _paused_only(op):
    if str(op.get("status", "PAUSED")).upper() != "PAUSED":
        raise PlanError(f"{op['kind']}: everything new is created PAUSED (got status {op.get('status')!r}); "
                        "enabling is a separate enable plan on the owner's command")


def _parent(op, entity):
    """('id', '123') or ('ref', 'g1') for entity 'campaign' / 'ad_group'; exactly one of <entity>_id / _ref."""
    has_id, has_ref = op.get(f"{entity}_id") not in (None, ""), op.get(f"{entity}_ref") not in (None, "")
    if has_id == has_ref:
        raise PlanError(f"{op['kind']}: give exactly one of '{entity}_id' (existing) or '{entity}_ref' "
                        "(created earlier in this plan)")
    return ("id", _id(op, f"{entity}_id")) if has_id else ("ref", str(op[f"{entity}_ref"]))


def _parent_resource(ctx, op, entity):
    how, v = _parent(op, entity)
    if how == "ref":
        if v not in ctx.refs:
            raise PlanError(f"{op['kind']}: {entity}_ref {v!r} is not created earlier in this plan")
        return ctx.refs[v]
    coll = "campaigns" if entity == "campaign" else "adGroups"
    return f"customers/{ctx.cid}/{coll}/{v}"


def _parent_label(op, entity, before):
    how, v = _parent(op, entity)
    label = entity.replace("_", " ")
    if how == "ref":
        return f"new {label} (ref {v})"
    return f"{label} {v} {before.get('parent') or ''}".strip()


def _temp(ctx, collection):
    rn = f"customers/{ctx.cid}/{collection}/{ctx.next_temp}"
    ctx.next_temp -= 1
    return rn


def _mask(update_mask, *paths):
    update_mask.paths.extend(paths)


def _date(op, key):
    import re as _re
    import datetime as _dt
    v = op.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or not _re.match(DATE_RE, v):
        raise PlanError(f"{op['kind']}: '{key}' must be YYYY-MM-DD")
    try:
        _dt.date.fromisoformat(v)
    except ValueError:
        raise PlanError(f"{op['kind']}: '{key}' is not a real date: {v}")
    return v


# ------------------------------------------------------------------ bidding (create and change)
def validate_bidding(op):
    s = _choice(op, "bidding_strategy", BIDDING)
    need = {"TARGET_CPA": "target_cpa", "TARGET_ROAS": "target_roas"}.get(s)
    may = {"MAXIMIZE_CLICKS": {"cpc_cap"}, "TARGET_CPA": {"target_cpa"}, "TARGET_ROAS": {"target_roas"}}.get(s, set())
    for k in ("cpc_cap", "target_cpa", "target_roas"):
        if k in op and k not in may:
            raise PlanError(f"{op['kind']}: '{k}' does not belong to {s}"
                            + (" (use TARGET_CPA / TARGET_ROAS for a target)" if k != "cpc_cap" else
                               " (a CPC cap is set only with MAXIMIZE_CLICKS)"))
    if need and need not in op:
        raise PlanError(f"{op['kind']}: {s} needs '{need}'")
    for k in may & set(op):
        _positive(op, k)
    if "target_roas" in op and float(op["target_roas"]) > 1000:
        raise PlanError(f"{op['kind']}: 'target_roas' is a ratio (3.5 means 350%); {op['target_roas']} is too high")
    return s


def want_bidding(op):
    """The bidding state the op asks for, in the same normalized form as read_bidding()."""
    s = str(op["bidding_strategy"]).upper()
    w = {"strategy": s}
    if s == "MAXIMIZE_CLICKS":
        w["cpc_cap_micros"] = micros(op["cpc_cap"]) if "cpc_cap" in op else None
    if s == "TARGET_CPA":
        w["target_cpa_micros"] = micros(op["target_cpa"])
    if s == "TARGET_ROAS":
        w["target_roas"] = round(float(op["target_roas"]), 4)
    return w


BIDDING_FIELDS = ("campaign.bidding_strategy_type, campaign.bidding_strategy, "
                  "campaign.target_spend.cpc_bid_ceiling_micros, campaign.maximize_conversions.target_cpa_micros, "
                  "campaign.maximize_conversion_value.target_roas, campaign.target_cpa.target_cpa_micros, "
                  "campaign.target_roas.target_roas")


def read_bidding(r):
    """Normalized bidding of a campaign row. Maximize conversions with a target reads as TARGET_CPA, the old
    standard Target CPA / Target ROAS strategies read as TARGET_CPA / TARGET_ROAS too."""
    t = r.get("campaign.bidding_strategy_type")
    if t == "TARGET_SPEND":
        cap = r.get("campaign.target_spend.cpc_bid_ceiling_micros") or None
        return {"strategy": "MAXIMIZE_CLICKS", "cpc_cap_micros": int(cap) if cap else None}
    if t == "MAXIMIZE_CONVERSIONS":
        tc = r.get("campaign.maximize_conversions.target_cpa_micros") or 0
        return {"strategy": "TARGET_CPA", "target_cpa_micros": int(tc)} if tc else {"strategy": "MAXIMIZE_CONVERSIONS"}
    if t == "TARGET_CPA":
        return {"strategy": "TARGET_CPA", "target_cpa_micros": int(r.get("campaign.target_cpa.target_cpa_micros") or 0)}
    if t == "MAXIMIZE_CONVERSION_VALUE":
        tr = r.get("campaign.maximize_conversion_value.target_roas") or 0
        return ({"strategy": "TARGET_ROAS", "target_roas": round(float(tr), 4)} if tr
                else {"strategy": "MAXIMIZE_CONVERSION_VALUE"})
    if t == "TARGET_ROAS":
        return {"strategy": "TARGET_ROAS", "target_roas": round(float(r.get("campaign.target_roas.target_roas") or 0), 4)}
    if t == "MANUAL_CPC":
        return {"strategy": "MANUAL_CPC"}
    return {"strategy": str(t), "unsupported": True}


def bidding_text(b):
    s = b["strategy"]
    if b.get("unsupported"):
        return f"{s} (not changeable by this tool)"
    txt = BIDDING_LABEL.get(s, s)
    if b.get("cpc_cap_micros"):
        txt += f", CPC cap {money(b['cpc_cap_micros'])}"
    elif s == "MAXIMIZE_CLICKS":
        txt += ", no CPC cap"
    if b.get("target_cpa_micros"):
        txt += f" {money(b['target_cpa_micros'])}"
    if b.get("target_roas"):
        txt += f" {b['target_roas'] * 100:.0f}%"
    return txt


def apply_bidding(client, camp, want):
    """Set the bidding oneof on a Campaign message; returns the update-mask paths (masks are written by hand:
    the generic helper drops empty messages and false booleans)."""
    s = want["strategy"]
    if s == "MAXIMIZE_CLICKS":
        client.copy_from(camp.target_spend, client.get_type("TargetSpend"))
        if want.get("cpc_cap_micros"):
            camp.target_spend.cpc_bid_ceiling_micros = want["cpc_cap_micros"]
        return ["target_spend.cpc_bid_ceiling_micros"]
    if s in ("MAXIMIZE_CONVERSIONS", "TARGET_CPA"):
        client.copy_from(camp.maximize_conversions, client.get_type("MaximizeConversions"))
        if want.get("target_cpa_micros"):
            camp.maximize_conversions.target_cpa_micros = want["target_cpa_micros"]
        return ["maximize_conversions.target_cpa_micros"]
    if s in ("MAXIMIZE_CONVERSION_VALUE", "TARGET_ROAS"):
        client.copy_from(camp.maximize_conversion_value, client.get_type("MaximizeConversionValue"))
        if want.get("target_roas"):
            camp.maximize_conversion_value.target_roas = want["target_roas"]
        return ["maximize_conversion_value.target_roas"]
    if s == "MANUAL_CPC":
        client.copy_from(camp.manual_cpc, client.get_type("ManualCpc"))
        camp.manual_cpc.enhanced_cpc_enabled = False
        return ["manual_cpc.enhanced_cpc_enabled"]
    raise PlanError(f"unsupported bidding strategy {s}")


def _audience_restrictions(client, holder, current, mode):
    """Replace only the AUDIENCE entry of a targeting setting; other dimensions are kept as read."""
    keep = [r for r in (current or []) if r.get("targeting_dimension") != "AUDIENCE"]
    for r in keep + [{"targeting_dimension": "AUDIENCE", "bid_only": mode == "OBSERVATION"}]:
        tr = client.get_type("TargetRestriction")
        tr.targeting_dimension = client.enums.TargetingDimensionEnum[r["targeting_dimension"]]
        tr.bid_only = bool(r.get("bid_only", False))
        holder.targeting_setting.target_restrictions.append(tr)


def audience_mode_of(restrictions):
    for r in restrictions or []:
        if r.get("targeting_dimension") == "AUDIENCE":
            return "OBSERVATION" if r.get("bid_only") else "TARGETING"
    return None


def _final_url_suffix(op, kind):
    """The final URL suffix is the query string Google appends after '?': no leading '?'/'&', no whitespace."""
    suf = op.get("final_url_suffix")
    if suf is not None and (not isinstance(suf, str) or suf.startswith(("?", "&")) or " " in suf
                            or any(ch.isspace() for ch in suf)):
        raise PlanError(f"{kind}: 'final_url_suffix' is the part after '?', without '?' and spaces")
    return suf


# ------------------------------------------------------------------ campaign_create (campaign-build plans only)
CAMPAIGN_CREATE_KEYS = ({"ref", "name", "daily_budget", "search_partners", "display_network", "locations",
                         "excluded_locations", "location_targeting", "languages", "eu_political_ads",
                         "final_url_suffix", "start_date", "end_date", "audience_mode", "status"} | BIDDING_KEYS)

Q_CAMPAIGN_CREATED = ("SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
                      + BIDDING_FIELDS + ", campaign.network_settings.target_google_search, "
                      "campaign.network_settings.target_search_network, campaign.network_settings.target_content_network, "
                      "campaign.geo_target_type_setting.positive_geo_target_type, "
                      "campaign.contains_eu_political_advertising, campaign.final_url_suffix, "
                      "campaign.start_date_time, campaign.end_date_time, campaign_budget.amount_micros, "
                      "campaign_budget.explicitly_shared FROM campaign WHERE campaign.resource_name = '{rn}'")


def _h_campaign_create():
    def validate(op):
        _require(op, "ref", "name", "daily_budget", "bidding_strategy")
        _name(op)
        _positive(op, "daily_budget")
        validate_bidding(op)
        _bool(op, "search_partners"); _bool(op, "display_network"); _bool(op, "eu_political_ads")
        locs = _const_ids(op, "locations", "geoTargetConstants", True)
        excl = _const_ids(op, "excluded_locations", "geoTargetConstants", False)
        if set(locs) & set(excl):
            raise PlanError("campaign_create: a location is both targeted and excluded")
        if len(locs) + len(excl) > MAX_LOCATIONS:
            raise PlanError(f"campaign_create: more than {MAX_LOCATIONS} locations; split the build")
        _choice(op, "location_targeting", ("PRESENCE", "PRESENCE_OR_INTEREST"), "PRESENCE")
        _const_ids(op, "languages", "languageConstants", True)
        if "audience_mode" in op:
            _choice(op, "audience_mode", AUDIENCE_MODES)
        _final_url_suffix(op, "campaign_create")
        sd, ed = _date(op, "start_date"), _date(op, "end_date")
        if sd and ed and ed < sd:
            raise PlanError("campaign_create: end_date is before start_date")
        _paused_only(op)

    def read(ctx, op):
        taken = ctx.q("SELECT campaign.id FROM campaign WHERE campaign.name = '%s' AND campaign.status != 'REMOVED'"
                      % gaql_escape(op["name"]))
        btaken = ctx.q("SELECT campaign_budget.id FROM campaign_budget WHERE campaign_budget.name = '%s' "
                       "AND campaign_budget.status != 'REMOVED'" % gaql_escape(budget_name(op)))
        return {"found": False, "name_taken": bool(taken), "budget_name_taken": bool(btaken)}

    def build(ctx, op, before):
        if before.get("name_taken"):
            raise RefusedError(f"campaign_create: a campaign named {op['name']!r} already exists")
        if before.get("budget_name_taken"):
            raise RefusedError(f"campaign_create: a budget named {budget_name(op)!r} already exists")
        cl, e = ctx.client, ctx.client.enums
        out = []
        mb = cl.get_type("MutateOperation")
        b = mb.campaign_budget_operation.create
        b.resource_name = _temp(ctx, "campaignBudgets")
        b.name = budget_name(op)
        b.amount_micros = micros(op["daily_budget"])
        b.delivery_method = e.BudgetDeliveryMethodEnum.STANDARD
        b.explicitly_shared = False
        out.append(mb)
        mc = cl.get_type("MutateOperation")
        c = mc.campaign_operation.create
        c.resource_name = _temp(ctx, "campaigns")
        ctx.refs[str(op["ref"])] = c.resource_name
        c.name = op["name"]
        c.status = e.CampaignStatusEnum.PAUSED
        c.advertising_channel_type = e.AdvertisingChannelTypeEnum.SEARCH
        c.campaign_budget = b.resource_name
        apply_bidding(cl, c, want_bidding(op))
        c.network_settings.target_google_search = True
        c.network_settings.target_search_network = op["search_partners"]
        c.network_settings.target_content_network = op["display_network"]
        c.network_settings.target_partner_search_network = False
        c.geo_target_type_setting.positive_geo_target_type = e.PositiveGeoTargetTypeEnum[
            _choice(op, "location_targeting", ("PRESENCE", "PRESENCE_OR_INTEREST"), "PRESENCE")]
        c.geo_target_type_setting.negative_geo_target_type = e.NegativeGeoTargetTypeEnum.PRESENCE
        c.contains_eu_political_advertising = e.EuPoliticalAdvertisingStatusEnum[
            "CONTAINS_EU_POLITICAL_ADVERTISING" if op["eu_political_ads"] else "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"]
        if op.get("final_url_suffix"):
            c.final_url_suffix = op["final_url_suffix"]
        if op.get("start_date"):
            c.start_date_time = f"{op['start_date']} 00:00:00"
        if op.get("end_date"):
            c.end_date_time = f"{op['end_date']} 23:59:59"
        if op.get("audience_mode"):
            _audience_restrictions(cl, c, [], op["audience_mode"].upper())
        out.append(mc)
        for res, neg in ([(r, False) for r in _const_ids(op, "locations", "geoTargetConstants", True)]
                         + [(r, True) for r in _const_ids(op, "excluded_locations", "geoTargetConstants", False)]):
            m = cl.get_type("MutateOperation")
            cc = m.campaign_criterion_operation.create
            cc.campaign = c.resource_name
            cc.location.geo_target_constant = res
            if neg:
                cc.negative = True
            out.append(m)
        for res in _const_ids(op, "languages", "languageConstants", True):
            m = cl.get_type("MutateOperation")
            cc = m.campaign_criterion_operation.create
            cc.campaign = c.resource_name
            cc.language.language_constant = res
            out.append(m)
        return out

    def readback(ctx, op, rn):
        rows = ctx.q(Q_CAMPAIGN_CREATED.format(rn=gaql_escape(rn))) if rn else []
        if not rows:
            return {"found": False}
        r = rows[0]
        crit = ctx.q("SELECT campaign_criterion.type, campaign_criterion.negative FROM campaign_criterion "
                     f"WHERE campaign.id = {r['campaign.id']} AND campaign_criterion.type IN (LOCATION, LANGUAGE)")
        return {"found": True, "status": r["campaign.status"], "name": r["campaign.name"],
                "channel": r["campaign.advertising_channel_type"],
                "daily_budget_micros": int(r["campaign_budget.amount_micros"]),
                "bidding": read_bidding(r),
                "search_partners": bool(r["campaign.network_settings.target_search_network"]),
                "display_network": bool(r["campaign.network_settings.target_content_network"]),
                "location_targeting": r["campaign.geo_target_type_setting.positive_geo_target_type"],
                "eu_political_ads": r["campaign.contains_eu_political_advertising"] == "CONTAINS_EU_POLITICAL_ADVERTISING",
                "locations": sum(1 for x in crit if x["campaign_criterion.type"] == "LOCATION"),
                "languages": sum(1 for x in crit if x["campaign_criterion.type"] == "LANGUAGE")}

    def expected(op):
        return {"found": True, "status": "PAUSED", "name": op["name"], "channel": "SEARCH",
                "daily_budget_micros": micros(op["daily_budget"]), "bidding": want_bidding(op),
                "search_partners": op["search_partners"], "display_network": op["display_network"],
                "location_targeting": str(op.get("location_targeting", "PRESENCE")).upper(),
                "eu_political_ads": op["eu_political_ads"],
                "locations": len(op["locations"]) + len(op.get("excluded_locations") or []),
                "languages": len(op["languages"])}

    def describe(op, before):
        nets = "Google Search" + (" + Search partners" if op["search_partners"] else "") + \
               (" + Display" if op["display_network"] else "")
        parts = [f"PAUSED Search campaign '{op['name']}'", f"daily budget {float(op['daily_budget']):.2f} (own, not shared)",
                 bidding_text(want_bidding(op)), f"networks: {nets}",
                 f"locations {', '.join(str(x) for x in op['locations'])} "
                 f"({str(op.get('location_targeting', 'PRESENCE')).lower().replace('_', ' ')})"]
        if op.get("excluded_locations"):
            parts.append("excluded " + ", ".join(str(x) for x in op["excluded_locations"]))
        parts.append("languages " + ", ".join(str(x) for x in op["languages"]))
        parts.append("EU political ads: " + ("yes" if op["eu_political_ads"] else "no"))
        if op.get("final_url_suffix"):
            parts.append(f"final URL suffix {op['final_url_suffix']}")
        if op.get("start_date") or op.get("end_date"):
            parts.append(f"dates {op.get('start_date') or 'now'} .. {op.get('end_date') or 'no end'}")
        if op.get("audience_mode"):
            parts.append(f"audiences: {op['audience_mode'].lower()}")
        return f"new campaign (ref {op['ref']})", "campaign", "(absent)", "; ".join(parts)

    def undo(op, before):
        return None, (f"campaign '{op['name']}' was created PAUSED and spends nothing; if it is not wanted, remove it "
                      "by hand in Google Ads (this tool never removes)")

    def shown(op, after):
        if not after.get("found"):
            return "MISSING"
        return (f"{after['status']} {after['channel']} budget {money(after['daily_budget_micros'])} "
                f"{bidding_text(after['bidding'])}; {after['locations']} locations, {after['languages']} languages")

    return dict(allowed=lambda op: CAMPAIGN_CREATE_KEYS, validate=validate, read=read, build=build, expected=expected,
                describe=describe, undo=undo, readback=readback, shown=shown, primary=1)


def budget_name(op):
    return f"{op['name']} budget"


# ------------------------------------------------------------------ ad_group_create
def _h_ad_group_create():
    def validate(op):
        _require(op, "ref", "name")
        _name(op)
        _parent(op, "campaign")
        if "cpc_bid" in op:
            _positive(op, "cpc_bid")
        if "audience_mode" in op:
            _choice(op, "audience_mode", AUDIENCE_MODES)
        if "final_url_suffix" in op:
            if not isinstance(op["final_url_suffix"], str) or not op["final_url_suffix"]:
                raise PlanError("ad_group_create: 'final_url_suffix' must be a non-empty string (omit it for none)")
            _final_url_suffix(op, "ad_group_create")
        _paused_only(op)

    def read(ctx, op):
        how, v = _parent(op, "campaign")
        if how == "ref":
            return {"found": False, "parent_found": True, "name_taken": False}
        camp = ctx.q(f"SELECT campaign.id, campaign.name FROM campaign WHERE campaign.id = {v} "
                     "AND campaign.status != 'REMOVED'")
        if not camp:
            return {"found": False, "parent_found": False}
        taken = ctx.q(f"SELECT ad_group.id FROM ad_group WHERE campaign.id = {v} AND ad_group.name = '%s' "
                      "AND ad_group.status != 'REMOVED'" % gaql_escape(op["name"]))
        return {"found": False, "parent_found": True, "parent": camp[0]["campaign.name"], "name_taken": bool(taken)}

    def build(ctx, op, before):
        if not before.get("parent_found"):
            raise RefusedError(f"ad_group_create: campaign {op.get('campaign_id')} not found")
        if before.get("name_taken"):
            raise RefusedError(f"ad_group_create: ad group {op['name']!r} already exists in campaign {op.get('campaign_id')}")
        mo = ctx.client.get_type("MutateOperation")
        a = mo.ad_group_operation.create
        a.resource_name = _temp(ctx, "adGroups")
        ctx.refs[str(op["ref"])] = a.resource_name
        a.campaign = _parent_resource(ctx, op, "campaign")
        a.name = op["name"]
        a.status = ctx.client.enums.AdGroupStatusEnum.PAUSED
        a.type_ = ctx.client.enums.AdGroupTypeEnum.SEARCH_STANDARD
        if "cpc_bid" in op:
            a.cpc_bid_micros = micros(op["cpc_bid"])
        if op.get("audience_mode"):
            _audience_restrictions(ctx.client, a, [], op["audience_mode"].upper())
        if op.get("final_url_suffix"):
            a.final_url_suffix = op["final_url_suffix"]
        return mo

    def readback(ctx, op, rn):
        suf = ", ad_group.final_url_suffix" if op.get("final_url_suffix") else ""  # read only when one was set
        rows = ctx.q("SELECT ad_group.name, ad_group.status, ad_group.type, ad_group.cpc_bid_micros%s FROM ad_group "
                     "WHERE ad_group.resource_name = '%s'" % (suf, gaql_escape(rn))) if rn else []
        if not rows:
            return {"found": False}
        r = rows[0]
        got = {"found": True, "name": r["ad_group.name"], "status": r["ad_group.status"],
               "cpc_bid_micros": r["ad_group.cpc_bid_micros"]}
        if suf:
            got["final_url_suffix"] = r.get("ad_group.final_url_suffix") or ""
        return got

    def expected(op):
        e = {"found": True, "name": op["name"], "status": "PAUSED"}
        if "cpc_bid" in op:
            e["cpc_bid_micros"] = micros(op["cpc_bid"])
        if op.get("final_url_suffix"):
            e["final_url_suffix"] = op["final_url_suffix"]
        return e

    def describe(op, before):
        bid = f", default CPC {float(op['cpc_bid']):.2f}" if "cpc_bid" in op else ""
        aud = f", audiences {op['audience_mode'].lower()}" if op.get("audience_mode") else ""
        suf = f", final URL suffix {op['final_url_suffix']}" if op.get("final_url_suffix") else ""
        return (_parent_label(op, "campaign", before), "ad group", "(absent)",
                f"PAUSED Search ad group '{op['name']}' (ref {op['ref']}){bid}{aud}{suf}")

    def undo(op, before):
        return None, f"ad group '{op['name']}' was created PAUSED; if not wanted, remove it by hand (this tool never removes)"

    def shown(op, after):
        return f"{after['status']} '{after['name']}'" if after.get("found") else "MISSING"

    return dict(allowed=lambda op: {"ref", "name", "campaign_id", "campaign_ref", "cpc_bid", "audience_mode", "status",
                                    "final_url_suffix"},
                validate=validate, read=read, build=build, expected=expected, describe=describe, undo=undo,
                readback=readback, shown=shown)


# ------------------------------------------------------------------ rsa_create
def _assets(op, key, lo, hi, limit, pins):
    from gads_editor import width
    items = op.get(key)
    if not isinstance(items, list) or not lo <= len(items) <= hi:
        raise PlanError(f"rsa_create: '{key}' must be a list of {lo} to {hi} texts")
    out, seen = [], set()
    for n, it in enumerate(items, 1):
        text, pin = (it, None) if isinstance(it, str) else ((it or {}).get("text"), (it or {}).get("pin"))
        if isinstance(it, dict) and set(it) - {"text", "pin"}:
            raise PlanError(f"rsa_create: {key} {n} has unknown fields {sorted(set(it) - {'text', 'pin'})}")
        if not isinstance(text, str) or not text.strip():
            raise PlanError(f"rsa_create: {key} {n} is empty")
        if width(text) > limit:
            raise PlanError(f"rsa_create: {key} {n} is {width(text)} characters; the limit is {limit}")
        if text.casefold() in seen:
            raise PlanError(f"rsa_create: {key} {n} repeats an earlier text")
        seen.add(text.casefold())
        if pin is not None and str(pin).upper() not in pins:
            raise PlanError(f"rsa_create: {key} {n} pin must be one of {', '.join(pins)}")
        out.append((text, str(pin).upper() if pin else None))
    return out


def _h_rsa_create():
    def validate(op):
        _require(op, "final_url")
        _parent(op, "ad_group")
        if not str(op["final_url"]).lower().startswith(("http://", "https://")):
            raise PlanError("rsa_create: 'final_url' must start with http:// or https://")
        _assets(op, "headlines", 3, 15, 30, HEADLINE_PINS)
        _assets(op, "descriptions", 2, 4, 90, DESCRIPTION_PINS)
        from gads_editor import width
        for p in ("path1", "path2"):
            if p in op and (not isinstance(op[p], str) or width(op[p]) > 15 or " " in op[p]):
                raise PlanError(f"rsa_create: '{p}' must be text of at most 15 characters without spaces")
        if "path2" in op and "path1" not in op:
            raise PlanError("rsa_create: 'path2' needs 'path1'")
        _paused_only(op)

    def read(ctx, op):
        how, v = _parent(op, "ad_group")
        if how == "ref":
            return {"found": False, "parent_found": True}
        ag = ctx.q(f"SELECT ad_group.id, ad_group.name FROM ad_group WHERE ad_group.id = {v} AND ad_group.status != 'REMOVED'")
        if not ag:
            return {"found": False, "parent_found": False}
        return {"found": False, "parent_found": True, "parent": ag[0]["ad_group.name"]}

    def build(ctx, op, before):
        if not before.get("parent_found"):
            raise RefusedError(f"rsa_create: ad group {op.get('ad_group_id')} not found")
        cl = ctx.client
        mo = cl.get_type("MutateOperation")
        a = mo.ad_group_ad_operation.create
        a.ad_group = _parent_resource(ctx, op, "ad_group")
        a.status = cl.enums.AdGroupAdStatusEnum.PAUSED
        a.ad.final_urls.append(op["final_url"])
        for key, target in (("headlines", a.ad.responsive_search_ad.headlines),
                            ("descriptions", a.ad.responsive_search_ad.descriptions)):
            lo, hi, lim, pins = (3, 15, 30, HEADLINE_PINS) if key == "headlines" else (2, 4, 90, DESCRIPTION_PINS)
            for text, pin in _assets(op, key, lo, hi, lim, pins):
                t = cl.get_type("AdTextAsset")
                t.text = text
                if pin:
                    t.pinned_field = cl.enums.ServedAssetFieldTypeEnum[pin]
                target.append(t)
        if op.get("path1"):
            a.ad.responsive_search_ad.path1 = op["path1"]
        if op.get("path2"):
            a.ad.responsive_search_ad.path2 = op["path2"]
        return mo

    def readback(ctx, op, rn):
        rows = ctx.q("SELECT ad_group_ad.status, ad_group_ad.ad.type, ad_group_ad.ad.final_urls, "
                     "ad_group_ad.policy_summary.approval_status FROM ad_group_ad "
                     "WHERE ad_group_ad.resource_name = '%s'" % gaql_escape(rn)) if rn else []
        if not rows:
            return {"found": False}
        r = rows[0]
        return {"found": True, "status": r["ad_group_ad.status"], "type": r["ad_group_ad.ad.type"],
                "final_urls": list(r["ad_group_ad.ad.final_urls"] or []),
                "approval": r.get("ad_group_ad.policy_summary.approval_status")}

    def describe(op, before):
        h = len(op["headlines"]); d = len(op["descriptions"])
        path = "/".join(p for p in (op.get("path1"), op.get("path2")) if p)
        return (_parent_label(op, "ad_group", before), "responsive search ad", "(absent)",
                f"PAUSED RSA -> {op['final_url']}{(' /' + path) if path else ''}; {h} headlines, {d} descriptions: "
                + " | ".join(t for t, _ in _assets(op, "headlines", 3, 15, 30, HEADLINE_PINS))
                + " || " + " | ".join(t for t, _ in _assets(op, "descriptions", 2, 4, 90, DESCRIPTION_PINS)))

    def undo(op, before):
        return None, "the new ad was created PAUSED; if not wanted, remove it by hand (this tool never removes)"

    def shown(op, after):
        return (f"{after['status']} {after['type']} (policy review: {after.get('approval')})"
                if after.get("found") else "MISSING")

    return dict(allowed=lambda op: {"ad_group_id", "ad_group_ref", "final_url", "headlines", "descriptions",
                                    "path1", "path2", "status"},
                validate=validate, read=read, build=build,
                expected=lambda op: {"found": True, "status": "PAUSED", "type": "RESPONSIVE_SEARCH_AD",
                                     "final_urls": [op["final_url"]]},
                describe=describe, undo=undo, readback=readback, shown=shown)


# ------------------------------------------------------------------ campaign_bidding (existing campaign)
def _h_campaign_bidding():
    def validate(op):
        _require(op, "campaign_id", "bidding_strategy")
        _id(op, "campaign_id")
        validate_bidding(op)

    def read(ctx, op):
        rows = ctx.q(f"SELECT campaign.id, campaign.name, campaign.status, {BIDDING_FIELDS} FROM campaign "
                     f"WHERE campaign.id = {_id(op, 'campaign_id')}")
        if not rows:
            return {"found": False}
        r = rows[0]
        if r.get("campaign.bidding_strategy"):
            raise RefusedError(f"campaign {op['campaign_id']}: uses a portfolio bid strategy shared with other "
                               "campaigns; this tool changes only the campaign's own strategy")
        return {"found": True, "name": r["campaign.name"], "bidding": read_bidding(r)}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        u = mo.campaign_operation.update
        u.resource_name = f"customers/{ctx.cid}/campaigns/{_id(op, 'campaign_id')}"
        _mask(mo.campaign_operation.update_mask, *apply_bidding(ctx.client, u, want_bidding(op)))
        return mo

    def describe(op, before):
        return (f"campaign {op['campaign_id']} {before.get('name') or ''}".strip(), "bidding",
                bidding_text(before["bidding"]), bidding_text(want_bidding(op)))

    def undo(op, before):
        b = before["bidding"]
        if b.get("unsupported"):
            return None, f"campaign {op['campaign_id']}: the old strategy {b['strategy']} cannot be restored by this tool; set it by hand"
        u = {"kind": "campaign_bidding", "campaign_id": op["campaign_id"], "bidding_strategy": b["strategy"]}
        if b.get("cpc_cap_micros"):
            u["cpc_cap"] = b["cpc_cap_micros"] / 1_000_000
        if b.get("target_cpa_micros"):
            u["target_cpa"] = b["target_cpa_micros"] / 1_000_000
        if b.get("target_roas"):
            u["target_roas"] = b["target_roas"]
        return u, None

    def shown(op, after):
        return bidding_text(after["bidding"]) if after.get("found") else "MISSING"

    return dict(allowed=lambda op: {"campaign_id"} | BIDDING_KEYS, validate=validate, read=read, build=build,
                expected=lambda op: {"bidding": want_bidding(op)}, describe=describe, undo=undo, shown=shown,
                note="bidding change: Smart Bidding may restart learning (1-2 weeks); offer an experiment")


# ------------------------------------------------------------------ rename
RENAME = {"campaign": ("campaign", "campaigns", "campaign_operation"),
          "ad_group": ("ad_group", "adGroups", "ad_group_operation")}


def _h_rename():
    def validate(op):
        _require(op, "entity", "name")
        ent = op["entity"]
        if ent not in RENAME:
            raise PlanError("rename: 'entity' must be campaign or ad_group")
        _require(op, f"{ent}_id"); _id(op, f"{ent}_id")
        _name(op)

    def read(ctx, op):
        ent = op["entity"]
        res = RENAME[ent][0]
        extra = "" if ent == "campaign" else ", campaign.id"
        rows = ctx.q(f"SELECT {res}.id, {res}.name{extra} FROM {res} WHERE {res}.id = {_id(op, ent + '_id')}")
        if not rows:
            return {"found": False}
        scope = "" if ent == "campaign" else f"campaign.id = {rows[0]['campaign.id']} AND "
        taken = ctx.q(f"SELECT {res}.id FROM {res} WHERE {scope}{res}.name = '%s' AND {res}.status != 'REMOVED'"
                      % gaql_escape(op["name"]))
        return {"found": True, "name": rows[0][f"{res}.name"],
                "name_taken": any(str(t[f"{res}.id"]) != str(op[ent + "_id"]) for t in taken)}

    def build(ctx, op, before):
        if before.get("name_taken"):
            raise RefusedError(f"rename: the name {op['name']!r} is already used")
        ent = op["entity"]
        _, coll, field = RENAME[ent]
        mo = ctx.client.get_type("MutateOperation")
        u = getattr(mo, field).update
        u.resource_name = f"customers/{ctx.cid}/{coll}/{_id(op, ent + '_id')}"
        u.name = op["name"]
        _mask(getattr(mo, field).update_mask, "name")
        return mo

    def undo(op, before):
        u = dict(op); u["name"] = before["name"]
        return u, None

    return dict(allowed=lambda op: {"entity", "name", f"{op.get('entity')}_id"}, validate=validate, read=read,
                build=build, expected=lambda op: {"name": op["name"]},
                describe=lambda op, b: (f"{op['entity'].replace('_', ' ')} {op[op['entity'] + '_id']}", "name",
                                        b["name"], op["name"]),
                undo=undo, shown=lambda op, a: a.get("name") if a.get("found") else "MISSING")


# ------------------------------------------------------------------ final URL suffix of an existing campaign
Q_CAMPAIGN_SUFFIX = ("SELECT campaign.id, campaign.name, campaign.status, campaign.final_url_suffix FROM campaign "
                     "WHERE campaign.id = {id}")


def _h_campaign_final_url_suffix():
    """Changes only campaign.final_url_suffix (explicit one-path field mask): status, budget, bidding, targeting
    and every other field stay as they are. The read-back checks the suffix AND that the status did not move."""
    def validate(op):
        _require(op, "campaign_id")
        if "final_url_suffix" not in op:
            raise PlanError("campaign_final_url_suffix: missing 'final_url_suffix'")
        _id(op, "campaign_id")
        if not isinstance(op["final_url_suffix"], str):
            raise PlanError("campaign_final_url_suffix: 'final_url_suffix' must be a string (\"\" clears it)")
        _final_url_suffix(op, "campaign_final_url_suffix")

    def read(ctx, op):
        rows = ctx.q(Q_CAMPAIGN_SUFFIX.format(id=_id(op, "campaign_id")))
        if not rows:
            return {"found": False}
        r = rows[0]
        return {"found": True, "name": r["campaign.name"], "status": r["campaign.status"],
                "final_url_suffix": r.get("campaign.final_url_suffix") or ""}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        u = mo.campaign_operation.update
        u.resource_name = f"customers/{ctx.cid}/campaigns/{_id(op, 'campaign_id')}"
        u.final_url_suffix = op["final_url_suffix"]
        _mask(mo.campaign_operation.update_mask, "final_url_suffix")  # explicit: an empty suffix is still sent
        return mo

    def shown_suffix(v):
        return v if v else "(empty)"

    def describe(op, before):
        return (f"campaign {op['campaign_id']} {before.get('name') or ''}".strip(), "final URL suffix",
                shown_suffix(before.get("final_url_suffix")), shown_suffix(op["final_url_suffix"]))

    def undo(op, before):
        return {"kind": "campaign_final_url_suffix", "campaign_id": op["campaign_id"],
                "final_url_suffix": before.get("final_url_suffix") or ""}, None

    def shown(op, after):
        if not after.get("found"):
            return "MISSING"
        return f"{shown_suffix(after['final_url_suffix'])} (status {after['status']})"

    return dict(allowed=lambda op: {"campaign_id", "final_url_suffix"}, validate=validate, read=read, build=build,
                expected=lambda op, before: {"final_url_suffix": op["final_url_suffix"], "status": before["status"]},
                expected_uses_before=True, describe=describe, undo=undo, shown=shown,
                note="final URL suffix: applies to every click of the campaign from the next ad serve; an ad group or "
                     "ad level suffix, if any, overrides it; auto-tagging (gclid) is not affected")


# ------------------------------------------------------------------ final URL suffix of an existing ad group
Q_AD_GROUP_SUFFIX = ("SELECT ad_group.id, ad_group.name, ad_group.status, ad_group.final_url_suffix, campaign.id, "
                     "campaign.name FROM ad_group WHERE ad_group.id = {id}")


def _h_ad_group_final_url_suffix():
    """Changes only ad_group.final_url_suffix (explicit one-path field mask): status, bids, name, targeting and every
    other field stay as they are. A group suffix overrides the campaign suffix for the group's clicks, so it carries
    the full UTM set. The read-back checks the suffix AND that the status did not move."""
    kind = "ad_group_final_url_suffix"

    def validate(op):
        _require(op, "ad_group_id")
        if "final_url_suffix" not in op:
            raise PlanError(f"{kind}: missing 'final_url_suffix'")
        _id(op, "ad_group_id")
        if not isinstance(op["final_url_suffix"], str):
            raise PlanError(f"{kind}: 'final_url_suffix' must be a string (\"\" clears it)")
        _final_url_suffix(op, kind)

    def read(ctx, op):
        rows = ctx.q(Q_AD_GROUP_SUFFIX.format(id=_id(op, "ad_group_id")))
        if not rows:
            return {"found": False}
        r = rows[0]
        return {"found": True, "name": r["ad_group.name"], "status": r["ad_group.status"],
                "campaign": r.get("campaign.name") or "", "final_url_suffix": r.get("ad_group.final_url_suffix") or ""}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        u = mo.ad_group_operation.update
        u.resource_name = f"customers/{ctx.cid}/adGroups/{_id(op, 'ad_group_id')}"
        u.final_url_suffix = op["final_url_suffix"]
        _mask(mo.ad_group_operation.update_mask, "final_url_suffix")  # explicit: an empty suffix is still sent
        return mo

    def shown_suffix(v):
        return v if v else "(empty)"

    def describe(op, before):
        where = f" ({before['campaign']})" if before.get("campaign") else ""
        return (f"ad group {op['ad_group_id']} {before.get('name') or ''}{where}".strip(), "final URL suffix",
                shown_suffix(before.get("final_url_suffix")), shown_suffix(op["final_url_suffix"]))

    def undo(op, before):
        return {"kind": kind, "ad_group_id": op["ad_group_id"],
                "final_url_suffix": before.get("final_url_suffix") or ""}, None

    def shown(op, after):
        if not after.get("found"):
            return "MISSING"
        return f"{shown_suffix(after['final_url_suffix'])} (status {after['status']})"

    return dict(allowed=lambda op: {"ad_group_id", "final_url_suffix"}, validate=validate, read=read, build=build,
                expected=lambda op, before: {"final_url_suffix": op["final_url_suffix"], "status": before["status"]},
                expected_uses_before=True, describe=describe, undo=undo, shown=shown,
                note="ad group final URL suffix: applies to every click of the group from the next ad serve and "
                     "overrides the campaign suffix (it must carry the full UTM set); an ad level suffix, if any, "
                     "overrides it; auto-tagging (gclid) is not affected")


# ------------------------------------------------------------------ conversion goals
GOAL_NOTE = "conversion goals change what Smart Bidding optimises for and what the Conversions column counts"


GOAL_CATEGORIES = ("DEFAULT", "PAGE_VIEW", "PURCHASE", "SIGNUP", "DOWNLOAD", "ADD_TO_CART", "BEGIN_CHECKOUT",
                   "SUBSCRIBE_PAID", "PHONE_CALL_LEAD", "IMPORTED_LEAD", "SUBMIT_LEAD_FORM", "BOOK_APPOINTMENT",
                   "REQUEST_QUOTE", "GET_DIRECTIONS", "OUTBOUND_CLICK", "CONTACT", "ENGAGEMENT", "STORE_VISIT",
                   "STORE_SALE", "QUALIFIED_LEAD", "CONVERTED_LEAD", "YOUTUBE_FOLLOW_ON_VIEWS", "MESSAGE_LEAD",
                   "IN_APP_AD_REVENUE")
GOAL_ORIGINS = ("WEBSITE", "GOOGLE_HOSTED", "APP", "CALL_FROM_ADS", "STORE", "YOUTUBE_HOSTED", "LOCAL_SERVICES_ADS")


def _goal_part(op, key):
    allowed = GOAL_CATEGORIES if key == "category" else GOAL_ORIGINS
    return _choice(op, key, allowed)


def _h_conversion_action_primary():
    def validate(op):
        _require(op, "conversion_action_id"); _id(op, "conversion_action_id"); _bool(op, "primary")

    def read(ctx, op):
        rows = ctx.q("SELECT conversion_action.id, conversion_action.name, conversion_action.category, "
                     "conversion_action.origin, conversion_action.status, conversion_action.primary_for_goal "
                     f"FROM conversion_action WHERE conversion_action.id = {_id(op, 'conversion_action_id')}")
        if not rows:
            return {"found": False}
        r = rows[0]
        return {"found": True, "name": r["conversion_action.name"], "category": r["conversion_action.category"],
                "origin": r["conversion_action.origin"], "status": r["conversion_action.status"],
                "primary": bool(r["conversion_action.primary_for_goal"])}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        u = mo.conversion_action_operation.update
        u.resource_name = f"customers/{ctx.cid}/conversionActions/{_id(op, 'conversion_action_id')}"
        u.primary_for_goal = op["primary"]
        _mask(mo.conversion_action_operation.update_mask, "primary_for_goal")
        return mo

    def pv(v):
        return "primary" if v else "secondary"

    def undo(op, before):
        u = dict(op); u["primary"] = before["primary"]
        return u, None

    return dict(allowed=lambda op: {"conversion_action_id", "primary"}, validate=validate, read=read, build=build,
                expected=lambda op: {"primary": op["primary"]},
                describe=lambda op, b: (f"conversion action {op['conversion_action_id']} {b.get('name') or ''} "
                                        f"({b.get('category')}/{b.get('origin')})".strip(), "goal role",
                                        pv(b["primary"]), pv(op["primary"])),
                undo=undo, shown=lambda op, a: pv(a["primary"]) if a.get("found") else "MISSING", note=GOAL_NOTE)


def _goal_handler(kind, level):
    """level 'account' -> CustomerConversionGoal; 'campaign' -> CampaignConversionGoal. `biddable` true means the
    category/origin goal is used for bidding (shown as 'bid on'), false means it is not ('report only')."""
    res = "customer_conversion_goal" if level == "account" else "campaign_conversion_goal"
    keys = {"category", "origin", "biddable"} | ({"campaign_id"} if level == "campaign" else set())

    def validate(op):
        _require(op, "category", "origin")
        _goal_part(op, "category"); _goal_part(op, "origin"); _bool(op, "biddable")
        if level == "campaign":
            _require(op, "campaign_id"); _id(op, "campaign_id")

    def read(ctx, op):
        where = (f" WHERE {res}.campaign = 'customers/{ctx.cid}/campaigns/{_id(op, 'campaign_id')}'"
                 if level == "campaign" else "")
        rows = ctx.q(f"SELECT {res}.category, {res}.origin, {res}.biddable FROM {res}{where}")
        cat, org = op["category"].upper(), op["origin"].upper()
        hit = next((r for r in rows if r[f"{res}.category"] == cat and r[f"{res}.origin"] == org), None)
        if not hit:
            return {"found": False}
        return {"found": True, "biddable": bool(hit[f"{res}.biddable"])}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        field = f"{res}_operation"
        u = getattr(mo, field).update
        key = f"{op['category'].upper()}~{op['origin'].upper()}"
        u.resource_name = (f"customers/{ctx.cid}/customerConversionGoals/{key}" if level == "account" else
                           f"customers/{ctx.cid}/campaignConversionGoals/{_id(op, 'campaign_id')}~{key}")
        u.biddable = op["biddable"]
        _mask(getattr(mo, field).update_mask, "biddable")
        return mo

    def bv(v):
        return "bid on (in Conversions)" if v else "report only"

    def undo(op, before):
        u = dict(op); u["biddable"] = before["biddable"]
        return u, None

    where = (lambda op: "account default goals") if level == "account" else (lambda op: f"campaign {op['campaign_id']} goals")
    return dict(allowed=lambda op: keys, validate=validate, read=read, build=build,
                expected=lambda op: {"biddable": op["biddable"]},
                describe=lambda op, b: (f"{where(op)}: {op['category'].upper()}/{op['origin'].upper()}", "biddable",
                                        bv(b["biddable"]), bv(op["biddable"])),
                undo=undo, shown=lambda op, a: bv(a["biddable"]) if a.get("found") else "MISSING", note=GOAL_NOTE)


def _h_campaign_goal_level():
    def validate(op):
        _require(op, "campaign_id", "level"); _id(op, "campaign_id"); _choice(op, "level", ("CUSTOMER", "CAMPAIGN"))

    def read(ctx, op):
        rows = ctx.q("SELECT conversion_goal_campaign_config.goal_config_level FROM conversion_goal_campaign_config "
                     f"WHERE conversion_goal_campaign_config.campaign = "
                     f"'customers/{ctx.cid}/campaigns/{_id(op, 'campaign_id')}'")
        if not rows:
            return {"found": False}
        return {"found": True, "level": rows[0]["conversion_goal_campaign_config.goal_config_level"]}

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        u = mo.conversion_goal_campaign_config_operation.update
        u.resource_name = f"customers/{ctx.cid}/conversionGoalCampaignConfigs/{_id(op, 'campaign_id')}"
        u.goal_config_level = ctx.client.enums.GoalConfigLevelEnum[op["level"].upper()]
        _mask(mo.conversion_goal_campaign_config_operation.update_mask, "goal_config_level")
        return mo

    def lv(v):
        return {"CUSTOMER": "account default goals", "CAMPAIGN": "campaign-specific goals"}.get(v, v)

    def undo(op, before):
        u = dict(op); u["level"] = before["level"]
        return u, None

    return dict(allowed=lambda op: {"campaign_id", "level"}, validate=validate, read=read, build=build,
                expected=lambda op: {"level": op["level"].upper()},
                describe=lambda op, b: (f"campaign {op['campaign_id']}", "goal setting",
                                        lv(b["level"]), lv(op["level"].upper())),
                undo=undo, shown=lambda op, a: lv(a["level"]) if a.get("found") else "MISSING", note=GOAL_NOTE)


# ------------------------------------------------------------------ audiences (Search: observation / targeting)
def _audience_parent_entity(op):
    lvl = op.get("level")
    if lvl not in ("campaign", "ad_group"):
        raise PlanError(f"{op['kind']}: 'level' must be campaign or ad_group")
    return lvl


def _h_audience_add():
    def validate(op):
        _require(op, "level", "audience_type", "audience_id")
        ent = _audience_parent_entity(op)
        _parent(op, ent)
        if op["audience_type"] not in AUDIENCE_TYPES:
            raise PlanError(f"audience_add: 'audience_type' must be one of {', '.join(AUDIENCE_TYPES)}")
        _id(op, "audience_id")
        _paused_only(op)

    def allowed(op):
        ent = op.get("level") if op.get("level") in ("campaign", "ad_group") else "ad_group"
        return {"level", "audience_type", "audience_id", f"{ent}_id", f"{ent}_ref", "status"}

    def _res(ctx, op):
        _, _, coll, _ = AUDIENCE_TYPES[op["audience_type"]]
        return f"customers/{ctx.cid}/{coll}/{_id(op, 'audience_id')}"

    def read(ctx, op):
        ent = op["level"]
        how, v = _parent(op, ent)
        if how == "ref":
            return {"found": False, "parent_found": True}
        crit = "campaign_criterion" if ent == "campaign" else "ad_group_criterion"
        parent = ctx.q(f"SELECT {ent}.id, {ent}.name FROM {ent} WHERE {ent}.id = {v}")
        if not parent:
            return {"found": False, "parent_found": False}
        field, sub, coll, ctype = AUDIENCE_TYPES[op["audience_type"]]
        rows = ctx.q(f"SELECT {crit}.criterion_id, {crit}.{field}.{sub} FROM {crit} WHERE {ent}.id = {v} "
                     f"AND {crit}.type = {ctype} AND {crit}.negative = FALSE"
                     + (f" AND {crit}.status != 'REMOVED'" if ent == "ad_group" else ""))
        want = f"/{coll}/{_id(op, 'audience_id')}"
        dup = any(str(r.get(f"{crit}.{field}.{sub}") or "").endswith(want) for r in rows)
        return {"found": dup, "parent_found": True, "parent": parent[0][f"{ent}.name"]}

    def build(ctx, op, before):
        if not before.get("parent_found"):
            raise RefusedError(f"audience_add: {op['level']} not found")
        if before.get("found"):
            raise RefusedError(f"audience_add: {op['audience_type']} {op['audience_id']} is already on this {op['level']}")
        mo = ctx.client.get_type("MutateOperation")
        field, sub, _, _ = AUDIENCE_TYPES[op["audience_type"]]
        if op["level"] == "campaign":
            c = mo.campaign_criterion_operation.create
            c.campaign = _parent_resource(ctx, op, "campaign")
        else:
            c = mo.ad_group_criterion_operation.create
            c.ad_group = _parent_resource(ctx, op, "ad_group")
            c.status = ctx.client.enums.AdGroupCriterionStatusEnum.PAUSED
        setattr(getattr(c, field), sub, _res(ctx, op))
        return mo

    def readback(ctx, op, rn):
        crit = "campaign_criterion" if op["level"] == "campaign" else "ad_group_criterion"
        st = f", {crit}.status" if crit == "ad_group_criterion" else ""
        rows = ctx.q(f"SELECT {crit}.criterion_id{st} FROM {crit} WHERE {crit}.resource_name = '%s'"
                     % gaql_escape(rn)) if rn else []
        if not rows:
            return {"found": False}
        return {"found": True, "status": rows[0].get(f"{crit}.status")}

    def expected(op):
        return {"found": True, "status": "PAUSED"} if op["level"] == "ad_group" else {"found": True}

    def describe(op, before):
        st = " PAUSED" if op["level"] == "ad_group" else ""
        return (_parent_label(op, op["level"], before), "audience", "(absent)",
                f"{op['audience_type']} {op['audience_id']}{st} (mode: the {op['level'].replace('_', ' ')}'s audience "
                "setting, observation unless set to targeting)")

    def undo(op, before):
        return None, (f"remove {op['audience_type']} {op['audience_id']} from {op['level']} by hand if not wanted "
                      "(this tool never removes)")

    def shown(op, after):
        return ("present" + (f" {after['status']}" if after.get("status") else "")) if after.get("found") else "MISSING"

    return dict(allowed=allowed, validate=validate, read=read, build=build, expected=expected, describe=describe,
                undo=undo, readback=readback, shown=shown)


def _h_audience_mode():
    def validate(op):
        _require(op, "level", "mode")
        ent = _audience_parent_entity(op)
        _require(op, f"{ent}_id"); _id(op, f"{ent}_id")
        _choice(op, "mode", AUDIENCE_MODES)

    def read(ctx, op):
        ent = op["level"]
        rows = ctx.q(f"SELECT {ent}.id, {ent}.name, {ent}.targeting_setting.target_restrictions FROM {ent} "
                     f"WHERE {ent}.id = {_id(op, ent + '_id')}")
        if not rows:
            return {"found": False}
        cur = rows[0].get(f"{ent}.targeting_setting.target_restrictions") or []
        cur = [{"targeting_dimension": r.get("targeting_dimension"), "bid_only": bool(r.get("bid_only", False))}
               for r in cur]
        return {"found": True, "name": rows[0][f"{ent}.name"], "restrictions": cur, "mode": audience_mode_of(cur)}

    def build(ctx, op, before):
        ent = op["level"]
        field = "campaign_operation" if ent == "campaign" else "ad_group_operation"
        mo = ctx.client.get_type("MutateOperation")
        u = getattr(mo, field).update
        u.resource_name = f"customers/{ctx.cid}/{'campaigns' if ent == 'campaign' else 'adGroups'}/{_id(op, ent + '_id')}"
        _audience_restrictions(ctx.client, u, before["restrictions"], op["mode"].upper())
        _mask(getattr(mo, field).update_mask, "targeting_setting.target_restrictions")
        return mo

    def undo(op, before):
        if before["mode"] is None:
            return None, f"{op['level']} {op[op['level'] + '_id']}: audience setting was not set before; set it back by hand if needed"
        u = dict(op); u["mode"] = before["mode"]
        return u, None

    def mv(v):
        return {"OBSERVATION": "observation (bid only)", "TARGETING": "targeting (only these audiences see ads)",
                None: "not set"}[v]

    return dict(allowed=lambda op: {"level", "mode", f"{op.get('level')}_id"}, validate=validate, read=read,
                build=build, expected=lambda op: {"mode": op["mode"].upper()},
                describe=lambda op, b: (f"{op['level'].replace('_', ' ')} {op[op['level'] + '_id']} {b.get('name') or ''}".strip(),
                                        "audience setting", mv(b["mode"]), mv(op["mode"].upper())),
                undo=undo, shown=lambda op, a: mv(a["mode"]) if a.get("found") else "MISSING",
                note="TARGETING narrows who can see the ads to the listed audiences")


def _h_audience_status():
    q = ("SELECT ad_group.id, campaign.id, ad_group_criterion.criterion_id, ad_group_criterion.type, "
         "ad_group_criterion.status FROM ad_group_criterion WHERE ad_group.id = {ag} "
         "AND ad_group_criterion.criterion_id = {cr}")

    def validate(op):
        _require(op, "ad_group_id", "criterion_id", "status")
        _id(op, "ad_group_id"); _id(op, "criterion_id"); _status(op)

    def read(ctx, op):
        rows = ctx.q(q.format(ag=_id(op, "ad_group_id"), cr=_id(op, "criterion_id")))
        if not rows:
            return {"found": False}
        r = rows[0]
        if r["ad_group_criterion.type"] not in ("USER_LIST", "USER_INTEREST", "CUSTOM_AUDIENCE"):
            raise RefusedError(f"audience_status: criterion {op['criterion_id']} is a {r['ad_group_criterion.type']}, "
                               "not an audience (keywords use keyword_status)")
        b = {"found": True, "type": r["ad_group_criterion.type"], "status": r["ad_group_criterion.status"]}
        if _status(op) == "ENABLED":
            b["enable_impact"] = enable_impact(ctx, r["campaign.id"])
        return b

    def build(ctx, op, before):
        mo = ctx.client.get_type("MutateOperation")
        o = mo.ad_group_criterion_operation
        o.update.resource_name = f"customers/{ctx.cid}/adGroupCriteria/{_id(op, 'ad_group_id')}~{_id(op, 'criterion_id')}"
        o.update.status = ctx.client.enums.AdGroupCriterionStatusEnum[_status(op)]
        _mask(o.update_mask, "status")
        return mo

    def undo(op, before):
        u = dict(op); u["status"] = before["status"]
        return u, None

    return dict(allowed=lambda op: {"ad_group_id", "criterion_id", "status"}, validate=validate, read=read,
                build=build, expected=lambda op: {"status": _status(op)},
                describe=lambda op, b: (f"audience {b.get('type')} {op['criterion_id']} (ad group {op['ad_group_id']})",
                                        "status", b["status"], _status(op)), undo=undo)


KINDS = {
    "campaign_status": _status_handler(
        "campaign", "campaign_id",
        "SELECT campaign.id, campaign.name, campaign.status FROM campaign WHERE campaign.id = {id}",
        "customers/{cid}/campaigns/{id}", "campaign_operation", "CampaignStatusEnum", "campaign",
        lambda op, row: _id(op, "campaign_id")),
    "campaign_budget_amount": _h_budget(),
    "ad_group_status": _status_handler(
        "ad group", "ad_group_id",
        "SELECT ad_group.id, ad_group.name, ad_group.status, campaign.id FROM ad_group WHERE ad_group.id = {id}",
        "customers/{cid}/adGroups/{id}", "ad_group_operation", "AdGroupStatusEnum", "ad_group",
        lambda op, row: row["campaign.id"]),
    "keyword_add": _h_keyword_add(),
    "keyword_status": _h_keyword_existing("keyword_status", "status"),
    "keyword_cpc_bid": _h_keyword_existing("keyword_cpc_bid", "cpc"),
    "negative_keyword_add": _h_negative_add(),
    "shared_negative_add": _h_shared_negative(),
    "ad_status": _h_ad_status(),
    "audience_status": _h_audience_status(),
    "campaign_create": _h_campaign_create(),
    "ad_group_create": _h_ad_group_create(),
    "rsa_create": _h_rsa_create(),
    "audience_add": _h_audience_add(),
    "campaign_bidding": _h_campaign_bidding(),
    "audience_mode": _h_audience_mode(),
    "rename": _h_rename(),
    "campaign_final_url_suffix": _h_campaign_final_url_suffix(),
    "ad_group_final_url_suffix": _h_ad_group_final_url_suffix(),
    "conversion_action_primary": _h_conversion_action_primary(),
    "account_goal_biddable": _goal_handler("account_goal_biddable", "account"),
    "campaign_goal_biddable": _goal_handler("campaign_goal_biddable", "campaign"),
    "campaign_goal_level": _h_campaign_goal_level(),
}
CREATE_KINDS = ("keyword_add", "negative_keyword_add", "shared_negative_add", "campaign_create", "ad_group_create",
                "rsa_create", "audience_add")
STATUS_KINDS = ("campaign_status", "ad_group_status", "keyword_status", "ad_status", "audience_status")
REF_KINDS = {"campaign_create": "campaign", "ad_group_create": "ad_group"}  # kinds that define a `ref`
# Plan kinds. "changes" (also when plan_kind is absent): at most 25 operations, nothing may be ENABLED.
# "campaign_build": ONE new campaign tree (one campaign_create first, everything else hangs off its refs),
#   at most BUILD_MAX_OPS operations, one atomic request. "enable": only *_status ENABLED operations; executed only
#   on the owner's explicit command; the preview states the maximum monthly spend.
PLAN_KINDS = ("changes", "campaign_build", "enable")
BUILD_MAX_OPS = 200


# ---------------------------------------------------------------------------
# Plan handling
# ---------------------------------------------------------------------------
def load_plan(path):
    try:
        with open(path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except OSError as exc:
        raise PlanError(f"cannot read plan file {path!r}: {exc.strerror or exc}")
    except ValueError as exc:  # JSONDecodeError and bad UTF-8
        raise PlanError(f"plan file {path!r} is not valid JSON: {exc}")
    validate_plan(plan)
    return plan


def plan_kind(plan):
    return plan.get("plan_kind", "changes")


def validate_plan(plan, customer_id=None):
    ops = plan.get("operations") if isinstance(plan, dict) else None
    if not isinstance(ops, list) or not ops:
        raise PlanError("plan needs a non-empty 'operations' list")
    pk = plan_kind(plan)
    if pk not in PLAN_KINDS:
        raise PlanError(f"plan_kind must be one of {', '.join(PLAN_KINDS)} (absent = changes), got {pk!r}")
    if pk == "campaign_build" and len(ops) > BUILD_MAX_OPS:
        raise PlanError(f"campaign-build plan has {len(ops)} operations; the limit for one campaign tree is "
                        f"{BUILD_MAX_OPS}. Build fewer ad groups now and add the rest in later plans")
    if pk != "campaign_build" and len(ops) > MAX_OPS:
        raise PlanError(f"plan has {len(ops)} operations; the limit is {MAX_OPS}. Split it into separately approved plans")
    if customer_id and plan.get("customer_id") and "".join(c for c in str(plan["customer_id"]) if c.isdigit()) != customer_id:
        raise PlanError("plan customer_id differs from the configured account; this CLI writes only to the configured customer")
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            raise PlanError(f"operation {i}: must be an object")
        kind = op.get("kind")
        if kind not in KINDS:
            raise PlanError(f"operation {i}: unsupported kind {kind!r}; supported: {', '.join(KINDS)}")
        if kind in CREATE_KINDS and str(op.get("status", "PAUSED")).upper() != "PAUSED":
            raise PlanError(f"operation {i}: creates must be PAUSED")
        try:
            KINDS[kind]["validate"](op)
            extra = sorted(set(op) - {"kind"} - set(KINDS[kind]["allowed"](op)))
            if extra:
                hint = ""
                if kind == "negative_keyword_add" and any(k in ("ad_group_id", "campaign_id") for k in extra):
                    hint = f" (level={op.get('level')!r} uses only {'ad_group_id' if op.get('level') == 'ad_group' else 'campaign_id'})"
                raise PlanError(f"{kind}: unknown or misplaced field(s) {extra}; allowed: "
                                f"{sorted(set(KINDS[kind]['allowed'](op)) | {'kind'})}{hint}")
        except PlanError as e:
            raise PlanError(f"operation {i}: {e}")
    _validate_plan_kind(pk, ops)
    _validate_refs(ops)


def _is_enable(op):
    return op["kind"] in STATUS_KINDS and str(op.get("status")).upper() == "ENABLED"


def _validate_plan_kind(pk, ops):
    for i, op in enumerate(ops, 1):
        if pk == "enable" and not _is_enable(op):
            raise PlanError(f"operation {i}: an enable plan holds only status ENABLED operations "
                            f"({', '.join(STATUS_KINDS)}); never mix it with other changes")
        if pk != "enable" and _is_enable(op):
            raise PlanError(f"operation {i}: enabling is owner-only. Put it in its own plan with "
                            "\"plan_kind\": \"enable\"; that plan is executed only on the owner's explicit command")
        if op["kind"] == "campaign_create" and pk != "campaign_build":
            raise PlanError(f"operation {i}: campaign_create needs \"plan_kind\": \"campaign_build\"")
    if pk == "campaign_build":
        if ops[0]["kind"] != "campaign_create" or sum(op["kind"] == "campaign_create" for op in ops) != 1:
            raise PlanError("a campaign-build plan starts with exactly one campaign_create and holds no other")
        for i, op in enumerate(ops[1:], 2):
            uses_ref = any(op.get(f"{e}_ref") not in (None, "") for e in ("campaign", "ad_group"))
            if op["kind"] not in CREATE_KINDS or op["kind"] == "shared_negative_add" or not uses_ref:
                raise PlanError(f"operation {i}: a campaign-build plan holds only the new campaign's tree (creates "
                                "under its campaign_ref / ad_group_ref); changes to existing entities go in a separate plan")


def _validate_refs(ops):
    """Refs are defined by campaign_create / ad_group_create, unique, and used only after their definition and
    for the right entity. Keywords and negatives under a new parent must not repeat inside the plan."""
    defined, seen = {}, set()
    for i, op in enumerate(ops, 1):
        for ent in ("campaign", "ad_group"):
            r = op.get(f"{ent}_ref")
            if r not in (None, "") and defined.get(str(r)) != ent:
                raise PlanError(f"operation {i}: {ent}_ref {r!r} is not a {ent.replace('_', ' ')} created earlier in this plan")
        if op["kind"] in ("keyword_add", "negative_keyword_add"):
            parent = op.get("ad_group_ref") or op.get("campaign_ref")
            if parent:
                key = (op["kind"], str(parent), norm_text(op["text"]), _match(op))
                if key in seen:
                    raise PlanError(f"operation {i}: '{op['text']}' [{_match(op)}] repeats under the same new parent")
                seen.add(key)
        if op["kind"] in REF_KINDS:
            r = str(op["ref"])
            if r in defined:
                raise PlanError(f"operation {i}: ref {r!r} is defined twice")
            defined[r] = REF_KINDS[op["kind"]]


def plan_hash(customer_id, plan, before):
    blob = json.dumps({"customer_id": customer_id, "plan": plan, "before": before},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def read_before(ctx, plan):
    before = []
    for i, op in enumerate(plan["operations"], 1):
        b = KINDS[op["kind"]]["read"](ctx, op)
        if op["kind"] not in CREATE_KINDS and not b.get("found"):
            raise RefusedError(f"operation {i}: {op['kind']} target not found in the account")
        before.append(b)
    return before


def _uses_ref(op):
    return any(op.get(f"{e}_ref") not in (None, "") for e in ("campaign", "ad_group"))


def read_after(ctx, plan, resources, spans):
    """Read-back after execute. New entities (and creates under a new parent) are read by the resource name Google
    returned; everything else is re-read the same way as before the change."""
    after = []
    for op, (_, _, prim) in zip(plan["operations"], spans):
        h = KINDS[op["kind"]]
        if "readback" in h and (op["kind"] in ("campaign_create", "ad_group_create", "rsa_create", "audience_add")
                                or _uses_ref(op)):
            after.append(h["readback"](ctx, op, resources[prim] if prim < len(resources) else ""))
        else:
            after.append(h["read"](ctx, op))
    return after


def build_mutate_ops(ctx, plan, before):
    """All MutateOperations of the plan, in plan order (a create comes before anything that names it by ref).
    ctx.spans[i] = (first index, count, index of the entity to read back) for plan operation i."""
    ctx.refs, ctx.next_temp, ctx.spans = {}, -1, []
    mops = []
    for op, b in zip(plan["operations"], before):
        built = KINDS[op["kind"]]["build"](ctx, op, b)
        built = built if isinstance(built, list) else [built]
        ctx.spans.append((len(mops), len(built), len(mops) + KINDS[op["kind"]].get("primary", 0)))
        mops.extend(built)
    return mops


def describe_rows(plan, before):
    rows = []
    for i, (op, b) in enumerate(zip(plan["operations"], before), 1):
        ent, field, was, will = KINDS[op["kind"]]["describe"](op, b)
        undo_op, manual = KINDS[op["kind"]]["undo"](op, b)
        undo_txt = manual if manual else f"set {field} back to {was}"
        rows.append([str(i), op["kind"], ent, field, str(was), str(will), undo_txt])
    return rows


def monthly_delta_micros(plan, before):
    total = 0
    for op, b in zip(plan["operations"], before):
        if op["kind"] == "campaign_budget_amount":
            total += (micros(op["amount"]) - b["amount_micros"]) * MONTH_DAYS
    return total


def enable_impacts(before):
    """One entry per campaign whose budget an ENABLE in this plan can start spending (deduplicated)."""
    seen, out = set(), []
    for b in before:
        imp = b.get("enable_impact")
        if imp and imp["campaign_id"] not in seen:
            seen.add(imp["campaign_id"])
            out.append(imp)
    return out


def monthly_unlocked_micros(before):
    """Sum of daily budget x 30.4 over the campaigns above (DAILY budgets only)."""
    return sum(i["daily_budget_micros"] * MONTH_DAYS for i in enable_impacts(before)
               if i.get("found") and i.get("budget_period") == "DAILY")


def check_enable_plan(plan, before):
    """An enable plan must be able to state its monthly maximum: every campaign it touches has a readable DAILY budget."""
    if plan_kind(plan) != "enable":
        return
    for i in enable_impacts(before):
        if not i.get("found") or i.get("budget_period") != "DAILY":
            raise RefusedError(f"enable plan: campaign {i['campaign_id']} has no readable DAILY budget, so the monthly "
                               "maximum cannot be stated; the owner enables it by hand")


def build_summary(plan, api_ops, cur):
    ops = plan["operations"]
    camp = ops[0]
    count = {k: sum(op["kind"] == k for op in ops) for k in KINDS}
    negs = count["negative_keyword_add"]
    daily = micros(camp["daily_budget"])
    return [f"CAMPAIGN BUILD PLAN: one new campaign tree '{camp['name']}': {count['ad_group_create']} ad groups, "
            f"{count['keyword_add']} keywords, {negs} negatives, {count['rsa_create']} responsive search ads, "
            f"{count['audience_add']} audiences.",
            f"Size: {len(ops)} plan operations (a campaign-build plan may hold up to {BUILD_MAX_OPS}; other plans "
            f"{MAX_OPS}), sent as {api_ops} API operations in ONE atomic request: all of it is created or none.",
            "Everything is created PAUSED and spends nothing. It can spend only after a separate enable plan that the "
            f"owner commands: then up to {daily * MONTH_DAYS / 1_000_000:.2f}{cur} a month "
            f"(daily budget {daily / 1_000_000:.2f} x {MONTH_DAYS})."]


def format_preview(plan, before, customer_id, h, currency=None, api_ops=None):
    rows = describe_rows(plan, before)
    head = [["#", "kind", "entity", "field", "BEFORE", "AFTER", "UNDO"]]
    pk = plan_kind(plan)
    cur = f" {currency}" if currency else ""
    lines = [f"Account: customer {mask_id(customer_id)}  (all {len(rows)} operations listed below, none omitted)"]
    if pk == "enable":
        lines.append("ENABLE PLAN: this starts spending. Execute it ONLY on the owner's explicit command to enable "
                     "(a general OK or an approval of another plan is not that command).")
    if pk == "campaign_build":
        lines.extend(build_summary(plan, api_ops if api_ops is not None else len(rows), cur))
    lines.append(table(head + rows))
    notes = sorted({KINDS[op["kind"]]["note"] for op in plan["operations"] if KINDS[op["kind"]].get("note")})
    for n in notes:
        lines.append(f"Note: {n}")
    d = monthly_delta_micros(plan, before)
    if any(op["kind"] == "campaign_budget_amount" for op in plan["operations"]):
        lines.append(f"Estimated monthly spend effect of budget changes (delta x {MONTH_DAYS}): {d / 1_000_000:+.2f}{cur}")
    else:
        lines.append("Estimated monthly spend effect: none from budgets (no budget change in this plan)")
    imps = enable_impacts(before)
    for i in imps:
        if not i.get("found"):
            lines.append(f"ENABLE impact: campaign {i['campaign_id']} not readable; the spend it can unlock is UNKNOWN")
        elif i.get("budget_period") != "DAILY":
            lines.append(f"ENABLE impact: campaign {i['campaign_id']} {i['campaign_name']} (now {i['campaign_status']}) "
                         f"has a {i['budget_period']} budget; the monthly maximum cannot be computed")
        else:
            shared = " (shared budget)" if i.get("budget_shared") else ""
            lines.append(f"ENABLE impact: campaign {i['campaign_id']} {i['campaign_name']} (now {i['campaign_status']}) "
                         f"daily budget {money(i['daily_budget_micros'])}{shared}: up to "
                         f"{i['daily_budget_micros'] * MONTH_DAYS / 1_000_000:.2f}{cur} a month once it can run "
                         f"(daily x {MONTH_DAYS})")
    if imps:
        lines.append(f"Max monthly spend unlocked by the enables in this plan: {monthly_unlocked_micros(before) / 1_000_000:.2f}{cur}")
    lines.append(f"planHash: {h}")
    if pk == "enable":
        lines.append("Owner approval for this planHash must be the owner's own command to enable, recorded in the task.")
    return "\n".join(lines)


def _paths(plan_path):
    stem = plan_path[:-5] if plan_path.endswith(".json") else plan_path
    return stem + ".preview.json", stem + ".undo.json"


def _currency(ctx):
    try:
        rows = ctx.q("SELECT customer.currency_code FROM customer")
        return rows[0]["customer.currency_code"] if rows else None
    except Exception:  # noqa: BLE001
        return None


def undo_plan(plan, before):
    """Undo of a plan. Re-enabling something is never mixed into it: those operations go to `enable_operations`,
    which become a separate enable plan only on the owner's command."""
    undo_ops, enable_ops, manual = [], [], []
    for op, b in zip(plan["operations"], before):
        u, m = KINDS[op["kind"]]["undo"](op, b)
        if u:
            (enable_ops if _is_enable(u) else undo_ops).append(u)
        if m:
            manual.append(m)
    out = {"description": "UNDO of: " + str(plan.get("description", "")), "operations": undo_ops,
           "manual_steps": manual}
    if enable_ops:
        out["enable_operations"] = enable_ops
        manual.append("re-enabling is owner-only: `enable_operations` go into a separate plan with "
                      "\"plan_kind\": \"enable\", executed only on the owner's explicit command")
    return out


def preview(ctx, plan_path, plan=None, out=print):
    plan = plan or load_plan(plan_path)
    validate_plan(plan, ctx.cid)
    before = read_before(ctx, plan)
    check_enable_plan(plan, before)
    mops = build_mutate_ops(ctx, plan, before)
    # validate_only changes nothing, so a transient error may be retried here.
    with_backoff(lambda: ctx.ga.mutate(request={"customer_id": ctx.cid, "mutate_operations": mops,
                                                "partial_failure": False, "validate_only": True},
                                       timeout=MUTATE_TIMEOUT))
    h = plan_hash(ctx.cid, plan, before)
    text = format_preview(plan, before, ctx.cid, h, _currency(ctx), api_ops=len(mops))
    out(text)
    out("Google validate_only: OK (nothing was changed)")
    pp, _ = _paths(plan_path)
    with open(pp, "w", encoding="utf-8") as fh:
        json.dump({"planHash": h, "customerId": ctx.cid, "planKind": plan_kind(plan), "apiOperations": len(mops),
                   "plan": plan, "before": before, "validateOnly": "ok", "estimatedMonthlySpendDelta": monthly_delta_micros(plan, before) / 1_000_000,
                   "maxMonthlySpendUnlocked": monthly_unlocked_micros(before) / 1_000_000},
                  fh, indent=2, ensure_ascii=False)
    out(f"wrote {pp}")
    return h


def _drift_report(plan_path, plan, before):
    pp, _ = _paths(plan_path)
    if not os.path.exists(pp):
        return "no preview file found to compare against"
    with open(pp, encoding="utf-8") as fh:
        prev = json.load(fh)
    lines = []
    if prev.get("plan") != plan:
        lines.append("the plan file was edited after the preview")
    for i, (a, b) in enumerate(zip(prev.get("before", []), before), 1):
        if a != b:
            lines.append(f"operation {i}: before values changed in the account: preview {json.dumps(a, sort_keys=True)} -> now {json.dumps(b, sort_keys=True)}")
    return "; ".join(lines) or "hash differs"


def _result_resources(resp, n):
    out = []
    for r in list(getattr(resp, "mutate_operation_responses", []) or [])[:n]:
        name = ""
        for attr in ("campaign_result", "campaign_budget_result", "ad_group_result", "ad_group_criterion_result",
                     "campaign_criterion_result", "shared_criterion_result", "ad_group_ad_result",
                     "conversion_action_result", "customer_conversion_goal_result", "campaign_conversion_goal_result",
                     "conversion_goal_campaign_config_result"):
            sub = getattr(r, attr, None)
            rn = getattr(sub, "resource_name", "") if sub is not None else ""
            if isinstance(rn, str) and rn:
                name = rn
                break
        out.append(name)
    return out


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)


def _state_unknown(out, undo, up, reason, resources=(), request_id=None):
    """Loud block + record of everything known, then exit code 4. The mutate is never retried."""
    created = [r for r in resources if r]
    undo.update({"state": "UNKNOWN", "reason": reason, "created_resources": created, "request_id": request_id})
    _write_json(up, undo)
    out("=" * 70)
    out("STATE UNKNOWN - the change MAY HAVE BEEN APPLIED")
    out(f"Reason: {mask_text(reason)}")
    if request_id:
        out(f"Google request id: {request_id}")
    if created:
        out("Created resources known so far: " + ", ".join(mask_text(r) for r in created))
    out("Do this before anything else: re-read the affected entities with `gads query` "
        "(status, budget, keywords) and compare with the preview.")
    out("Do NOT run --execute again for this plan and do not retry the change blindly.")
    out(f"Everything known was written to {up}")
    out("=" * 70)
    raise StateUnknownError(reason)


def execute(ctx, plan_path, approved_hash, out=print):
    plan = load_plan(plan_path)
    validate_plan(plan, ctx.cid)
    if not approved_hash:
        raise RefusedError("--execute needs --approved-hash <planHash> from the approved preview")
    before = read_before(ctx, plan)
    h = plan_hash(ctx.cid, plan, before)
    if h != approved_hash:
        raise RefusedError("approved hash does not match the current plan + live state. "
                           f"Approved {approved_hash[:12]}..., now {h[:12]}.... Cause: {_drift_report(plan_path, plan, before)}. "
                           "Run a new preview and get a new approval.")
    check_enable_plan(plan, before)
    mops = build_mutate_ops(ctx, plan, before)
    spans = list(ctx.spans)
    _, up = _paths(plan_path)
    undo = undo_plan(plan, before)
    undo.update({"state": "executing", "planHash": h})
    _write_json(up, undo)
    # One batch, partial failure off: all-or-nothing. Never retried (creates are not idempotent).
    try:
        resp = ctx.ga.mutate(request={"customer_id": ctx.cid, "mutate_operations": mops, "partial_failure": False},
                             timeout=MUTATE_TIMEOUT)
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
        rid = getattr(exc, "request_id", None)
        if isinstance(exc, Exception) and rejected_by_google(exc):
            undo.update({"state": "NOT APPLIED (rejected by Google)", "request_id": rid})
            _write_json(up, undo)
            out("Google rejected the whole batch (partial failure is off): nothing was changed."
                + (f" Request id: {rid}" if rid else ""))
            raise
        _state_unknown(out, undo, up, f"the mutate call ended without a clear answer ({type(exc).__name__}: "
                                      f"{mask_text(str(exc))[:200]})", request_id=rid)
    resources = _result_resources(resp, len(mops))
    try:
        after = read_after(ctx, plan, resources, spans)  # re-read every changed entity
    except Exception as exc:  # noqa: BLE001
        _state_unknown(out, undo, up, "the mutate call returned success but the read-back failed "
                                      f"({type(exc).__name__}: {mask_text(str(exc))[:200]})", resources)
    rows, ok_all = [], True
    for i, (op, a) in enumerate(zip(plan["operations"], after), 1):
        h_ = KINDS[op["kind"]]
        exp = h_["expected"](op, before[i - 1]) if h_.get("expected_uses_before") else h_["expected"](op)
        ok = all(a.get(k) == v for k, v in exp.items())
        ok_all &= ok
        ent, field, was, will = h_["describe"](op, before[i - 1])
        if "shown" in h_:
            shown = h_["shown"](op, a)
        else:
            shown = a.get("status") if field == "status" else (money(a.get("amount_micros")) if field == "daily budget"
                    else (money(a.get("cpc_bid_micros")) if field == "cpc bid" else ("present" if a.get("found") else "MISSING")))
        prim = spans[i - 1][2]
        rows.append([str(i), ent, field, str(was), str(will), str(shown), "verified" if ok else "MISMATCH",
                     mask_text(resources[prim]) if prim < len(resources) else ""])
    out(table([["#", "entity", "field", "BEFORE", "APPROVED", "AFTER (read back)", "state", "resource"]] + rows))
    undo.update({"state": "applied" if ok_all else "applied, READBACK MISMATCH", "applied_resources": resources,
                 "created_resources": [r for op, (start, n, _) in zip(plan["operations"], spans)
                                       if op["kind"] in CREATE_KINDS for r in resources[start:start + n] if r]})
    _write_json(up, undo)
    out(f"undo plan: {up}")
    if not ok_all:
        out("READBACK MISMATCH: stop, do not continue with other batches, report to the owner.")
    return ok_all
