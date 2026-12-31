#!/usr/bin/env python3
"""Big-move watchlist: WHERE a large move is likely soon. Never which direction.

    python3 big_moves.py      # write report/big_moves.txt. Sends nothing.

For the ~500 largest Nasdaq companies: when results are next expected, how far
the stock usually moves on them, and recent purchases by executives. The report
also checks both guesses against the past, using only what was known before.
"""

import datetime
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import numpy as np

import daily_pick as k
import fund_pit as fp

OUT = fp.ROOT / "report" / "big_moves.txt"
NY = ZoneInfo("America/New_York")
AHEAD, SHOW, MIN_PAST = 21, 10, 4       # days ahead, names shown, past results needed
INSIDER_DAYS, INSIDER_MIN = 60, 25000   # look back, smallest total worth showing


def day_of(s):
    return datetime.date.fromisoformat(s)


def filings(cik):
    time.sleep(0.5)
    r = fp._get("https://data.sec.gov/submissions/CIK%010d.json" % cik)["filings"]["recent"]
    keys = ("form", "filingDate", "acceptanceDateTime", "items", "accessionNumber", "primaryDocument")
    return [dict(zip(keys, x)) for x in zip(*(r[c] for c in keys))]


def releases(fs):
    """[(New York date, after the close?)] of every results announcement (8-K item 2.02)."""
    out = []
    for f in fs:
        if f["form"] == "8-K" and "2.02" in (f["items"] or ""):
            t = datetime.datetime.fromisoformat(f["acceptanceDateTime"].replace("Z", "+00:00")).astimezone(NY)
            out.append((t.date(), t.hour >= 16))
    return sorted(set(out))


def quarterly(fs):
    """The announcement that belongs to each 10-Q or 10-K. Skips early hints and updates."""
    rel, out = releases(fs), []
    for d in sorted({day_of(f["filingDate"]) for f in fs if f["form"] in ("10-Q", "10-K")}):
        near = [r for r in rel if -45 <= (r[0] - d).days <= 3]
        if near and near[-1] not in out:
            out.append(near[-1])
    return out


def reaction(b, ev):
    """Move on the first session that could react to the announcement, or None."""
    d, after = ev[0].isoformat(), ev[1]
    i = next((n for n, x in enumerate(b["d"]) if (x > d if after else x >= d)), None)
    if not i or (day_of(b["d"][i]) - ev[0]).days > 5:
        return None
    return b["c"][i] / b["c"][i - 1] - 1


def expected(evs):
    """Next date, guessed as the matching results a year ago plus 52 weeks."""
    if not evs:
        return None
    c = [e[0] + datetime.timedelta(364) for e in evs]
    c = [x for x in c if x > evs[-1][0] + datetime.timedelta(45)]
    return min(c) if c else None


def buys(cik, fs, today):
    """Open-market purchases by officers and directors: [(name, role, date, dollars)]."""
    out, seen = [], set()
    start = (today - datetime.timedelta(INSIDER_DAYS)).isoformat()
    for f in [f for f in fs if f["form"] == "4" and f["filingDate"] >= start][:25]:
        url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (
            cik, f["accessionNumber"].replace("-", ""), f["primaryDocument"].split("/")[-1])
        time.sleep(0.15)
        req = urllib.request.Request(url, headers={"User-Agent": fp._cfg_ua()})
        with urllib.request.urlopen(req, timeout=30) as r:
            out += [x for x in parse4(r.read()) if x not in seen and not seen.add(x)]
    return out


def parse4(raw):
    x = ET.fromstring(raw)

    def val(n, path):
        return (n.findtext(path) or "").strip()
    who = x.find("reportingOwner")
    rel = who.find("reportingOwnerRelationship")
    yes = lambda t: val(rel, t).lower() in ("1", "true")
    if not (yes("isOfficer") or yes("isDirector")):
        return []
    role = val(rel, "officerTitle") if yes("isOfficer") else "Director"
    out = []
    for t in x.iter("nonDerivativeTransaction"):
        if val(t, "transactionCoding/transactionCode") != "P":
            continue
        n = val(t, "transactionAmounts/transactionShares/value")
        p = val(t, "transactionAmounts/transactionPricePerShare/value")
        if n and p:
            out.append((val(who, "reportingOwnerId/rptOwnerName").title(), role or "Officer",
                        val(t, "transactionDate/value")[:10], float(n) * float(p)))
    return out


