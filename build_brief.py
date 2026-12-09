#!/usr/bin/env python3
"""Weekly brief builder: the mechanical half of the brief, so the AI only does research and writing.

  python3 build_brief.py prices --out prices.json
      Fetches daily closes (Yahoo Finance; Nasdaq and CoinGecko as fallbacks), picks the price date
      (the last completed US close), computes 1W/1M/3M returns with exact arithmetic, cross-checks
      two closes against Nasdaq, and writes every number the page shows.

  python3 build_brief.py page --prices prices.json --news news.json [--out weekly-brief-DATE.html]
      Checks the AI-written news.json, merges it with prices.json (numbers always come from
      prices.json), escapes it safely and writes the finished page from weekly-brief-template.html.

  Monday prep:  prices  ->  week --prices prices.json --out week.json  ->  prep --week week.json --watch watch.json
      week: this week's watchlist earnings plus the largest companies reporting, high-impact economic
      events in the US, euro area, UK, China and Japan (Lisbon times), market holidays, early closes and
      options expiry. prep: checks the AI-written watch.json and writes monday-prep-<Monday>.html.

Standard library only. Exit code 1 means the input needs fixing; the message says what.
"""
import argparse, calendar, datetime as dt, json, re, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
NY, LISBON, UTC = ZoneInfo("America/New_York"), ZoneInfo("Europe/Lisbon"), dt.timezone.utc
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

STOCKS = [("NVDA", "Nvidia", "main"), ("SPCX", "SpaceX", "main"), ("BABA", "Alibaba", "main"), ("AMZN", "Amazon", "main"),
          ("ORCL", "Oracle", "main"), ("NBIS", "Nebius Group", "main"), ("PLTR", "Palantir", "second"),
          ("BSY", "Bentley Systems", "second"), ("PRCT", "PROCEPT BioRobotics", "second"), ("PCOR", "Procore", "second")]
INDICES = [("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq Composite"), ("^VIX", "VIX")]
PRICES = [("BZ=F", "Brent crude"), ("GC=F", "Gold"), ("BTC-USD", "Bitcoin"), ("ETH-USD", "Ether")]
US_SERIES = [s for s, *_ in STOCKS] + ["^GSPC", "^IXIC"]
# Nasdaq fallback: (symbol, assetclass, name shown when a fund stands in, show the close?)
NASDAQ_FALLBACK = {"^IXIC": ("COMP", "index", None, True), "^GSPC": ("SPY", "etf", None, False),
                   "BZ=F": ("BNO", "etf", "Brent crude (BNO fund)", False), "GC=F": ("GLD", "etf", "Gold (GLD fund)", False)}
# Futures series jump when a contract rolls over, so weekly changes for oil and gold come from funds that hold
# rolling futures (BNO) or bullion (GLD); the futures price is still shown as the level when Yahoo is reachable.
CHANGE_FROM_FUND = {"BZ=F": "BNO", "GC=F": "GLD"}
COINGECKO = {"BTC-USD": "bitcoin", "ETH-USD": "ethereum"}
STATUSES = {"confirmed", "single-source", "developing", "data"}
THEATRES = ["Russia–Ukraine", "Iran", "Yemen and the Red Sea"]
NAMES = {s: n for s, n, *_ in STOCKS} | dict(INDICES) | dict(PRICES)


def get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def get_retry(url, waits=(3, 10)):
    """GET with a short back-off when Yahoo answers 429 (too many requests)."""
    for wait in (*waits, None):
        try:
            return get(url)
        except urllib.error.HTTPError as e:
            if e.code != 429 or wait is None:
                raise
            time.sleep(wait)


def yahoo_batch(symbols):
    """All symbols in one request (Yahoo's spark endpoint), so the weekly run makes 1 call instead of about 20.
    Returns {symbol: rows}; symbols missing from the answer are simply absent."""
    q = ",".join(urllib.parse.quote(s, safe="") for s in symbols)
    data = get_retry(f"https://query1.finance.yahoo.com/v7/finance/spark?symbols={q}&range=6mo&interval=1d")
    items = (data.get("spark") or {}).get("result") if isinstance(data.get("spark"), dict) else None
    out = {}
    if items is not None:  # v7 shape: {"spark": {"result": [{"symbol", "response": [chart result]}]}}
        for it in items:
            resp = (it.get("response") or [None])[0]
            if it.get("symbol") and resp:
                try:
                    out[it["symbol"]] = chart_rows(resp)
                except (ValueError, KeyError, TypeError):
                    pass
    else:  # v8 shape: {"NVDA": {"timestamp": [...], "close": [...]}, ...}
        for sym, it in data.items():
            if isinstance(it, dict) and "timestamp" in it and "close" in it:
                try:
                    out[sym] = chart_rows({"meta": it.get("meta") or {}, "timestamp": it["timestamp"], "indicators": {"quote": [{"close": it["close"]}]}})
                except (ValueError, KeyError, TypeError):
                    pass
    return out


