"""Shared pieces for the gads CLI: config, client, errors, backoff, GAQL helpers, output.

No secret value is ever printed or logged here. Only variable NAMES are reported.
"""
import csv
import enum
import io
import json
import logging
import math
import os
import random
import re
import sys
import tempfile
import time

# ---------------------------------------------------------------------------
# CONFIG BLOCK: the only place that names the secrets (agency service account).
# The account ID is not a stored secret: it is the current client's ID from the client card.
# Default form:
#   export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- gads ...
# Route choice is deterministic: AGENCY_ADS_SERVICE_ACCOUNT_JSON present -> service account, else OAuth.
# ---------------------------------------------------------------------------
SERVICE_ACCOUNT_ENV = "AGENCY_ADS_SERVICE_ACCOUNT_JSON"   # JSON CONTENT, not a path
DEVELOPER_TOKEN_ENV = "AGENCY_ADS_DEVELOPER_TOKEN"
OAUTH_ENV = {
    "client_id": "AGENCY_ADS_OAUTH_CLIENT_ID",
    "client_secret": "AGENCY_ADS_OAUTH_CLIENT_SECRET",
    "refresh_token": "AGENCY_ADS_REFRESH_TOKEN",
}
CUSTOMER_ID_ENV = "GOOGLE_ADS_CUSTOMER_ID"          # the account, 10 digits, dashes allowed
LOGIN_CUSTOMER_ID_ENV = "AGENCY_ADS_LOGIN_CUSTOMER_ID"  # optional, for client accounts under a manager account; absent = direct access. The company-wide GOOGLE_ADS_LOGIN_CUSTOMER_ID is ignored: it leaks into every run and breaks the direct service-account route (USER_PERMISSION_DENIED).
ROUTE_SA, ROUTE_OAUTH = "service_account", "oauth"
# ---------------------------------------------------------------------------


class ConfigError(Exception):
    pass


class RefusedError(Exception):
    """A safety refusal (drift, limit). Exit code 3."""


class PlanError(RefusedError):
    """The plan file is missing, unreadable or invalid. Exit code 3, printed as PLAN ERROR."""


class ClientError(Exception):
    """The Google Ads client could not be built from the given credentials (malformed key etc.)."""


class StateUnknownError(Exception):
    """The mutate call may or may not have been applied. Exit code 4."""


EXIT_OK, EXIT_CONFIG, EXIT_API, EXIT_REFUSED, EXIT_STATE_UNKNOWN = 0, 1, 2, 3, 4
READ_TIMEOUT = 60.0      # seconds per read / search page / planner request
MUTATE_TIMEOUT = 120.0   # seconds for the one executing mutate


def pick_route(env=None):
    env = os.environ if env is None else env
    return ROUTE_SA if env.get(SERVICE_ACCOUNT_ENV) else ROUTE_OAUTH


def required_names(route):
    base = [DEVELOPER_TOKEN_ENV, CUSTOMER_ID_ENV]
    return ([SERVICE_ACCOUNT_ENV] if route == ROUTE_SA else list(OAUTH_ENV.values())) + base


def all_env_names():
    return [SERVICE_ACCOUNT_ENV, DEVELOPER_TOKEN_ENV] + list(OAUTH_ENV.values()) + [CUSTOMER_ID_ENV]


def normalize_customer_id(value):
    digits = re.sub(r"\D", "", value or "")
    if len(digits) != 10:
        raise ConfigError(f"{CUSTOMER_ID_ENV} must be 10 digits (dashes allowed)")
    return digits


def env_status(env=None):
    """{name: bool} for every name the CLI reads. Names only, never values."""
    env = os.environ if env is None else env
    return {n: bool(env.get(n)) for n in all_env_names() + [LOGIN_CUSTOMER_ID_ENV]}


