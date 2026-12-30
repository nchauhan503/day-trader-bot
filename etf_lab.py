#!/usr/bin/env python3
"""S4-S6: monthly ETF rules, tested over 20+ years against holding SPY.

    python3 etf_lab.py        # download, test, write report/etf_lab.txt

Rules and pass bar: report/strategy_register.txt, written before any run.
ETFs, not today's S&P 100 list: a list of today's winners applied backwards
makes any momentum test look good. Research only. Nothing is alerted or traded.
"""

import datetime
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "report" / "etf_lab.txt"
UA = "Mozilla/5.0"
COST = 0.0010                 # per dollar traded, each side
CASH = "SHY"
SECTORS = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]
ASSETS = ["SPY", "EFA", "IEF", "VNQ", "GLD"]


def fetch(sym):
    """[(date, dividend-adjusted close)], oldest first."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
           "?period1=0&period2=%d&interval=1d" % (sym, time.time()))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        b = json.loads(r.read().decode())["chart"]["result"][0]
    adj = b["indicators"]["adjclose"][0]["adjclose"]
    return [(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date().isoformat(), float(c))
            for t, c in zip(b["timestamp"], adj) if c]


def align(px, syms):
    """Dates every symbol has, and each symbol's prices on them."""
    maps = {s: dict(px[s]) for s in syms}
    days = sorted(set.intersection(*(set(m) for m in maps.values())))
    return days, {s: [maps[s][d] for d in days] for s in syms}


def month_ends(days):
    """Index of each finished month's last session. The running month is left out."""
    return [i for i in range(len(days) - 1) if days[i][:7] != days[i + 1][:7]]


# Each rule gets month-end closes up to and including the signal month.

def above_ma(closes, n):
    return closes[-1] > sum(closes[-n:]) / n


def s4(m, ma=10, look=12):
    """Top 3 sectors by return from `look` months ago to last month."""
    rank = sorted(SECTORS, key=lambda s: m[s][-2] / m[s][-1 - look], reverse=True)[:3]
    w = {}
    for s in rank:
        k = s if above_ma(m[s], ma) else CASH
        w[k] = w.get(k, 0) + 1 / 3
    return w


def s5(m, ma=10, look=None):
    w = {}
    for s in ASSETS:
        k = s if above_ma(m[s], ma) else CASH
        w[k] = w.get(k, 0) + 1 / len(ASSETS)
    return w


def s6(m, ma=10, look=None):
    return {"SPY" if above_ma(m["SPY"], ma) else CASH: 1.0}


def hold(weights):
    return lambda m, ma=10, look=None: dict(weights)


def run(days, px, rule, ma=10, look=12, warm=13):
    """Daily equity. Signal at a month-end close, traded at the NEXT session's close."""
    ends = month_ends(days)
    trade = {}
    for k in range(warm - 1, len(ends)):
        m = {s: [px[s][i] for i in ends[:k + 1]] for s in px}
        trade[ends[k] + 1] = rule(m, ma=ma, look=look)
    start = min(trade)
    held, eq, curve, turn = {}, 1.0, [], 0.0
    for i in range(start, len(days)):
        if held:
            g = {s: w * px[s][i] / px[s][i - 1] for s, w in held.items()}
            tot = sum(g.values())
            eq *= tot
            held = {s: v / tot for s, v in g.items()}
        if i in trade:
            new = trade[i]
            t = sum(abs(new.get(s, 0) - held.get(s, 0)) for s in set(new) | set(held))
            eq *= 1 - COST * t
            turn += t
            held = new
        curve.append((days[i], eq))
    return curve, turn


def stats(curve, cash, lo="0000", hi="9999"):
    """CAGR, volatility, Sharpe over cash, worst drawdown, for sessions in [lo, hi)."""
    c = [x for x in curve if lo <= x[0] < hi]
    ch = dict(cash)
    yrs = (datetime.date.fromisoformat(c[-1][0]) - datetime.date.fromisoformat(c[0][0])).days / 365.25
    r = [c[i][1] / c[i - 1][1] - 1 for i in range(1, len(c))]
    x = [a - (ch[c[i + 1][0]] / ch[c[i][0]] - 1) for i, a in enumerate(r)]
    mean, mr = sum(x) / len(x), sum(r) / len(r)
    sdx = math.sqrt(sum((a - mean) ** 2 for a in x) / (len(x) - 1))
    sd = math.sqrt(sum((a - mr) ** 2 for a in r) / (len(r) - 1))
    peak, dd = 0, 0
    for _, e in c:
        peak = max(peak, e)
        dd = min(dd, e / peak - 1)
    return {"cagr": (c[-1][1] / c[0][1]) ** (1 / yrs) - 1, "vol": sd * math.sqrt(252),
            "sharpe": mean / sdx * math.sqrt(252) if sdx > 1e-12 else 0.0, "dd": dd,
            "from": c[0][0], "to": c[-1][0]}


