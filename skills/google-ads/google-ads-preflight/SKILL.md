---
name: google-ads-preflight
description: >-
  Use before launching or building any new Google Ads campaign, ad group or set of ads, and before
  enabling anything that was created paused. A checklist of landing page, plan, required fields,
  tracking, ad limits and post-creation checks. Run it first, then hand the build to google-ads-write
  or Google Ads Editor.
---

# Google Ads Pre-flight Checklist

## Description

Most failed launches fail on small things: a landing page that does not load, a missing required field, over-length ad text, tracking that was never connected, a budget typed in the wrong unit. This checklist finds them before money is spent. The idea of a launch checklist comes from the public MIT-licensed `google-ads` skill by mikeOnBreeze (see THIRD_PARTY_NOTICES.md); the items here are rewritten for Handoff.

## Use When

- A new campaign, ad group, keyword set or RSA set is about to be built
- Something created paused is about to be enabled
- The user asks "is this ready to launch?"

## Implementation

Work through the sections in order. Record the result of every line in the task as a document (done, failed, not applicable, with evidence).

### 1. Landing page is live

For every final URL run, and record the output:

```bash
curl -sI -L -o /dev/null -w '%{http_code} %{url_effective} %{num_redirects}\n' URL
```

Expected: `200`, an `url_effective` on the same domain as the ad, and no redirect chain to another domain (few or zero redirects). Some servers answer HEAD badly; if the result looks wrong, repeat with a normal GET before failing the line. The page shows the product the ad promises, and it loads on mobile. A 404, a login wall, a redirect to another domain or a different product stops the launch. The same check applies to final URLs of ads that are already live (a 404 or redirect on a live ad is an audit finding). Check the page text against the ad copy; for message match use `landing-page-audit`.

### 2. Plan the structure on paper first

Fill this table in the task before building anything. Changing structure afterwards through the API is slow and error-prone.

| Element | Plan | Limit |
|---|---|---|
| Campaign name and type (Search, PMax, Shopping, Demand Gen) | | |
| Daily budget (in account currency, and the monthly maximum = daily x 30.4) | | |
| Bidding strategy and, if a target, its source | | |
| Ad group names and the keywords in each | | |
| Match types and negatives | | |
| Headlines (3 to 15) | | 30 characters each |
| Descriptions (2 to 4) | | 90 characters each |
| Final URL for each ad group | | must return 200 |
| Locations, languages, networks | | |
| Start and end dates (if a promotion) | | |
| Conversion goal this campaign is judged on | | |

Every number in the plan needs evidence (a query with date range, or an owner statement). Do not invent benchmarks.

### 3. Required and easy-to-forget fields

- The campaign-level declaration about EU political advertising is required on new campaigns through the API, even for ads that are not political. A missing value gives a confusing error. Editor shows it as a campaign setting.
- Ad text limits are strict: headlines 30 and descriptions 90 characters, counted exactly. The API rejects over-length text rather than trimming it. Run the text through `gads editor-csv`, which lists every row that is too long.
- Budgets are written in currency units in `gads mutate` plans. In raw API work, 50.00 is `50000000` micros.
- Ad copy states only claims confirmed by the client's site, card or the owner; health, finance, legal, licence and guarantee claims get a separate line for the reviewer. Use the compliance-scan skill only if it is attached.

### 4. Tracking and goals

- The conversion action this campaign will be judged on exists, is enabled and has recent data (`conversion-tracking`). An action shown as inactive, or with no recent data, is a failed line.
- The goal is counted as primary only if the owner wants bidding to use it.
- Smart Bidding needs enough conversions; do not choose a target-based strategy on a new campaign without a documented reason.

### 5. Build route

- A few changes (up to 25) of the kinds `gads mutate` supports, or small additions to an existing structure (new ad groups, RSAs, keywords, negatives, audiences): `google-ads-write`, plan kind `changes` (everything created PAUSED).
- A new Search campaign: `google-ads-write`, plan kind `campaign_build`. One plan holds the campaign with its settings from the plan table and required fields above (budget, bidding strategy and target, networks, locations with presence targeting, languages, EU political ads declaration, final URL suffix, dates), its ad groups, keywords, negatives, RSAs and audiences: up to 200 operations, created as one atomic request, all PAUSED. A bigger build is split into several approved plans.
- Optional: Editor CSV from `gads editor-csv` for a bulk upload the owner prefers to do himself. Not required for anything `gads mutate` supports; names in the CSV must match exactly.

### 6. After creation, before enabling

Read the built structure back with `gads query` and check: status is PAUSED as intended, budget equals the plan, location and language targeting match, ads are "Eligible" or "Under review" (not "Disapproved", not limited by policy), the conversion goal is attached, an end date is set if the offer is time-limited. Enabling is a separate enable plan through `google-ads-write`, prepared and executed only on the owner's explicit command.

### 7. Health checks on an existing account

Use these when auditing, or before enabling something in an account that already runs:

- Empty ad groups: an enabled ad group with no active ads or no active keywords holds budget and shows nothing. List them with `gads query` and fix or pause them.
- Final URLs on live ads that return 404 or redirect elsewhere (use the curl line in section 1).
- Conversion actions that are inactive or have had no recent data.

## Best Practices

- A failed line stops the launch. Fix it, then re-run that section.
- Never enable and spend in the same step as building.
- Keep the filled checklist as the evidence reviewers ask for (`google-ads-team-checklist`).

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Safe Google Ads Changes](../google-ads-write/) - Build and enable through approval
- [Landing Page Audit](../landing-page-audit/) - Message match and page quality
- [Conversion Tracking](../conversion-tracking/) - Goals and tags
- [Ad Copy Generation](../ad-copy-generation/) - Copy within the limits

## Keywords

google ads launch checklist, preflight, campaign creation, landing page 200, rsa limits, eu political advertising, paused
