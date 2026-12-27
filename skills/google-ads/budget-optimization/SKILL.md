---
name: budget-optimization
description: >-
  Use when the user asks where to spend more or less in Google Ads, how to move budget between
  campaigns, why campaigns are limited by budget, how to pace a monthly budget, or whether to use
  shared budgets (not used here). For bid strategies and targets use bidding-strategy.
---

# Budget Optimization

## Description

The Budget Optimization skill applies AI-driven forecasting and portfolio theory to allocate advertising budgets across campaigns for maximum return. Rather than treating each campaign as an isolated budget silo, this skill models the entire account as an investment portfolio, dynamically shifting spend toward campaigns with the highest marginal return on ad spend (ROAS) while respecting business constraints like minimum brand presence and geographic coverage.

The optimization engine ingests historical performance data, seasonality patterns, competitive dynamics, and conversion lag curves to build predictive models for each campaign's response to budget changes. It identifies campaigns that are impression-share-limited (underfunded relative to demand), campaigns with diminishing returns (overfunded past the efficient frontier), and campaigns where budget shifts would yield measurable incremental conversions.

Portfolio bidding strategies are a key lever. The skill keeps one budget per campaign (shared budgets are not used: changing one moves every campaign on it, and `google-ads-write` refuses them), checks whether portfolio bid strategies can aggregate conversion signals across thin-data campaigns, and times seasonal budget adjustments relative to demand curves, in steps of 10% or less. It produces actionable budget reallocation plans with expected impact projections and confidence intervals.

## Use When

- User asks to "optimize my budget" or "allocate budget better"
- User mentions "budget pacing" or "campaigns running out of budget"
- User wants to know "where to increase spend" or "where to cut budget"
- User asks about "shared budgets" (answer: not used, see Best Practices) or "portfolio bidding"
- User mentions "ROAS optimization" or "maximize conversions within budget"
- User asks about "seasonal budget adjustments" or "budget planning"
- User wants to "reduce wasted spend" or "improve budget efficiency"
- User mentions "impression share lost to budget"

## Architecture

```mermaid
flowchart TD
    A[Historical Performance Data] --> B[Data Preparation]
    C[Seasonality Signals] --> B
    D[Competitive Landscape] --> B

    B --> E[Campaign Response Modeling]
    E --> F[Marginal CPA Curves]
    E --> G[Impression Share Opportunity]
    E --> H[Conversion Lag Analysis]

    F --> I[Portfolio Optimizer]
    G --> I
    H --> I

    J[Business Constraints] --> I
    K[Total Budget Envelope] --> I

    I --> L{Optimization Strategy}
    L --> M[Shift to High ROAS]
    L --> N[Fund Impression Share Gaps]
    L --> O[Seasonal Pre-Allocation]
    L --> P[Portfolio Bid Strategy Setup]

    M --> Q[Budget Reallocation Plan]
    N --> Q
    O --> Q
    P --> Q

    Q --> R[Expected Impact Projection]
    Q --> S[Implementation Schedule]
    Q --> T[Monitoring Thresholds]
```

## Implementation


> The code blocks below are illustrative sketches of the logic, not scripts to run: functions they call that fetch data do not exist here. Get the data with `gads` (see `google-ads-connection`) and apply the logic to it. Numeric thresholds in them are examples, not benchmarks.

> **Data in Handoff:** pull account data read-only with the gads CLI, for example
> `export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" query "SELECT ... FROM ..." --format csv --out result.csv`.
> Credentials come only from `handoff-with`; see `google-ads-connection`. Deliver findings as task documents or attachments. Any change to the account goes through `google-ads-write`.

Budget optimization engine with marginal return modeling:

```javascript
async function optimizeBudgets(customerId, config) {
  const { totalBudget, lookbackDays = 90, constraints = {} } = config;

  const campaignData = await getCampaignPerformance(customerId, lookbackDays);
  const seasonalFactors = calculateSeasonalFactors(campaignData);
  const marginalCurves = buildMarginalReturnCurves(campaignData);

  const currentAllocation = campaignData.map(c => ({
    campaignId: c.id,
    name: c.name,
    currentBudget: c.dailyBudget,
    spend: c.avgDailySpend,
    conversions: c.avgDailyConversions,
    roas: c.conversionValue / c.cost,
    impressionShareLostBudget: c.isLostBudget,
    marginalCPA: marginalCurves[c.id].marginalCPA
  }));

  return portfolioOptimize(currentAllocation, totalBudget, constraints);
}

function buildMarginalReturnCurves(campaignData) {
  const curves = {};

  for (const campaign of campaignData) {
    const dailyData = campaign.dailyMetrics.sort((a, b) => a.cost - b.cost);
    const costBuckets = createCostBuckets(dailyData, 10);

    curves[campaign.id] = {
      marginalCPA: calculateMarginalCPA(costBuckets),
      saturationPoint: findSaturationPoint(costBuckets),
      elasticity: calculateBudgetElasticity(costBuckets)
    };
  }

  return curves;
}

function portfolioOptimize(campaigns, totalBudget, constraints) {
  const { minBrandSpend = 0, geoMinimums = {}, maxShift = 0.1 } = constraints;

  let remainingBudget = totalBudget;
  const allocations = [];

  const constrainedCampaigns = applyMinimumConstraints(campaigns, constraints);
  remainingBudget -= constrainedCampaigns.reduce((sum, c) => sum + c.allocatedBudget, 0);

  const flexibleCampaigns = campaigns.filter(c =>
    !constrainedCampaigns.find(cc => cc.campaignId === c.campaignId)
  );

  const sorted = flexibleCampaigns.sort((a, b) => a.marginalCPA - b.marginalCPA);

  for (const campaign of sorted) {
    const maxBudget = campaign.currentBudget * (1 + maxShift);
    const optimalBudget = Math.min(
      calculateOptimalBudget(campaign),
      maxBudget,
      remainingBudget
    );
    allocations.push({ ...campaign, newBudget: optimalBudget });
    remainingBudget -= optimalBudget;
  }

  return { allocations: [...constrainedCampaigns, ...allocations], unallocated: remainingBudget };
}
```

Seasonal budget adjustment planner:

```javascript
function planSeasonalAdjustments(campaignData, forecastWindow = 90) {
  const seasonalPatterns = detectSeasonality(campaignData, { minHistoryDays: 365 });

  return seasonalPatterns.map(pattern => ({
    campaignId: pattern.campaignId,
    upcomingPeaks: pattern.peaks.filter(p => p.daysAway <= forecastWindow),
    recommendedPreBudgetIncrease: pattern.peaks.map(peak => ({
      startDate: subtractDays(peak.date, 7),
      endDate: addDays(peak.date, 3),
      budgetMultiplier: peak.historicalLift,
      confidence: peak.confidence
    })),
    lowSeasons: pattern.troughs.filter(t => t.daysAway <= forecastWindow).map(trough => ({
      startDate: trough.startDate,
      endDate: trough.endDate,
      budgetMultiplier: trough.historicalDrop,
      reallocationTarget: findBestAlternative(campaignData, trough)
    }))
  }));
}
```

## Best Practices

1. Never optimize budgets without first verifying conversion tracking accuracy
2. Use a 90-day lookback minimum to capture enough data for reliable marginal return curves
3. Limit each budget step to 10% of the daily budget or less (the same limit as audit check F3), then wait 2 weeks plus the conversion lag before the next step. State the monthly maximum effect of every step (daily difference x 30.4) in the plan
4. Set minimum spend constraints for brand campaigns regardless of ROAS ranking
5. Start raising budgets 5-7 days before seasonal peaks to allow smart bidding to adjust, in steps of 10% or less (a larger historical lift is reached in several steps, or is an owner decision with the monthly maximum stated)
6. Monitor impression share lost to budget as the primary signal for underfunded campaigns
7. Consolidate campaigns with under 15 monthly conversions before optimizing budgets
8. No shared budgets: one budget per campaign, so every change affects only the campaign it names
9. Account for conversion lag when evaluating recent budget changes
10. Review portfolio bid strategy performance monthly and adjust target metrics accordingly

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Conversion Tracking](../conversion-tracking/) - Budget decisions must be based on accurate attribution data
- [Quality Score Optimization](../quality-score-optimization/) - Prevents budget allocation toward campaigns with structural quality issues
- [Competitor Analysis](../competitor-analysis/) - Competitive pressure signals justify budget defense or reallocation

## Keywords

budget optimization, budget allocation, google ads budget, campaign budget, shared budgets, portfolio bidding, ROAS optimization, budget pacing, seasonal budgets, impression share budget, budget forecasting, media planning, spend optimization, cost efficiency, budget management