def check(names):
    """Both guesses, tested on every past result with only earlier information."""
    rows, off = [], []
    for n in names:
        mv = n["moves"]
        for j, (e, m) in enumerate(mv):
            past = [abs(x) for _, x in mv[:j]]
            if len(past) >= MIN_PAST:
                rows.append((np.median(past), m))
            g = expected([x for x, _ in mv[:j]]) if j >= 4 else None
            if g:
                off.append(abs((e[0] - g).days))
    if len(rows) < 100:
        raise RuntimeError("only %d past results to check against" % len(rows))
    rows.sort()
    third = len(rows) // 3
    o = ["DOES IT WORK? Checked on %d past results, using only what was known before each." % len(rows)]
    for label, part in (("calm", rows[:third]), ("middle", rows[third:2 * third]), ("jumpy", rows[2 * third:])):
        m = np.array([x[1] for x in part])
        o.append("  %-7s typical move %4.1f%%   moved 10%%+: %2.0f%%   rose 20%%+: %4.1f%%   fell 20%%+: %4.1f%%   up %2.0f%% of the time" % (
            label, 100 * np.median(abs(m)), 100 * np.mean(abs(m) >= .1), 100 * np.mean(m >= .2),
            100 * np.mean(m <= -.2), 100 * np.mean(m > 0)))
    off = np.array(off)
    o.append("  Date guess: within 3 days %.0f%% of the time, within 7 days %.0f%%" % (
        100 * np.mean(off <= 3), 100 * np.mean(off <= 7)))
    return o


def main():
    now = datetime.datetime.now(NY)
    today = now.date()
    cutoff = (now + datetime.timedelta(hours=7)).date().isoformat()    # keeps today's close after 5 PM
    uni = k.universe()
    px = k.many(lambda u: k.bars(u[0], 7, cutoff), uni)
    fs = k.many(lambda u: filings(u[3]), uni, 4)
    if sum(bool(b) for b in px) < 0.8 * len(uni) or sum(f is not None for f in fs) < 0.9 * len(uni):
        raise RuntimeError("too much data missing: prices %d, filings %d" % (
            sum(bool(b) for b in px), sum(f is not None for f in fs)))
    names = []
    for u, b, f in zip(uni, px, fs):
        if not b or not f or len(b["c"]) < 60:
            continue
        evs = quarterly(f)
        mv = [(e, r) for e, r in ((e, reaction(b, e)) for e in evs) if r is not None]
        names.append({"u": u, "b": b, "f": f, "evs": evs, "moves": mv, "next": expected(evs)})
    text = report(names, today)
    OUT.write_text(text + "\n")
    print(text)
    return 0


def report(names, today):
    soon = []
    for n in names:
        if not n["next"] or not 0 <= (n["next"] - today).days <= AHEAD or len(n["moves"]) < MIN_PAST:
            continue
        # An announcement since the last quarterly report may already be this quarter's.
        if any(r[0] > n["evs"][-1][0] + datetime.timedelta(45) for r in releases(n["f"])):
            continue
        m = np.array([x for _, x in n["moves"]][-12:])
        d = abs(np.diff(n["b"]["c"][-61:]) / n["b"]["c"][-61:-1])
        soon.append(dict(n, m=m, usual=float(np.median(abs(m))), day=float(np.median(d))))
    soon.sort(key=lambda n: -n["usual"])
    o = ["BIG-MOVE WATCHLIST  made %s, prices to %s" % (today, max(n["b"]["d"][-1] for n in names)),
         "Results expected in the next %d days: %d companies. The %d that usually move most:" % (
             AHEAD, len(soon), min(SHOW, len(soon))),
         "Direction is NOT predicted. Dates are guesses from last year. Check the company's site.", ""]
    for n in soon[:SHOW]:
        m = n["m"]
        o.append("%s  %s  $%.2f" % (n["u"][0], n["u"][1], n["b"]["c"][-1]))
        o.append("  Results around %s. Usually moves %.0f%% on results, against %.1f%% on a normal day." % (
            n["next"].strftime("%a %b %-d"), 100 * n["usual"], 100 * n["day"]))
        o.append("  Last %d: up %d, down %d. Best %+.0f%%, worst %+.0f%%." % (
            len(m), (m > 0).sum(), (m <= 0).sum(), 100 * m.max(), 100 * m.min()))
        try:
            b = buys(n["u"][3], n["f"], today)
            if sum(x[3] for x in b) >= INSIDER_MIN:
                o.append("  Bought by insiders in the last %d days: $%s by %s." % (
                    INSIDER_DAYS, "{:,.0f}".format(sum(x[3] for x in b)),
                    ", ".join(sorted({"%s (%s)" % (x[0], x[1]) for x in b}))))
            else:
                o.append("  No notable insider buying in the last %d days." % INSIDER_DAYS)
        except Exception as exc:
            o.append("  Insider filings could not be read (%s)." % type(exc).__name__)
        o.append("")
    return "\n".join(o + check(names) + ["", "Research only. Not advice, not a buy list."])


if __name__ == "__main__":
    sys.exit(main())
