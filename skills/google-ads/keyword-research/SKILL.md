---
name: keyword-research
description: >-
  Use when the user wants new Google Ads keywords, keyword grouping, match type choices, search
  volume and CPC estimates, or a keyword plan for a new campaign. For reviewing searches that
  already happened, or adding negatives, use search-terms-negatives.
---

# Keyword Research

## Description

The Keyword Research skill delivers a systematic approach to keyword discovery, expansion, and optimization for Google Ads campaigns. Starting from seed keywords, it builds comprehensive keyword universes through multiple expansion vectors: semantic variations, competitor keyword mining, search term report analysis, long-tail discovery, and intent-based grouping. The result is a structured keyword strategy that maximizes relevant coverage while minimizing wasted spend.

Match type selection is a critical component. The skill evaluates each keyword against conversion probability, search volume, competition intensity, and cost-per-click economics to recommend the optimal match type. Broad match keywords are paired with smart bidding strategies, phrase match captures high-intent variations, and exact match locks in proven converters. The skill continuously refines match type assignments based on search term report feedback loops.

Negative keyword management is equally important. The skill mines search term reports for irrelevant queries, builds hierarchical negative keyword lists (account-level, campaign-level, ad-group-level), and maintains shared negative keyword lists across campaigns. Proactive negative keyword discovery prevents budget waste before it occurs by identifying common irrelevant query patterns for each industry vertical.

## Use When

- User asks for "keyword research" or "keyword ideas"
- User wants to "expand keywords" or "find new keywords"
- User mentions "negative keywords" or "search term mining"
- User asks about "match types" (broad, phrase, exact)
- User wants to "reduce wasted spend" on irrelevant queries
- User asks to "build a keyword list" or "keyword strategy"
- User mentions "keyword grouping" or "ad group structure"
- User wants "long-tail keywords" or "low competition keywords"
- User asks to "analyze search terms" or "query mining"

## Architecture

```mermaid
flowchart TD
    A[Seed Keywords] --> B[Expansion Engine]

    B --> C[Semantic Expansion]
    B --> D[Competitor Mining]
    B --> E[Search Term Report]
    B --> F[Long-Tail Discovery]
    B --> G[Question Queries]

    C --> H[Raw Keyword Universe]
    D --> H
    E --> H
    F --> H
    G --> H

    H --> I[Deduplication & Normalization]
    I --> J[Intent Classification]

    J --> K[Informational]
    J --> L[Commercial]
    J --> M[Transactional]
    J --> N[Navigational]

    L --> O[Match Type Assignment]
    M --> O
    N --> O

    K --> P[Negative Keyword Candidates]

    O --> Q[Keyword Grouping Engine]
    Q --> R[Themed Ad Groups]

    P --> S[Negative Keyword Lists]
    S --> T[Account-Level Negatives]
    S --> U[Campaign-Level Negatives]
    S --> V[Ad Group-Level Negatives]

    R --> W[Final Keyword Strategy]
    T --> W
    U --> W
    V --> W
```

## Implementation


> The code blocks below are illustrative sketches of the logic, not scripts to run: functions they call that fetch data do not exist here. Get the data with `gads` (see `google-ads-connection`) and apply the logic to it. Numeric thresholds in them are examples, not benchmarks.

> **Data in Handoff:** pull account data read-only with the gads CLI, for example
> `export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" query "SELECT ... FROM ..." --format csv --out result.csv`.
> Credentials come only from `handoff-with`; see `google-ads-connection`. Deliver findings as task documents or attachments. Any change to the account goes through `google-ads-write`. Keyword Planner data comes from `gads keyword-ideas` (seeds, URL, geo, language) and `gads keyword-metrics`.
>
> **Access and limits:** Keyword Planner methods are not allowed at all on an Explorer-level developer token; they need Basic access. Explorer access gives 2,880 operations a day for other calls, Basic gives 15,000 operations a day. `keyword-ideas` takes at most 20 seeds per request; `keyword-metrics` (historical metrics) takes up to 1,000 keywords per request. Both back off on rate limits, so do not repeat identical calls and save partial results.
>
> **Geo and language:** `--geo` and `--language` accept ids with or without the `geoTargetConstants/` or `languageConstants/` prefix (for example `2840` or `geoTargetConstants/2840`). If no language is given, all languages are used, so set one when the market is language-specific.

Keyword expansion and match type assignment engine:

```javascript
const MATCH_TYPES = {
  BROAD: 'BROAD',
  PHRASE: 'PHRASE',
  EXACT: 'EXACT'
};

const INTENT_CATEGORIES = ['informational', 'commercial', 'transactional', 'navigational'];

async function expandKeywords(seedKeywords, config) {
  const { customerId, industry, maxKeywords = 500 } = config;

  const expansionResults = await Promise.all([
    semanticExpansion(seedKeywords),
    competitorKeywordMining(seedKeywords, industry),
    searchTermReportMining(customerId),
    longTailDiscovery(seedKeywords),
    questionQueryExpansion(seedKeywords)
  ]);

  const rawKeywords = deduplicateAndNormalize(expansionResults.flat());
  const classifiedKeywords = rawKeywords.map(kw => ({
    ...kw,
    intent: classifyIntent(kw.text),
    suggestedMatchType: assignMatchType(kw)
  }));

  return classifiedKeywords.slice(0, maxKeywords);
}

function assignMatchType(keyword) {
  if (keyword.conversionRate > 0.05 && keyword.volume < 1000) {
    return MATCH_TYPES.EXACT;
  }
  if (keyword.intent === 'transactional' && keyword.wordCount >= 3) {
    return MATCH_TYPES.PHRASE;
  }
  if (keyword.volume > 5000 && keyword.competitorPresence) {
    return MATCH_TYPES.BROAD;
  }
  return MATCH_TYPES.PHRASE;
}

function classifyIntent(keywordText) {
  const transactionalSignals = ['buy', 'order', 'purchase', 'price', 'cost', 'cheap', 'deal', 'discount', 'coupon', 'hire', 'book'];
  const commercialSignals = ['best', 'top', 'review', 'compare', 'vs', 'alternative', 'recommended'];
  const informationalSignals = ['how', 'what', 'why', 'when', 'guide', 'tutorial', 'tips'];

  const text = keywordText.toLowerCase();
  if (transactionalSignals.some(s => text.includes(s))) return 'transactional';
  if (commercialSignals.some(s => text.includes(s))) return 'commercial';
  if (informationalSignals.some(s => text.includes(s))) return 'informational';
  return 'commercial';
}
```

Negative keyword mining and list management:

```javascript
async function mineNegativeKeywords(customerId, lookbackDays = 30) {
  const searchTerms = await getSearchTermReport(customerId, lookbackDays);

  const negatives = searchTerms.filter(term => {
    const hasClicks = term.clicks > 0;
    const noConversions = term.conversions === 0;
    const highSpend = term.costMicros > 5000000;
    const lowCTR = term.ctr < 0.01;
    const irrelevantIntent = term.classifiedIntent === 'informational';

    return hasClicks && noConversions && (highSpend || lowCTR || irrelevantIntent);
  });

  return categorizeNegatives(negatives);
}

function buildNegativeKeywordLists(negatives) {
  return {
    accountLevel: negatives.filter(n => n.universallyIrrelevant),
    campaignLevel: groupBy(negatives.filter(n => n.campaignSpecific), 'campaignId'),
    adGroupLevel: groupBy(negatives.filter(n => n.adGroupSpecific), 'adGroupId'),
    sharedLists: buildSharedLists(negatives)
  };
}

function groupKeywordsIntoAdGroups(keywords, maxPerGroup = 20) {
  const groups = [];
  const themes = extractThemes(keywords);

  for (const theme of themes) {
    const themeKeywords = keywords.filter(kw => kw.theme === theme.id);
    if (themeKeywords.length <= maxPerGroup) {
      groups.push({ theme: theme.name, keywords: themeKeywords });
    } else {
      const subGroups = splitBySubTheme(themeKeywords, maxPerGroup);
      groups.push(...subGroups);
    }
  }

  return groups;
}
```

## Best Practices

1. Start with 5-10 core seed keywords that represent your highest-value products or services
2. Group keywords by intent and theme into tightly themed ad groups of 10-20 keywords
3. Use exact match for proven high-converting terms to maintain bid precision
4. Pair broad match exclusively with smart bidding strategies (Target CPA, Target ROAS)
5. Review search term reports weekly and add negatives before wasted spend accumulates
6. Build shared negative keyword lists for universally irrelevant terms (jobs, free, DIY)
7. Include long-tail keywords (3+ words) to capture specific, high-intent searches
8. Review keywords that spend and consistently score below 4 on Quality Score; treat the score as a diagnostic and never pause on it alone
9. Use campaign-level negatives to prevent keyword cannibalization between campaigns
10. Re-run keyword expansion quarterly to capture seasonal and trending queries
11. Compare keyword text case-insensitively when deduplicating ideas or checking them against existing keywords and negatives

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Ad Copy Generation](../ad-copy-generation/) - New keywords require corresponding ad copy with keyword-ad alignment
- [Competitor Analysis](../competitor-analysis/) - Competitor keyword gaps reveal expansion opportunities
- [Quality Score Optimization](../quality-score-optimization/) - Keyword Quality Scores guide match type and ad group restructuring decisions

## Keywords

keyword research, keyword expansion, negative keywords, match type optimization, broad match, phrase match, exact match, search term mining, keyword grouping, ad group structure, long-tail keywords, keyword intent, keyword strategy, google ads keywords, ppc keywords
