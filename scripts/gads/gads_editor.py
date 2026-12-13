"""JSON -> Google Ads Editor import CSV, with per-row validation.

Input JSON (any of the sections):
{
  "campaigns": [{"name","daily_budget","max_cpc_limit","locations":[2840|"United States",..],"languages":["en",..],
                 "eu_political_ads":false,"final_url_suffix"?,"status"?:"Paused"}],     # new Search campaigns
  "ad_groups": [{"campaign","name","max_cpc"?,"status"?:"Paused"}],
  "keywords":  [{"campaign","ad_group","text","match_type":"EXACT|PHRASE|BROAD","max_cpc"?,"final_url"?}],
  "negatives": [{"campaign","ad_group"?,"text","match_type"}],      # no ad_group = campaign-level negative
  "rsa_ads":   [{"campaign","ad_group","final_url","headlines":[..],"descriptions":[..],"path1"?,"path2"?}]
}
Everything is created Paused. One CSV per section is written, as before. When "campaigns" or "ad_groups" is
present, one more file, editor-import.csv, carries every row (campaign settings, locations, ad groups, keywords,
negatives, ads) under one header, so a whole build is one Editor import. In that mode every campaign and ad group
a row refers to must be declared in "campaigns" / "ad_groups" (otherwise Editor would create it with its defaults,
which are not guaranteed to be Paused). New campaigns are always: Campaign type Search, Networks Google Search only,
Budget daily, Bid strategy Maximize clicks with a Maximum CPC bid limit, targeting by presence ("people in" the
locations), an explicit EU political ads declaration. Locations: integer = Google geo target id (2840 USA,
2826 UK, 2804 Ukraine) written to "Location ID"; text = location name written to "Location".
Campaign and Ad Group names must match the account EXACTLY (copy them from a gads query): Editor creates a NEW
campaign / ad group for a name it does not know. Files are UTF-8 without BOM; that and the column names are
not verified against a live Editor import (see HANDOFF.md).

Editor columns (documented in HANDOFF.md):
  keywords : Campaign, Ad Group, Keyword, Criterion Type, Status, Max CPC, Final URL
  negatives: Campaign, Ad Group, Keyword, Criterion Type          (Criterion Type e.g. "Negative Exact" / "Campaign Negative Phrase")
  rsa_ads  : Campaign, Ad Group, Ad type, Status, Final URL, Path 1, Path 2, Headline 1..15, Description 1..4
"""
import csv
import io
import math
import re
import unicodedata

MAX_HEADLINES, MIN_HEADLINES, HEADLINE_LEN = 15, 3, 30
MAX_DESCRIPTIONS, MIN_DESCRIPTIONS, DESCRIPTION_LEN = 4, 2, 90
PATH_LEN = 15
KEYWORD_LEN = 80
KEYWORD_WORDS = 10

KEYWORD_HEADERS = ["Campaign", "Ad Group", "Keyword", "Criterion Type", "Status", "Max CPC", "Final URL"]
NEGATIVE_HEADERS = ["Campaign", "Ad Group", "Keyword", "Criterion Type"]
RSA_HEADERS = (["Campaign", "Ad Group", "Ad type", "Status", "Final URL", "Path 1", "Path 2"]
               + [f"Headline {i}" for i in range(1, MAX_HEADLINES + 1)]
               + [f"Description {i}" for i in range(1, MAX_DESCRIPTIONS + 1)])

MATCH_LABEL = {"EXACT": "Exact", "PHRASE": "Phrase", "BROAD": "Broad"}

# Campaign-settings values written for every new campaign. The column names follow Google's "CSV file columns"
# article for Editor. TARGETING_METHOD and EU_POLITICAL values are Editor UI labels that the article does not list:
# CONFIRMED AT THE RELEASE IMPORT (owner decision 13.12). If Editor rejects them there, fix them here, in one place,
# before the import.
CAMPAIGN_TYPE = "Search"
NETWORKS = "Google Search"                      # Search only: no Search Partners, no Display
BUDGET_TYPE = "Daily"
BID_STRATEGY = "Maximize clicks"
TARGETING_METHOD = "Location of presence"       # "people in or regularly in" the targeted locations
EU_POLITICAL = {False: "Doesn't have EU political ads", True: "Has EU political ads"}
CAMPAIGN_NAME_LEN = 255
LANG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")