def yahoo(symbol):
    """Completed daily closes as [(date, close)] for one symbol."""
    return chart_rows(get_retry(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=6mo&interval=1d")["chart"]["result"][0])


def chart_rows(r):
    """Completed daily closes from one Yahoo chart result, dated in the symbol's own exchange time zone."""
    meta = r.get("meta") or {}; tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    now = dt.datetime.now(UTC).timestamp()
    live_from = reg.get("start") if reg.get("end") and now < reg["end"] else None  # a session is still trading
    by_date = {}
    for t, c in zip(r.get("timestamp") or [], r["indicators"]["quote"][0]["close"]):
        if c is None or (live_from is not None and t >= live_from):
            continue  # skip gaps and the live bar of a session that has not closed
        by_date[dt.datetime.fromtimestamp(t, tz).date()] = c
    if not by_date:
        raise ValueError("empty series")
    return sorted(by_date.items())


def nasdaq(symbol, assetclass, start):
    today = dt.datetime.now(NY).date()
    url = (f"https://api.nasdaq.com/api/quote/{urllib.parse.quote(symbol)}/historical?assetclass={assetclass}"
           f"&fromdate={start.isoformat()}&todate={today.isoformat()}&limit=400")
    rows = ((get(url).get("data") or {}).get("tradesTable") or {}).get("rows") or []
    by_date = {}
    for r in rows:
        try:
            by_date[dt.datetime.strptime(r["date"], "%m/%d/%Y").date()] = float(str(r["close"]).replace("$", "").replace(",", ""))
        except (KeyError, ValueError, TypeError):
            continue
    if today in by_date and dt.datetime.now(NY).time() < dt.time(16, 15):
        del by_date[today]
    if not by_date:
        raise ValueError("empty series")
    return sorted(by_date.items())


def coingecko(coin):
    r = get(f"https://api.coingecko.com/api/v3/coins/{coin}/market_chart?vs_currency=usd&days=120&interval=daily")
    # A point stamped 00:00 UTC on day D+1 is the close of day D; the last point may be a live price.
    out = {}
    for ms, price in r.get("prices", []):
        t = dt.datetime.fromtimestamp(ms / 1000, UTC)
        if t.hour == 0 and t.minute == 0:
            out[t.date() - dt.timedelta(days=1)] = price
    if not out:
        raise ValueError("empty series")
    return sorted(out.items())


def on_or_before(rows, day):
    c = [x for x in rows if x[0] <= day]
    return c[-1] if c else None


def months_back(d, n):
    m = d.month - n; y = d.year + (m - 1) // 12; m = (m - 1) % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def returns(rows, price_date, starts):
    """Close on the price date and % change from each start date; None where the data can't support it."""
    end = on_or_before(rows, price_date)
    out = {k: None for k in starts}
    if not end:
        return None, out, {}
    frm = {}
    for k, day in starts.items():
        s = on_or_before(rows, day)
        if s and s[0] < end[0]:
            out[k] = round((end[1] / s[1] - 1) * 100, 2)
            frm[k] = s
    return end, out, frm


def fund_rows(symbol, start, used, yh):
    rows = yh(symbol)
    if rows:
        used.add("Yahoo Finance"); return rows
    rows = nasdaq(symbol, "etf", start); used.add("Nasdaq"); return rows


def cmd_prices(args):
    notes, used, series, fallbacks = [], set(), {}, {}
    start = dt.datetime.now(NY).date() - dt.timedelta(days=130)
    every = [s for s, *_ in STOCKS] + [s for s, _ in INDICES] + [s for s, _ in PRICES] + list(CHANGE_FROM_FUND.values())
    blocked = False
    try:
        batch = yahoo_batch(every)
        print(f"Yahoo batch: {len(batch)} of {len(every)} symbols in one request", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        batch = {}
        blocked = isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 429)
        print(f"Yahoo batch failed: {type(e).__name__} {getattr(e, 'code', '')}", file=sys.stderr)

    def yh(sym):
        """Rows from the batch; one single request only for a symbol the batch missed, never when Yahoo is blocking."""
        if sym in batch:
            return batch[sym]
        if blocked:
            return None
        try:
            return yahoo(sym)
        except Exception:  # noqa: BLE001
            return None

    def fetch(sym):
        rows = yh(sym)
        if rows:
            used.add("Yahoo Finance"); return rows, None
        err = "Yahoo: blocked" if blocked else "Yahoo: unavailable"
        if sym in COINGECKO:
            try:
                rows = coingecko(COINGECKO[sym]); used.add("CoinGecko"); return rows, "coingecko"
            except Exception as e:  # noqa: BLE001
                return [], f"{err}; CoinGecko: {type(e).__name__}"
        if sym == "^VIX":
            return [], err + "; no free fallback for the VIX"
        nd_sym, cls, _, _ = NASDAQ_FALLBACK.get(sym, (sym, "stocks", None, True))
        try:
            rows = nasdaq(nd_sym, cls, start); used.add("Nasdaq"); return rows, "nasdaq"
        except Exception as e:  # noqa: BLE001
            return [], f"{err}; Nasdaq: {type(e).__name__}"

    for sym in [s for s, *_ in STOCKS] + [s for s, _ in INDICES] + [s for s, _ in PRICES]:
        rows, info = fetch(sym)
        series[sym] = rows
        if info in ("nasdaq", "coingecko"):
            fallbacks[sym] = info
        elif info:
            notes.append(f"{NAMES[sym]} could not be fetched this week.")
            print(f"fetch failed for {sym}: {info}", file=sys.stderr)

    last_us = [series[s][-1][0] for s in US_SERIES if series.get(s)]
    if not last_us:
        sys.exit("No US market data could be fetched, so the price date is unknown. Check network access to query1.finance.yahoo.com or api.nasdaq.com.")
    price_date = max(last_us)  # the freshest completed US close; a lagging source can't pull it back
    targets = {"1W": price_date - dt.timedelta(days=7), "1M": months_back(price_date, 1), "3M": months_back(price_date, 3)}
    # Anchor every window to the US trading day actually used, so all assets (crypto included) share the same dates.
    ref = next((series[s] for s in ["^GSPC"] + US_SERIES if series.get(s)), [])
    starts = {k: (on_or_before(ref, d) or (d,))[0] for k, d in targets.items()}

    def block(sym):
        end, r, frm = returns(series[sym], price_date, starts)
        if end and end[0] < price_date and sym not in COINGECKO:
            notes.append(f"{NAMES[sym]}'s latest close is from {end[0]:%a %d %b}, not {price_date:%a %d %b}.")
        return end, r, frm

    stocks = []
    for sym, name, tier in STOCKS:
        end, r, _ = block(sym)
        stocks.append({"ticker": sym, "name": name, "tier": tier, "close": round(end[1], 2) if end else None, **r})
    indices = []
    for sym, name in INDICES:
        end, r, frm = block(sym)
        show_close = NASDAQ_FALLBACK.get(sym, (None, None, None, True))[3] if fallbacks.get(sym) == "nasdaq" else True
        item = {"ticker": sym, "name": name, "close": round(end[1], 2) if end and show_close else None, **r}
        if sym == "^VIX":
            item["prevWeekClose"] = round(frm["1W"][1], 2) if frm.get("1W") else None
        indices.append(item)
    prices = []
    for sym, name in PRICES:
        end, r, _ = block(sym)
        fb = NASDAQ_FALLBACK.get(sym) if fallbacks.get(sym) == "nasdaq" else None
        change = r["1W"]
        if sym in CHANGE_FROM_FUND and not fb:
            try:
                fund_change = returns(fund_rows(CHANGE_FROM_FUND[sym], start, used, yh), price_date, {"1W": starts["1W"]})[1]["1W"]
            except Exception as e:  # noqa: BLE001 - keep the futures change, but say it may include a roll
                fund_change = None
                print(f"fund {CHANGE_FROM_FUND[sym]} unavailable: {type(e).__name__}", file=sys.stderr)
            if fund_change is not None:
                change = fund_change
            elif change is not None:
                notes.append(f"{name}'s weekly change uses futures prices and may include a contract rollover.")
        prices.append({"name": fb[2] if fb else name, "unit": "$", "close": None if fb else (round(end[1], 2) if end else None), "1W": change})
    if fallbacks.get("^GSPC") == "nasdaq":
        notes.append("S&P 500 returns are measured with the SPY fund because Yahoo Finance was unavailable.")
    if any(fallbacks.get(s) == "nasdaq" for s in ("BZ=F", "GC=F")):
        notes.append("Oil and gold are measured with the BNO and GLD funds because Yahoo Finance was unavailable.")

    # Cross-check two stock closes against Nasdaq when Yahoo was the source.
    for sym in ("NVDA", "AMZN"):
        if fallbacks.get(sym) or not series[sym]:
            continue
        try:
            other = on_or_before(nasdaq(sym, "stocks", price_date - dt.timedelta(days=10)), price_date)
            mine = on_or_before(series[sym], price_date)
            if other and mine and other[0] == mine[0] and abs(other[1] / mine[1] - 1) > 0.01:
                notes.append(f"{NAMES[sym]}'s close differs by more than 1% between Yahoo Finance ({mine[1]:.2f}) and Nasdaq ({other[1]:.2f}).")
        except Exception as e:  # noqa: BLE001 - a failed cross-check is reported, not fatal
            print(f"cross-check skipped for {sym}: {type(e).__name__}", file=sys.stderr)

    src_label = " and ".join(sorted(used)) + " daily closes" if used else "No price source reachable"
    src_url = "https://finance.yahoo.com/" if "Yahoo Finance" in used else "https://www.nasdaq.com/market-activity"
    out = {"pricesAsOf": price_date.isoformat(), "pricesSource": {"label": src_label, "url": src_url},
           "windows": {k: {"from": d.isoformat(), "to": price_date.isoformat()} for k, d in starts.items()},
           "indices": indices, "stocks": stocks, "prices": prices, "priceNotes": notes}
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    big = [f"{s['ticker']} {s['1W']:+.1f}%" for s in stocks if isinstance(s["1W"], (int, float)) and abs(s["1W"]) > 10]
    print(f"price date {price_date} | news week starts after the close on {starts['1W']} | sources: {src_label} | moves over 10%: {', '.join(big) or 'none'}")
    for n in notes:
        print("note:", n)


# ---------- page ----------

def host(url):
    h = urllib.parse.urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


class Checker:
    def __init__(self, news_from, today, prices_as_of):
        self.problems, self.news_from, self.today, self.prices_as_of = [], news_from, today, prices_as_of

    def bad(self, where, msg):
        self.problems.append(f"{where}: {msg}")

    def date(self, v, where, lo=None, hi=None):
        try:
            d = dt.date.fromisoformat(str(v))
        except ValueError:
            self.bad(where, f"date {v!r} is not a real YYYY-MM-DD date"); return
        if (lo and d < lo) or (hi and d > hi):
            self.bad(where, f"date {d} is outside {lo or '…'} to {hi or '…'}")

    def sources(self, lst, where, minimum=1):
        good = []
        for s in lst if isinstance(lst, list) else []:
            if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"].startswith("https://"):
                good.append({"label": str(s.get("label") or host(s["url"])), "url": s["url"]})
            else:
                self.bad(where, "a source without an https link")
        if len(good) < minimum:
            self.bad(where, f"needs at least {minimum} source(s) with an https link")
        return good

    def source(self, s, where):
        got = self.sources([s] if s else [], where)
        return got[0] if got else None

    def item(self, x, where, need, lo, hi):
        if not isinstance(x, dict):
            self.bad(where, "must be an object"); return None
        for k in need:
            if not isinstance(x.get(k), str) or not x[k].strip():
                self.bad(where, f"missing text field {k!r}")
        if "date" in need or "date" in x:
            self.date(x.get("date"), where, lo, hi)
        if "status" in need and x.get("status") not in STATUSES:
            self.bad(where, f"status {x.get('status')!r} must be one of {sorted(STATUSES)}")
        x["sources"] = self.sources(x.get("sources"), where)
        if x.get("status") == "confirmed" and len({host(s["url"]) for s in x["sources"]}) < 2:
            self.bad(where, "'confirmed' needs two sources from different outlets; otherwise use 'single-source'")
        return x


def cmd_page(args):
    P = json.loads(Path(args.prices).read_text())
    N = json.loads(Path(args.news).read_text())
    if not isinstance(N, dict):
        sys.exit("news.json must be a JSON object")
    today = dt.datetime.now(LISBON).date()
    news_from = dt.date.fromisoformat(P["windows"]["1W"]["from"])
    prices_as_of = dt.date.fromisoformat(P["pricesAsOf"])
    c = Checker(news_from, today, prices_as_of)
    soon = today + dt.timedelta(days=21)

    if not isinstance(N.get("finding"), str) or not N["finding"].strip():
        c.bad("finding", "missing")
    if N.get("notice") is not None and not isinstance(N["notice"], str):
        c.bad("notice", "must be text or null")
    mood = N.get("mood")
    if mood is not None:
        if not isinstance(mood, dict) or not isinstance(mood.get("text"), str):
            c.bad("mood", "must be {\"text\", \"source\"}"); mood = None
        else:
            mood = {"text": mood["text"], "source": c.source(mood.get("source"), "mood")}
    lists = {k: N.get(k) if isinstance(N.get(k), list) else c.bad(k, "must be a list") or [] for k in ("headlines", "markets", "comingUp", "wars")}
    headlines = [c.item(x, f"headlines[{i}]", ("date", "title", "summary", "why", "region", "status"), news_from, today) for i, x in enumerate(lists["headlines"])]
    markets = [c.item(x, f"markets[{i}]", ("date", "title", "summary", "impact", "status"), news_from, soon) for i, x in enumerate(lists["markets"])]
    coming = [c.item(x, f"comingUp[{i}]", ("date", "event", "why"), prices_as_of, soon) for i, x in enumerate(lists["comingUp"])]
    wars = []
    for i, w in enumerate(lists["wars"]):
        if not isinstance(w, dict):
            c.bad(f"wars[{i}]", "must be an object"); continue
        pts = w.get("points") if isinstance(w.get("points"), list) else c.bad(f"wars[{i}]", "points must be a list") or []
        pts = [c.item(p, f"wars[{w.get('theatre')}].points[{j}]", ("date", "text", "status"), news_from, today) for j, p in enumerate(pts)]
        if pts and not (isinstance(w.get("marketAngle"), str) and w["marketAngle"].strip()):
            c.bad(f"wars[{w.get('theatre')}]", "missing marketAngle")
        wars.append({"theatre": w.get("theatre"), "points": [p for p in pts if p], "marketAngle": w.get("marketAngle")})
    if [w["theatre"] for w in wars] != THEATRES:
        c.bad("wars", f"must be exactly these theatres in order: {THEATRES}")
    crypto = N.get("crypto") if isinstance(N.get("crypto"), dict) else (c.bad("crypto", "must be an object") or {})
    crypto = {"text": crypto.get("text") if isinstance(crypto.get("text"), str) else "", "sources": c.sources(crypto.get("sources"), "crypto", 0)}
    guidance = []
    for i, g in enumerate(N.get("guidance") or []):
        g = c.item(g, f"guidance[{i}]", ("ticker", "date", "text"), news_from, today)
        if g:
            g["source"] = c.source(g.get("source"), f"guidance[{i}]"); g.pop("sources", None); guidance.append(g)

    watch = N.get("watchlist") if isinstance(N.get("watchlist"), dict) else (c.bad("watchlist", "must be an object keyed by ticker") or {})
    stocks = []
    for s in P["stocks"]:
        w = watch.get(s["ticker"]) if isinstance(watch.get(s["ticker"]), dict) else {}
        why = w.get("why")
        if why is not None:
            why = c.item(why, f"watchlist.{s['ticker']}.why", ("date", "short", "text"), news_from, today)
            if why is not None and not isinstance(why.get("verified"), bool):
                c.bad(f"watchlist.{s['ticker']}.why", "verified must be true or false")
        ne = w.get("nextEarnings")
        if ne is not None:
            where = f"watchlist.{s['ticker']}.nextEarnings"
            if not isinstance(ne, dict):
                c.bad(where, "must be an object or null"); ne = None
            else:
                c.date(ne.get("date"), where, prices_as_of)
                if ne.get("status") not in ("confirmed", "estimated"):
                    c.bad(where, "status must be 'confirmed' or 'estimated'")
                ne["source"] = c.source(ne.get("source"), where)
        stocks.append({**s, "why": why or None, "nextEarnings": ne or None})

    if c.problems and not args.allow_problems:
        print("news.json needs fixing:", *c.problems, sep="\n  - ", file=sys.stderr)
        sys.exit(1)

    now = dt.datetime.now(LISBON)
    notice = " ".join([n for n in [N.get("notice")] + P.get("priceNotes", []) if isinstance(n, str) and n]) or None
    data = {
        "title": N.get("title") or f"The week to {prices_as_of:%A} {prices_as_of.day} {prices_as_of:%B %Y}",
        "generated": N.get("generated") or f"{now:%a} {now.day} {now:%b %Y, %H:%M} Lisbon",
        "pricesAsOf": P["pricesAsOf"], "pricesSource": P["pricesSource"], "windows": P["windows"],
        "notice": notice, "finding": N.get("finding"), "mood": mood,
        "indices": P["indices"], "prices": P["prices"], "crypto": crypto,
        "headlines": [x for x in headlines if x], "markets": [x for x in markets if x], "comingUp": [x for x in coming if x],
        "wars": wars, "guidance": guidance, "stocks": stocks,
    }
    tpl_path = Path(args.template) if args.template else HERE / "weekly-brief-template.html"
    tpl = tpl_path.read_text()
    m = re.search(r'(<script id="brief-data" type="application/json">\n)(.*?)(\n</script>)', tpl, re.S)
    if not m:
        sys.exit(f"{tpl_path} has no brief-data block")
    payload = json.dumps(data, indent=1, ensure_ascii=False).replace("<", "\\u003c")
    out = Path(args.out or f"weekly-brief-{P['pricesAsOf']}.html")
    out.write_text(tpl[:m.start(2)] + payload + tpl[m.end(2):])
    alerts = sum(1 for s in stocks if isinstance(s.get("1W"), (int, float)) and abs(s["1W"]) > 10) + len(guidance)
    flagged = sum(1 for x in data["headlines"] + data["markets"] + [p for w in wars for p in w["points"]] if x.get("status") in ("single-source", "developing"))
    print(f"wrote {out} | alerts: {alerts} | single-source or developing items: {flagged}")
    for p in c.problems:
        print("allowed problem:", p)


# ---------- week (Monday prep) ----------

REGIONS = {"United States": "US", "Euro Zone": "Euro area", "United Kingdom": "UK", "China": "China", "Japan": "Japan"}
KEY_EVENT = re.compile(r"Interest Rate Decision|Press Conference|Loan Prime Rate|^(Core )?CPI( (YoY|MoM))?$|^(Core )?Inflation Rate|PCE Price Index|^(Core )?PPI( (YoY|MoM))?$|Non[- ]?farm Payrolls|^Unemployment Rate$|^GDP( Growth Rate)?( Annualized)?( (YoY|QoQ))?$|^Retail Sales( (YoY|MoM))?$|ISM (Manufacturing|Non-Manufacturing|Services) PMI|Michigan Consumer Sentiment|JOLTS", re.I)
EXPECTED_WEEKDAY = {"Fed Interest Rate Decision": 2, "ECB Interest Rate Decision": 3, "BoE Interest Rate Decision": 3}
GIANT = 100e9  # "giants": companies worth over $100 billion, at most --giants of them
CAL_SOURCES = [{"label": "Nasdaq earnings calendar", "url": "https://www.nasdaq.com/market-activity/earnings"},
               {"label": "Nasdaq economic calendar", "url": "https://www.nasdaq.com/market-activity/economic-calendar"}]


def nth_weekday(y, m, wd, n):
    d = dt.date(y, m, 1) + dt.timedelta(days=(wd - dt.date(y, m, 1).weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def last_weekday(y, m, wd):
    d = dt.date(y, m, calendar.monthrange(y, m)[1])
    return d - dt.timedelta(days=(d.weekday() - wd) % 7)


def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25; g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31; day = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(y, month, day)


def observed(d, saturday_to_friday=True):
    if d.weekday() == 5:
        return d - dt.timedelta(days=1) if saturday_to_friday else None
    return d + dt.timedelta(days=1) if d.weekday() == 6 else d


def nyse_calendar(y):
    """NYSE full holidays and 13:00 early closes for year y (published rules)."""
    hol = {observed(dt.date(y, 1, 1), saturday_to_friday=False): "New Year's Day",
           nth_weekday(y, 1, 0, 3): "Martin Luther King Jr. Day", nth_weekday(y, 2, 0, 3): "Presidents' Day",
           easter(y) - dt.timedelta(days=2): "Good Friday", last_weekday(y, 5, 0): "Memorial Day",
           observed(dt.date(y, 6, 19)): "Juneteenth", observed(dt.date(y, 7, 4)): "Independence Day",
           nth_weekday(y, 9, 0, 1): "Labor Day", nth_weekday(y, 11, 3, 4): "Thanksgiving",
           observed(dt.date(y, 12, 25)): "Christmas"}
    hol.pop(None, None)
    early = {nth_weekday(y, 11, 3, 4) + dt.timedelta(days=1): "day after Thanksgiving"}
    for d, why in ((dt.date(y, 12, 24), "Christmas Eve"), (dt.date(y, 7, 3), "day before Independence Day")):
        if d.weekday() < 5 and d not in hol and (d + dt.timedelta(days=1)) not in early:
            early[d] = why
    return hol, early


def market_flags(day):
    hol, early = nyse_calendar(day.year)
    flags = []
    if day in hol:
        flags.append({"kind": "holiday", "text": f"US markets closed ({hol[day]})"})
    if day in early:
        flags.append({"kind": "early", "text": f"US markets close early at 18:00 Lisbon ({early[day]})"})
    third = nth_weekday(day.year, day.month, 4, 3)
    expiry = third - dt.timedelta(days=1) if third in hol else third
    if day == expiry:
        if day.month in (3, 6, 9, 12):
            flags.append({"kind": "expiry", "text": "Quadruple witching: stock and index options and futures expire; S&P 500 quarterly rebalance at the close"})
        else:
            flags.append({"kind": "expiry", "text": "Monthly options expiry"})
    return flags


def clean(v):
    import html
    v = html.unescape(str(v or "")).replace("\xa0", " ").strip()
    return v or None


SUFFIX = re.compile(r"(,?\s+(Inc\.?|Incorporated|Corporation|Corp\.?|plc|PLC|Ltd\.?|Limited|N\.V\.|S\.A\.|AG|SE|Co\.|Company|Holdings?|Group))+$")


def company(name):
    return SUFFIX.sub("", clean(name) or "").strip() or clean(name)


def money_to_float(v):
    digits = re.sub(r"[^0-9.]", "", str(v or ""))
    return float(digits) if digits else 0.0


def cmd_week(args):
    P = json.loads(Path(args.prices).read_text())
    today = dt.datetime.now(LISBON).date()
    monday = today + dt.timedelta(days=(7 - today.weekday()) % 7) if today.weekday() >= 5 else today - dt.timedelta(days=today.weekday())
    if args.week_of:
        monday = dt.date.fromisoformat(args.week_of); monday -= dt.timedelta(days=monday.weekday())
    days = [monday + dt.timedelta(days=i) for i in range(5)]
    notes, watch_syms = [], {s for s, *_ in STOCKS}
    names = {s: n for s, n, *_ in STOCKS}

    # Earnings: the API date is the report date.
    earnings = {d: [] for d in days}
    for d in days:
        try:
            rows = (get(f"https://api.nasdaq.com/api/calendar/earnings?date={d.isoformat()}").get("data") or {}).get("rows") or []
        except Exception as e:  # noqa: BLE001
            notes.append(f"Earnings for {d:%a %d %b} could not be fetched."); print(f"earnings {d}: {type(e).__name__}", file=sys.stderr); continue
        for r in rows:
            cap = money_to_float(r.get("marketCap"))
            sym = clean(r.get("symbol"))
            if sym in watch_syms or cap >= 50e9:
                t = {"time-pre-market": "before the open", "time-after-hours": "after the close"}.get(r.get("time"), "time not given")
                earnings[d].append({"ticker": sym, "name": names.get(sym) or company(r.get("name")), "time": t,
                                    "epsForecast": clean(r.get("epsForecast")), "marketCap": cap, "watchlist": sym in watch_syms})
        earnings[d].sort(key=lambda e: (not e["watchlist"], -e["marketCap"]))
    giants = sorted([e for d in days for e in earnings[d] if not e["watchlist"] and e["marketCap"] >= GIANT], key=lambda e: -e["marketCap"])
    keep_giants = {e["ticker"] for e in giants[:args.giants]}
    all_big = [{**e, "date": d.isoformat()} for d in days for e in earnings[d]]
    for d in days:
        earnings[d] = [e for e in earnings[d] if e["watchlist"] or e["ticker"] in keep_giants]

    # Economic events: the API's date D lists the events of D-1 (New York time), so query one day later.
    events, all_events = {d: [] for d in days}, []
    for q in [monday] + [d + dt.timedelta(days=1) for d in days]:
        event_day_ny = q - dt.timedelta(days=1)
        try:
            rows = (get(f"https://api.nasdaq.com/api/calendar/economicevents?date={q.isoformat()}").get("data") or {}).get("rows") or []
        except Exception as e:  # noqa: BLE001
            notes.append(f"Economic events for {event_day_ny:%a %d %b} could not be fetched."); print(f"events {q}: {type(e).__name__}", file=sys.stderr); continue
        merged = {}
        for r in rows:
            region = REGIONS.get(r.get("country"))
            name = clean(r.get("eventName"))
            if not region or not name:
                continue
            try:
                hh, mm = (int(x) for x in str(r.get("gmt")).split(":")[:2])
                when = (dt.datetime(event_day_ny.year, event_day_ny.month, event_day_ny.day, tzinfo=NY) + dt.timedelta(hours=hh, minutes=mm)).astimezone(LISBON)
                timed = True
            except (ValueError, OverflowError):
                when, timed = dt.datetime(event_day_ny.year, event_day_ny.month, event_day_ny.day, 12, tzinfo=NY).astimezone(LISBON), False
            key = (when if timed else None, event_day_ny, region, name)
            m = merged.setdefault(key, {"when": when, "timed": timed, "region": region, "event": name, "consensus": [], "previous": [], "key": bool(KEY_EVENT.search(name))})
            for k in ("consensus", "previous"):
                v = clean(r.get(k))
                if v:
                    m[k].append(v)
        for m in merged.values():
            d = m["when"].date()
            if d not in events:
                continue  # weekend spill-over (Sunday in New York, or Friday night past midnight in Lisbon)
            item = {"time": m["when"].strftime("%H:%M") if m["timed"] else "time to be confirmed", "region": m["region"], "event": m["event"],
                    "forecast": " / ".join(m["consensus"]) or None, "previous": " / ".join(m["previous"]) or None, "key": m["key"]}
            all_events.append({**item, "date": d.isoformat()})
            if m["key"]:
                events[d].append(item)
            expected = EXPECTED_WEEKDAY.get(m["event"])
            if expected is not None and m["timed"] and m["when"].astimezone(NY).weekday() != expected:
                notes.append(f"Check the calendar dates: the {m['event']} shows on a {m['when']:%A}, which is unusual.")
    for d in days:
        events[d].sort(key=lambda e: (not e["time"][0].isdigit(), e["time"]))
    all_events.sort(key=lambda e: (e["date"], not e["time"][0].isdigit(), e["time"]))

    idx = {i["ticker"]: i for i in P["indices"]}
    wk = [s["1W"] for s in P["stocks"] if isinstance(s.get("1W"), (int, float))]
    out = {
        "weekOf": monday.isoformat(), "weekEnd": days[-1].isoformat(), "pricesAsOf": P["pricesAsOf"], "pricesSource": P["pricesSource"],
        "lastWeek": {"sp500": idx.get("^GSPC", {}).get("1W"), "nasdaq": idx.get("^IXIC", {}).get("1W"),
                     "vix": {"close": idx.get("^VIX", {}).get("close"), "prevWeekClose": idx.get("^VIX", {}).get("prevWeekClose")},
                     "watchlistAvg": round(sum(wk) / len(wk), 2) if wk else None,
                     "movers": [{"ticker": s["ticker"], "name": s["name"], "1W": s["1W"]} for s in P["stocks"] if isinstance(s.get("1W"), (int, float)) and abs(s["1W"]) > 10]},
        "days": [{"date": d.isoformat(), "flags": market_flags(d), "earnings": earnings[d], "events": events[d]} for d in days],
        "allEvents": all_events, "allEarnings": sorted(all_big, key=lambda e: (e["date"], -e["marketCap"])),
        "notes": sorted(set(notes)) + P.get("priceNotes", []), "sources": CAL_SOURCES + [P["pricesSource"]],
    }
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    n_e = sum(len(x["earnings"]) for x in out["days"]); n_k = sum(len(x["events"]) for x in out["days"])
    print(f"week of {monday} | {n_e} earnings (watchlist + {len(keep_giants)} giants) | {n_k} key events | {len(all_events)} events in all")
    for n in out["notes"]:
        print("note:", n)


def cmd_prep(args):
    W = json.loads(Path(args.week).read_text())
    A = json.loads(Path(args.watch).read_text())
    if not isinstance(A, dict):
        sys.exit("watch.json must be a JSON object")
    monday = dt.date.fromisoformat(W["weekOf"]); friday = dt.date.fromisoformat(W["weekEnd"])
    today = dt.datetime.now(LISBON).date()
    c = Checker(monday - dt.timedelta(days=10), friday + dt.timedelta(days=7), monday)
    if not isinstance(A.get("finding"), str) or not A["finding"].strip():
        c.bad("finding", "missing")
    if A.get("notice") is not None and not isinstance(A["notice"], str):
        c.bad("notice", "must be text or null")
    items = A.get("watch") if isinstance(A.get("watch"), list) else (c.bad("watch", "must be a list") or [])
    if not 3 <= len(items) <= 5:
        c.bad("watch", f"needs 3 to 5 items (has {len(items)})")
    watch = [c.item(x, f"watch[{i}]", ("date", "title", "why", "status"), monday - dt.timedelta(days=10), friday + dt.timedelta(days=7)) for i, x in enumerate(items)]
    if c.problems and not args.allow_problems:
        print("watch.json needs fixing:", *c.problems, sep="\n  - ", file=sys.stderr)
        sys.exit(1)
    now = dt.datetime.now(LISBON)
    data = {**W, "title": f"The week ahead: {monday.day} to {friday.day} {friday:%B %Y}" if monday.month == friday.month else f"The week ahead: {monday.day} {monday:%B} to {friday.day} {friday:%B %Y}",
            "generated": f"{now:%a} {now.day} {now:%b %Y, %H:%M} Lisbon", "finding": A.get("finding"),
            "notice": " ".join([n for n in [A.get("notice")] + W.get("notes", []) if isinstance(n, str) and n]) or None,
            "watch": [x for x in watch if x]}
    tpl_path = Path(args.template) if args.template else HERE / "monday-prep-template.html"
    tpl = tpl_path.read_text()
    m = re.search(r'(<script id="brief-data" type="application/json">\n)(.*?)(\n</script>)', tpl, re.S)
    if not m:
        sys.exit(f"{tpl_path} has no brief-data block")
    payload = json.dumps(data, indent=1, ensure_ascii=False).replace("<", "\\u003c")
    out = Path(args.out or f"monday-prep-{W['weekOf']}.html")
    out.write_text(tpl[:m.start(2)] + payload + tpl[m.end(2):])
    flagged = sum(1 for x in data["watch"] if x.get("status") in ("single-source", "developing"))
    print(f"wrote {out} | watch items: {len(data['watch'])} | single-source or developing: {flagged}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("prices"); a.add_argument("--out", default="prices.json"); a.set_defaults(fn=cmd_prices)
    b = sub.add_parser("page"); b.add_argument("--prices", default="prices.json"); b.add_argument("--news", default="news.json")
    b.add_argument("--out"); b.add_argument("--template"); b.add_argument("--allow-problems", action="store_true")
    b.set_defaults(fn=cmd_page)
    w = sub.add_parser("week"); w.add_argument("--prices", default="prices.json"); w.add_argument("--out", default="week.json")
    w.add_argument("--giants", type=int, default=5); w.add_argument("--week-of", help="any date in the week (default: this week, or next week at the weekend)"); w.set_defaults(fn=cmd_week)
    m = sub.add_parser("prep"); m.add_argument("--week", default="week.json"); m.add_argument("--watch", default="watch.json")
    m.add_argument("--out"); m.add_argument("--template"); m.add_argument("--allow-problems", action="store_true"); m.set_defaults(fn=cmd_prep)
    args = ap.parse_args(); args.fn(args)


if __name__ == "__main__":
    main()
