---
name: quality-score-optimization
description: >-
  Use when the user asks about Google Ads Quality Score, expected click-through rate, ad relevance
  or landing page experience, or has high CPCs and low ad rank caused by quality rather than bids.
---

# Quality Score Optimization

## Description

The Quality Score Optimization skill provides a systematic framework for diagnosing, tracking, and improving Quality Score across every keyword in a Google Ads account. Quality Score is Google's 1-10 rating of the overall relevance and quality of your keywords, ads, and landing pages. It directly impacts ad rank, cost-per-click, and whether your ads show at all. Better quality can lower the CPC you pay for the same position.

The skill decomposes Quality Score into its three sub-components — Expected Click-Through Rate (eCTR), Ad Relevance, and Landing Page Experience — and provides targeted improvement strategies for each. It goes beyond the current snapshot by tracking historical Quality Score trends at the keyword level, identifying score degradation patterns, and correlating changes with account modifications. This longitudinal analysis reveals the root causes behind score fluctuations.

The optimization engine prioritizes improvement efforts by weighting keywords by spend volume. A Quality Score improvement on a keyword consuming $1,000/day has far greater impact than the same improvement on a $5/day keyword. The skill generates impact-ranked improvement plans, estimates CPC savings, and tracks improvement progress against the account's own earlier Quality Score and CPC (no invented industry benchmarks).

## Use When

- User asks about "Quality Score" or "QS optimization"
- User mentions "high CPCs" that may relate to quality issues
- User wants to "improve ad rank" without increasing bids
- User asks about "expected CTR", "ad relevance", or "landing page experience"
- User mentions "below average" quality components
- User wants to "reduce cost per click" through quality improvements
- User asks "why aren't my ads showing" (may be QS related)
- User wants to "track Quality Score changes over time"

## Architecture

```mermaid
flowchart TD
    A[Google Ads API:\nKeyword Quality Data] --> B[QS Data Extraction]

    B --> C[Current QS Snapshot]
    B --> D[Historical QS Tracking]
    B --> E[Sub-Component Breakdown]

    E --> F[Expected CTR Analysis]
    E --> G[Ad Relevance Analysis]
    E --> H[Landing Page Experience Analysis]

    F --> I[CTR Improvement Engine]
    I --> I1[Ad Copy Testing]
    I --> I2[Ad Extension Optimization]
    I --> I3[Audience Refinement]

    G --> J[Relevance Improvement Engine]
    J --> J1[Keyword-Ad Alignment]
    J --> J2[Ad Group Restructuring]
    J --> J3[DKI Opportunities]

    H --> K[Landing Page Improvement Engine]
    K --> K1[Page Speed Optimization]
    K --> K2[Content Relevance Matching]
    K --> K3[Mobile Experience Audit]

    I1 --> L[Spend-Weighted Priority Ranker]
    I2 --> L
    I3 --> L
    J1 --> L
    J2 --> L
    J3 --> L
    K1 --> L
    K2 --> L
    K3 --> L

    L --> M[QS Improvement Plan]
    M --> N[Estimated CPC Savings]
    M --> O[Implementation Roadmap]
    M --> P[Progress Tracking Dashboard]
```

## Implementation


> The code blocks below are illustrative sketches of the logic, not scripts to run: functions they call that fetch data do not exist here. Get the data with `gads` (see `google-ads-connection`) and apply the logic to it. Numeric thresholds in them are examples, not benchmarks.

> **Data in Handoff:** pull account data read-only with the gads CLI, for example
> `export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" query "SELECT ... FROM ..." --format csv --out result.csv`.
> Credentials come only from `handoff-with`; see `google-ads-connection`. Deliver findings as task documents or attachments. Any change to the account goes through `google-ads-write`.

Quality Score extraction and analysis engine:

```javascript
async function analyzeQualityScores(customerId) {
  const keywordData = await getKeywordQualityData(customerId);

  const analysis = keywordData.map(kw => ({
    keyword: kw.text,
    matchType: kw.matchType,
    qualityScore: kw.qualityScore,
    expectedCtr: kw.expectedCtr,
    adRelevance: kw.adRelevance,
    landingPageExperience: kw.landingPageExperience,
    monthlySpend: kw.costMicros / 1_000_000,
    impressions: kw.impressions,
    weightedImpact: calculateWeightedImpact(kw)
  }));

  return {
    distribution: buildQSDistribution(analysis),
    bottomKeywords: analysis.filter(kw => kw.qualityScore <= 5)
      .sort((a, b) => b.weightedImpact - a.weightedImpact),
    componentBreakdown: analyzeComponents(analysis),
    estimatedSavings: estimateCPCSavings(analysis),
    improvementPlan: generateImprovementPlan(analysis)
  };
}

// Assumption for ranking only. Google doesn't publish how much CPC falls per point.
const ASSUMED_CPC_CUT_PER_POINT = 0.1;

function calculateWeightedImpact(keyword) {
  const spendWeight = keyword.costMicros / 1_000_000;
  const qsDeficit = 10 - keyword.qualityScore;
  const cpcSavingsPerPoint = keyword.avgCpc * ASSUMED_CPC_CUT_PER_POINT;
  return spendWeight * qsDeficit * cpcSavingsPerPoint;
}

function analyzeComponents(keywords) {
  const components = { expectedCtr: [], adRelevance: [], landingPageExperience: [] };

  for (const kw of keywords) {
    if (kw.expectedCtr === 'BELOW_AVERAGE') components.expectedCtr.push(kw);
    if (kw.adRelevance === 'BELOW_AVERAGE') components.adRelevance.push(kw);
    if (kw.landingPageExperience === 'BELOW_AVERAGE') components.landingPageExperience.push(kw);
  }

  return {
    expectedCtr: {
      belowAverage: components.expectedCtr,
      totalSpendAffected: sumSpend(components.expectedCtr),
      strategies: [
        'Test new ad copy with stronger CTAs and benefit statements',
        'Add sitelink and callout extensions to increase ad real estate',
        'Refine audience targeting to reach higher-intent users',
        'Use ad customizers for time-sensitive or location-specific messaging'
      ]
    },
    adRelevance: {
      belowAverage: components.adRelevance,
      totalSpendAffected: sumSpend(components.adRelevance),
      strategies: [
        'Restructure ad groups to tighter keyword themes (max 15-20 keywords)',
        'Include exact keyword text in at least 2 headlines per RSA',
        'Use dynamic keyword insertion where natural',
        'Create SKAGs for highest-spend keywords with persistent relevance issues'
      ]
    },
    landingPageExperience: {
      belowAverage: components.landingPageExperience,
      totalSpendAffected: sumSpend(components.landingPageExperience),
      strategies: [
        'Improve page load speed (target under 3 seconds on mobile)',
        'Ensure keyword-relevant content appears above the fold',
        'Add trust signals: reviews, certifications, security badges',
        'Optimize mobile layout with clear CTA and minimal form fields'
      ]
    }
  };
}
```

Historical Quality Score tracking:

```javascript
async function trackQualityScoreHistory(customerId, keyword, days = 180) {
  const snapshots = await getHistoricalQSSnapshots(customerId, keyword, days);

  return {
    trend: calculateTrend(snapshots),
    changePoints: detectChangePoints(snapshots),
    correlations: correlateWithAccountChanges(snapshots, customerId),
    forecast: forecastQS(snapshots, 30)
  };
}

function estimateCPCSavings(keywords) {
  let totalMonthlySavings = 0;

  for (const kw of keywords) {
    if (kw.qualityScore < 7) {
      const targetQS = Math.min(kw.qualityScore + 2, 10);
      const qsImprovement = targetQS - kw.qualityScore;
      const cpcReduction = qsImprovement * ASSUMED_CPC_CUT_PER_POINT;
      const monthlySavings = kw.monthlySpend * cpcReduction;
      totalMonthlySavings += monthlySavings;
    }
  }

  return { estimatedMonthlySavings: totalMonthlySavings, annualized: totalMonthlySavings * 12 };
}
```

## Best Practices

1. Focus QS improvement efforts on keywords accounting for the top 80% of spend
2. Target "below average" sub-components first — they offer the highest improvement leverage
3. Restructure ad groups with more than 30 keywords into tighter thematic clusters
4. Give every ad group at least one strong RSA with headlines matching its core keywords (the limit is three enabled RSAs)
5. Track QS weekly, not daily, to filter out short-term Google fluctuations
6. Use historical QS data to correlate score changes with specific account modifications
7. Don't chase QS on low-volume keywords — the signal is unreliable under 100 monthly impressions
8. Improve landing page experience systemically (site speed, mobile UX) for account-wide impact
9. Label any CPC saving as an estimate, and say which reduction per point it assumes
10. Accept that QS 7-8 is the realistic target for most keywords — pursuing QS 10 has diminishing returns

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Ad Copy Generation](../ad-copy-generation/) - eCTR and ad relevance improvements require optimized ad copy
- [Landing Page Audit](../landing-page-audit/) - Landing page experience is one of three QS sub-components
- [Keyword Research](../keyword-research/) - Keyword-ad group alignment directly impacts ad relevance scores

## Keywords

quality score, QS optimization, expected CTR, ad relevance, landing page experience, google ads quality score, CPC reduction, ad rank improvement, quality score tracking, keyword quality, quality score components, quality score history, quality score improvement
