# Handoff adaptation

Fork of itallstartedwithaidea/agent-skills (upstream remote `upstream`), adapted to run on the Handoff agent platform. Only `skills/google-ads/` is imported. Upstream author credit stays in README.md and LICENSE; third-party material is in THIRD_PARTY_NOTICES.md.

## Setup command (run once at import)

`["scripts/gads/gads","setup"]` with cwd = snapshot root and env `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`. Creates `"$CLAUDE_PLUGIN_DATA/venv"` (python3.12, `uv` preferred, `venv`+pip fallback), installs the pinned `google-ads` major from `scripts/gads/requirements.txt`. Idempotent; non-zero exit on failure. Paths contain a space: always quote.

## Secrets (names only; values are injected per command by `handoff-with`)

Default form, the only one skills use (service-account route):

```
export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"
handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" <subcommand> ...
```

| Name | Meaning |
|---|---|
| `AGENCY_ADS_SERVICE_ACCOUNT_JSON` | Service-account JSON content (not a path). Written to a 0600 temp file for client construction and deleted in a `finally` block |
| `AGENCY_ADS_DEVELOPER_TOKEN` | Developer token |
| `GOOGLE_ADS_CUSTOMER_ID` | Not a stored secret: the current client's account ID from the client card (10 digits, dashes allowed), set with `export` in the same shell call. `AGENCY_ADS_LOGIN_CUSTOMER_ID` (optional) is read if present: needed when the client account sits under a manager account |

OAuth fallback, used only when `AGENCY_ADS_SERVICE_ACCOUNT_JSON` is absent: `AGENCY_ADS_OAUTH_CLIENT_ID`, `AGENCY_ADS_OAUTH_CLIENT_SECRET`, `AGENCY_ADS_REFRESH_TOKEN` (plus developer token and customer ID). Route choice is deterministic and every command states the route on its header line (stderr; `check` prints it on stdout). The names live in one config block at the top of `scripts/gads/gads_common.py`.

## CLI exit codes

0 ok, 1 config or usage (also unreadable input files), 2 API or auth error, partial result, or read-back mismatch, 3 safety refusal or bad plan (output says `REFUSED` for drift and limits, `PLAN ERROR` for a missing, unreadable or invalid plan file, unknown or misplaced plan fields, non-PAUSED create, more than 25 operations), 4 STATE UNKNOWN.

Exit 4 means the executing mutate ended without a clear answer (timeout, network, internal/transient error, anything without an API error payload) or succeeded but the read-back failed. The CLI prints a loud STATE UNKNOWN block, writes what it knows (created resource names, request id, reason) to `<plan>.undo.json` (`"state": "UNKNOWN"`), and never retries the mutate. The next step is always a `gads query` re-read. A definite rejection by Google (API error code, not transient/internal) is exit 2 with "nothing was changed" and `"state": "NOT APPLIED"`.

Client construction (`load_from_dict` refreshes credentials over the network) runs inside the same error handling as every call: invalid_grant, a bad key, or no network gives a plain explanation (`AUTH ERROR`, or `NOT READY` in `check`), never a traceback.

Printed output masks the customer id to its last 4 digits; the SDK's own request logging (which prints full ids and fault payloads) is silenced unless `--verbose` is given. Files written next to the plan (`.preview.json`, `.undo.json`) keep the real resource names because they are the working record.

## Timeouts, retries, quotas

Reads, search pages, planner requests and validate_only: 60 s; the executing mutate: 120 s (`READ_TIMEOUT`, `MUTATE_TIMEOUT` in `gads_common.py`). Backoff retries only per-minute rate errors (`RESOURCE_TEMPORARILY_EXHAUSTED`, `RESOURCE_EXHAUSTED`), `UNAVAILABLE`, and `DEADLINE_EXCEEDED` for reads. It does not retry `ACCESS_PROHIBITED`, `EXCESSIVE_LONG_TERM_QUERY_RESOURCE_CONSUMPTION`, daily quota, or auth/permission errors, and never retries the executing mutate. Keyword Planner methods are not allowed at Explorer access at all (Basic needed); Explorer is 2,880 operations a day for other calls, Basic 15,000.

