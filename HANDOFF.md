# Handoff adaptation

Fork of itallstartedwithaidea/agent-skills (upstream remote `upstream`), adapted to run on the Handoff agent platform. Only `skills/google-ads/` is imported. Upstream author credit stays in README.md and LICENSE; third-party material is in THIRD_PARTY_NOTICES.md.

## Setup command (run once at import)

`["scripts/gads/gads","setup"]` with cwd = snapshot root and env `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`. Creates `"$CLAUDE_PLUGIN_DATA/venv"` (python3.12, `uv` preferred, `venv`+pip fallback), installs the pinned `google-ads` major from `scripts/gads/requirements.txt`. Idempotent; non-zero exit on failure. Paths contain a space: always quote.

## Secrets (names only; values are injected per command by `handoff-with`)

Default form, the only one skills use (service-account route):

```
handoff-with GOOGLE_SERVICE_ACCOUNT_JSON,GREESPI_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" <subcommand> ...
```

| Name | Meaning |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Service-account JSON content (not a path). Written to a 0600 temp file for client construction and deleted in a `finally` block |
| `GREESPI_ADS_DEVELOPER_TOKEN` | Developer token |
| `GOOGLE_ADS_CUSTOMER_ID` | The one account (10 digits, dashes allowed). No login-customer-id (direct access); optional `GOOGLE_ADS_LOGIN_CUSTOMER_ID` is read if present |

OAuth fallback, used only when `GOOGLE_SERVICE_ACCOUNT_JSON` is absent: `GREESPI_ADS_OAUTH_CLIENT_ID`, `GREESPI_ADS_OAUTH_CLIENT_SECRET`, `GREESPI_ADS_REFRESH_TOKEN` (plus developer token and customer ID). Route choice is deterministic and every command states the route on its header line (stderr; `check` prints it on stdout). The names live in one config block at the top of `scripts/gads/gads_common.py`.

## CLI exit codes

0 ok, 1 config or usage, 2 API error or partial result, 3 safety refusal (hash drift, bad plan, over 25 ops, non-PAUSED create).

## Changes

| File | What | Why |
|---|---|---|
| `scripts/gads/` (`gads`, `gads.py`, `gads_common.py`, `gads_mutate.py`, `gads_editor.py`, `requirements.txt`, `tests/`) | New CLI: setup, check, query, keyword-ideas, keyword-metrics, mutate, editor-csv; offline pytest suite | Agents have no MCP; one audited path for data and writes; no key ever in files |
| `.claude-plugin/plugin.json` | New (upstream only had marketplace.json); name `google-ads-skills`, skills list limited to `./skills/google-ads/*` | Plugin-bundle import |
| `.claude-plugin/marketplace.json` | google-ads-skills plugin skill list updated (mcp renamed, 3 added) | Keep paths valid |
| `skills/google-ads/google-ads-connection` (was `google-ads-mcp`) | Rewritten as the platform connection skill: gads, routes, access levels, errors, no per-version table | MCP install steps do not apply |
| `skills/google-ads/google-ads-write` | Merged pedronauck mutation rules with Handoff owner approval; Editor CSV for bulk | Safe writes by hash-checked plan |
| `skills/google-ads/google-ads-preflight` | New launch checklist | Catch launch failures before spend |
| `skills/google-ads/search-terms-cleanup` | New, from Ryze skill with every Ryze element removed | Exact negatives and keyword candidates |
| `skills/google-ads/google-ads-team-checklist` | New review rules for the department head | Evidence, quota, safety, compliance |
| other 23 upstream SKILL.md | Removed "Part of Agent Skills" line, footer, "Integration with Buddy Agent" sections and links to `ai-agent-engineering` skills (outside the import path); added a "Data in Handoff" note with the gads command to skills that run GAQL; audit and ad-copy wording adapted; link to `google-ads-mcp` renamed | Promo and non-importable references; data route |
| `README.md` | 5-line adaptation note on top | Orientation |
| `THIRD_PARTY_NOTICES.md` | MIT attribution | License |

## Merging upstream later

`git fetch upstream && git merge upstream/main`. Expect conflicts in every `skills/google-ads/*/SKILL.md` (footer and Buddy sections removed here), in `google-ads-write` and the renamed `google-ads-connection`, and in README.md. Resolve by taking upstream domain text and reapplying: promo removal, the Data-in-Handoff note, no MCP or subagent wording, links only inside `skills/google-ads/`. Re-check after a merge: new MCP or "connect a server" wording (grep `MCP`, `subagent`, `parallel`), new hard-coded API versions, new links to `../../` skills, `plugin.json` skills list matches directories, `scripts/validate-skills.sh`, and `python -m pytest scripts/gads/tests` with the SDK major from `requirements.txt`.

## Google Ads Editor CSV columns (`gads editor-csv`)

Everything is Paused. Not verified against a live Editor import in this environment; check the first file by hand.

| Section | Columns |
|---|---|
| keywords | Campaign, Ad Group, Keyword, Criterion Type (Exact/Phrase/Broad), Status, Max CPC, Final URL |
| negatives | Campaign, Ad Group, Keyword, Criterion Type (Negative Exact/Phrase/Broad; Campaign Negative Exact/Phrase/Broad when no ad group) |
| rsa_ads | Campaign, Ad Group, Ad type (Responsive search ad), Status, Final URL, Path 1, Path 2, Headline 1 to 15, Description 1 to 4 |
