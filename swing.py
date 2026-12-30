#!/usr/bin/env python3
"""S2, the daily post-earnings drift test. Rules are in report/strategy_register.txt.

    python3 swing.py          # first look on the cached year, plus the forward log
"""

import datetime
import json
import math
import sys
from pathlib import Path

import fund_pit as fp
import lab
import lab_fund2 as lf2

ROOT = Path(__file__).resolve().parent
LEDGER = ROOT / "report" / "swing_ledger.json"
COST = 0.0010          # 10 bps round trip
EVENT_SESSIONS = 5
HOLD = 10
MA = 20
# Restarted. Rows from 2026-12-16 to 2026-12-30 were logged with no SEC data and
# are kept, void, in report/swing_forward_void.json.
FORWARD_START = "2026-12-31"
MAX_MISSING = 8        # names allowed to lack filings or prices before a day is refused


def sessions(rows):
    return [r[0] for r in rows]


def event_within(filed, sess, i):
    """True if a 10-Q or 10-K was filed on one of the last EVENT_SESSIONS days."""
    if i < 0:
        return False
    lo = sess[max(0, i - EVENT_SESSIONS + 1)]
    hi = sess[i]
    return any(lo <= f <= hi for f in filed)


def trades_for(sym, spy):
    rows = lab.daily_closes(sym)
    if len(rows) < MA + HOLD + 2:
        return []
    fund = fp.load(sym)
    filed = lf2.quarterly_filed_dates(sym)
    sess = sessions(rows)
    spy_px = {d: c for d, c in spy}
    out = []
    busy_until = -1
    for i in range(MA, len(rows) - HOLD - 1):
        if i <= busy_until:
            continue
        day = sess[i]
        if not event_within(filed, sess, i):
            continue
        eg = fp.yoy_growth(fund, "eps_diluted", day)
        if eg is None or eg <= 0:
            continue
        ma = sum(c for _, c in rows[i - MA + 1:i + 1]) / MA
        if rows[i][1] <= ma:
            continue
        e_i, x_i = i + 1, i + 1 + HOLD
        entry, exit_ = rows[e_i][1], rows[x_i][1]
        spy_e, spy_x = spy_px.get(sess[e_i]), spy_px.get(sess[x_i])
        if not spy_e or not spy_x:
            continue
        raw = exit_ / entry - 1 - COST
        bench = spy_x / spy_e - 1
        out.append({"sym": sym, "signal": day, "entry_day": sess[e_i],
                    "exit_day": sess[x_i], "raw": raw, "excess": raw - bench})
        busy_until = x_i
    return out


def stats(xs):
    n = len(xs)
    if n == 0:
        return {"n": 0}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0
    return {"n": n, "mean": m, "t": (m / sd * math.sqrt(n)) if sd else 0,
            "win": 100.0 * sum(1 for x in xs if x > 0) / n}


def by_date_t(trades):
    """t-stat with one observation per signal date, the pass rule's definition."""
    by = {}
    for t in trades:
        by.setdefault(t["signal"], []).append(t["excess"])
    return stats([sum(v) / len(v) for v in by.values()])