## Mutate plan rules

Each operation kind accepts only its own fields (an unknown key, or a field of the other level such as `ad_group_id` with `level=campaign`, is a PLAN ERROR). Budget changes are for DAILY budgets only (`campaign_budget.period` is read; anything else is refused). Enabling a campaign, ad group, ad or keyword shows the campaign's daily budget and the maximum monthly spend (daily x 30.4) it can unlock, and that budget is part of the plan hash, so a budget change after the preview is reported as drift. Duplicate checks for keywords, negatives and shared negatives list the live criteria (REMOVED excluded) and compare text in Python, ignoring case and extra spaces, plus match type; keyword_add read-back verifies existence, PAUSED status and bid. Plans previewed before this change carry a different `before` shape for enable operations and for keyword_add, so their approved hashes no longer match: run a new preview.

## Changes

| File | What | Why |
|---|---|---|
| `scripts/gads/` (`gads`, `gads.py`, `gads_common.py`, `gads_mutate.py`, `gads_editor.py`, `requirements.txt`, `tests/`) | New CLI: setup, check, query, keyword-ideas, keyword-metrics, mutate, editor-csv; offline pytest suite | Agents have no MCP; one audited path for data and writes; no key ever in files |
| `.claude-plugin/plugin.json` | New (upstream only had marketplace.json); name `google-ads-skills`, skills list limited to `./skills/google-ads/*` | Plugin-bundle import |
| `.claude-plugin/marketplace.json` | google-ads-skills plugin list and the `all-skills` entry updated (mcp renamed to connection, 3 new skills added, search-terms-cleanup/negatives present); neutral top-level name, owner and description (credit stays in README and LICENSE) | Keep paths valid; no personal data of the upstream author in the manifest |
| `skills/google-ads/google-ads-connection` (was `google-ads-mcp`) | Rewritten as the platform connection skill: gads, routes, access levels, errors, no per-version table | MCP install steps do not apply |
| `skills/google-ads/google-ads-write` | Merged pedronauck mutation rules with Handoff owner approval; Editor CSV for bulk | Safe writes by hash-checked plan |
| `skills/google-ads/google-ads-preflight` | New launch checklist | Catch launch failures before spend |
| `skills/google-ads/search-terms-cleanup` | New, from Ryze skill with every Ryze element removed | Exact negatives and keyword candidates |
| `skills/google-ads/google-ads-team-checklist` | New review rules for the department head | Evidence, quota, safety, compliance |
| other 23 upstream SKILL.md | Removed "Part of Agent Skills" line, footer, "Integration with Buddy Agent" sections and links to `ai-agent-engineering` skills (outside the import path); added a "Data in Handoff" note with the gads command to skills that run GAQL; audit and ad-copy wording adapted; link to `google-ads-mcp` renamed | Promo and non-importable references; data route |
| `scripts/gads/` review fixes | Client construction inside error handling (invalid_grant, bad key, network: plain text, no traceback); STATE UNKNOWN (exit 4) on ambiguous mutate or failed read-back, never retried, explicit timeouts; PLAN ERROR for bad plans; SDK logging silenced and ids masked; backoff only for transient errors; own message for ACTION_NOT_PERMITTED_FOR_SUSPENDED_ACCOUNT; budget period DAILY only; keyword/negative duplicate checks in Python ignoring case and REMOVED, keyword_add read-back verifies status and bid; per-kind plan keys; enable preview shows daily budget and monthly maximum and hashes the budget; nan/inf refused; planner: metrics batch 1000, ideas 20 seeds, de-duplicated, geo/language with or without prefix, "all languages" header, corrected quota wording; editor: 10-word keyword check and wide characters count 2; wrapper resolves symlinks; tests use real SDK enums and real GoogleAdsException objects | Review findings |
| 29 upstream `SKILL.md` | "Platform Compatibility" table reduced to the single row "Handoff agents (Claude)"; `getAuctionInsights`, the audit "1,000 patterns" claim and "industry benchmarks" removed; hard-coded API versions removed from `google-ads-analysis` and `offline-enhanced-conversions` | Wrong claims, one platform |
| `google-ads-write`, `google-ads-connection`, `google-ads-preflight`, `google-ads-team-checklist` | Unsupported change kinds are manual steps plus an owner decision; Editor CSV scope (keywords, negatives, RSAs only); trust boundary; least privilege; STATE UNKNOWN and exit codes; login-customer-id in the handoff-with list; `check` reads `customer.manager` and `customer.test_account`; new error rows; final-URL check command; ad status; mikeOnBreeze audit checks | Review findings |
| `google-ads-analysis`, `google-ads-audit`, `performance-diagnosis`, `pmax-optimization`, `bidding-strategy`, `google-ads-math` | pedronauck analysis rules and reporting contract; real audit check list (Poisson zero-results rule, contribution-margin break-even, duplicate primary conversions, lost impression share, auto-apply review, immature data labels); PMax audit checks; smart-bidding status table; closed-day pacing | Replace the missing-knowledge-base claim; no invented benchmarks |
| `competitor-analysis`, `shopping-ads`, `search-terms-cleanup`, `search-terms-negatives`, `conversion-tracking`, `ad-copy-generation`, `google-ads-scripts`, `offline-enhanced-conversions`, `audience-targeting`, `keyword-research` | Auction insights and Merchant Center data come from owner exports; cleanup steps renumbered with immature-day separation and follow-up check, GAQL excludes removed items; negatives skill points to cleanup; validate tracking before optimizing; scripts that change the account need an owner decision; uploads with personal data are done by the owner; quota wording | Review findings |
| `scripts/gads/gads_mutate.py`, `tests/test_build.py`, `examples/campaign-build-sample.json`; `google-ads-write`, `google-ads-preflight`, `google-ads-team-checklist`, `google-ads-connection` | New plan kinds `campaign_build` (one Search campaign tree, up to 200 operations, one atomic request with temporary resource names) and `enable` (only status ENABLED, owner's explicit command, monthly maximum stated); ENABLED refused in every other plan; new kinds `campaign_create`, `ad_group_create`, `rsa_create`, `audience_add`, `audience_mode`, `audience_status`, `campaign_bidding`, `rename`, `conversion_action_primary`, `account_goal_biddable`, `campaign_goal_biddable`, `campaign_goal_level`; keywords and negatives under a new parent by ref; read-back of created entities by the returned resource name; undo keeps re-enables apart. Skills: supported kinds are done by the department, owner Allow with `liveWrite: true`, Editor CSV optional | Owner decision 15.12: the department builds and changes campaigns itself; enabling stays owner-only |
| `README.md` | 5-line adaptation note on top | Orientation |
| `THIRD_PARTY_NOTICES.md` | MIT attribution | License |

## Merging upstream later

`git fetch upstream && git merge upstream/main`. Expect conflicts in every `skills/google-ads/*/SKILL.md` (footer and Buddy sections removed here), in `google-ads-write` and the renamed `google-ads-connection`, and in README.md. Resolve by taking upstream domain text and reapplying: promo removal, the Data-in-Handoff note, no MCP or subagent wording, links only inside `skills/google-ads/`. Re-check after a merge: hard-coded API versions in `google-ads-analysis` and `offline-enhanced-conversions` (the SDK's default version is used; check Google's release notes), the `Platform Compatibility` tables, new MCP or "connect a server" wording (grep `MCP`, `subagent`, `parallel`), new hard-coded API versions, new links to `../../` skills, `plugin.json` skills list matches directories, `scripts/validate-skills.sh`, and `python -m pytest scripts/gads/tests` with the SDK major from `requirements.txt`.

## Google Ads Editor CSV columns (`gads editor-csv`)

Everything is Paused. Files are UTF-8 without BOM.

NOT verified against a live Editor import in this environment (no Editor here): every column name and value above, the `Criterion Type` labels (including the `Campaign Negative ...` and `Negative ...` forms), the `Ad type` value `Responsive search ad`, and whether Editor needs a BOM to read non-ASCII text correctly. A BOM was not added because nothing here proves it is needed or harmless; check the first import by hand and report the result here. A misspelled `Campaign` or `Ad Group` name makes Editor create a NEW campaign or ad group, so names must be copied exactly from a `gads query` result. The converter also checks keyword length (80 characters, 10 words) and RSA limits (headline 30, description 90, path 15) counting East Asian Wide/Fullwidth characters as 2.

| Section | Columns |
|---|---|
| keywords | Campaign, Ad Group, Keyword, Criterion Type (Exact/Phrase/Broad), Status, Max CPC, Final URL |
| negatives | Campaign, Ad Group, Keyword, Criterion Type (Negative Exact/Phrase/Broad; Campaign Negative Exact/Phrase/Broad when no ad group) |
| rsa_ads | Campaign, Ad Group, Ad type (Responsive search ad), Status, Final URL, Path 1, Path 2, Headline 1 to 15, Description 1 to 4 |
| campaigns | Campaign, Campaign Type (Search), Networks (Google Search), Budget, Budget type (Daily), Bid Strategy Type (Maximize clicks), Maximum CPC bid limit, Languages (codes joined by `;`), Targeting method (Location of presence), EU political ads (Doesn't have EU political ads / Has EU political ads), Final URL suffix, Campaign Status (Paused) |
| locations | Campaign, Location ID (geo target id) or Location (name) — one row per location |
| ad_groups | Campaign, Ad Group, Ad Group Status (Paused), Max CPC |
| editor-import.csv | All of the above in one file under one header, in the order campaigns, locations, ad groups, keywords, negatives, ads. Written only when the JSON has `campaigns` or `ad_groups` |

### Campaign settings in the JSON

```json
{
  "campaigns": [{"name": "Brand US", "daily_budget": 27.4, "max_cpc_limit": 20, "locations": [2840],
                 "languages": ["en"], "eu_political_ads": false,
                 "final_url_suffix": "utm_source=google&utm_medium=cpc&utm_campaign={campaignid}&utm_content={adgroupid}&utm_term={keyword}"}],
  "ad_groups": [{"campaign": "Brand US", "name": "Brand - Exact", "max_cpc": 15}]
}
```

| Field | Required | Rule |
|---|---|---|
| campaigns[].name | yes | up to 255 characters, unique (case ignored) |
| campaigns[].daily_budget | yes | positive number, account currency, not micros |
| campaigns[].max_cpc_limit | yes | positive number, account currency; the Maximize clicks CPC limit. May exceed a small daily budget (Google allows it) |
| campaigns[].locations | yes | non-empty list; integer = geo target id (2840 USA, 2826 UK, 2804 Ukraine) → `Location ID`; text = name → `Location`; no duplicates |
| campaigns[].languages | yes | non-empty list of Editor language codes (`en`, `uk`, `de`, ...) |
| campaigns[].eu_political_ads | yes | `true` or `false`, the declaration every new campaign needs |
| campaigns[].final_url_suffix | no | no leading `?` / `&`, no spaces |
| campaigns[].status, ad_groups[].status | no | only `Paused` |
| ad_groups[].campaign, ad_groups[].name | yes | unique pair (case ignored) |
| ad_groups[].max_cpc | no | positive number; with Maximize clicks Google uses the campaign limit |

Fixed for every new campaign (not configurable): Search type, Google Search network only (no Search Partners, no Display), daily budget, Maximize clicks, presence targeting ("people in or regularly in" the locations). In combined mode every campaign named by an ad group, keyword, negative or ad must be in `campaigns`, and every ad group named by a keyword, ad-group negative or ad must be in `ad_groups`; otherwise the converter stops, because Editor would create a missing one with its own defaults. Validation of keywords and ad text is the same as before; without `campaigns` / `ad_groups` the output is exactly as before. `--encoding utf-8-sig` or `utf-16` is available if an Editor version misreads UTF-8 without BOM. Example input: `scripts/gads/examples/editor-campaigns-test.json`.

The value labels of `Targeting method` and `EU political ads` are Editor UI labels that Google's column article does not list; they are constants at the top of `gads_editor.py`. Status: **confirmed at the release import** (owner decision 13.12): no separate test import was made; the owner imports the first real file at release and the result is read back through the API. If Editor complains about these two columns, they are fixed in the release package before the import, and the Editor version used is recorded here.
