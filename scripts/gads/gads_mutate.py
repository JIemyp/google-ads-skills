"""Safe write workflow: PREVIEW (default) then EXECUTE with an approved hash.

Plan file (JSON): {"description": "...", "operations": [ {"kind": "...", ...}, ... ]}
Money fields (`amount`, `cpc_bid`) are in account currency units, never micros.
Supported kinds:
  campaign_status        campaign_id, status (PAUSED|ENABLED)
  campaign_budget_amount campaign_id, amount            (refused for shared budgets)
  ad_group_status        ad_group_id, status
  keyword_add            ad_group_id, text, match_type, [cpc_bid], [status=PAUSED only]
  keyword_status         ad_group_id, criterion_id, status
  keyword_cpc_bid        ad_group_id, criterion_id, cpc_bid
  negative_keyword_add   level (ad_group|campaign), ad_group_id|campaign_id, text, match_type
  shared_negative_add    shared_set_id, text, match_type
  ad_status              ad_group_id, ad_id, status
"""
import hashlib
import json
import math
import os

from gads_common import (MUTATE_TIMEOUT, PlanError, RefusedError, StateUnknownError, mask_id,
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


def _h_keyword_add():
    def validate(op):
        _require(op, "ad_group_id", "text", "match_type")
        _id(op, "ad_group_id"); _match(op)
        st = str(op.get("status", "PAUSED")).upper()
        if st != "PAUSED":
            raise PlanError(f"keyword_add: new keywords must be created PAUSED, got {op.get('status')!r}")
        if "cpc_bid" in op:
            _positive(op, "cpc_bid")

    def read(ctx, op):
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
        c.ad_group = f"customers/{ctx.cid}/adGroups/{_id(op, 'ad_group_id')}"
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
        return (f"ad group {op['ad_group_id']} {before.get('ad_group') or ''}".strip(), "keyword",
                "(absent)", f"[{_match(op)}] {op['text']} PAUSED{bid}")

    def undo(op, before):
        return None, f"remove keyword [{_match(op)}] '{op['text']}' from ad group {op['ad_group_id']} (it was created PAUSED; the API plan format has no remove)"

    def shown(op, after):
        if not after.get("found"):
            return "MISSING"
        return f"present {after.get('status')}" + (f" cpc {money(after.get('cpc_bid_micros'))}" if "cpc_bid" in op else "")

    return dict(allowed=lambda op: {"ad_group_id", "text", "match_type", "cpc_bid", "status"}, validate=validate,
                read=read, build=build, expected=expected, describe=describe, undo=undo, shown=shown)


def _h_negative_add():
    def pid(op):
        return op["ad_group_id"] if op["level"] == "ad_group" else op["campaign_id"]

    def allowed(op):
        return {"level", "text", "match_type", "ad_group_id" if op.get("level") == "ad_group" else "campaign_id"}

    def validate(op):
        _require(op, "level", "text", "match_type")
        _match(op)
        if op["level"] == "ad_group":
            _require(op, "ad_group_id"); _id(op, "ad_group_id")
        elif op["level"] == "campaign":
            _require(op, "campaign_id"); _id(op, "campaign_id")
        else:
            raise PlanError("negative_keyword_add: level must be ad_group or campaign")

    def read(ctx, op):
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
            c.ad_group = f"customers/{ctx.cid}/adGroups/{_id(op, 'ad_group_id')}"
        else:
            c = mo.campaign_criterion_operation.create
            c.campaign = f"customers/{ctx.cid}/campaigns/{_id(op, 'campaign_id')}"
        c.negative = True
        c.keyword.text = op["text"]
        c.keyword.match_type = ctx.client.enums.KeywordMatchTypeEnum[_match(op)]
        return mo

    def describe(op, before):
        return (f"{op['level']} {pid(op)} {before.get('parent') or ''}".strip(), "negative keyword",
                "(absent)", f"[{_match(op)}] {op['text']}")

    def undo(op, before):
        return None, f"remove negative [{_match(op)}] '{op['text']}' from {op['level']} {pid(op)}"

    return dict(allowed=allowed, validate=validate, read=read, build=build, expected=lambda op: {"found": True},
                describe=describe, undo=undo)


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
}
CREATE_KINDS = ("keyword_add", "negative_keyword_add", "shared_negative_add")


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