def main():
    spy = lab.daily_closes("SPY")
    all_trades = []
    for sym in fp.UNIVERSE:
        try:
            all_trades.extend(trades_for(sym, spy))
        except Exception as exc:
            print("  %s: skipped (%s)" % (sym, exc))
    all_trades.sort(key=lambda t: t["signal"])
    if not all_trades:
        print("no trades")
        return 0
    days = sorted({t["signal"] for t in all_trades})
    print("S2 first look: %d trades, %d signal dates (%s .. %s)" % (
        len(all_trades), len(days), days[0], days[-1]))
    s = stats([t["excess"] for t in all_trades])
    print("  per trade   n=%d  excess %+.2f%%  t %+.2f  win %.0f%%" % (
        s["n"], 100 * s["mean"], s["t"], s["win"]))
    d = by_date_t(all_trades)
    print("  per date    n=%d  excess %+.2f%%  t %+.2f  win %.0f%%" % (
        d["n"], 100 * d["mean"], d["t"], d["win"]))
    half = days[len(days) // 2]
    for lab_, part in (("first half", [t for t in all_trades if t["signal"] < half]),
                       ("second half", [t for t in all_trades if t["signal"] >= half])):
        p = stats([t["excess"] for t in part])
        if p["n"]:
            print("  %-11s n=%d  excess %+.2f%%" % (lab_, p["n"], 100 * p["mean"]))
    LEDGER.write_text(json.dumps(all_trades, indent=2) + "\n")
    print("  (first look on the cached year; not a clean test. Forward log from %s)"
          % FORWARD_START)
    return 0


FWD = ROOT / "report" / "swing_forward.json"
STATUS = ROOT / "report" / "swing_status.json"


class DataMissing(RuntimeError):
    """Too little data to tell "no signal" from "could not look"."""


def write_status(day, ok, detail):
    STATUS.write_text(json.dumps({"day": day, "ok": ok, "detail": detail}, indent=2) + "\n")


def require_data(day):
    """Download today's filings, then refuse the day unless the data is there.

    data/ is gitignored and every GitHub run starts empty, so without this
    step fp.load() returns {} for every name and each day reads as "no signal".
    """
    fp.fetch_all(max_failures=MAX_MISSING)
    no_filings = [s for s in fp.UNIVERSE if not lf2.quarterly_filed_dates(s)]
    no_price = []
    for s in fp.UNIVERSE:
        try:
            if day not in sessions(lab.daily_closes(s)):
                no_price.append(s)
        except Exception:
            no_price.append(s)
    for what, names in (("filings", no_filings), ("prices", no_price)):
        if len(names) > MAX_MISSING:
            raise DataMissing("%s missing for %d of %d names"
                              % (what, len(names), len(fp.UNIVERSE)))
    return "filings %d/%d, prices %d/%d" % (
        len(fp.UNIVERSE) - len(no_filings), len(fp.UNIVERSE),
        len(fp.UNIVERSE) - len(no_price), len(fp.UNIVERSE))


def holding(sym, day, rows):
    """True while an earlier signal for `sym` is still open on `day`.

    The registered rule allows one position per name. Same window as
    busy_until in trades_for().
    """
    sess = sessions(lab.daily_closes(sym))
    return any(r["sym"] == sym and r["signal"] in sess
               and sess.index(r["signal"]) < sess.index(day) <= sess.index(r["signal"]) + 1 + HOLD
               for r in rows)


def signals_on(day):
    """Names that meet the S2 signal on `day`, using data up to that day only."""
    out = []
    for sym in fp.UNIVERSE:
        try:
            rows = lab.daily_closes(sym)
        except Exception:
            continue
        sess = sessions(rows)
        if day not in sess or sess.index(day) < MA:
            continue
        i = sess.index(day)
        fund = fp.load(sym)
        if not event_within(lf2.quarterly_filed_dates(sym), sess, i):
            continue
        eg = fp.yoy_growth(fund, "eps_diluted", day)
        if eg is None or eg <= 0:
            continue
        ma = sum(c for _, c in rows[i - MA + 1:i + 1]) / MA
        if rows[i][1] > ma:
            out.append(sym)
    return out


def forward(day):
    """Record S2 signals for `day` once. Scored later, when the exit has happened."""
    rows = json.loads(FWD.read_text()) if FWD.exists() else []
    if any(r["signal"] == day for r in rows):
        print("swing: %s already recorded" % day)
        return 0
    if day < FORWARD_START:
        print("swing: %s is before the forward window" % day)
        return 0
    if day not in sessions(lab.daily_closes("SPY")):
        print("swing: %s has no SPY close (holiday?), not recorded" % day)
        return 0
    try:
        detail = require_data(day)
    except Exception as exc:
        # Record nothing, so the next pass tries this day again.
        write_status(day, False, str(exc))
        raise
    write_status(day, True, detail)
    names = [s for s in signals_on(day) if not holding(s, day, rows)]
    for s in names:
        rows.append({"signal": day, "sym": s, "scored": False})
    if not names:
        rows.append({"signal": day, "sym": None, "scored": True})
    FWD.write_text(json.dumps(rows, indent=2) + "\n")
    print("swing: %s recorded %d signal(s): %s" % (day, len(names), ", ".join(names) or "none"))
    return 0


def score():
    """Fill exits for recorded signals once HOLD sessions have passed."""
    if not FWD.exists():
        print("swing: nothing recorded")
        return 0
    rows = json.loads(FWD.read_text())
    spy = {d: c for d, c in lab.daily_closes("SPY")}
    spy_sess = sorted(spy)
    done = 0
    for r in rows:
        if r["scored"] or r["sym"] is None:
            continue
        sess = sessions(lab.daily_closes(r["sym"]))
        px = {d: c for d, c in lab.daily_closes(r["sym"])}
        if r["signal"] not in sess:
            continue
        i = sess.index(r["signal"])
        if i + 1 + HOLD >= len(sess):
            continue
        e, x = sess[i + 1], sess[i + 1 + HOLD]
        raw = px[x] / px[e] - 1 - COST
        bench = spy[x] / spy[e] - 1
        r.update({"entry_day": e, "exit_day": x, "raw": raw,
                  "excess": raw - bench, "scored": True})
        done += 1
    FWD.write_text(json.dumps(rows, indent=2) + "\n")
    scored = [r for r in rows if r["scored"] and r["sym"]]
    print("swing: scored %d new; total forward trades %d" % (done, len(scored)))
    if scored:
        s = stats([r["excess"] for r in scored])
        print("  forward per trade  n=%d  excess %+.2f%%  t %+.2f  win %.0f%%" % (
            s["n"], 100 * s["mean"], s["t"], s["win"]))
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "first"
    if cmd == "forward":
        sys.exit(forward(sys.argv[2]))
    if cmd == "score":
        sys.exit(score())
    sys.exit(main())
