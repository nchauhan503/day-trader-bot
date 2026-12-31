#!/usr/bin/env python3
"""S8: one stock signal a day from the 500 largest Nasdaq companies. Paper only.

    python3 daily_pick.py signal    # settle open picks, choose today's, save it
    python3 daily_pick.py history   # replay the same rule over past years

Reads daily prices (Yahoo) and quarterly results as filed with the SEC. The
rule is in report/strategy_register.txt. "No trade" is a valid answer.
signal and history share facts_at(), chart(), choose(), plan() and trade(), so
the replay tests exactly what the phone gets.
"""

import datetime
import json
import math
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import fund_pit as fp

LEDGER = fp.ROOT / "report" / "daily_picks.json"
MESSAGE = fp.ROOT / "report" / "daily_pick.txt"
HISTORY = fp.ROOT / "report" / "daily_pick_history.txt"
RECORD = fp.ROOT / "report" / "daily_pick_history.json"
UA = "Mozilla/5.0"
TOP, START = 500, 0           # how many companies, after skipping this many larger ones
INDEX = "QQQ"
MIN_PRICE, MIN_DOLLARS = 5.0, 20e6
STALE_DAYS = 200              # newest quarter must have ended within this
RISK = 50.0                   # planned dollars lost at the stop
SLIP = 0.0005                 # each side
# S9: the same rule further down the list. rank to start at, minimum daily
# trading, slippage each side, fund to compare with.
TIERS = {"2": (500, 3e6, 0.0025, "IWM"), "3": (1000, 1e6, 0.0050, "IWM")}
COOLDOWN = 20                 # sessions before a name can be picked again
KINDS = {"SHORT": (2.0, 3.0, 20), "LONG": (4.0, 8.0, 126)}   # stop ATR, target ATR, sessions
SKIP = ("acquisition corp", " etf", "qqq", " fund", "ishares")


def use_tier(t):
    global START, MIN_DOLLARS, SLIP, INDEX, LEDGER, MESSAGE, HISTORY, RECORD
    START, MIN_DOLLARS, SLIP, INDEX = TIERS[t]
    LEDGER, MESSAGE, HISTORY, RECORD = (
        p.with_name(p.name.replace("daily_pick", "tier%s_pick" % t)) for p in (LEDGER, MESSAGE, HISTORY, RECORD))


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": UA})
    for n in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except Exception:
            if n == 2:
                raise
            time.sleep(2 * (n + 1))


# ------------------------------------------------------------------ data

def universe():
    """[(symbol, name, "", cik)] from the SEC's own list, one share class per company.

    The SEC file runs roughly from the largest company down. That order is not
    documented, so "500 largest" is approximate.
    """
    d = fp._get("https://www.sec.gov/files/company_tickers_exchange.json")
    at = {k: i for i, k in enumerate(d["fields"])}
    seen, out = set(), []
    for r in d["data"]:
        s, name, cik = r[at["ticker"]], r[at["name"]] or "", r[at["cik"]]
        if r[at["exchange"]] != "Nasdaq" or not s or cik in seen or any(k in name.lower() for k in SKIP):
            continue
        seen.add(cik)
        out.append((s, name.title() if name.isupper() else name, "", cik))
        if len(out) == START + TOP:
            return out[START:]
    raise RuntimeError("only %d Nasdaq companies found, expected %d" % (len(out), START + TOP))


def bars(sym, years, today):
    """dict of date/o/h/l/c/v arrays for finished sessions, split adjusted."""
    end = int(time.time())
    b = get("https://query1.finance.yahoo.com/v8/finance/chart/%s?period1=%d&period2=%d&interval=1d"
            % (sym, end - int(years * 365.25 * 86400), end))["chart"]["result"][0]
    q, off = b["indicators"]["quote"][0], b["meta"].get("gmtoffset", -18000)
    rows = []
    for t, *x in zip(b["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]):
        day = datetime.datetime.fromtimestamp(t + off, datetime.timezone.utc).date().isoformat()
        if None not in x and day < today:
            rows.append((day, *x))
    d = [r[0] for r in rows]
    a = np.array([r[1:] for r in rows], float).reshape(-1, 5)
    return {"d": d, "ix": {k: i for i, k in enumerate(d)}, "o": a[:, 0], "h": a[:, 1],
            "l": a[:, 2], "c": a[:, 3], "v": a[:, 4]}


def tradable(b):
    with np.errstate(invalid="ignore"):
        return (b["c"] >= MIN_PRICE) & (roll(b["c"] * b["v"], 20) >= MIN_DOLLARS)


def many(fn, items, workers=6):
    def one(x):
        try:
            return fn(x)
        except Exception:
            return None
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, items))