def validate_plan(plan, customer_id=None):
    ops = plan.get("operations") if isinstance(plan, dict) else None
    if not isinstance(ops, list) or not ops:
        raise PlanError("plan needs a non-empty 'operations' list")
    if len(ops) > MAX_OPS:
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


def build_mutate_ops(ctx, plan, before):
    return [KINDS[op["kind"]]["build"](ctx, op, b) for op, b in zip(plan["operations"], before)]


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


def format_preview(plan, before, customer_id, h, currency=None):
    rows = describe_rows(plan, before)
    head = [["#", "kind", "entity", "field", "BEFORE", "AFTER", "UNDO"]]
    lines = [f"Account: customer {mask_id(customer_id)}  (all {len(rows)} operations listed below, none omitted)",
             table(head + rows)]
    d = monthly_delta_micros(plan, before)
    cur = f" {currency}" if currency else ""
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
    undo_ops, manual = [], []
    for op, b in zip(plan["operations"], before):
        u, m = KINDS[op["kind"]]["undo"](op, b)
        if u:
            undo_ops.append(u)
        if m:
            manual.append(m)
    return {"description": "UNDO of: " + str(plan.get("description", "")), "operations": undo_ops,
            "manual_steps": manual}


def preview(ctx, plan_path, plan=None, out=print):
    plan = plan or load_plan(plan_path)
    validate_plan(plan, ctx.cid)
    before = read_before(ctx, plan)
    mops = build_mutate_ops(ctx, plan, before)
    # validate_only changes nothing, so a transient error may be retried here.
    with_backoff(lambda: ctx.ga.mutate(request={"customer_id": ctx.cid, "mutate_operations": mops,
                                                "partial_failure": False, "validate_only": True},
                                       timeout=MUTATE_TIMEOUT))
    h = plan_hash(ctx.cid, plan, before)
    text = format_preview(plan, before, ctx.cid, h, _currency(ctx))
    out(text)
    out("Google validate_only: OK (nothing was changed)")
    pp, _ = _paths(plan_path)
    with open(pp, "w", encoding="utf-8") as fh:
        json.dump({"planHash": h, "customerId": ctx.cid, "plan": plan, "before": before,
                   "validateOnly": "ok", "estimatedMonthlySpendDelta": monthly_delta_micros(plan, before) / 1_000_000,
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
                     "campaign_criterion_result", "shared_criterion_result", "ad_group_ad_result"):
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
    mops = build_mutate_ops(ctx, plan, before)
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
        after = read_before(ctx, plan)  # re-read every changed entity
    except Exception as exc:  # noqa: BLE001
        _state_unknown(out, undo, up, "the mutate call returned success but the read-back failed "
                                      f"({type(exc).__name__}: {mask_text(str(exc))[:200]})", resources)
    rows, ok_all = [], True
    for i, (op, a) in enumerate(zip(plan["operations"], after), 1):
        h_ = KINDS[op["kind"]]
        exp = h_["expected"](op)
        ok = all(a.get(k) == v for k, v in exp.items())
        ok_all &= ok
        ent, field, was, will = h_["describe"](op, before[i - 1])
        if "shown" in h_:
            shown = h_["shown"](op, a)
        else:
            shown = a.get("status") if field == "status" else (money(a.get("amount_micros")) if field == "daily budget"
                    else (money(a.get("cpc_bid_micros")) if field == "cpc bid" else ("present" if a.get("found") else "MISSING")))
        rows.append([str(i), ent, field, str(was), str(will), str(shown), "verified" if ok else "MISMATCH",
                     mask_text(resources[i - 1]) if i - 1 < len(resources) else ""])
    out(table([["#", "entity", "field", "BEFORE", "APPROVED", "AFTER (read back)", "state", "resource"]] + rows))
    undo.update({"state": "applied" if ok_all else "applied, READBACK MISMATCH", "applied_resources": resources,
                 "created_resources": [r for op, r in zip(plan["operations"], resources) if op["kind"] in CREATE_KINDS and r]})
    _write_json(up, undo)
    out(f"undo plan: {up}")
    if not ok_all:
        out("READBACK MISMATCH: stop, do not continue with other batches, report to the owner.")
    return ok_all
