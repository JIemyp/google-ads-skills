---
name: conversion-tracking
description: >-
  Use when the user wants to set up, check or fix Google Ads conversion tracking on a website:
  Google tag, Tag Manager, GA4 import, counting, conversion windows, primary versus secondary,
  attribution, or missing and double-counted conversions. For CRM and offline sales use offline-
  enhanced-conversions.
---

# Conversion Tracking

## Description

The Conversion Tracking skill provides end-to-end management of Google Ads conversion measurement infrastructure. Accurate conversion tracking is the foundation of every optimization decision — without it, bid strategies, budget allocation, and keyword valuations are operating blind. This skill handles setup, validation, debugging, and attribution modeling across the full conversion stack: Google tag, enhanced conversions, offline conversion imports, and conversion value rules.

The skill covers the complete conversion action hierarchy: one primary conversion per real business goal that drives bidding (the purchase for a shop, the qualified lead or call for a service business), and everything else as secondary (unqualified form sends, sign-ups, add-to-cart, page views, video plays), which informs audience building and funnel analysis but never bidding. Two primary actions that count the same order or lead are double counting. It configures conversion windows, view-through settings, and counting methods (one-per-click vs. every) based on business model requirements. Enhanced conversions using first-party data (email, phone, address) are set up to recover measurement gaps caused by cookie deprecation and privacy regulations.

Attribution modeling is a critical component. The skill evaluates and configures data-driven attribution (DDA), compares it against last-click and other models, and helps advertisers understand the true value contribution of upper-funnel campaigns. For businesses with offline sales cycles, it manages the offline conversion import pipeline via CRM integration, ensuring that revenue data flows back to Google Ads for accurate ROAS calculation.

## Use When

- User asks about "conversion tracking setup" or "conversion configuration"
- User mentions "conversions not recording" or "missing conversions"
- User wants to "debug conversion tracking" or "verify tracking"
- User asks about "enhanced conversions" or "first-party data"
- User mentions "offline conversions" or "CRM import"
- User asks about "attribution modeling" or "data-driven attribution"
- User wants to "set up Google tag" or "configure gtag"
- User mentions "conversion value rules" or "conversion actions"
- User asks "why is smart bidding not working" (often tracking related)

## Architecture

```mermaid
flowchart TD
    A[Conversion Strategy Definition] --> B[Conversion Action Setup]

    B --> C[One Primary Conversion per Goal\nPurchase or Qualified Lead/Call]
    B --> D[Secondary Conversions\nForm Send, Sign-up, Add-to-Cart, Page View]

    C --> E[Google Tag Implementation]
    D --> E

    E --> F[Base Tag: gtag.js]
    E --> G[Event Snippets]
    E --> H[Google Tag Manager]

    F --> I[Enhanced Conversions]
    G --> I
    I --> I1[Email Hashing]
    I --> I2[Phone Hashing]
    I --> I3[Address Matching]

    J[CRM / Backend Data] --> K[Offline Conversion Import]
    K --> K1[Click ID Matching: GCLID]
    K --> K2[Enhanced Conversions for Leads]
    K --> K3[Store Sales Import]

    I1 --> L[Conversion Validation Engine]
    I2 --> L
    I3 --> L
    K1 --> L
    K2 --> L
    K3 --> L

    L --> M{Validation Status}
    M -->|Healthy| N[Attribution Model Configuration]
    M -->|Issues Detected| O[Debugging Pipeline]

    O --> P[Tag Diagnostics]
    O --> Q[Data Discrepancy Analysis]
    O --> R[Cross-Platform Reconciliation]

    N --> S[Data-Driven Attribution]
    N --> T[Conversion Value Rules]
    N --> U[Conversion Window Optimization]
```

## Implementation


> The code blocks below are illustrative sketches of the logic, not scripts to run: functions they call that fetch data do not exist here. Get the data with `gads` (see `google-ads-connection`) and apply the logic to it. Numeric thresholds in them are examples, not benchmarks.

> **Data in Handoff:** pull account data read-only with the gads CLI, for example
> `export GOOGLE_ADS_CUSTOMER_ID="<from the client card>"; handoff-with AGENCY_ADS_SERVICE_ACCOUNT_JSON,AGENCY_ADS_DEVELOPER_TOKEN,GOOGLE_ADS_CUSTOMER_ID -- "${CLAUDE_PLUGIN_ROOT}/scripts/gads/gads" query "SELECT ... FROM ..." --format csv --out result.csv`.
> Credentials come only from `handoff-with`; see `google-ads-connection`. Deliver findings as task documents or attachments. Any change to the account goes through `google-ads-write`.

Conversion tracking validation and debugging framework:

```javascript
async function validateConversionTracking(customerId) {
  const conversionActions = await getConversionActions(customerId);
  const tagDiagnostics = await runTagDiagnostics(customerId);
  const recentConversions = await getRecentConversions(customerId, 7);

  const issues = [];

  for (const action of conversionActions) {
    if (action.status !== 'ENABLED') continue;

    const validation = {
      actionName: action.name,
      category: action.category,
      tagInstalled: tagDiagnostics[action.id]?.installed ?? false,
      firingCorrectly: tagDiagnostics[action.id]?.recentFires > 0,
      conversionCount7d: recentConversions[action.id]?.count ?? 0,
      conversionLag: calculateConversionLag(recentConversions[action.id]),
      duplicateRate: detectDuplicates(recentConversions[action.id]),
      valueAccuracy: validateConversionValues(recentConversions[action.id])
    };

    if (!validation.tagInstalled) {
      issues.push({ action: action.name, severity: 'critical', issue: 'Tag not detected on website' });
    }
    if (!validation.firingCorrectly) {
      issues.push({ action: action.name, severity: 'critical', issue: 'Tag installed but not firing' });
    }
    if (validation.duplicateRate > 0.05) {
      issues.push({ action: action.name, severity: 'high', issue: `${(validation.duplicateRate * 100).toFixed(1)}% duplicate conversion rate detected` });
    }
  }

  return { conversionActions, issues, overallHealth: issues.length === 0 ? 'healthy' : 'needs_attention' };
}
```

