---
name: ad-copy-generation
description: >-
  Use when the user wants Google Ads copy written, rewritten or reviewed: responsive search ad
  headlines and descriptions, Performance Max text, message angles, pinning or Ad Strength. Checks
  character limits and duplicate messages. For sitelinks, callouts and other extensions use ad-
  assets.
---

# Ad Copy Generation

## Description

The Ad Copy Generation skill produces high-performance responsive search ad (RSA) copy using AI-driven generation pipelines. It generates headlines (up to 15, max 30 characters each) and descriptions (up to 4, max 90 characters each), optimizing for ad strength, click-through rate, and conversion relevance while adhering to Google Ads editorial policies.

The generation engine applies proven copywriting frameworks including AIDA (Attention, Interest, Desire, Action), value-led messaging (Need, Value, How it helps), and benefit-driven messaging. Copy uses positive framing only: no fear, no "agitating" a problem, no urgency or scarcity pressure, and no discount, saving or price comparison as the main hook. Lead with value and the benefit. It incorporates dynamic keyword insertion (DKI) syntax where appropriate, manages pin strategies for controlled ad assembly, and generates systematic A/B testing variants. Each ad variant is scored against Google's ad strength criteria before submission.

Beyond generation, the skill manages the full ad copy lifecycle: competitive ad analysis to identify messaging gaps, performance-based variant pruning, and statistical significance testing for A/B experiments. A winner is only recommended with the evidence shown; any change goes to the owner as a proposal. Copy is checked against account history pulled with the gads CLI. Before any copy is proposed for upload, every claim in it must be confirmed by the client's site, card or the owner; health, finance, legal, licence and guarantee claims get a separate line for the reviewer. Use the compliance-scan skill only if it is attached. Bulk RSA sets go to the owner as a Google Ads Editor CSV (`gads editor-csv`), not through the API.

## Use When

- User asks to "write ad copy" or "generate ads"
- User wants "new headlines" or "new descriptions" for RSAs
- User mentions "ad strength" improvement
- User asks for "A/B test variants" or "ad testing"
- User wants to "improve click-through rate" on ads
- User mentions "responsive search ads" or "RSA optimization"
- User asks about "dynamic keyword insertion" or "DKI"
- User wants "pin strategy" recommendations
- User asks to "refresh stale ad copy" or "combat ad fatigue"

## Architecture

```mermaid
flowchart TD
    A[Input: Keywords, Landing Page, USPs] --> B[Context Analysis]
    B --> C[Landing Page Scraper]
    B --> D[Keyword Intent Classifier]
    B --> E[Competitor Ad Analyzer]

    C --> F[Message Map Builder]
    D --> F
    E --> F

    F --> G[AI Generation Engine]
    G --> H[Headline Generator\nmax 30 chars x 15]
    G --> I[Description Generator\nmax 90 chars x 4]

    H --> J[Policy Compliance Check]
    I --> J

    J --> K[Ad Strength Scorer]
    K -->|Excellent| L[Final Ad Variants]
    K -->|Good| L
    K -->|Average| M[Regenerate with Feedback]
    K -->|Poor| M
    M --> G

    L --> N[Pin Strategy Optimizer]
    N --> O[A/B Test Plan]
    O --> P[Deploy to Google Ads]
```

## Implementation


> The code blocks below are illustrative sketches of the logic, not scripts to run: functions they call that fetch data do not exist here. Get the data with `gads` (see `google-ads-connection`) and apply the logic to it. Numeric thresholds in them are examples, not benchmarks.

Core ad copy generation with character limit enforcement and DKI support:

```javascript
const HEADLINE_MAX_LENGTH = 30;
const DESCRIPTION_MAX_LENGTH = 90;
const MAX_HEADLINES = 15;
const MAX_DESCRIPTIONS = 4;

const COPYWRITING_FRAMEWORKS = {
  AIDA: ['attention', 'interest', 'desire', 'action'],
  VALUE_LED: ['need', 'value', 'how_it_helps'],
  BENEFIT: ['primary_benefit', 'secondary_benefit', 'proof', 'cta']
};

async function generateAdCopy(config) {
  const { keywords, landingPageUrl, usps, industry, targetAudience } = config;

  const landingPageContent = await scrapeLandingPage(landingPageUrl);
  const competitorAds = await analyzeCompetitorAds(keywords);
  const intentSignals = classifyKeywordIntent(keywords);

  const headlines = await generateHeadlines({
    keywords,
    usps,
    competitorAds,
    intentSignals,
    landingPageContent,
    maxLength: HEADLINE_MAX_LENGTH,
    count: MAX_HEADLINES
  });

  const descriptions = await generateDescriptions({
    keywords,
    usps,
    landingPageContent,
    maxLength: DESCRIPTION_MAX_LENGTH,
    count: MAX_DESCRIPTIONS
  });

  return buildAdVariants(headlines, descriptions);
}

function applyDynamicKeywordInsertion(headline, defaultText) {
  const dkiSyntax = `{KeyWord:${defaultText}}`;
  if (dkiSyntax.length <= HEADLINE_MAX_LENGTH) {
    return dkiSyntax;
  }
  return defaultText;
}

function generatePinStrategy(headlines, descriptions) {
  return {
    position1: headlines.filter(h => h.type === 'brand' || h.type === 'primary_keyword'),
    position2: headlines.filter(h => h.type === 'benefit' || h.type === 'usp'),
    position3: headlines.filter(h => h.type === 'cta' || h.type === 'value'),
    desc1: descriptions.filter(d => d.type === 'primary'),
    desc2: descriptions.filter(d => d.type === 'supporting')
  };
}
```

A/B testing framework for ad variants:

```javascript
function createABTestPlan(adVariants, config) {
  const { minImpressions = 1000, confidenceLevel = 0.95 } = config;

  return {
    controlGroup: adVariants[0],
    testGroups: adVariants.slice(1),
    evaluationCriteria: {
      primaryMetric: 'conversion_rate',
      secondaryMetrics: ['ctr', 'cost_per_conversion'],
      minImpressions,
      confidenceLevel,
      testDuration: calculateMinTestDuration(minImpressions)
    },
    decisionRules: {
      winner: 'statistically_significant_improvement',
      loser: 'statistically_significant_decline',
      inconclusive: 'extend_test_or_increase_budget'
    }
  };
}

function evaluateAdStrength(headlines, descriptions) {
  let score = 0;
  const uniqueHeadlines = new Set(headlines.map(h => h.text.toLowerCase()));
  if (uniqueHeadlines.size >= 8) score += 25;
  if (headlines.some(h => h.includesKeyword)) score += 15;
  if (headlines.some(h => h.includesCTA)) score += 15;
  if (headlines.some(h => h.includesNumber)) score += 10;
  if (descriptions.length >= 4) score += 15;
  if (descriptions.some(d => d.includesCTA)) score += 10;
  if (descriptions.some(d => d.includesUSP)) score += 10;

  if (score >= 80) return 'Excellent';
  if (score >= 60) return 'Good';
  if (score >= 40) return 'Average';
  return 'Poor';
}
```

## Best Practices

1. Always provide at least 10 unique headlines to give Google's algorithm maximum flexibility
2. Include at least one headline with a clear call-to-action (CTA)
3. Use dynamic keyword insertion sparingly and only when the default text reads naturally
4. Pin headlines only when brand or compliance requirements demand specific messaging positions
5. Test at least 3 ad variants per ad group before drawing performance conclusions
6. Wait for statistical significance (typically 1,000+ impressions) before pausing underperformers
7. Include numbers or specific facts (for example service area, opening hours, delivery time, taken from the client's site, card or owner) in at least 2-3 headlines. A discount or price is never the main hook, and no headline uses fear, urgency or scarcity wording
8. Mirror landing page language in descriptions to improve ad relevance and Quality Score
9. Refresh ad copy quarterly to combat ad fatigue and maintain competitive messaging
10. Use the ad strength indicator as a guide but optimize for conversions as the ultimate metric

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Quality Score Optimization](../quality-score-optimization/) - Ad copy directly impacts the Expected CTR and Ad Relevance components of Quality Score
- [Keyword Research](../keyword-research/) - Keyword-ad alignment is critical for ad relevance; keyword themes drive ad group copy strategy
- [Landing Page Audit](../landing-page-audit/) - Message match between ad copy and landing pages affects both Quality Score and conversion rates
- [Competitor Analysis](../competitor-analysis/) - Competitor messaging gaps inform differentiation strategy for ad copy

## Keywords

ad copy generation, responsive search ads, RSA optimization, headline generation, description writing, ad strength, A/B testing ads, dynamic keyword insertion, DKI, pin strategy, ad copy testing, google ads copywriting, ctr optimization, ad fatigue, ad variant testing
