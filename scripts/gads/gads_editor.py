"""JSON -> Google Ads Editor import CSV, with per-row validation.

Input JSON (any of the three sections):
{
  "keywords":  [{"campaign","ad_group","text","match_type":"EXACT|PHRASE|BROAD","max_cpc"?,"final_url"?}],
  "negatives": [{"campaign","ad_group"?,"text","match_type"}],      # no ad_group = campaign-level negative
  "rsa_ads":   [{"campaign","ad_group","final_url","headlines":[..],"descriptions":[..],"path1"?,"path2"?}]
}
Everything is created Paused. One CSV per section is written (Editor imports each shape separately).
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


def convert(data):
    """Return ({section: [row dicts]}, [error strings]). Errors are 'section[i]: message'."""
    sections, errors = {"keywords": [], "negatives": [], "rsa_ads": []}, []

    def err(sec, i, msgs):
        errors.extend(f"{sec}[{i}]: {m}" for m in msgs)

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


HEADERS = {"keywords": KEYWORD_HEADERS, "negatives": NEGATIVE_HEADERS, "rsa_ads": RSA_HEADERS}


def to_csv(section, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADERS[section], lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
