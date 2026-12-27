---
name: bidding-strategy
description: >-
  Use when the user asks which Google Ads bid strategy to use, how to set or change a target CPA
  or target ROAS, why Smart Bidding is underspending, overspending or stuck in learning, or
  whether to use portfolio strategies, seasonality adjustments or data exclusions.
---

# Bidding Strategy

## Description

This skill chooses and tunes Google Ads bid strategies. It matches the strategy to the goal and the amount of conversion data, sets a first target from real results, and reads Google's own status when bidding isn't working.

## Use When

- User asks "should I use Target CPA or Maximize Conversions"
- User asks what target CPA or target ROAS to set
- A campaign stopped spending after a target was changed
- A campaign shows "learning" or "limited"
- User is planning a sale or had a tracking outage

## Implementation

> **Data in Handoff:** run the GAQL in this skill with the gads CLI (read-only), for example
> `export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" query --file q.sql --format csv --out result.csv`.
> Credentials come only from `handoff-with`; see `google-ads-connection`. Attach results to the task as documents. Any change to the account goes through `google-ads-write`.

### 1. Check the data feeding it

Smart Bidding aims at whatever is marked primary. Look at that first. A newsletter sign-up counted the same as a sale will pull the bidding toward sign-ups.

```sql
SELECT
  conversion_action.name, conversion_action.category, conversion_action.type,
  conversion_action.primary_for_goal, conversion_action.counting_type,
  conversion_action.value_settings.default_value
FROM conversion_action
WHERE conversion_action.status = 'ENABLED'
```

### 2. Choose

| Situation | Start with |
|---|---|
| Reliable values, sales or scored leads | Maximize conversion value, then add a target ROAS |
| All conversions worth about the same | Maximize conversions, then add a target CPA |
| Few or no conversions yet | Maximize conversions without a target, or Maximize clicks with a CPC cap for a short time |
| Brand terms where being seen is the goal | Target impression share with a CPC cap |
| Tracking is broken | Fix tracking first. No strategy can work around it |

Then narrow the choice by conversion volume of the goal being bid on, in the last 30 days, and by break-even (all numbers here are rules of thumb, not Google limits):

| Conversions in 30 days | Strategy to test |
|---|---|
| Under 15 | No target strategy. Merge into a portfolio with similar campaigns, cut the budget, or pause as a test |
| 15 to 29 | Maximize conversions or conversion value without a target, or a portfolio. Do not add a target yet |
| 30 or more | A target CPA or target ROAS is reasonable |
| Manual CPC with 15 or more, profitable | A smart strategy test; set a target only after 2 weeks of data on it |
| Manual CPC, loss-making | Check keywords, search terms and the offer first |

A target ROAS must not sit below break-even ROAS (1 / contribution margin, never gross margin, see `google-ads-math`), and a target CPA must stay below break-even CPA, unless the owner sets a target above break-even for first purchases (customer-acquisition logic); that target is labelled "owner target, not break-even". A count-based strategy (Maximize conversions) on a campaign with very different order values ignores value; a value-based strategy is a test, never aimed below break-even.

In Search campaigns the targets are now optional settings inside Maximize conversions and Maximize conversion value. In the API they can appear in either place, so read both.

### 3. Set the first target from what's happening now

Use the last 30 days after removing the immature days (the last N days, N = conversion lag of the primary conversion action, 7 if unknown). Start at or slightly looser than the actual CPA or ROAS. Then move about 10% to 20% at a time, and wait at least two weeks plus the conversion lag between moves. A target moved by more than about 20% at once, or a strategy switch, usually restarts learning. Those are working habits, not Google limits.

```python
def next_target_cpa(actual_cpa, goal_cpa, step=0.15):
    """Move toward the goal by at most one step."""
    if goal_cpa >= actual_cpa:
        return goal_cpa
    return max(goal_cpa, actual_cpa * (1 - step))

print(next_target_cpa(80, 50))  # 68.0, not 50
```

### 4. Read the status before guessing

```sql
SELECT
  campaign.name, campaign.bidding_strategy_type,
  campaign.bidding_strategy_system_status,
  campaign.primary_status, campaign.primary_status_reasons,
  campaign.maximize_conversions.target_cpa_micros,
  campaign.maximize_conversion_value.target_roas,
  campaign.target_cpa.target_cpa_micros, campaign.target_roas.target_roas,
  campaign_budget.amount_micros,
  metrics.cost_micros, metrics.conversions, metrics.conversions_value
FROM campaign
WHERE campaign.status = 'ENABLED'
  AND segments.date DURING LAST_30_DAYS
```

| Status | Plain words | What to do |
|---|---|---|
| `LEARNING_*` | Still adjusting after a launch or change | Do not judge or change it. Wait 2 weeks plus the conversion lag after learning ends. The ending says what restarted it: setting, budget, conversion type |
| `LIMITED_BY_BUDGET` | The budget stops it bidding on all the traffic it wants | If the campaign makes money, a budget step of 10% or less; if it loses money, never raise the budget (more budget buys more of the same loss) |
| `LIMITED_BY_DATA` | Too few conversions to learn from | Combine campaigns, use a portfolio strategy, or pick a conversion that happens more often |
| `LIMITED_BY_CPC_BID_CEILING` | A bid cap holds it back | Raise or remove the cap |
| `LIMITED_BY_INVENTORY` | Not enough searches | Add keywords or widen the match; more budget will not help |
| `MISCONFIGURED_*` | The strategy cannot work as set, for example no active conversion action in its goal | Fix the setting named in the status first; no other verdict until then |

A paused or removed campaign gets no strategy advice. If a status is not in this table, quote it and say you have no checked description for it.

Do not judge a strategy until learning has ended, 2 weeks plus the conversion lag have passed since the last change, and the recent days are mature. Where Google Ads offers an experiment for the change, a split test is an option; it is not required.

### 5. Special cases

| Case | Use |
|---|---|
| Short sale of 1 to 7 days with a very different conversion rate | Seasonality adjustment |
| Tracking was down | Data exclusion for those click dates |
| Several small campaigns with the same goal | Portfolio strategy |
| Not sure which strategy wins | A campaign experiment |

## Best Practices

- Leave it alone while it learns. Each big change starts the wait again.
- Don't judge the immature days: the last N days, where N is the conversion lag of the primary conversion action (7 days if unknown). Late conversions make recent CPA look worse than it is.
- Manual bid adjustments for location, time and most audiences are ignored by Smart Bidding. A device adjustment of -100% still works.
- If spend falls after tightening a target, the target is too tight for the auction. Loosen it before you rebuild anything.
- Enhanced CPC has been retired for Search and Display. Ignore advice that recommends it.

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Budget Optimization](../budget-optimization/) - Budgets and targets work together
- [Google Ads Math](../google-ads-math/) - Find the break-even target
- [Offline and Enhanced Conversions](../offline-enhanced-conversions/) - Feed bidding better data
- [Campaign Experiments](../campaign-experiments/) - Test before switching

## Keywords

smart bidding, target cpa, target roas, maximize conversions, maximize conversion value, learning period, portfolio bidding, seasonality adjustment, data exclusion
