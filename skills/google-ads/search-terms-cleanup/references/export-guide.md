# Export guide

Checked: the menu paths below follow Google's help pages; they were not clicked through in a live account. Google changes menus. If a path is wrong, please open a "Platform changed" issue.

Use the same dates in every file: 30 complete days ending at least one conversion lag before the export day.

## 1. Search terms report (minimal set)

**Path:** Campaigns > Insights and reports > Search terms. Filter Campaign type: Search. Set the dates. Columns: add Keyword (under Attributes) if available. Download > CSV.
**Columns the skill uses:** `Search term`, `Match type`, `Campaign`, `Ad group`, `Cost`, `Clicks`, `Conversions`, `Conv. value`; `Keyword` if present.
**Note:** the match type here is how the search matched the keyword, not the keyword's own match type. Rows with little volume are hidden by Google.

Help: https://support.google.com/google-ads/answer/2472708

## 2. Campaign totals (minimal set)

**Path:** Campaigns, same dates, columns `Campaign type`, `Status`, `Cost`, `Conversions`, `Conv. value`. Download > CSV.
**Why:** coverage (Search campaigns only) and the yardstick T per goal.

## 3. Search keywords (optional)

**Path:** Campaigns > Audiences, keywords and content > Search keywords, same dates, columns `Campaign`, `Ad group`, `Keyword`, `Match type`, `Status`. Download > CSV. Or a Google Ads Editor export of keywords.
**Why:** a proposed negative must not block a keyword; a term equal to a keyword is judged at keyword level.

Help (Editor export): https://support.google.com/google-ads/editor/answer/38657

## 4. Negative keyword inventory (optional)

**Paths:**
- Account-level negatives: Admin > Account settings > Negative keywords. Include this list or confirm it is empty.
- Ad group and campaign negatives: Campaigns > Audiences, keywords and content > Search keywords > Negative search keywords. Download.
- Shared lists: Tools > Shared library > Negative keyword lists: open each list (keywords) and its Applied to campaigns tab.

Help: https://support.google.com/google-ads/answer/7102995 (negative keyword lists).

**Format the skill reads** (one row per negative or per list attachment; the user can type it by hand from screenshots):

```
Level,Campaign,Ad group,Negative keyword list,Negative keyword,Match type
Ad group,Generic - Hiking Boots,Hiking Boots - Core,,hiking boots sale,Exact
Campaign,Generic - Running Shoes,,,black friday,Phrase
Shared list,,,Junk terms,jobs,Phrase
Shared list attachment,Generic - Running Shoes,,Junk terms,,
```

- `Level` is `Ad group`, `Campaign`, `Account`, `Shared list` (a keyword inside a list) or `Shared list attachment` (a list attached to a campaign).
- Link lists to campaigns through the attachment rows. Same list name in two accounts: keep accounts apart.
- These rows illustrate the format only.

## 5. Adding the negatives

The skill produces the rows with `gads editor-csv` (JSON in, Editor CSV out). Columns for negatives: `Campaign`, `Ad Group`, `Keyword`, `Criterion Type`; `Criterion Type` is `Negative Exact` for an ad group negative and `Campaign Negative Exact` (or Phrase/Broad) for a campaign-level one. Example:

```
Campaign,Ad Group,Keyword,Criterion Type
Generic - Trail Shoes,Trail - Core,trail running jobs,Negative Exact
```

The accepted `Criterion Type` values are listed in Google Ads Editor's help (match type values: https://support.google.com/google-ads/editor/answer/47635).

**Google Ads Editor (owner):** Account > Import > From file (or Paste text). Check the staged rows (campaign, ad group, match type), then Post. See https://support.google.com/google-ads/editor/answer/57747 (column headers).

**Google Ads web:** Search terms page > tick the term > Add as negative keyword > choose the ad group > match type exact > Save. Help: https://support.google.com/google-ads/answer/7102466

After saving, check the negative appears in the right ad group with exact match. Re-run the check on 30 mature days after the change.