def build_config(env=None):
    """Returns (config dict for load_from_dict, customer_id, route, service_account_json or None)."""
    env = os.environ if env is None else env
    route = pick_route(env)
    missing = [n for n in required_names(route) if not env.get(n)]
    if missing:
        raise ConfigError(f"missing env ({route} route): " + ", ".join(missing)
                          + " (run via handoff-with NAME,NAME -- gads ...)")
    cfg = {"developer_token": env[DEVELOPER_TOKEN_ENV], "use_proto_plus": True}
    sa_json = None
    if route == ROUTE_SA:
        sa_json = env[SERVICE_ACCOUNT_ENV]
        try:
            if not isinstance(json.loads(sa_json), dict):
                raise ValueError
        except ValueError:
            raise ConfigError(f"{SERVICE_ACCOUNT_ENV} is not valid JSON content (it must hold the JSON itself, not a path)")
    else:
        cfg.update({k: env[n] for k, n in OAUTH_ENV.items()})
    login = env.get(LOGIN_CUSTOMER_ID_ENV)
    if login:
        cfg["login_customer_id"] = normalize_customer_id(login)
    return cfg, normalize_customer_id(env[CUSTOMER_ID_ENV]), route, sa_json


def make_client(env=None):
    """Client from env via load_from_dict. No API version is passed: SDK default.
    Service-account JSON goes to a 0600 temp file that is deleted in `finally` (never printed).
    Returns (client, customer_id). The route used is available via pick_route(env)."""
    from google.ads.googleads.client import GoogleAdsClient
    cfg, customer_id, _route, sa_json = build_config(env)
    register_customer(customer_id)
    path = None
    try:
        if sa_json is not None:
            fd, path = tempfile.mkstemp(prefix="gads-sa-", suffix=".json")  # mkstemp creates mode 0600
            os.chmod(path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(sa_json)
            cfg["json_key_file_path"] = path
        return GoogleAdsClient.load_from_dict(cfg), customer_id
    except (ValueError, KeyError, TypeError) as exc:  # e.g. a service-account JSON with a broken private key
        raise ClientError(f"the credentials could not be used to build the client ({type(exc).__name__}): the "
                          f"{'service-account key' if _route == ROUTE_SA else 'OAuth values'} look malformed or "
                          "incomplete. The owner must provide a fresh, complete credential. Nothing was changed.")
    finally:
        if path and os.path.exists(path):
            os.remove(path)


_KNOWN_CUSTOMERS = set()


def register_customer(cid):
    """Remember the configured customer id so every printed line can mask it."""
    _KNOWN_CUSTOMERS.add(cid)


def mask_id(cid):
    cid = re.sub(r"\D", "", str(cid or ""))
    return "..." + cid[-4:] if cid else ""


def mask_text(text):
    """Mask full customer ids in text that is printed (resource names, SDK messages): keep the last 4 digits."""
    text = str(text)
    for cid in _KNOWN_CUSTOMERS:
        for form in (cid, f"{cid[:3]}-{cid[3:6]}-{cid[6:]}"):
            text = text.replace(form, mask_id(cid))
    return re.sub(r"customers/(\d{6})(\d{4})", r"customers/...\2", text)


_SILENCER = {"handler": None}


def silence_sdk_logging(verbose=False):
    """The SDK logs full requests and fault payloads (with the unmasked customer id) to stderr.
    Default: nothing from the SDK loggers. --verbose turns them on (ids are then NOT masked)."""
    lg = logging.getLogger("google.ads.googleads")
    if _SILENCER["handler"] is not None:
        lg.removeHandler(_SILENCER["handler"])
    if verbose:
        h = logging.StreamHandler(sys.stderr)
        lg.setLevel(logging.INFO)
        lg.propagate = True
    else:
        h = logging.NullHandler()
        lg.setLevel(logging.ERROR)
        lg.propagate = False
    lg.addHandler(h)
    _SILENCER["handler"] = h


def sdk_version():
    try:
        from importlib.metadata import version
        return version("google-ads")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Errors and backoff
# ---------------------------------------------------------------------------
def error_codes(exc):
    """Set of upper-case API error code NAMES on a GoogleAdsException-like object (e.g. ACTION_NOT_PERMITTED).
    Works for proto-plus failures (use_proto_plus) and for raw protobuf ones."""
    names = set()
    failure = getattr(exc, "failure", None)
    for err in list(getattr(failure, "errors", []) or []):
        code = getattr(err, "error_code", None)
        if code is None:
            continue
        try:
            pb = getattr(code, "_pb", code)
            kind = pb.WhichOneof("error_code")
            number = getattr(pb, kind)
            enum_type = pb.DESCRIPTOR.fields_by_name[kind].enum_type
            names.add(enum_type.values_by_number[int(number)].name.upper())
        except Exception:  # noqa: BLE001
            names.update(re.findall(r"[A-Z][A-Z0-9_]{3,}", str(code)))
    return names


def grpc_status_name(exc):
    """'DEADLINE_EXCEEDED', 'UNAVAILABLE', ... when the exception carries a gRPC status, else ''."""
    for holder in (getattr(exc, "error", None), getattr(exc, "call", None), exc):
        try:
            return str(holder.code().name).upper()
        except Exception:  # noqa: BLE001
            continue
    return ""


def error_blob(exc):
    """Upper-case text with everything useful about an exception, incl. API error code names."""
    parts = [type(exc).__name__, str(exc)]
    failure = getattr(exc, "failure", None)
    for err in list(getattr(failure, "errors", []) or []):
        parts.append(getattr(err, "message", "") or "")
    parts.extend(sorted(error_codes(exc)))
    parts.append(grpc_status_name(exc))
    return " ".join(str(p) for p in parts).upper()


def _has(blob, *names):
    return any(re.search(r"(?<![A-Z0-9_])" + re.escape(n) + r"(?![A-Z0-9_])", blob) for n in names)


# Never retried: quota that retrying cannot fix, and anything about who may do what.
NO_RETRY_TOKENS = ("ACCESS_PROHIBITED", "EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION", "DAILY", "PER DAY",
                   "PERMISSION_DENIED", "USER_PERMISSION_DENIED", "AUTHENTICATION_ERROR", "AUTHORIZATION_ERROR",
                   "ACTION_NOT_PERMITTED", "DEVELOPER_TOKEN_NOT_APPROVED", "UNAUTHENTICATED", "INVALID_GRANT")
TRANSIENT_RATE = ("RESOURCE_TEMPORARILY_EXHAUSTED", "RESOURCE_EXHAUSTED", "RATE_EXCEEDED",
                  "EXCESSIVE_SHORT_TERM_QUERY_RESOURCE_CONSUMPTION")
TRANSIENT_TRANSPORT = ("UNAVAILABLE", "SERVICEUNAVAILABLE")
TRANSIENT_DEADLINE = ("DEADLINE_EXCEEDED", "DEADLINEEXCEEDED")


def is_transient(exc, reads=True):
    """True only for errors where waiting and asking again is right: per-minute rate limits and UNAVAILABLE;
    DEADLINE_EXCEEDED only for reads (`reads=True`), because a timed-out write may have been applied."""
    blob = error_blob(exc)
    if _has(blob, *NO_RETRY_TOKENS) or "DAILY" in blob:
        return False
    if _has(blob, *TRANSIENT_RATE) or _has(blob, *TRANSIENT_TRANSPORT):
        return True
    return reads and _has(blob, *TRANSIENT_DEADLINE)


def is_rate_error(exc):  # kept name: used by tests and callers
    return is_transient(exc, reads=True)


AMBIGUOUS_CODES = ("INTERNAL_ERROR", "TRANSIENT_ERROR", "UNKNOWN", "DEADLINE_EXCEEDED", "UNAVAILABLE")


def rejected_by_google(exc):
    """True when Google answered with a definite API error for the whole batch (nothing applied, because
    partial_failure is off). False for timeouts, network/transport failures, internal/transient errors and
    anything without an API error payload: those may have been applied."""
    failure = getattr(exc, "failure", None)
    if not list(getattr(failure, "errors", []) or []):
        return False
    codes = error_codes(exc)
    if not codes or any(c in AMBIGUOUS_CODES for c in codes):
        return False
    return grpc_status_name(exc) not in ("DEADLINE_EXCEEDED", "UNAVAILABLE", "UNKNOWN", "INTERNAL", "CANCELLED")


def is_auth_error(exc):
    if isinstance(exc, ClientError):
        return True
    blob = error_blob(exc)
    if "GOOGLEAUTHERROR" in blob or "REFRESHERROR" in blob or "TRANSPORTERROR" in blob:
        return True
    return _has(blob, "INVALID_GRANT", "UNAUTHENTICATED")


def explain_error(exc):
    """Plain-language cause for the common failures; falls back to the (masked) raw message."""
    if isinstance(exc, ClientError):
        return str(exc)
    blob = error_blob(exc)
    if _has(blob, "INVALID_GRANT") or "REFRESHERROR" in blob:
        if pick_route() == ROUTE_SA and not _has(blob, "REFRESH_TOKEN"):
            return ("invalid_grant: Google refused the service-account key (key deleted or disabled, wrong JSON, or "
                    "the machine clock is off by minutes). The owner must create a new key for the service account "
                    f"and update {SERVICE_ACCOUNT_ENV}. Nothing was changed.")
        return ("invalid_grant: the OAuth refresh token expired or was revoked. The owner must re-authorize. "
                "If the OAuth app is in Testing mode, tokens expire after 7 days: publish the app to Production. "
                f"Or switch to the service-account route (set {SERVICE_ACCOUNT_ENV}).")
    if "TRANSPORTERROR" in blob or isinstance(exc, (ConnectionError, TimeoutError)) or "SERVICEUNAVAILABLE" in blob:
        return ("Network problem while contacting Google (no answer or no route). Nothing was confirmed: "
                "retry later; if this was an execute, re-read the account before anything else.")
    if "GOOGLEAUTHERROR" in blob:
        return (f"Google authentication failed ({type(exc).__name__}): the credentials could not be used. "
                "Check that the service-account JSON / OAuth values are complete and current.")
    if "EXPLORER ACCESS" in blob:
        return ("Not allowed for use with Explorer access: Keyword Planner methods are not available at Explorer "
                "level at all and need Basic access. Since 09.2026 the access level belongs to the Google Cloud project "
                "that owns the service account (or OAuth client), not to the developer token. The owner applies for "
                "Basic in "+'Google Cloud Console (Google Ads API page of the Cloud project that owns the service account; brand verification first)'+".")
    if _has(blob, "DEVELOPER_TOKEN_NOT_APPROVED") or "EXPLORER" in blob:
        return ("Developer token access level: the token is not approved for this account "
                "(test/explorer level). The access level now belongs to the Google Cloud project; the owner applies for "
                "Basic in "+'Google Cloud Console (Google Ads API page of the Cloud project that owns the service account; brand verification first)'+".")
    if _has(blob, "USER_PERMISSION_DENIED"):
        return ("USER_PERMISSION_DENIED: the authorizing Google user cannot access this customer. "
                f"Check {CUSTOMER_ID_ENV}, or set {LOGIN_CUSTOMER_ID_ENV} to the manager account that owns the link.")
    if _has(blob, "ACTION_NOT_PERMITTED_FOR_SUSPENDED_ACCOUNT"):
        return ("ACTION_NOT_PERMITTED_FOR_SUSPENDED_ACCOUNT: the Google Ads account is suspended, so changes are "
                "refused for every login. Nothing was changed. Only the owner can resolve the suspension with Google.")
    if _has(blob, "ACTION_NOT_PERMITTED"):
        return ("ACTION_NOT_PERMITTED: this login has read-only access to the account, so changes are refused. "
                "The owner must raise its role in Google Ads (Admin > Access and security) to Standard "
                "for the service-account email (or the OAuth user). Nothing was changed.")
    if _has(blob, "ACCESS_PROHIBITED"):
        return "ACCESS_PROHIBITED: this developer token or account may not use this API method. Retrying will not help."
    if _has(blob, "EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION"):
        return ("EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION: this query used too much over time. "
                "Narrow the date range or the columns; retrying the same query will not help.")
    if "DAILY" in blob and _has(blob, *TRANSIENT_RATE):
        return ("RESOURCE_EXHAUSTED: the daily quota is used up (Explorer access allows 2,880 operations a day, "
                "Basic 15,000). Retrying today will not help.")
    if _has(blob, *TRANSIENT_RATE):
        return "RESOURCE_EXHAUSTED: per-minute rate limit hit. Wait and batch more."
    if _has(blob, "REQUESTED_METRICS_FOR_MANAGER"):
        return "Metrics were requested from a manager account: query the client account instead."
    if _has(blob, "CUSTOMER_NOT_FOUND"):
        return f"CUSTOMER_NOT_FOUND: no such customer id. Check {CUSTOMER_ID_ENV} (10 digits, no manager id)."
    return mask_text(f"{type(exc).__name__}: {str(exc)[:500]}")


def with_backoff(fn, max_retries=5, base=1.0, cap=60.0, sleep=time.sleep, rng=random.random, log=None, reads=True):
    """Call fn(); on a transient error retry with exponential backoff + jitter. Everything else raises at once."""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            if not is_transient(exc, reads=reads) or attempt >= max_retries:
                raise
            delay = min(cap, base * (2 ** attempt)) * (0.5 + rng() / 2)
            attempt += 1
            if log:
                log(f"transient error, retry {attempt}/{max_retries} in {delay:.1f}s")
            sleep(delay)


# ---------------------------------------------------------------------------
# GAQL helpers
# ---------------------------------------------------------------------------
def gaql_escape(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def select_fields(gaql):
    m = re.search(r"\bSELECT\b(.*?)\bFROM\b", gaql, re.I | re.S)
    if not m:
        raise ValueError("GAQL must contain SELECT ... FROM")
    return [f.strip() for f in m.group(1).split(",") if f.strip()]


def plain(v):
    if isinstance(v, enum.Enum):
        return v.name
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if hasattr(type(v), "to_dict"):
        return type(v).to_dict(v, use_integers_for_enums=False, preserving_proto_field_name=True)
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if hasattr(v, "__iter__"):
        return [plain(x) for x in v]
    return str(v)


def field_value(row, path):
    obj = row
    for part in path.split("."):
        obj = getattr(obj, part)
    return plain(obj)


def row_to_dict(row, fields):
    return {f: field_value(row, f) for f in fields}


def run_query(ga, customer_id, gaql, limit_rows=None, max_retries=5, sleep=time.sleep, log=None):
    """Run GAQL; the SDK pager walks all pages. Returns (rows as dicts, truncated)."""
    fields = select_fields(gaql)

    def go():
        out, truncated = [], False
        for row in ga.search(customer_id=customer_id, query=gaql, timeout=READ_TIMEOUT):
            if limit_rows is not None and len(out) >= limit_rows:
                truncated = True
                break
            out.append(row_to_dict(row, fields))
        return out, truncated

    return with_backoff(go, max_retries=max_retries, sleep=sleep, log=log)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def _cell(v):
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return "" if v is None else str(v)


def render(rows, fmt, fields=None):
    if fields is None:
        fields = list(rows[0].keys()) if rows else []
    if fmt == "json":
        return json.dumps(rows, indent=2, ensure_ascii=False) + "\n"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(fields)
        for r in rows:
            w.writerow([_cell(r.get(f)) for f in fields])
        return buf.getvalue()
    if fmt == "table":
        return table([fields] + [[_cell(r.get(f)) for f in fields] for r in rows])
    raise ValueError(f"unknown format {fmt}")


def table(matrix):
    if not matrix:
        return ""
    widths = [max(len(str(r[i])) for r in matrix) for i in range(len(matrix[0]))]
    lines = []
    for n, r in enumerate(matrix):
        lines.append("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))
    return "\n".join(lines) + "\n"


def emit(text, out=None):
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {out}", file=sys.stderr)
    else:
        sys.stdout.write(text)


def log(msg):
    print(msg, file=sys.stderr)
