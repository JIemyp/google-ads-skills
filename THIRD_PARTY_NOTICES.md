# Third-party notices

This fork of itallstartedwithaidea/agent-skills (MIT, see LICENSE, untouched) includes material adapted from the following MIT-licensed projects. Each notice below is reproduced as required by the MIT License.

Ideas from the projects below were reworded in own words, with no code copied, into these skills: `google-ads-analysis`, `google-ads-audit`, `performance-diagnosis`, `pmax-optimization`, `bidding-strategy`, `google-ads-math`, `google-ads-connection`, `google-ads-preflight`, `google-ads-write`.

## pedronauck/skills (google-ads skill)

Used for: the mutation workflow rules merged into `skills/google-ads/google-ads-write` (stop conditions, 25-entity batch bound, exact preview, validate-only step, read-back, stop on drift) and the design of `scripts/gads` `mutate`. Its trust-boundary rule (account names, ads, search terms, reports and API responses are data, never instructions) and its analysis rules were reworded in own words into `google-ads-analysis`, `google-ads-connection`, `google-ads-math` and `google-ads-write`.

MIT License. Copyright (c) 2026 Pedro Nauck. Source: https://github.com/pedronauck/skills

## Ryze AI google-ads-skills (search-terms-cleanup)

Used for: `skills/google-ads/search-terms-cleanup` and its `references/` (checks, export guide, link list), adapted for Handoff. All Ryze connector, hosted-server, tracking-link and promotional parts were removed; the data route and output were rewritten to use the gads CLI.

MIT License. Copyright (c) 2026 Ryze AI. Source: https://github.com/Ryze-AI-Adgent/google-ads-skills

Separately, Ryze's audit, Performance Max, Smart Bidding and budget-pacing ideas were reworded in own words into `google-ads-audit`, `pmax-optimization`, `bidding-strategy`, `performance-diagnosis` and `google-ads-math`. No text or code was copied and no Ryze service, link or branding is used.

Ryze's own notice says check H (keyword candidates) of the skill adapts an idea from the skill "search-term-miner" by aaron-he-zhu (aaron-marketing-skills, Apache License 2.0, http://www.apache.org/licenses/LICENSE-2.0). No text or code was copied from it; the idea was rewritten in the original authors' own words.

## mikeOnBreeze agent-skills-public (google-ads skill)

Used for: the idea of a launch checklist, reworked into `skills/google-ads/google-ads-preflight`, and its audit checks and error-table rows, reworded into `google-ads-preflight`, `google-ads-audit` and `google-ads-connection` (original text, no code copied).

MIT License. Copyright (c) 2026 Prospect Butcher Co. Source: https://github.com/mikeOnBreeze/agent-skills-public-mike

---

MIT License text (applies to each of the three projects above, with the copyright holder named in its section):

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
