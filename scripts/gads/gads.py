#!/usr/bin/env python3
"""gads: small Google Ads CLI for Handoff agents (official google-ads SDK, SDK-default API version).

Run with secrets injected for this one command:
  export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- gads <subcommand> ...\nOAuth alternative (used when AGENCY_ADS_SERVICE_ACCOUNT_JSON is absent): AGENCY_ADS_OAUTH_CLIENT_ID,\nAGENCY_ADS_OAUTH_CLIENT_SECRET,AGENCY_ADS_REFRESH_TOKEN instead of AGENCY_ADS_SERVICE_ACCOUNT_JSON.
Exit codes: 0 ok, 1 config/usage, 2 API/auth error or partial result, 3 safety refusal or bad plan (PLAN ERROR),
4 STATE UNKNOWN (a mutate may have been applied: re-read the account before anything else).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gads_common as C  # noqa: E402

DEFAULT_NETWORK = "SEARCH"
CHECK_QUERY = ("SELECT customer.descriptive_name, customer.currency_code, customer.time_zone, "
               "customer.manager, customer.test_account FROM customer")
IDEAS_MAX_SEEDS = 20          # API limit for keyword_seed / keyword_and_url_seed
METRICS_MAX_KEYWORDS = 10000  # API limit for historical metrics
METRICS_DEFAULT_BATCH = 1000


# ------------------------------------------------------------------ setup
def venv_dir():
    data = os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(HERE, ".data")
    return os.path.join(data, "venv")


def _run(cmd):
    print("+ " + " ".join(cmd), file=sys.stderr)
    subprocess.run(cmd, check=True)


def _installed_ok(py, req_major):
    r = subprocess.run([py, "-c", "from importlib.metadata import version;print(version('google-ads'))"],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip().split(".")[0] == str(req_major)


def cmd_setup(args):
    venv = venv_dir()
    py = os.path.join(venv, "bin", "python")
    reqs = os.path.join(HERE, "requirements.txt")
    major = None
    for line in open(reqs, encoding="utf-8"):
        if line.strip().startswith("google-ads"):
            major = line.split(">=")[1].split(",")[0].split(".")[0].strip()
    if os.path.exists(py) and _installed_ok(py, major):
        print(f"gads setup: already installed in {venv}")
        return 0
    os.makedirs(os.path.dirname(venv), exist_ok=True)
    try:
        uv = shutil.which("uv")
        if uv:
            if not os.path.exists(py):
                _run([uv, "venv", "--python", "3.12", venv])
            _run([uv, "pip", "install", "-p", py, "-r", reqs])
        else:
            if not os.path.exists(py):
                _run(["python3.12", "-m", "venv", venv])
            _run([py, "-m", "pip", "install", "--quiet", "-r", reqs])
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        C.log(f"gads setup FAILED: {exc}")
        return 1
    if not _installed_ok(py, major):
        C.log("gads setup FAILED: google-ads not importable after install")
        return 1
    print(f"gads setup: ok ({venv})")
    return 0


# ------------------------------------------------------------------ check
def cmd_check(args):
    status = C.env_status()
    route = C.pick_route()
    print(f"Auth route: {route} ({C.SERVICE_ACCOUNT_ENV} {'present' if route == C.ROUTE_SA else 'absent'} -> "
          f"{'service account' if route == C.ROUTE_SA else 'OAuth refresh token'})")
    print("Environment (names only):")
    for n, present in status.items():
        opt = " (optional)" if n == C.LOGIN_CUSTOMER_ID_ENV else ""
        need = n in C.required_names(route)
        print(f"  {n}{opt}: {'present' if present else ('MISSING' if need else 'absent')}")
    print(f"google-ads SDK: {C.sdk_version() or 'not installed (run: gads setup)'}")
    try:
        client, cid = C.make_client()  # refreshes credentials over the network: auth failures land below
        ga = client.get_service("GoogleAdsService")
        customers = C.with_backoff(lambda: client.get_service("CustomerService").list_accessible_customers(
            timeout=C.READ_TIMEOUT), log=C.log)
        names = list(customers.resource_names)
        print(f"accessible customers: {len(names)}")
        rows, _ = C.run_query(ga, cid, CHECK_QUERY, log=C.log)
        r = rows[0] if rows else {}
        print(f"customer {C.mask_id(cid)}: {r.get('customer.descriptive_name')} | "
              f"{r.get('customer.currency_code')} | {r.get('customer.time_zone')}")
        print(f"manager account: {r.get('customer.manager')} | test account: {r.get('customer.test_account')}")
        if r.get("customer.manager"):
            print("WARNING: this id is a MANAGER account; metrics cannot be read from it. Use the client account id.")
        if r.get("customer.test_account"):
            print("WARNING: this is a TEST account, not the real one; data in it is not real.")
        print(f"READY: read access works (route: {route})")
        return 0
    except C.ConfigError as exc:
        C.log(f"NOT READY: CONFIG: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        C.log("NOT READY: " + C.explain_error(exc))
        return 2


# ------------------------------------------------------------------ query
def cmd_query(args):
    gaql = args.gaql
    if args.file:
        gaql = open(args.file, encoding="utf-8").read()
    if not gaql:
        C.log("give a GAQL string or --file")
        return 1
    client, cid = C.make_client()
    ga = client.get_service("GoogleAdsService")
    rows, truncated = C.run_query(ga, cid, gaql, limit_rows=args.limit_rows, max_retries=args.max_retries, log=C.log)
    C.emit(C.render(rows, args.format, C.select_fields(gaql)), args.out)
    if truncated:
        C.log(f"WARNING: stopped at --limit-rows {args.limit_rows}; result is PARTIAL")
        return 2
    C.log(f"{len(rows)} rows")
    return 0


# ------------------------------------------------------------------ keyword planner
def _seeds(args):
    seeds = list(args.seed or [])
    if args.seeds_file:
        seeds += [l.strip() for l in open(args.seeds_file, encoding="utf-8") if l.strip()]
    return list(dict.fromkeys(seeds))


def _const(value, prefix, what):
    """Accept '2840' or 'geoTargetConstants/2840' (any case of the prefix); return the full resource name."""
    v = str(value).strip()
    if v.lower().startswith(prefix.lower() + "/"):
        v = v[len(prefix) + 1:]
    if not v.isdigit():
        raise C.ConfigError(f"{what} must be a numeric id, with or without the '{prefix}/' prefix (got {value!r})")
    return f"{prefix}/{v}"


def planner_scope(args):
    geos = [_const(g, "geoTargetConstants", "--geo") for g in (args.geo or [])]
    lang = _const(args.language, "languageConstants", "--language") if args.language else None
    return geos, lang


def planner_header(args, geos, lang):
    return (f"scope: geo = {', '.join(geos) if geos else 'none given (no location filter)'}; "
            f"language = {lang if lang else 'ALL LANGUAGES (none given)'}; network = {args.network}")


def _planner_request(client, cid, args, req_type):
    geos, lang = planner_scope(args)
    req = client.get_type(req_type)
    req.customer_id = cid
    if lang:
        req.language = lang
    req.geo_target_constants.extend(geos)
    req.keyword_plan_network = (client.enums.KeywordPlanNetworkEnum.GOOGLE_SEARCH_AND_PARTNERS
                                if args.network == "SEARCH_AND_PARTNERS"
                                else client.enums.KeywordPlanNetworkEnum.GOOGLE_SEARCH)
    return req


def _idea_row(r):
    m = r.keyword_idea_metrics
    return {"keyword": r.text, "avg_monthly_searches": m.avg_monthly_searches,
            "competition": getattr(m.competition, "name", m.competition),
            "competition_index": m.competition_index,
            "low_top_of_page_bid": (m.low_top_of_page_bid_micros or 0) / 1e6,
            "high_top_of_page_bid": (m.high_top_of_page_bid_micros or 0) / 1e6}


def _metric_row(r):
    m = r.keyword_metrics
    return {"keyword": r.text, "avg_monthly_searches": m.avg_monthly_searches,
            "competition": getattr(m.competition, "name", m.competition),
            "competition_index": m.competition_index,
            "low_top_of_page_bid": (m.low_top_of_page_bid_micros or 0) / 1e6,
            "high_top_of_page_bid": (m.high_top_of_page_bid_micros or 0) / 1e6}


FIELDS = ["keyword", "avg_monthly_searches", "competition", "competition_index",
          "low_top_of_page_bid", "high_top_of_page_bid"]


def _dedupe(rows):
    """Drop repeated keywords across batches (case/space-insensitive); the first row wins."""
    seen, out = set(), []
    for r in rows:
        k = " ".join(str(r.get("keyword", "")).split()).casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def run_planner_batches(batches, call, to_row, out, fmt, sleep_s, max_retries, sleep=time.sleep, dedupe=False):
    """Run call(batch) per batch with backoff; save partial results after every batch. Returns exit code."""
    rows, code = [], 0
    for n, batch in enumerate(batches, 1):
        if n > 1:
            sleep(sleep_s)
        try:
            resp = C.with_backoff(lambda b=batch: list(call(b)), max_retries=max_retries, sleep=sleep, log=C.log)
        except Exception as exc:  # noqa: BLE001
            C.log(f"batch {n}/{len(batches)} FAILED: {C.explain_error(exc)}; saving {len(rows)} rows collected so far")
            code = 2
            break
        rows.extend(to_row(r) for r in resp)
        if dedupe:
            rows = _dedupe(rows)
        if out:
            C.emit(C.render(rows, fmt, FIELDS), out)
        C.log(f"batch {n}/{len(batches)} ok ({len(rows)} rows)")
    if not out:
        C.emit(C.render(rows, fmt, FIELDS))
    return code


def _batches(seq, size):
    return [seq[i:i + size] for i in range(0, len(seq), size)]


def cmd_keyword_ideas(args):
    seeds = _seeds(args)
    if not seeds and not args.url:
        C.log("give --seed/--seeds-file and/or --url")
        return 1
    geos, lang = planner_scope(args)  # validates --geo/--language before any network use
    C.log(planner_header(args, geos, lang))
    client, cid = C.make_client()
    svc = client.get_service("KeywordPlanIdeaService")

    def call(batch):
        req = _planner_request(client, cid, args, "GenerateKeywordIdeasRequest")
        if batch and args.url:
            req.keyword_and_url_seed.url = args.url
            req.keyword_and_url_seed.keywords.extend(batch)
        elif batch:
            req.keyword_seed.keywords.extend(batch)
        else:
            req.url_seed.url = args.url
        return svc.generate_keyword_ideas(request=req, timeout=C.READ_TIMEOUT)

    size = max(1, min(args.batch_size or IDEAS_MAX_SEEDS, IDEAS_MAX_SEEDS))
    batches = _batches(seeds, size) if seeds else [[]]
    return run_planner_batches(batches, call, _idea_row, args.out, args.format, args.sleep, args.max_retries,
                               dedupe=True)


def cmd_keyword_metrics(args):
    seeds = _seeds(args)
    if not seeds:
        C.log("give --seed/--seeds-file")
        return 1
    geos, lang = planner_scope(args)
    C.log(planner_header(args, geos, lang))
    client, cid = C.make_client()
    svc = client.get_service("KeywordPlanIdeaService")

    def call(batch):
        req = _planner_request(client, cid, args, "GenerateKeywordHistoricalMetricsRequest")
        req.keywords.extend(batch)
        return svc.generate_keyword_historical_metrics(request=req, timeout=C.READ_TIMEOUT).results

    size = max(1, min(args.batch_size or METRICS_DEFAULT_BATCH, METRICS_MAX_KEYWORDS))
    return run_planner_batches(_batches(seeds, size), call, _metric_row, args.out, args.format,
                               args.sleep, args.max_retries, dedupe=True)


# ------------------------------------------------------------------ mutate
def cmd_mutate(args):
    import gads_mutate as M
    if args.approved_hash and not args.execute:
        C.log("--approved-hash only makes sense with --execute")
        return 1
    plan = M.load_plan(args.plan)  # a missing or invalid plan fails here as PLAN ERROR, before any credentials are used
    client, cid = C.make_client()
    ctx = M.Ctx(client, client.get_service("GoogleAdsService"), cid)
    if args.execute:
        print(f"Auth route: {C.pick_route()}")
        ok = M.execute(ctx, args.plan, args.approved_hash)  # StateUnknownError -> exit 4 in main()
        return 0 if ok else 2
    M.preview(ctx, args.plan, plan=plan, out=lambda t: print(f"Auth route: {C.pick_route()}\n{t}" if t.startswith("Account:") else t))
    return 0


# ------------------------------------------------------------------ editor-csv
def cmd_editor_csv(args):
    import gads_editor as E
    try:
        with open(args.input, encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError as exc:
        C.log(f"INPUT ERROR: {args.input} is not valid JSON: {exc}")
        return C.EXIT_CONFIG
    if not isinstance(data, dict):
        C.log("INPUT ERROR: the JSON must be an object with campaigns / ad_groups / keywords / negatives / rsa_ads")
        return C.EXIT_CONFIG
    sections, errors = E.convert(data)
    if errors:
        print("VALIDATION ERRORS (nothing written):", file=sys.stderr)
        for e in errors:
            print("  " + e, file=sys.stderr)
        return 3
    os.makedirs(args.out_dir, exist_ok=True)
    wrote = 0
    for sec, rows in sections.items():
        if rows:
            path = os.path.join(args.out_dir, f"{sec}.csv")
            with open(path, "w", encoding=args.encoding, newline="") as fh:
                fh.write(E.to_csv(sec, rows))
            print(f"wrote {path} ({len(rows)} rows)")
            wrote += 1
    if not wrote:
        C.log("input had no rows")
        return 1
    if "campaigns" in sections:  # campaign settings present: one file for the whole build
        path = os.path.join(args.out_dir, "editor-import.csv")
        with open(path, "w", encoding=args.encoding, newline="") as fh:
            fh.write(E.combined_csv(sections))
        print(f"wrote {path} ({sum(len(r) for r in sections.values())} rows; import this one file in Editor)")
        for sec, (total, paused) in E.paused_report(sections).items():
            print(f"  {sec}: {total} rows, {paused} Paused")
    return 0


# ------------------------------------------------------------------ parser
def _planner_args(p, urls):
    p.add_argument("--seed", action="append", help="seed keyword (repeatable)")
    p.add_argument("--seeds-file", help="file with one seed per line")
    if urls:
        p.add_argument("--url", help="seed page URL")
    p.add_argument("--geo", action="append",
                   help="geo target constant id, e.g. 2840 or geoTargetConstants/2840 (repeatable)")
    p.add_argument("--language", help="language constant id, e.g. 1000 or languageConstants/1000 (English); "
                                      "none given = all languages")
    p.add_argument("--network", choices=["SEARCH", "SEARCH_AND_PARTNERS"], default=DEFAULT_NETWORK)
    p.add_argument("--batch-size", type=int, default=None,
                   help=("seeds per request (default and max 20)" if urls else
                         f"keywords per request (default {METRICS_DEFAULT_BATCH}, max {METRICS_MAX_KEYWORDS})"))
    p.add_argument("--sleep", type=float, default=2.0, help="seconds between batches")
    p.add_argument("--max-retries", type=int, default=5)
    p.add_argument("--format", choices=["csv", "json", "table"], default="csv")
    p.add_argument("--out")


def build_parser():
    ap = argparse.ArgumentParser(prog="gads", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verbose", action="store_true",
                    help="show the SDK's own request logging (it prints full customer ids and fault payloads)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="create the venv in $CLAUDE_PLUGIN_DATA/venv and install google-ads (idempotent)")
    sub.add_parser("check", help="env names present, SDK version, harmless read, plain-language errors")

    q = sub.add_parser("query", help="run GAQL (paginated)")
    q.add_argument("gaql", nargs="?")
    q.add_argument("--file")
    q.add_argument("--format", choices=["csv", "json", "table"], default="csv")
    q.add_argument("--out")
    q.add_argument("--limit-rows", type=int, default=50000, help="stop (exit 2, partial) after this many rows")
    q.add_argument("--max-retries", type=int, default=5)

    note = ("Keyword Planner methods are NOT allowed at Explorer access at all (they need Basic access); Explorer "
            "gives 2,880 operations a day for other calls, Basic 15,000. Requests are batched with sleeps and backoff "
            "(ideas: <=20 seeds per request; historical metrics: up to 1000 keywords per request by default).")
    ki = sub.add_parser("keyword-ideas", help="GenerateKeywordIdeas. " + note, description=note)
    _planner_args(ki, True)
    km = sub.add_parser("keyword-metrics", help="GenerateKeywordHistoricalMetrics. " + note, description=note)
    _planner_args(km, False)

    m = sub.add_parser("mutate", help="preview (default) or execute a plan (changes <=25 operations, campaign_build "
                                      "<=200, enable = owner command only); see gads_mutate.py")
    m.add_argument("plan")
    m.add_argument("--execute", action="store_true")
    m.add_argument("--approved-hash")

    e = sub.add_parser("editor-csv", help="JSON (campaigns, ad_groups, keywords, negatives, rsa_ads) -> Google Ads "
                                          "Editor CSV files; with campaigns also one combined editor-import.csv")
    e.add_argument("input")
    e.add_argument("--out-dir", default="editor-csv")
    e.add_argument("--encoding", choices=["utf-8", "utf-8-sig", "utf-16"], default="utf-8",
                   help="file encoding (default utf-8 without BOM; utf-16 is what Editor itself exports)")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    C.silence_sdk_logging(args.verbose)
    handlers = {"setup": cmd_setup, "check": cmd_check, "query": cmd_query, "keyword-ideas": cmd_keyword_ideas,
                "keyword-metrics": cmd_keyword_metrics, "mutate": cmd_mutate, "editor-csv": cmd_editor_csv}
    if args.cmd in ("query", "keyword-ideas", "keyword-metrics", "mutate"):
        # Header line on stderr (keeps CSV/JSON on stdout clean); `check` prints its own.
        route = C.pick_route()
        C.log(f"gads {args.cmd}: auth route = {route}")
    try:
        return handlers[args.cmd](args)
    except C.ConfigError as exc:
        C.log(f"CONFIG: {exc}")
        return C.EXIT_CONFIG
    except C.PlanError as exc:
        C.log(f"PLAN ERROR: {exc}")
        return C.EXIT_REFUSED
    except C.RefusedError as exc:
        C.log(f"REFUSED: {C.mask_text(exc)}")
        return C.EXIT_REFUSED
    except C.StateUnknownError:
        C.log("exit 4: STATE UNKNOWN (see the block above); re-read the account before anything else")
        return C.EXIT_STATE_UNKNOWN
    except OSError as exc:
        C.log(f"FILE ERROR: {exc.strerror or exc}: {getattr(exc, 'filename', '') or ''}")
        return C.EXIT_CONFIG
    except KeyboardInterrupt:
        C.log("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001  (never a raw traceback: auth, network and API failures end here)
        label = "AUTH ERROR" if C.is_auth_error(exc) else "API ERROR"
        C.log(f"{label}: {C.explain_error(exc)}")
        return C.EXIT_API


if __name__ == "__main__":
    sys.exit(main())