def company_facts(cik):
    time.sleep(0.5)           # 4 workers, well under SEC's 10 requests a second
    return fp._extract(fp._get("https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json" % cik))


# ------------------------------------------------------------------ the rule

def roll(x, n):
    s = np.cumsum(np.insert(x, 0, 0.0))
    o = np.full(len(x), np.nan)
    if len(x) >= n:
        o[n - 1:] = (s[n:] - s[:-n]) / n
    return o


def chart(b):
    """Chart readings for every session. Row i uses sessions up to i only."""
    c, n = b["c"], len(b["c"])
    pc = np.concatenate([c[:1], c[:-1]])
    atr = roll(np.maximum(b["h"], pc) - np.minimum(b["l"], pc), 14)
    m50, m200, mom = roll(c, 50), roll(c, 200), np.full(n, np.nan)
    if n > 252:
        mom[252:] = c[231:n - 21] / c[:n - 252] - 1
    with np.errstate(invalid="ignore"):
        ok = ((c > m50) & (m50 > m200) & (mom > 0) & (c <= m50 + 4 * atr)
              & tradable(b))
    return {"ok": ok, "atr": atr, "m50": m50, "m200": m200, "mom": mom}


def facts_at(f, day):
    """Growth and margin an investor could read on `day`, or None."""
    q = fp.quarters_as_of(f, "eps_diluted", day)
    if not q or fp._days(q[-1]["end"], day) > STALE_DAYS:
        return None
    eps, rev, mar = (fp.yoy_growth(f, "eps_diluted", day), fp.yoy_growth(f, "revenue", day),
                     fp.margin_now(f, day))
    if None in (eps, rev, mar) or eps <= 0 or rev <= 0 or mar <= 0:
        return None
    return {"eps": eps, "rev": rev, "margin": mar, "quarter": q[-1]["end"], "filed": q[-1]["filed"]}


def choose(cands):
    """Best average rank on 12-month trend, EPS growth, sales growth and margin."""
    if not cands:
        return None
    score = {c["sym"]: 0.0 for c in cands}
    for k in ("mom", "eps", "rev", "margin"):
        for r, c in enumerate(sorted(cands, key=lambda c: (c[k], c["sym"]))):
            score[c["sym"]] += r
    return max(cands, key=lambda c: (score[c["sym"]], c["sym"]))


def plan(c):
    """Entry limit, stop, target and time limit, all fixed before the trade."""
    kind = "LONG" if c["rev"] >= 0.10 and c["margin"] >= 0.15 else "SHORT"
    s, t, n = KINDS[kind]
    return {"kind": kind, "limit": c["close"] + 0.5 * c["atr"], "stop": c["close"] - s * c["atr"],
            "target": c["close"] + t * c["atr"], "sessions": n}


def trade(b, i, p):
    """Follow plan p, signalled at close i. A day touching both levels counts as a stop."""
    o, h, l, c = b["o"], b["h"], b["l"], b["c"]
    e = i + 1
    if e >= len(c):
        return {"state": "waiting"}
    if o[e] <= p["stop"] or l[e] > p["limit"]:
        return {"state": "skipped", "entry_day": b["d"][e]}
    at_open = o[e] <= p["limit"]
    fill = min(o[e], p["limit"]) * (1 + SLIP)
    r = {"entry_day": b["d"][e], "entry": fill}
    for j in range(e, min(len(c), e + p["sessions"])):
        why = None
        if l[j] <= p["stop"]:
            why, px = "stop", p["stop"] if j == e else min(o[j], p["stop"])
        elif h[j] >= p["target"] and (j > e or at_open):
            why, px = "target", p["target"] if j == e else max(o[j], p["target"])
        elif j == e + p["sessions"] - 1:
            why, px = "time limit", c[j]
        if why:
            px *= 1 - SLIP
            return dict(r, state="closed", exit_day=b["d"][j], exit=px, why=why, ret=px / fill - 1)
    return dict(r, state="open", ret=c[-1] / fill - 1)


def over(b, d0, d1):
    """Buy at d0's open, sell at d1's close. None when either day is missing."""
    i, j = b["ix"].get(d0), b["ix"].get(d1)
    return None if i is None or j is None else b["c"][j] / b["o"][i] - 1


def candidate(u, b, ch, i, f):
    return dict(f, sym=u[0], name=u[1], sector=u[2], close=float(b["c"][i]), atr=float(ch["atr"][i]),
                mom=float(ch["mom"][i]), m50=float(ch["m50"][i]), m200=float(ch["m200"][i]))