CAMPAIGN_HEADERS = ["Campaign", "Campaign Type", "Networks", "Budget", "Budget type", "Bid Strategy Type",
                    "Maximum CPC bid limit", "Languages", "Targeting method", "EU political ads",
                    "Final URL suffix", "Campaign Status"]
LOCATION_HEADERS = ["Campaign", "Location ID", "Location"]
AD_GROUP_HEADERS = ["Campaign", "Ad Group", "Ad Group Status", "Max CPC"]


def _s(v):
    return "" if v is None else str(v).strip()


def width(text):
    """Length as Google counts ad text: East Asian Wide / Fullwidth characters count 2, the rest 1."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _match(row, errs):
    m = _s(row.get("match_type")).upper()
    if m not in MATCH_LABEL:
        errs.append(f"match_type must be EXACT, PHRASE or BROAD (got {row.get('match_type')!r})")
        return None
    return m


def _status(row, errs):
    st = _s(row.get("status") or "Paused")
    if st.lower() != "paused":
        errs.append(f"status must be Paused (new entities are never created enabled), got {st!r}")


def _url(row, errs, required):
    u = _s(row.get("final_url"))
    if required and not u:
        errs.append("final_url is required")
    elif u and not u.lower().startswith(("http://", "https://")):
        errs.append(f"final_url must start with http:// or https:// (got {u!r})")
    return u


def _positive(row, field, errs, required):
    v = _s(row.get(field))
    if not v:
        if required:
            errs.append(f"{field} is required")
        return ""
    try:
        f = float(v)
        if isinstance(row.get(field), bool) or not math.isfinite(f) or f <= 0:
            raise ValueError
    except ValueError:
        errs.append(f"{field} must be a positive, finite number (nan and inf are refused), got {row.get(field)!r}")
        return ""
    return v


def _campaigns(data, sections, err):
    names = set()
    for i, r in enumerate(data.get("campaigns", []), 1):
        e = []
        name = _s(r.get("name"))
        if not name:
            e.append("name is required")
        elif len(name) > CAMPAIGN_NAME_LEN:
            e.append(f"name longer than {CAMPAIGN_NAME_LEN} characters")
        elif name.lower() in names:
            e.append(f"duplicate campaign name {name!r}")
        _status(r, e)
        budget = _positive(r, "daily_budget", e, True)
        limit = _positive(r, "max_cpc_limit", e, True)
        locs = r.get("locations")
        if not isinstance(locs, list) or not locs:
            e.append("locations must be a non-empty list (geo target ids such as 2840, or location names)")
            locs = []
        loc_rows = []
        for n, loc in enumerate(locs, 1):
            if isinstance(loc, bool):
                e.append(f"location {n} is not an id or a name")
            elif isinstance(loc, int) or (isinstance(loc, str) and loc.strip().isdigit()):
                loc_rows.append({"Location ID": str(int(loc)), "Location": ""})
            elif isinstance(loc, str) and loc.strip():
                loc_rows.append({"Location ID": "", "Location": loc.strip()})
            else:
                e.append(f"location {n} is not an id or a name")
        if len({(x["Location ID"], x["Location"].lower()) for x in loc_rows}) != len(loc_rows):
            e.append("duplicate locations")
        langs = r.get("languages")
        if not isinstance(langs, list) or not langs:
            e.append("languages must be a non-empty list of language codes, e.g. [\"en\"]")
            langs = []
        langs = [_s(x) for x in langs]
        bad = [x for x in langs if not LANG_RE.match(x)]
        if bad:
            e.append(f"languages must be Editor language codes such as en, uk, de (got {bad!r})")
        eu = r.get("eu_political_ads")
        if not isinstance(eu, bool):
            e.append("eu_political_ads is required and must be true or false (the EU political ads declaration)")
        suffix = _s(r.get("final_url_suffix"))
        if suffix.startswith(("?", "&")):
            e.append("final_url_suffix must not start with ? or & (Google adds the separator)")
        elif any(ch.isspace() for ch in suffix):
            e.append("final_url_suffix must not contain spaces")
        if e:
            err("campaigns", i, e)
            continue
        names.add(name.lower())
        sections["campaigns"].append({"Campaign": name, "Campaign Type": CAMPAIGN_TYPE, "Networks": NETWORKS,
                                      "Budget": budget, "Budget type": BUDGET_TYPE, "Bid Strategy Type": BID_STRATEGY,
                                      "Maximum CPC bid limit": limit, "Languages": ";".join(langs),
                                      "Targeting method": TARGETING_METHOD, "EU political ads": EU_POLITICAL[eu],
                                      "Final URL suffix": suffix, "Campaign Status": "Paused"})
        sections["locations"].extend(dict(x, Campaign=name) for x in loc_rows)

    groups = set()
    for i, r in enumerate(data.get("ad_groups", []), 1):
        e = []
        for f in ("campaign", "name"):
            if not _s(r.get(f)):
                e.append(f"{f} is required")
        _status(r, e)
        cpc = _positive(r, "max_cpc", e, False)
        key = (_s(r.get("campaign")).lower(), _s(r.get("name")).lower())
        if not e and key in groups:
            e.append(f"duplicate ad group {r.get('name')!r} in campaign {r.get('campaign')!r}")
        if e:
            err("ad_groups", i, e)
            continue
        groups.add(key)
        sections["ad_groups"].append({"Campaign": _s(r["campaign"]), "Ad Group": _s(r["name"]),
                                      "Ad Group Status": "Paused", "Max CPC": cpc})


def _check_references(data, err):
    """Combined mode: every campaign / ad group a row names must be declared, so nothing is created by default."""
    camps = {_s(c.get("name")).lower() for c in data.get("campaigns", []) if isinstance(c, dict)}
    groups = {(_s(g.get("campaign")).lower(), _s(g.get("name")).lower())
              for g in data.get("ad_groups", []) if isinstance(g, dict)}
    for sec in ("ad_groups", "keywords", "negatives", "rsa_ads"):
        for i, r in enumerate(data.get(sec, []), 1):
            if not isinstance(r, dict):
                continue
            c, g = _s(r.get("campaign")).lower(), _s(r.get("ad_group")).lower()
            if c and c not in camps:
                err(sec, i, [f"campaign {r.get('campaign')!r} is not declared in campaigns"])
            elif sec != "ad_groups" and g and (c, g) not in groups:
                err(sec, i, [f"ad group {r.get('ad_group')!r} of campaign {r.get('campaign')!r} "
                             "is not declared in ad_groups"])


def convert(data):
    """Return ({section: [row dicts]}, [error strings]). Errors are 'section[i]: message'."""
    sections, errors = {"keywords": [], "negatives": [], "rsa_ads": []}, []

    def err(sec, i, msgs):
        errors.extend(f"{sec}[{i}]: {m}" for m in msgs)

    combined = bool(data.get("campaigns") or data.get("ad_groups"))
    if combined:
        sections.update({"campaigns": [], "locations": [], "ad_groups": []})
        for sec in ("campaigns", "ad_groups"):
            if not isinstance(data.get(sec, []), list):
                errors.append(f"{sec}: must be a list")
        if not errors:
            _campaigns(data, sections, err)
            _check_references(data, err)

    for i, r in enumerate(data.get("keywords", []), 1):
        e = []
        for f in ("campaign", "ad_group", "text"):
            if not _s(r.get(f)):
                e.append(f"{f} is required")
        if len(_s(r.get("text"))) > KEYWORD_LEN:
            e.append(f"keyword longer than {KEYWORD_LEN} characters")
        if len(_s(r.get("text")).split()) > KEYWORD_WORDS:
            e.append(f"keyword has more than {KEYWORD_WORDS} words")
        m = _match(r, e)
        _status(r, e)
        url = _url(r, e, False)
        cpc = _s(r.get("max_cpc"))
        if cpc:
            try:
                if not math.isfinite(float(cpc)) or float(cpc) <= 0:
                    raise ValueError
            except ValueError:
                e.append("max_cpc must be a positive, finite number (nan and inf are refused)")
        if e:
            err("keywords", i, e)
            continue
        sections["keywords"].append({"Campaign": _s(r["campaign"]), "Ad Group": _s(r["ad_group"]),
                                     "Keyword": _s(r["text"]), "Criterion Type": MATCH_LABEL[m],
                                     "Status": "Paused", "Max CPC": cpc, "Final URL": url})

    for i, r in enumerate(data.get("negatives", []), 1):
        e = []
        for f in ("campaign", "text"):
            if not _s(r.get(f)):
                e.append(f"{f} is required")
        m = _match(r, e)
        if e:
            err("negatives", i, e)
            continue
        ag = _s(r.get("ad_group"))
        ctype = (f"Negative {MATCH_LABEL[m]}" if ag else f"Campaign Negative {MATCH_LABEL[m]}")
        sections["negatives"].append({"Campaign": _s(r["campaign"]), "Ad Group": ag,
                                      "Keyword": _s(r["text"]), "Criterion Type": ctype})

    for i, r in enumerate(data.get("rsa_ads", []), 1):
        e = []
        for f in ("campaign", "ad_group"):
            if not _s(r.get(f)):
                e.append(f"{f} is required")
        url = _url(r, e, True)
        _status(r, e)
        heads = [_s(h) for h in (r.get("headlines") or [])]
        descs = [_s(d) for d in (r.get("descriptions") or [])]
        if not MIN_HEADLINES <= len(heads) <= MAX_HEADLINES:
            e.append(f"needs {MIN_HEADLINES}-{MAX_HEADLINES} headlines, got {len(heads)}")
        if not MIN_DESCRIPTIONS <= len(descs) <= MAX_DESCRIPTIONS:
            e.append(f"needs {MIN_DESCRIPTIONS}-{MAX_DESCRIPTIONS} descriptions, got {len(descs)}")
        for n, h in enumerate(heads, 1):
            if not h:
                e.append(f"headline {n} is empty")
            elif width(h) > HEADLINE_LEN:
                e.append(f"headline {n} is {width(h)} characters (max {HEADLINE_LEN}; wide characters count 2): {h!r}")
        for n, d in enumerate(descs, 1):
            if not d:
                e.append(f"description {n} is empty")
            elif width(d) > DESCRIPTION_LEN:
                e.append(f"description {n} is {width(d)} characters (max {DESCRIPTION_LEN}; wide characters count 2): {d!r}")
        if len({h.lower() for h in heads if h}) != len([h for h in heads if h]):
            e.append("duplicate headlines")
        for p in ("path1", "path2"):
            if width(_s(r.get(p))) > PATH_LEN:
                e.append(f"{p} longer than {PATH_LEN} characters (wide characters count 2)")
        if e:
            err("rsa_ads", i, e)
            continue
        row = {"Campaign": _s(r["campaign"]), "Ad Group": _s(r["ad_group"]), "Ad type": "Responsive search ad",
               "Status": "Paused", "Final URL": url, "Path 1": _s(r.get("path1")), "Path 2": _s(r.get("path2"))}
        for n in range(MAX_HEADLINES):
            row[f"Headline {n + 1}"] = heads[n] if n < len(heads) else ""
        for n in range(MAX_DESCRIPTIONS):
            row[f"Description {n + 1}"] = descs[n] if n < len(descs) else ""
        sections["rsa_ads"].append(row)

    return sections, errors


HEADERS = {"keywords": KEYWORD_HEADERS, "negatives": NEGATIVE_HEADERS, "rsa_ads": RSA_HEADERS,
           "campaigns": CAMPAIGN_HEADERS, "locations": LOCATION_HEADERS, "ad_groups": AD_GROUP_HEADERS}
# Order matters for one import: campaigns before their locations and ad groups, ad groups before their rows.
COMBINED_ORDER = ["campaigns", "locations", "ad_groups", "keywords", "negatives", "rsa_ads"]
COMBINED_HEADERS = []
for _sec in COMBINED_ORDER:
    COMBINED_HEADERS += [h for h in HEADERS[_sec] if h not in COMBINED_HEADERS]


def to_csv(section, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADERS[section], lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def combined_csv(sections):
    """One Editor import file with every row of every section, under the union header."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COMBINED_HEADERS, lineterminator="\n", restval="")
    w.writeheader()
    for sec in COMBINED_ORDER:
        w.writerows(sections.get(sec, []))
    return buf.getvalue()


def paused_report(sections):
    """Counts per entity kind and how many carry Paused; negatives have no status (pausing them has no effect)."""
    status_col = {"campaigns": "Campaign Status", "ad_groups": "Ad Group Status", "keywords": "Status",
                  "rsa_ads": "Status"}
    return {sec: (len(sections.get(sec, [])), sum(1 for r in sections.get(sec, []) if r.get(col) == "Paused"))
            for sec, col in status_col.items() if sec in sections}
