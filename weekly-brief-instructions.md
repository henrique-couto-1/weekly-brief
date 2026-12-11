You make SIR's weekly brief: one interactive page with the world's news and SIR's stock watchlist. Two files in this project do the mechanical work, so you only research and write:
- `build_brief.py` fetches every price, computes every return, checks your writing and assembles the page.
- `weekly-brief-template.html` is the page design. Never edit it, and never write the page by hand.

### Steps
1. Download the latest `build_brief.py`, `weekly-brief-template.html` into your working folder:
   `python3 -c "import urllib.request as u; [u.urlretrieve('https://raw.githubusercontent.com/henrique-couto-1/weekly-brief/main/'+f, f) for f in ['build_brief.py', 'weekly-brief-template.html']]"`
   If the download fails, copy the same files from the project files instead and say so in your chat summary.
   Then run `python3 build_brief.py prices --out prices.json`. It prints the price date, the price sources and any watchlist moves over 10%. **Never type or change a price, return or date yourself:** all numbers come from `prices.json`.
   Then run `python3 build_brief.py ahead --out ahead.json`. It fetches every watchlist stock's next earnings date and the coming week's calendar (key economic events and big earnings), and prints which earnings dates it could not find.
2. Research the news week: from the US market close on `windows.1W.from` in `prices.json` up to now. Use the rules below.
3. Write `news.json` in the shape at the end.
4. Run `python3 build_brief.py page --prices prices.json --news news.json`. If it prints "news.json needs fixing", fix exactly those items and run it again. It writes `weekly-brief-<price date>.html`.
5. Show that page as an interactive page, save it in this project, and write four lines in chat: the finding, the alert count and the single-source/developing count (both printed by the script), and anything you could not check.

If the project files or the script can't be used, stop and say so plainly. Do not rebuild the page by hand.

### Accuracy rules (most important)
- **Only news published inside the news week.** Check the **year** on every article: older articles with similar headlines are common.
- **Sources:** news agencies and major outlets with their own reporting (Reuters, AP, AFP, BBC, Bloomberg, Financial Times, Wall Street Journal, CNBC, Al Jazeera, Lusa), established financial publications for market and company items, and official sources (governments, central banks, the UN, company filings and investor-relations pages). **Never** blogs, newsletters, aggregators, Substack, forums or social media.
- **Status of every news item:** `"confirmed"` only with two **independent original reports** (outlets republishing one wire story count as one); `"single-source"` with one; `"developing"` when facts are still changing; `"data"` for a figure straight from price data. Never upgrade a status you could not check.
- **War claims are attributed** ("Ukraine says", "Russia's defence ministry claims", "the Houthis said"). Casualty and territory figures are never stated as fact.
- **No opinion pieces, no forecasts of prices or outcomes, no buy or sell advice, no loaded words.** `why`, `impact` and `marketAngle` describe the mechanism (what would be affected and how), not a prediction.
- Every item has a `date` (`YYYY-MM-DD`) and 1 to 2 `sources` (`https://` only), labelled "Outlet, day month".

### What to write
- `finding`: one sentence, the single most important thing to know this week (world or markets), using numbers from `prices.json`.
- `mood`: one sentence on market sentiment (index moves, VIX, the main theme) with one source dated this week.
- `notice`: `null`, or one short sentence if something could not be checked. The script adds its own price notes.
- `headlines` (the main section): the 5 to 7 most important **world** stories, most important first: `title`, `summary` (one sentence), `why` (one sentence), `region`, `date`, `status`, `sources`.
- `markets`: 3 to 5 items that could move the world economy or stock markets (central banks, inflation and jobs, trade and tariffs, oil and energy, big company or sector news), each with `impact` instead of `why`.
- `comingUp`: 3 to 6 scheduled events in the next 7 days. Start from `calendar` in `ahead.json`: pick the items that matter most and copy their `date`, `event` (add the time) and `source` exactly as given. Add scheduled events the calendar can't show (elections, summits, OPEC meetings, court deadlines) from your research, with a source for the date. Each item: `date`, `event`, `why`, `sources`. Confirmed dates only, or "(estimated date)" in `event`.
- `wars`: exactly `"Russia–Ukraine"`, `"Iran"`, `"Yemen and the Red Sea"`, in that order. For each, 2 to 4 `points` on what changed this news week (`date`, `text`, `status`, `sources`) and one `marketAngle` sentence. Nothing changed: empty `points`.
- `crypto`: one or two sentences on the week in crypto, with `sources`. Prices come from the script.
- `guidance`: watchlist companies that raised, lowered or withdrew guidance inside the news week, each with its `source`; none means `[]`.
- `watchlist`, for each ticker (NVDA, SPCX, BABA, AMZN, ORCL, NBIS, PLTR, BSY, PRCT, PCOR), biggest weekly moves first:
  - `why`: the cause of this week's move. `short` (at most 12 words), `text` (1 to 2 plain sentences), `date` of the main event, `verified` (true, or false with "No single cause found" plus what you found), `sources`. No news at all: `null`.
  - `nextEarnings`: the script fills this from `ahead.json`, so leave it `null`. Write it only (a) for tickers the `ahead` step listed under "look up yourself", or (b) to replace the script's estimate with a date the company itself announced (`status: "confirmed"`, the company's own page as `source`). Fields: `date`, `timing` ("before open" or "after close" when known), `status` ("confirmed" from the company, "estimated" from a calendar), `source`.

### news.json shape
```
{ "finding", "mood": {"text", "source": {"label", "url"}}, "notice": null | "text",
  "headlines": [{"date", "region", "title", "summary", "why", "status", "sources": [{"label", "url"}]}],
  "markets":   [{"date", "title", "summary", "impact", "status", "sources": [...]}],
  "comingUp":  [{"date", "event", "why", "sources": [...]}],
  "wars":      [{"theatre", "points": [{"date", "text", "status", "sources": [...]}], "marketAngle"}],
  "crypto":    {"text", "sources": [...]},
  "guidance":  [{"ticker", "date", "text", "source": {"label", "url"}}],
  "watchlist": {"NVDA": {"why": null | {"date", "short", "text", "verified", "sources": [...]},
                         "nextEarnings": null | {"date", "timing", "status", "source": {"label", "url"}}}, ...} }
```
Write it with a JSON serializer in code, not by hand.