# ------------------------------------------------------------------ daily signal

def money(x):
    return "${:,.2f}".format(x)


def describe(c, p):
    name = c["name"].split(" Common")[0].split(" Class")[0].split(" Ordinary")[0]
    risk = p["limit"] - p["stop"]
    n, gain = int(RISK / risk), p["target"] - p["limit"]
    label = "LONG TERM (up to 6 months)" if p["kind"] == "LONG" else "SHORT TERM (up to 4 weeks)"
    return "\n".join([
        "PAPER SIGNAL: %s - %s" % (c["sym"], name), label, "",
        "Buy at or below: %s (last close %s)" % (money(p["limit"]), money(c["close"])),
        "Sell for profit: %s (%+.0f%%)" % (money(p["target"]), 100 * gain / p["limit"]),
        "Sell to cut loss: %s (%+.0f%%)" % (money(p["stop"]), -100 * risk / p["limit"]),
        "Or sell after %d trading days. Next session only: skip it if the price stays above the buy limit." % p["sessions"],
        ("%d share%s risks about $%.0f." % (n, "" if n == 1 else "s", n * risk)) if n else
        "One share risks %s, more than your $%.0f limit." % (money(risk), RISK), "",
        "Why this one:",
        "- Sales %+.0f%% and earnings per share %+.0f%% on a year ago (quarter to %s)" % (
            100 * c["rev"], 100 * c["eps"], c["quarter"]),
        "- Keeps %.0f cents of each sales dollar as operating profit" % (100 * c["margin"]),
        "- Up %.0f%% over the year to last month" % (100 * c["mom"]),
        "- Above its 50-day (%s) and 200-day (%s) averages" % (money(c["m50"]), money(c["m200"])),
        "- Best combined rank of %d that passed every check" % c["passed"],
        "Watch for: next results, likely around %s." % (
            datetime.date.fromisoformat(c["filed"]) + datetime.timedelta(91)).strftime("%b %-d")])


def record(rows):
    done = [r for r in rows if r.get("state") == "closed"]
    live = sum(r.get("state") == "open" for r in rows)
    if not done:
        return "Paper record: none closed yet, %d open." % live
    q = [r["ret"] - r["qqq"] for r in done if r.get("qqq") is not None]
    return "Paper record: %d closed, %.0f%% won, average %+.1f%%, %+.1f%% against %s. %d open." % (
        len(done), 100 * sum(r["ret"] > 0 for r in done) / len(done),
        100 * sum(r["ret"] for r in done) / len(done), 100 * sum(q) / max(1, len(q)), INDEX, live)


def settle(rows, qqq, today):
    """Bring every unfinished pick up to date. Returns the ones that just closed."""
    new = []
    for r in rows:
        if r.get("state") not in ("waiting", "open"):
            continue
        b = bars(r["sym"], 1.5, today)
        i = b["ix"].get(r["signal"])
        if i is None:
            continue
        k = b["c"][i] / r["close"]                    # not 1 after a stock split
        p = dict(r["plan"], **{x: r["plan"][x] * k for x in ("limit", "stop", "target")})
        t = trade(b, i, p)
        for x in ("entry", "exit"):
            if x in t:
                t[x] /= k
        r.update({x: float(v) if isinstance(v, np.floating) else v for x, v in t.items()})
        if r["state"] == "closed":
            v = over(qqq, r["entry_day"], r["exit_day"])
            r["qqq"] = None if v is None else float(v)
            new.append(r)
    return new


