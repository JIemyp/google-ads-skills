# Checks and their sources

Use this file when writing the tables. Each fix says where the user makes it. Never apply a fix yourself.

| # | Check | Fires when | Type of rule | Source | Minimal set? |
|---|---|---|---|---|---|
| A | Coverage | visible terms cost / Search campaigns cost; above 100% means dates, network or filters differ | arithmetic | Google hides terms with little volume from the report, so part of the spend is never visible (search terms report: https://support.google.com/google-ads/answer/2472708 | yes |
| B | Yardstick T | no target given: cost / conversions of the Search campaigns with the same goal, from campaign totals | rule of thumb | one number per goal keeps the ranking simple; mixing goals gives a wrong cost per conversion | yes |
| C | Maturity | spend in the last conversion-lag days of the period, or a campaign launched in them | rule of thumb | conversions arrive after the click; zero on fresh clicks is not evidence | yes |
| D1 | Protect | any conversion in the ad group, brand, real offer, own campaign goal, equal to a keyword in the ad group | rule of thumb | a negative here removes value or blocks a keyword | yes (keywords only with file 3) |
| D2 | Ready exact negative | out-of-scope intent, cost above 0, zero conversions, no conflict | rule of thumb | intent decides; scope as narrow as possible so nothing else is blocked | yes |
| D3 | High priority | cost at least 0.5 × T | rule of thumb | half the cost of one conversion spent on a term that cannot convert; carried from the earlier version of this skill | yes |
| E1 | Review | relevant term, zero conversions, cost / T from 1 to under 3 | rule of thumb | Poisson: at 1 expected conversion, zero happens by chance about 37% of the time | yes |
| E2 | Investigate | relevant term, zero conversions, cost / T at least 3 | rule of thumb | Poisson: at 3 expected, zero by chance about 5% | yes |
| F1 | Already blocked | an applicable negative covers a term | documented rule (matching) | negative keyword matching: https://support.google.com/google-ads/answer/2453972 | no: needs file 4 |
| F2 | Conflict | an applicable negative blocks a keyword, a converting term, the brand or a campaign's own goal | documented rule (matching) | same page as F1; shared lists apply only to attached campaigns: https://support.google.com/google-ads/answer/7102995 | no: needs files 3 and 4 |
| G | Phrase theme | two or more out-of-scope terms share the word that makes them junk, or one term carries a clear junk word | analysis only | a phrase negative blocks every query with those words in its scope, so it needs the owner's decision | yes |

**Not enough data:** with fewer than 1 expected conversion, a zero says nothing. Without mature days, zero-conversion labels are "(provisional)".

## Negative matching (Google's documented rules, F1 and F2)

| Negative type | Blocks | Does not block |
|---|---|---|
| Exact `[running shoe store jobs]` | the query "running shoe store jobs" only | "running shoe store jobs near me" |
| Phrase `"jobs"` | any query containing "jobs" | "job" (singular), because negatives do not match close variants |
| Broad `hiking jobs` | queries with both words in any order | queries with only one of them |

- An ad group negative applies to that ad group; a campaign negative to all its ad groups; a shared list to every campaign it is attached to; an account-level negative to all eligible campaigns.
- A negative wins over a positive keyword: if they collide, the keyword does not serve on that query.
- Link shared lists to campaigns by the attachment rows, not by the list name alone.

## Protection, in detail

- A converting term is protected in its ad group. If it converts elsewhere and not here, hold it and ask whether it fits here.
- Brand terms are protected even with zero conversions.
- A campaign that collects sign-ups or leads on purpose: its offer words ("free running plan") are its goal. A phrase negative "free" at account level or on a list attached to it would stop it.
- A term equal to a keyword: the problem, if any, is the keyword. Leave it to a keyword review or a full account audit.

## Money in findings

- **Recorded spend is exact:** cost in the period comes straight from the export, with the formula shown once.
- **Never promise a saving.** Past spend on a term is exposure; after a negative, the budget may be spent on other searches.
- **Count money once.** Campaign, keyword and search term rows show the same spend. Phrase theme totals are a breakdown of the same terms, never added to the exact total.
- **Projections are an order of magnitude:** "tens of USD a month at current spend", never an exact amount.

## Shared reference: contribution margin and break-even

Used only if the user asks whether a term pays. Contribution margin = gross margin − shipping − payment fees − returns and discounts (all as shares of revenue). Break-even ROAS = 1 / contribution margin; break-even cost per purchase = average order value × contribution margin. Example: 45% − 6% − 2% − 2% = 35%, break-even ROAS 1 / 0.35 = 2.86. Ask that conversion value and margin are on the same base (with or without tax). This skill does not use break-even as T: T stays the target or the yardstick (check B).
