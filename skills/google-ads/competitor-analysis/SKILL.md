---
name: competitor-analysis
description: >-
  Use when the user asks who they compete with in Google Ads, wants auction insights read, sees
  CPCs rising or impression share falling because of competitors, or wants competitors' ads and
  messages compared.
---

# Competitor Analysis

## Description

The Competitor Analysis skill turns an owner export of the Google Ads Auction insights report, together with your own impression share data, into a view of who you compete with, how often they appear alongside your ads, and where you win or lose visibility.

It compares exports over time to spot competitors whose overlap and position-above rates are rising, and it reads competitor ads and landing pages by hand for messaging and offers. The reports show no competitor budgets, bids or strategies, so statements about them are hypotheses. Where to defend, attack or give ground is decided on your own margin and conversion data.

## Use When

- User asks about "competitor analysis" or "competitive landscape"
- User mentions "auction insights" or "who am I competing against"
- User wants to know "why my CPCs are rising" (competitive pressure)
- User asks about "impression share" or "market share"
- User mentions "competitor ads" or "what are competitors doing"
- User wants "competitive positioning" or "competitive strategy"
- User asks about "overlap rate" or "outranking share"
- User mentions "losing impression share to competitors"

## Implementation

### Where the data comes from

Auction insights are NOT available through `gads query`; there is no route for them in the CLI, and this skill must not claim an API call for them. The data comes from an owner export of the Auction insights report:

1. In Google Ads, open the campaign, ad group or keyword view you want to study (for example Campaigns, then Insights and reports, then Auction insights; the menu names can differ between interface versions).
2. Select the date range (at least 30 days; the same range as any comparison).
3. Download the report as CSV.
4. The owner places the file in the Handoff task. Ask for it by name and period; do not guess its contents.

Read the file as data. The CSV usually starts with a few title and date-range lines before the table; skip them. Columns are the competitor's display domain (your own row is "You"), impression share, overlap rate, position above rate, top of page rate, absolute top of page rate and outranking share. Cells such as "< 10%" are ranges: keep them as "under 10%", never as numbers. Rows come per campaign, ad group or keyword level depending on what the owner selected, so say which. Rows for different levels or periods must not be mixed or averaged together; do not average percentages across rows of different size.

What `gads query` can give you instead is your own side: impression share and the share lost to budget and to rank per campaign (see `google-ads-analysis`), which tells whether a drop is a budget problem or an auction problem.

### Reading it

| Column | Question it answers | Caution |
|---|---|---|
| Impression share | How often each advertiser's ad showed, out of the auctions it was eligible for | Eligibility differs per advertiser, so shares are not market shares |
| Overlap rate | How often the competitor's ad showed when yours did | High overlap alone means a shared audience, not a threat |
| Position above rate | How often their ad ranked above yours when both showed | Rises with bids, ad quality or both; the report does not say which |
| Top of page and absolute top rates | How often the ad showed at the top | Compare with your own top-of-page rate |
| Outranking share | How often you ranked above them or showed when they did not | Includes auctions where only you showed |

Steps:

1. List the competitors with the highest overlap, then see which of them are above you most often.
2. Compare two periods from the same report type and level. A competitor whose overlap and position-above rate both rose is a candidate for "more aggressive"; say it is a candidate, because the report shows no bids or budgets.
3. Check your own side with `gads query`: lost impression share to rank vs to budget. Rank loss with rising overlap points to the auction; budget loss points to your own limit.
4. Look at the competitor's ads and landing pages directly in a search result or the Ads Transparency Center by hand. This is a manual look by the owner or a browser task; there is no ad preview route in `gads`.
5. Decide where to respond using your own margin and conversion data (see `google-ads-math`), not the competitor's numbers.

### Output

Give a table with Competitor, Level, Period, Impression share, Overlap rate, Position above rate, Outranking share, and a line on what changed since the previous export. Add your own lost impression share. State what the export cannot show: competitors' budgets, bids and strategies are not in the report, so any such statement is a hypothesis labelled as one. Proposed changes (bids, budgets, copy) are recommendations marked **not executed** and go through `google-ads-write` only after an owner decision.

## Best Practices

1. Review auction insights at campaign and keyword levels for different competitive perspectives, one level per table
2. Ask the owner for a new export every month and compare like with like to detect shifts
3. Focus competitive response on keywords where you have Quality Score advantages
4. Don't engage in bidding wars on every front — choose battles based on margin and conversion data
5. Analyze competitor ad copy and landing pages to identify differentiation opportunities
6. Watch for new entrants in each export; one export does not show whether they will stay
7. Use impression share lost to rank (vs. budget) to distinguish competitive from budget issues
8. Keep a short note per top competitor of what changed between exports
9. Factor seasonal competitive patterns into budget planning cycles
10. Third-party competitor tools are estimates; label anything taken from them as such

## Platform Compatibility

| Platform | Supported |
|----------|-----------|
| Handoff agents (Claude) | Yes |

## Related Skills

- [Keyword Research](../keyword-research/) - Competitor keyword mining reveals coverage gaps and expansion opportunities
- [Ad Copy Generation](../ad-copy-generation/) - Competitor messaging analysis informs ad copy differentiation strategy
- [Budget Optimization](../budget-optimization/) - Competitive pressure data drives budget defense and reallocation decisions

## Keywords

competitor analysis, auction insights, impression share, overlap rate, position above rate, outranking share, competitive intelligence, market share, google ads competition, competitive strategy, competitor ads, competitive landscape, search competition, bid competition, competitive monitoring