def signal(today=None, save=True):
    """Message text, or None when this session already has its signal."""
    today = today or datetime.datetime.now(datetime.timezone.utc).astimezone(
        __import__("zoneinfo").ZoneInfo("America/New_York")).date().isoformat()
    rows = json.loads(LEDGER.read_text()) if LEDGER.exists() else []
    qqq = bars(INDEX, 2, today)
    day = qqq["d"][-1]
    if fp._days(day, today) > 5:
        raise RuntimeError("newest index price is %s, too old" % day)
    if any(r["signal"] == day for r in rows):
        return None
    closed = settle(rows, qqq, today)
    uni = universe()
    px = many(lambda u: bars(u[0], 2, today), uni)
    fresh = [(u, b) for u, b in zip(uni, px) if b and b["d"] and b["d"][-1] == day]
    if len(fresh) < 0.8 * TOP:
        raise RuntimeError("prices for only %d of %d stocks" % (len(fresh), TOP))
    recent = set(qqq["d"][-COOLDOWN:])
    busy = {r["sym"] for r in rows if r.get("sym") and (
        r.get("state") in ("waiting", "open") or r["signal"] in recent)}
    ready = [(u, b, ch) for u, b, ch in ((u, b, chart(b)) for u, b in fresh) if ch["ok"][-1]]
    facts = many(lambda x: company_facts(x[0][3]), ready, 4)
    if sum(f is not None for f in facts) < 0.9 * len(ready):
        raise RuntimeError("SEC results missing for too many stocks")
    cands = []
    for (u, b, ch), f in zip(ready, facts):
        g = facts_at(f, day) if f else None
        if g:
            cands.append(candidate(u, b, ch, len(b["c"]) - 1, g))
    c = choose([x for x in cands if x["sym"] not in busy])
    head = ["Closed: %s %+.1f%% (%s)" % (r["sym"], 100 * r["ret"], r["why"]) for r in closed]
    if c:
        c["passed"], p = len(cands), plan(c)
        rows.append({"signal": day, "sym": c["sym"], "close": c["close"], "plan": p,
                     "facts": {k: c[k] for k in ("mom", "eps", "rev", "margin", "quarter")}, "state": "waiting"})
        text = describe(c, p)
    else:
        rows.append({"signal": day, "sym": None, "state": "none"})
        text = "NO TRADE TODAY\n%d stocks had a good chart. None also passed the business checks and was free to pick." % len(ready)
    tail = [record(rows)]
    if RECORD.exists():
        tail.append(json.loads(RECORD.read_text())["line"])
    text = "\n".join(head + ([""] if head else []) + [text, ""] + tail + ["Not advice. No order was placed."])
    if save:
        LEDGER.write_text(json.dumps(rows, indent=1) + "\n")
        MESSAGE.write_text(text + "\n")
    return text


def preview():
    """Tonight's pick from the latest finished session. Saves no trade, sends nothing."""
    ny = datetime.datetime.now(__import__("zoneinfo").ZoneInfo("America/New_York"))
    text = signal((ny + datetime.timedelta(hours=7)).date().isoformat(), save=False)
    MESSAGE.with_name(MESSAGE.name.replace("pick.txt", "pick_preview.txt")).write_text(
        "PREVIEW made %s New York time. Not sent, not in the paper record.\n\n%s\n" % (ny.strftime("%Y-%m-%d %H:%M"), text))
    print(text)


# ------------------------------------------------------------------ history

def tstat(x):
    return float(np.mean(x) / np.std(x, ddof=1) * math.sqrt(len(x))) if len(x) > 2 and np.std(x) > 0 else 0.0


def replay(stocks, facts, qqq):
    """Run the daily rule over every past session. stocks: [(u, bars)]."""
    ch, can = [chart(b) for _, b in stocks], [tradable(b) for _, b in stocks]
    filed = [sorted({r["filed"] for m in f.values() for r in m}) if f else [] for f in facts]
    memo, last, until, out = {}, {}, {}, []
    for t in range(253, len(qqq["d"]) - 1):
        day, cands = qqq["d"][t], []
        for k, (u, b) in enumerate(stocks):
            i = b["ix"].get(day)
            if i is None or not ch[k]["ok"][i] or not facts[k]:
                continue
            if t - last.get(u[0], -999) < COOLDOWN or day <= until.get(u[0], ""):
                continue
            key = (k, sum(x <= day for x in filed[k]))
            if key not in memo:
                memo[key] = facts_at(facts[k], day)
            g = memo[key]
            if g and fp._days(g["quarter"], day) <= STALE_DAYS:
                cands.append(dict(candidate(u, b, ch[k], i, g), k=k, i=i))
        c = choose(cands)
        if not c:
            out.append(None)
            continue
        b, p = stocks[c["k"]][1], plan(c)
        r = trade(b, c["i"], p)
        last[c["sym"]] = t
        if r["state"] == "skipped":
            out.append(None)
            continue
        if r["state"] != "closed":
            until[c["sym"]] = "9999"
            continue
        until[c["sym"]] = r["exit_day"]
        same = [v for v in (over(x, r["entry_day"], r["exit_day"]) for n, (_, x) in enumerate(stocks)
                              if day in x["ix"] and can[n][x["ix"][day]]) if v is not None]
        out.append(dict(r, sym=c["sym"], signal=day, kind=p["kind"], same=float(np.mean(same)),
                        qqq=over(qqq, r["entry_day"], r["exit_day"])))
    return out