def wins(rets):
    """Share of wins, average win, average loss."""
    w, l = [r for r in rets if r > 0], [r for r in rets if r <= 0]
    return (len(w) / max(1, len(rets)), sum(w) / max(1, len(w)), sum(l) / max(1, len(l)), len(rets))


def monthly(curve):
    ends = [curve[i][1] for i in month_ends([d for d, _ in curve])]
    return [b / a - 1 for a, b in zip(ends, ends[1:])]


def beats(a, b):
    """'return': more money. 'risk': better Sharpe and a drawdown a third smaller."""
    won = set()
    if a["cagr"] > b["cagr"] and a["sharpe"] >= b["sharpe"]:
        won.add("return")
    if a["sharpe"] > b["sharpe"] and a["dd"] >= b["dd"] * 2 / 3:
        won.add("risk")
    return won


def line(name, s):
    return "  %-22s CAGR %6.1f%%  vol %5.1f%%  Sharpe %5.2f  worst drop %6.1f%%" % (
        name, 100 * s["cagr"], 100 * s["vol"], s["sharpe"], 100 * s["dd"])


def report(px):
    o = ["ETF rules S4-S6, monthly, %.0f bps cost per side, dividends included." % (COST * 1e4),
         "A look at history, not a forward result. Rules fixed before the run.", ""]
    for name, rule, syms in (("S4 sector momentum", s4, SECTORS),
                             ("S5 five-asset trend", s5, ASSETS),
                             ("S6 SPY trend", s6, ["SPY"])):
        days, p = align(px, sorted(set(syms) | {"SPY", CASH}))
        cash = list(zip(days, p[CASH]))
        cur, turn = run(days, p, rule)
        spy, _ = run(days, p, hold({"SPY": 1.0}))
        mid = cur[len(cur) // 2][0]
        o.append("%s  %s to %s" % (name, cur[0][0], cur[-1][0]))
        got = []
        for label, lo, hi in (("all", "0000", "9999"), ("first half", "0000", mid),
                              ("second half", mid, "9999")):
            a, b = stats(cur, cash, lo, hi), stats(spy, cash, lo, hi)
            got.append(beats(a, b))
            o += ["  [%s]" % label, line("rule", a), line("hold SPY", b)]
        for label, c in (("rule", cur), ("hold SPY", spy)):
            o.append("  months: %-9s up %.0f%% of the time, average up %+.1f%%, average down %+.1f%%" % (
                (label,) + tuple(100 * v for v in wins(monthly(c))[:3])))
        yrs = len(cur) / 252
        o.append("  traded %.1fx the portfolio a year" % (turn / yrs))
        near = []
        for ma in (8, 10, 12):
            for look in ((6, 9, 12) if rule is s4 else (12,)):
                s = stats(run(days, p, rule, ma=ma, look=look)[0], cash)
                near.append(s["sharpe"])
        base = stats(spy, cash)["sharpe"]
        ok = sum(x > base for x in near)
        o.append("  nearby settings: Sharpe %.2f to %.2f, %d of %d above SPY's %.2f" % (
            min(near), max(near), ok, len(near), base))
        both = sorted(set.intersection(*got))
        passed = bool(both) and ok == len(near)
        o += ["  VERDICT: %s" % ("PASS on %s, go to forward log" % " and ".join(both) if passed else "FAIL"), ""]
    return "\n".join(o)


def main():
    px = {}
    for s in sorted(set(SECTORS + ASSETS + [CASH])):
        px[s] = fetch(s)
        if len(px[s]) < 2500:
            raise SystemExit("%s: only %d daily rows, refusing to test" % (s, len(px[s])))
        time.sleep(0.3)
    text = report(px)
    OUT.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
