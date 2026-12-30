#!/usr/bin/env python3
"""S7: 12 classic chart rules on each of 9 US sectors, with luck measured.

    python3 chart_lab.py      # download, test, write report/chart_lab.txt

Step 1  find "promising" rule + sector pairs in the years up to SPLIT
Step 2  test only those pairs, unchanged, on the years after SPLIT
Luck is measured by sliding a rule's own buy/sell calendar along the price
history: same time invested, same number of trades, wrong dates. A real signal
has to beat its own calendar on nearly all of those wrong dates.
Rules and pass bar: report/strategy_register.txt. Research only.
"""

import sys
import time

import numpy as np

import etf_lab as e

OUT = e.ROOT / "report" / "chart_lab.txt"
SPLIT = "2015-01-01"
P = 0.05


def sma(c, n):
    s = np.cumsum(np.insert(c, 0, 0.0))
    o = np.full(len(c), np.nan)
    o[n - 1:] = (s[n:] - s[:-n]) / n
    return o


def ema(c, n):
    o, a = np.empty(len(c)), 2 / (n + 1)
    o[0] = c[0]
    for i in range(1, len(c)):
        o[i] = a * c[i] + (1 - a) * o[i - 1]
    return o


def rsi(c, n):
    d = np.diff(c, prepend=c[0])
    up, dn, o = 0.0, 0.0, np.full(len(c), 50.0)
    for i in range(1, len(c)):
        up += (max(d[i], 0) - up) / n
        dn += (max(-d[i], 0) - dn) / n
        o[i] = 100 * up / (up + dn) if up + dn else 50
    return o


def prior(c, n, f):
    """f (max or min) of the n closes before each day, today excluded."""
    o = np.full(len(c), np.nan)
    o[n:] = f(np.lib.stride_tricks.sliding_window_view(c, n)[:-1], axis=1)
    return o


def latch(buy, sell):
    o, on = np.zeros(len(buy)), False
    for i in range(len(buy)):
        on = bool(buy[i]) if not on else not bool(sell[i])
        o[i] = on
    return o


def rules(c):
    """name -> 1 (own it) or 0 (cash) at each close, from closes up to that day."""
    m5, m20, m50, m200 = (sma(c, n) for n in (5, 20, 50, 200))
    sd = np.full(len(c), np.nan)
    sd[19:] = np.lib.stride_tricks.sliding_window_view(c, 20).std(axis=1)
    macd = ema(c, 12) - ema(c, 26)
    r14, r2 = rsi(c, 14), rsi(c, 2)
    down = np.diff(c, prepend=c[0]) < 0
    d3 = down & np.roll(down, 1) & np.roll(down, 2)
    with np.errstate(invalid="ignore"):
        return {
            "price > 200-day avg": (c > m200) * 1.0,
            "price > 50-day avg": (c > m50) * 1.0,
            "golden cross 50/200": (m50 > m200) * 1.0,
            "MACD above signal": (macd > ema(macd, 9)) * 1.0,
            "RSI above 50": (r14 > 50) * 1.0,
            "RSI oversold bounce": latch(r14 < 30, r14 > 55),
            "2-day RSI dip, uptrend": latch((r2 < 10) & (c > m200), c > m5),
            "Bollinger dip": latch(c < m20 - 2 * sd, c > m20),
            "Bollinger breakout": latch(c > m20 + 2 * sd, c < m20),
            "20-day breakout": latch(c > prior(c, 20, np.max), c < prior(c, 10, np.min)),
            "near 52-week high": (c > 0.95 * prior(c, 250, np.max)) * 1.0,
            "3 down days": latch(d3, c > m5),
        }


def judge(pos, x):
    """(Sharpe, Sharpe of holding, luck p-value). x is daily return over cash.

    pos[i] is what was held during x[i]. All circular slides come from one FFT.
    """
    n = len(x)
    cost = e.COST * np.abs(np.diff(pos, append=pos[0])).sum() / n
    f = np.conj(np.fft.rfft(pos))
    m1 = np.fft.irfft(f * np.fft.rfft(x), n) / n
    m2 = np.fft.irfft(f * np.fft.rfft(x * x), n) / n
    sh = (m1 - cost) / np.sqrt(np.maximum(m2 - m1 ** 2, 1e-12)) * np.sqrt(252)
    luck = sh[60:n - 60]
    return sh[0], x.mean() / x.std() * np.sqrt(252), (1 + (luck >= sh[0]).sum()) / (1 + len(luck))


