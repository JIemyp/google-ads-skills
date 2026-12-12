---
name: google-ads-write
description: >-
  Use before making any change to a live Google Ads account: pausing or enabling campaigns,
  changing budgets, bids or targets, adding keywords or negatives, creating ads or campaigns, or
  applying recommendations. Sets the preview, owner approval, execute, read-back and undo steps.
  Always load this before running any command that writes to Google Ads.
---

# Safe Google Ads Changes

## Description

This skill controls how an agent changes a live Google Ads account in Handoff. Every change is previewed exactly, approved by the human owner in Handoff, executed only with the approved hash, read back, and recorded with its undo. Anything new is created paused. Large or structural work goes to the owner as a Google Ads Editor file, not through the API.

## Use When

- User asks to pause, enable or rename anything in Google Ads
- User asks to change a budget, bid, target CPA or target ROAS
- User asks to add keywords, negative keywords, ads or audiences
- User asks to create a campaign or apply a Google recommendation
- Another skill has ended in a recommendation and the user says "do it"

## Implementation

All writes use `gads mutate`. Command prefix used below:

```bash
handoff-with GOOGLE_SERVICE_ACCOUNT_JSON,GREESPI_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" mutate plan.json
```

### Stop conditions

Do not write when any of these is missing or unclear: the account identity (the configured customer only), exact entity IDs and types, current values read just now, the requested new values and scope, a validation result, a recorded owner approval of this exact preview, a way to read the result back. Never widen a change from a sample, a similar name, a campaign family or a manager account.

### 1. Choose the route

| Work | Route |
|---|---|
| Up to 25 changes of the supported kinds | `gads mutate` (below) |
| Bulk new structures, new campaigns or ad groups, new semantics, dozens of RSAs, anything over 25 | Google Ads Editor CSV from `gads editor-csv`, attached to the task for the owner to upload. Not the API |

Supported kinds in a plan: `campaign_status`, `campaign_budget_amount`, `ad_group_status`, `keyword_add` (PAUSED only), `keyword_status`, `keyword_cpc_bid`, `negative_keyword_add` (ad group or campaign), `shared_negative_add`, `ad_status`. Money is in account currency units, never micros. Plan format is in `scripts/gads/gads_mutate.py`.

### 2. Write the plan and preview

Write `plan.json` (`{"description": "...", "operations": [...]}`, at most 25 operations, one approval batch). Run it without flags: this is PREVIEW and changes nothing. It reads the current values live, shows BEFORE, AFTER and UNDO for every operation, adds the estimated monthly spend effect for budget changes (daily difference x 30.4), runs Google's `validate_only`, and writes `plan.preview.json` with the `planHash` (SHA-256 of the plan and the values it read).

Shared budgets are refused, because changing one moves every campaign that uses it. Removal is not supported: offer pause instead.

### 3. Owner approval in Handoff

Raise an owner decision in Handoff with the full preview table as its summary: account, every entity with its ID, before and after, the money effect, the undo, and the `planHash`. List every item. Never write "and N others". State the largest monthly cost the change could cause.

Execute only after the human decision is recorded, and quote that decision in the task. A yes to an earlier change does not carry over. If the owner changes any part, run a new preview and ask again. A reply that widens scope invalidates the preview.

### 4. Execute

```bash
... gads mutate plan.json --execute --approved-hash <planHash from the approved preview>
```

The command re-reads the live values and refuses if the hash differs (the account drifted or the plan was edited). It refuses any create that is not PAUSED, refuses more than 25 operations, sends one batch with partial failure off, then reads every changed entity back and prints the after-state and writes `plan.undo.json`. It does not retry, because creates are not idempotent.

On a refusal or a read-back mismatch: stop all remaining batches, report what differs, and ask the owner. Do not "fix and retry" without a new preview and approval. Larger requests are split into separate plans, each approved on its own.

### 5. Record

Attach `plan.json`, `plan.preview.json`, `plan.undo.json` and the printed after-state to the task. Report one status per entity: verified, failed, partial failure or unknown. "Submitted" is not "verified".

### How careful to be

| Change | Risk | Extra step |
|---|---|---|
| Enable a campaign, create spend, raise a budget | High | State the most it could cost per month |
| Change bid strategy or target | High | Say it may restart learning. Offer an experiment |
| Change which conversions are primary | High | Say Smart Bidding will start optimising for something else |
| Remove anything | High | Offer to pause instead. Removed items cannot be re-enabled |
| Add negative keywords | Medium | Check for conflicts with active keywords first |
| Pause a keyword or ad | Low | Check the ad group still has something running |

## Best Practices

- Create campaigns, ad groups, ads and keywords paused, and tell the owner they are paused. Enabling is a separate, approved plan.
- Change one main thing at a time, so the effect can be measured.
- Check the micros mistake: plans use currency units (`60` means 60.00), results from GAQL are micros.
- On the same day, a campaign can spend up to twice its average daily budget. Say so if it matters.
- Ad copy goes through the company compliance-scan skill before it is proposed, when that skill is available.
- Never put keys, tokens or service-account JSON in a message, plan, log or commit.

## Limitations

This skill is a set of instructions. The CLI enforces the hash, PAUSED-only creates and the 25-operation limit, but only the recorded owner decision authorizes a write.

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Google Ads Analysis](../google-ads-analysis/) - Read the current state first
- [Campaign Experiments](../campaign-experiments/) - Test a risky change on part of the traffic
- [Google Ads Connection](../google-ads-connection/) - Credentials and errors
- [Pre-flight checklist](../google-ads-preflight/) - Before any launch
- [Team checklist](../google-ads-team-checklist/) - What reviewers check

## Keywords

google ads changes, mutate, preview, planHash, approved hash, pause campaign, change budget, editor csv, undo, validate only