def summary(out, note=""):
    tr = [r for r in out if r]
    if len(tr) < 50:
        raise RuntimeError("only %d past trades, too few to report" % len(tr))

    def row(name, x):
        w, l = [r["ret"] for r in x if r["ret"] > 0], [r["ret"] for r in x if r["ret"] <= 0]
        return "%-12s %5d trades  won %3.0f%%  win %+5.1f%%  loss %+5.1f%%  avg %+5.2f%%  %s %+5.2f%%  same list %+5.2f%%" % (
            name, len(x), 100 * len(w) / len(x), 100 * np.mean(w or [0]), 100 * np.mean(l or [0]),
            100 * np.mean([r["ret"] for r in x]), INDEX, 100 * np.mean([r["qqq"] for r in x]),
            100 * np.mean([r["same"] for r in x]))
    o = ["One signal a day, companies %d to %d, replayed %s to %s. %s" % (
            START + 1, START + TOP, tr[0]["signal"], tr[-1]["signal"], note),
         "Slippage %.2f%% each side. Minimum daily trading $%.0fM." % (100 * SLIP, MIN_DOLLARS / 1e6),
         INDEX + " and 'same list' are the returns over the same days as each trade.",
         "Same list = its stocks that were $5+ and traded enough on the signal day.",
         "The list is TODAY'S companies, so every past number is flattered. 'Same list' carries",
         "most of that same flattery, so beating it is the test that counts.", "", row("all", tr)]
    for k in KINDS:
        x = [r for r in tr if r["kind"] == k]
        if x:
            o.append(row(k.lower(), x))
    for y in sorted({r["signal"][:4] for r in tr}):
        o.append(row(y, [r for r in tr if r["signal"][:4] == y]))
    best = sorted(r["ret"] for r in tr)
    o += ["", "Middle trade %+.2f%%. Average without the 1%% best trades %+.2f%%." % (
        100 * np.median(best), 100 * np.mean(best[:-max(1, len(best) // 100)]))]
    ok = True
    for name, key in (("same list", "same"), (INDEX, "qqq")):
        months = {}
        for r in tr:
            months.setdefault(r["signal"][:7], []).append(r["ret"] - r[key])
        m = [float(np.mean(v)) for _, v in sorted(months.items())]
        a, b = np.mean(m[:len(m) // 2]), np.mean(m[len(m) // 2:])
        ok = ok and np.mean(m) > 0 and tstat(m) >= 2 and a > 0 and b > 0
        o.append("Against %s, by month: average %+.2f%%, t %.1f, first half %+.2f%%, second half %+.2f%%" % (
            name, 100 * np.mean(m), tstat(m), 100 * a, 100 * b))
    ex = float(np.mean([r["ret"] - r["same"] for r in tr]))
    o += ["Days without a trade: %d" % sum(r is None for r in out),
          "VERDICT: %s" % ("PASS" if ok else "FAIL")]
    line = "Past replay: won %.0f%%, %+.1f%% a trade against its own list. %s." % (
        100 * np.mean([r["ret"] > 0 for r in tr]), 100 * ex, "Passed the test" if ok else "NOT a proven edge")
    return "\n".join(o), {"line": line, "pass": bool(ok)}


def history(years=8):
    today = datetime.date.today().isoformat()
    uni, qqq = universe(), bars(INDEX, years, today)
    px = many(lambda u: bars(u[0], years, today), uni)
    st = [(u, b) for u, b in zip(uni, px) if b and len(b["d"]) > 260]
    facts = many(lambda x: company_facts(x[0][3]), st, 4)
    got, have = sum(f is not None for f in facts), sum(bool(f) for f in facts)
    if len(st) < 0.8 * TOP or got < 0.9 * len(st):
        raise RuntimeError("history needs more data: prices %d, downloads %d" % (len(st), got))
    text, js = summary(replay(st, facts, qqq), "%d stocks with prices, %d with SEC results." % (len(st), have))
    size = [float(np.mean((b["c"] * b["v"])[-20:])) for _, b in st]
    text += "\nCheck of the list: typical stock trades $%.1fM a day. First: %s. Last: %s." % (
        np.median(size) / 1e6, ", ".join(u[0] for u, _ in st[:5]), ", ".join(u[0] for u, _ in st[-5:]))
    HISTORY.write_text(text + "\n")
    RECORD.write_text(json.dumps(js) + "\n")
    print(text)


if __name__ == "__main__":
    if len(sys.argv) > 2:
        use_tier(sys.argv.pop())
    if sys.argv[1:] == ["history"]:
        history()
    elif sys.argv[1:] == ["preview"]:
        preview()
    elif sys.argv[1:] == ["signal"]:
        print(signal() or "already signalled for the latest session")
    else:
        sys.exit(__doc__)