def spells(pos, x):
    """Net return over cash of each separate trade."""
    out, cur = [], None
    for p, r in zip(pos, x):
        if p:
            cur = (1 - e.COST if cur is None else cur) * (1 + r)
        elif cur is not None:
            out.append(cur * (1 - e.COST) - 1)
            cur = None
    return out + ([cur - 1] if cur is not None else [])


def scan(px, sectors=e.SECTORS):
    days, p = e.align(px, sorted(set(sectors) | {e.CASH}))
    cash = np.array(p[e.CASH])
    rows = []
    for s in sectors:
        c = np.array(p[s])
        x = (c[1:] / c[:-1]) - (cash[1:] / cash[:-1])   # x[i] earned from day i to i+1
        for name, sig in rules(c).items():
            pos = np.concatenate([[0.0], sig[:-2]])       # known at i-1, traded at i
            d = np.array(days[1:])
            a = (d < SPLIT) & (np.arange(len(d)) >= 251)
            b = d >= SPLIT
            rows.append((s, name, judge(pos[a], x[a]), judge(pos[b], x[b]),
                         e.wins(spells(pos[b], x[b]))))
    return days, rows


def good(j):
    return j[0] > j[1] and j[2] < P


def verdict(row, need):
    """PASS allows for how many pairs step 1 let through. WATCH does not."""
    a = row[3]
    if a[0] <= a[1] or a[2] >= P:
        return ""
    return "PASS" if a[2] < need else "WATCH"


def report(px):
    days, rows = scan(px)
    first = [r for r in rows if good(r[2])]
    need = P / max(1, len(first))
    v = [verdict(r, need) for r in first]
    o = ["S7 chart rules by sector: %d pairs, %s to %s, split at %s" % (
            len(rows), days[251], days[-1], SPLIT),
         "Signal at a close, traded at the next close, %.0f bps per side." % (e.COST * 1e4), "",
         "Step 1, before the split: %d pairs look promising. Luck alone gives up to about %.0f." % (
            len(first), P * len(rows)),
         "Step 2, after the split: %d of those %d still beat holding the sector; %d PASS (p < %.4f), %d WATCH (p < %.2f)." % (
            sum(r[3][0] > r[3][1] for r in first), len(first), v.count("PASS"), need, v.count("WATCH"), P), "",
         "%-5s %-24s %28s %28s" % ("", "", "before: Sharpe / hold / p", "after: Sharpe / hold / p")]
    for row in sorted(first, key=lambda r: r[3][2]):
        s, n, a, b, w = row
        o.append("%-5s %-24s %12.2f /%5.2f /%6.3f %14.2f /%5.2f /%6.3f  %s" % (
            (s, n) + a + b + (verdict(row, need),)))
    o += ["", "The same pairs, trade by trade, after the split:"]
    for s, n, _, _, w in sorted(first, key=lambda r: r[3][2]):
        o.append("%-5s %-24s %4d trades, %3.0f%% won, average win %+.1f%%, average loss %+.1f%%" % (
            s, n, w[3], 100 * w[0], 100 * w[1], 100 * w[2]))
    o += ["", "By rule, all sectors, after the split (sectors where it beat holding):"]
    for n in dict.fromkeys(r[1] for r in rows):
        k = [r for r in rows if r[1] == n]
        o.append("  %-24s %d of %d" % (n, sum(r[3][0] > r[3][1] for r in k), len(k)))
    return "\n".join(o)


def main():
    px = {}
    for s in e.SECTORS + [e.CASH]:
        px[s] = e.fetch(s)
        if len(px[s]) < 2500:
            raise SystemExit("%s: only %d daily rows, refusing to test" % (s, len(px[s])))
        time.sleep(0.3)
    text = report(px)
    OUT.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
