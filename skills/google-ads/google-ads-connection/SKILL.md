---
name: google-ads-connection
description: >-
  Use when an agent needs to read live Google Ads data in Handoff, check that the connection works,
  or fix credential, permission, access-level or API version errors. Covers the gads CLI,
  service-account and OAuth routes, developer-token access levels and what each error means.
---

# Google Ads Connection (gads CLI)

## Description

In Handoff an agent has no MCP server and no stored keys. Google Ads is reached through one small command line tool, `gads`, built on the official `google-ads` SDK. Secrets are injected for a single command by `handoff-with` and never appear in files, logs or messages. This skill says how to run it, how to check readiness, and what the usual errors mean.

## Use When

- A task needs live Google Ads numbers, search terms, keyword ideas or account settings
- The user asks to connect, check or test the Google Ads access
- A command fails with an authentication, permission, access-level, quota or version error

## Implementation

### The command form

Default form (service-account route). Only these three names are needed:

```bash
handoff-with GOOGLE_SERVICE_ACCOUNT_JSON,GREESPI_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" <subcommand> ...
```

| Value | Where it comes from |
|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | The JSON content (not a path) of a Google Cloud service account that has been added as a user on the Ads account |
| `GREESPI_ADS_DEVELOPER_TOKEN` | Google Ads manager account, under Admin, API Center |
| `GOOGLE_ADS_CUSTOMER_ID` | The Ads account to work in, 10 digits, dashes allowed. The CLI works only in this account |

Fallback, used only when `GOOGLE_SERVICE_ACCOUNT_JSON` is absent: OAuth with `GREESPI_ADS_OAUTH_CLIENT_ID`, `GREESPI_ADS_OAUTH_CLIENT_SECRET`, `GREESPI_ADS_REFRESH_TOKEN` (plus the developer token and customer ID). Skills do not use this form by default. An optional `GOOGLE_ADS_LOGIN_CUSTOMER_ID` is read if present (needed only when access goes through a manager account).

The route is chosen deterministically: service account if `GOOGLE_SERVICE_ACCOUNT_JSON` is set, otherwise OAuth. Every command prints the route it used on its header line.

### First use and readiness

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" setup    # once; the platform runs it at import. Idempotent.
handoff-with GOOGLE_SERVICE_ACCOUNT_JSON,GREESPI_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" check
```

`check` prints which names are present (names only), the SDK version, the route, then a harmless read: the list of accessible customers and `SELECT customer.descriptive_name, customer.currency_code, customer.time_zone FROM customer`. A row back means sign-in and the developer token both work on that account.

### Commands

| Command | Use |
|---|---|
| `query` | Run GAQL (string or `--file`), paginated, `--format csv\|json\|table`, `--out`, `--limit-rows` guard |
| `keyword-ideas` | Keyword Planner ideas from seeds and/or a URL, with geo, language and network |
| `keyword-metrics` | Historical metrics for given keywords |
| `mutate` | Preview or execute a plan of up to 25 changes. Only through `google-ads-write` |
| `editor-csv` | Turn JSON (keywords, negatives, RSA ads) into Google Ads Editor import CSVs |

Keyword Planner is rate limited, and Explorer-level developer tokens get about 2,880 operations a day. The CLI batches seeds, sleeps between batches and backs off on `RESOURCE_EXHAUSTED`. Money fields in GAQL results are micros: divide by 1,000,000.

### Common errors

| Error | Meaning | Fix |
|---|---|---|
| `DEVELOPER_TOKEN_NOT_APPROVED` with "not allowed for use with Explorer access" | The token has Explorer access, which cannot use Keyword Planner | The owner applies for Basic access in API Center. Until then, use exports |
| `DEVELOPER_TOKEN_NOT_APPROVED` (other) | The token only works on test accounts | Apply for a higher access level in API Center |
| `USER_PERMISSION_DENIED` | The service account or Google user cannot reach that customer, or a manager ID is missing | Add the service account as a user on the account. Check `GOOGLE_ADS_CUSTOMER_ID`. For manager access set `GOOGLE_ADS_LOGIN_CUSTOMER_ID` |
| `ACTION_NOT_PERMITTED` on a change or `gads mutate` preview | The login can read but has a read-only role on the account | Nothing was changed. Tell the owner: in Google Ads, Admin > Access and security, set the service-account email to Standard. Until then deliver changes as a Google Ads Editor CSV |
| `invalid_grant` (OAuth route) | The refresh token expired or was revoked | The owner must re-authorize. Tokens from an OAuth app still in "Testing" expire after 7 days: publish the app to Production. Or use the service-account route |
| `REQUESTED_METRICS_FOR_MANAGER` | Metrics were requested from a manager account | Query the client account |
| `RESOURCE_EXHAUSTED` | Rate or daily quota | Wait, request fewer rows or fewer seeds. The CLI already retries with backoff |
| Version or `UNSUPPORTED_VERSION` errors | The SDK's default API version was retired | Check the `google-ads` release notes, then raise the pinned major in `scripts/gads/requirements.txt` and run `gads setup` |

### API versions

The CLI never pins an API version: it uses the default of the installed SDK major (pinned in `requirements.txt`). Google retires each version on a published schedule. Before changing the pin, read the SDK release notes and the [sunset dates](https://developers.google.com/google-ads/api/docs/sunset-dates) rather than relying on a table here.

## Best Practices

- Never print, log, write or paste a secret. If one appears in a chat or file, tell the owner so it can be replaced.
- Reads are free to run within quota. Writes only through `google-ads-write`.
- Save results as task attachments, not in local paths that the next run will not see.

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Google Ads Analysis](../google-ads-analysis/) - Use the connection to answer questions
- [Safe Google Ads Changes](../google-ads-write/) - The only route for changes
- [Team checklist](../google-ads-team-checklist/) - What reviewers check

## Keywords

google ads connection, gads cli, service account, developer token, explorer access, basic access, login customer id, api version, invalid_grant