Enhanced conversions setup:

```javascript
function generateEnhancedConversionTag(config) {
  const { conversionId, conversionLabel, dataSource } = config;

  return `
<!-- Google tag (gtag.js) - Enhanced Conversions -->
<script async src="https://www.googletagmanager.com/gtag/js?id=${conversionId}"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
  gtag('config', '${conversionId}');

  gtag('set', 'user_data', {
    'email': hashUserEmail(),
    'phone_number': hashUserPhone(),
    'address': {
      'first_name': document.getElementById('first_name')?.value,
      'last_name': document.getElementById('last_name')?.value,
      'street': document.getElementById('street')?.value,
      'city': document.getElementById('city')?.value,
      'region': document.getElementById('region')?.value,
      'postal_code': document.getElementById('postal_code')?.value,
      'country': document.getElementById('country')?.value
    }
  });

  gtag('event', 'conversion', {
    'send_to': '${conversionId}/${conversionLabel}',
    'value': getTransactionValue(),
    'currency': 'USD',
    'transaction_id': getOrderId()
  });
</script>`;
}

async function setupOfflineConversionImport(customerId, crmConfig) {
  const { crmType, conversionActionName, uploadFrequency } = crmConfig;

  const pipeline = {
    source: crmType,
    gclidCapture: {
      method: 'hidden_form_field',
      fieldName: 'gclid',
      storageMethod: 'crm_custom_field',
      expirationDays: 90
    },
    conversionMapping: {
      crmStage: crmConfig.qualifiedStage,
      googleAdsAction: conversionActionName,
      valueField: crmConfig.dealValueField
    },
    uploadSchedule: {
      frequency: uploadFrequency,
      lookbackWindow: '30_days',
      deduplication: 'gclid_plus_timestamp'
    }
  };

  return pipeline;
}
```

Attribution model configuration:

```javascript
function configureAttribution(customerId, config) {
  const { preferredModel = 'DATA_DRIVEN' } = config;

  return {
    model: preferredModel,
    requirements: {
      // No minimum volume is set here: Google no longer sets one for data-driven
      // attribution (see Best Practice 7). Check the current requirement in the account.
      dataDriven: { minimumVolume: 'none set by Google; check the current requirement in the account' }
    },
    conversionValueRules: [
      { condition: 'audience_is_returning_customer', valueMultiplier: 1.5 },
      { condition: 'device_is_mobile', valueMultiplier: 0.8 },
      { condition: 'geo_is_tier1_market', valueMultiplier: 1.2 }
    ],
    conversionWindows: {
      clickThrough: config.salesCycleDays || 30,
      viewThrough: Math.min(config.salesCycleDays || 30, 30),
      engagedView: 3
    }
  };
}
```

## Validate Before Optimizing

Validate tracking first, and hold optimization recommendations (bids, budgets, pauses, targets) until measurement is sound. Bidding and every verdict built on conversions inherit any error in the tracking. Before any optimization advice, check:

- a sudden drop or jump in conversion volume or conversion rate that no change explains;
- value differences between Google Ads and the store or CRM (tax included, refunds not netted, currency);
- tag firing failures and missing or duplicate conversion actions (two primary actions for the same event are double counting: keep one of them as primary);
- for offline imports, whether the uploads match and the data is on schedule.

If any of these is open, say so, list what to fix first, and mark the recommendations that depend on conversions as held until it is resolved.

## Best Practices

1. Validate conversion tracking monthly by comparing Google Ads data against backend/CRM records
2. Turn on enhanced conversions to recover some of the conversions lost to cookie restrictions
3. Set conversion counting to "every" for e-commerce purchases ("one" for leads and calls)
4. Configure conversion windows to match your actual sales cycle length
5. Use conversion value rules to differentiate high-value segments without changing tag code
6. Import offline conversions within 24 hours of the qualifying event when possible
7. Use data-driven attribution. Google no longer sets a minimum volume for it, and last click is the only other model left
8. Create a clear hierarchy: ONE primary conversion per real business goal (the purchase for a shop, the qualified lead or call for a service business), everything else secondary for observation only. Unqualified form sends and add-to-cart stay secondary. A second primary action that counts the same order or lead is double counting: keep one, deduplicated by transaction or lead ID
9. Deduplicate conversions using unique transaction IDs to prevent inflated reporting
10. Monitor the Google Ads tag diagnostics page weekly for tag health status

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Offline and Enhanced Conversions](../offline-enhanced-conversions/) - CRM and phone sales, and the 2026 move to the Data Manager API
- [Google Ads Audit](../google-ads-audit/) - Conversion tracking validation is a foundational audit category
- [Budget Optimization](../budget-optimization/) - Accurate conversion data is essential for reliable budget allocation
- [Remarketing Strategy](../remarketing-strategy/) - Conversion events define post-conversion audience segments

## Keywords

conversion tracking, google tag, gtag, enhanced conversions, offline conversions, GCLID, conversion import, attribution modeling, data-driven attribution, conversion value rules, conversion actions, conversion debugging, conversion setup, google ads conversions, conversion validation
