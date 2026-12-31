#!/usr/bin/env python3
"""One pass for the single cron job.

Weekday behavior, America/Los_Angeles:
  - at or after 5:00 AM, if today's report is not in the repo yet: run the
    pre-market scan and push that report to ntfy
  - then a buy/sell pass on 5-minute technicals (signals.py). A BUY names the
    stock, stop, target and size. A later SELL names that same stock when the
    stop, the target, or the trend fails, or at 12:50 PM Pacific.

Nothing is bought. Paper mode.
"""

import datetime
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
INTRADAY_ALERTS = False
DAILY_SIGNAL = False          # off until the user turns it on
PICK_STATUS = ROOT / "report" / "daily_pick_status.json"
PT = ZoneInfo("America/Los_Angeles")
REPORT = ROOT / "report" / "latest.txt"
HISTORY = ROOT / "report" / "history"
# trader/ is gitignored, so a later GitHub run cannot see files left only there.
# These copies live under report/ and are committed.
SAVED_WATCHLIST = ROOT / "report" / "watchlist.json"
SAVED_STATE = ROOT / "report" / "intraday-state.json"
LOCAL_WATCHLIST = ROOT / "trader" / "watchlist.json"
LOCAL_STATE = ROOT / "trader" / "intraday-state.json"


def sh(cmd, timeout=900):
    print("+ " + " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=ROOT)
    return r.returncode


def push_report(topic):
    if not topic or not REPORT.exists():
        print("morning report not pushed (no topic or no report)")
        return
    extra = ""
    score = ROOT / "report" / "scorecard.txt"
    if score.exists():
        extra = "\n\n" + "\n".join(score.read_text().splitlines()[:3])
    # A broken S2 log used to look exactly like a quiet one. Say so instead.
    status = ROOT / "report" / "swing_status.json"
    if status.exists():
        s2 = json.loads(status.read_text())
        if not s2.get("ok"):
            extra += "\n\nWARNING: S2 test not logged %s: %s" % (s2.get("day"), s2.get("detail"))
    body = (REPORT.read_text().rstrip() + extra + "\n").encode("utf-8")
    req = urllib.request.Request(
        "https://ntfy.sh/" + topic, data=body, method="POST")
    req.add_header("Title", "Pre-market scan")
    req.add_header("Tags", "chart_with_upwards_trend")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print("morning report pushed to ntfy (%s)" % r.status)
    except Exception as exc:
        print("ntfy push failed: %s" % exc, file=sys.stderr)


def push_text(topic, title, text):
    if not topic:
        print("%s not pushed (no topic)" % title)
        return
    req = urllib.request.Request("https://ntfy.sh/" + topic, data=text.encode("utf-8"), method="POST")
    req.add_header("Title", title)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print("%s pushed to ntfy (%s)" % (title, r.status))
    except Exception as exc:
        print("ntfy push failed: %s" % exc, file=sys.stderr)


def daily_signal(now, topic):
    """One paper signal before the open. Retries each pass, and says so if it gives up."""
    if not (now.weekday() < 5 and datetime.time(5) <= now.time() < datetime.time(6, 25)):
        return
    try:
        import daily_pick
        text = daily_pick.signal()
        if text:
            push_text(topic, "Daily paper signal", text)
    except Exception as exc:
        print("daily signal failed: %s" % exc, file=sys.stderr)
        day = now.strftime("%Y-%m-%d")
        told = PICK_STATUS.exists() and json.loads(PICK_STATUS.read_text()).get("failed") == day
        if now.time() >= datetime.time(6, 5) and not told:
            PICK_STATUS.write_text(json.dumps({"failed": day, "detail": str(exc)}) + "\n")
            push_text(topic, "Daily paper signal", "No signal today: the data was incomplete.")


def publish_local(src, dest):
    if src.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        print("saved %s" % dest.relative_to(ROOT))


def restore_local(src, dest):
    if dest.exists() or not src.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    print("restored %s" % dest.relative_to(ROOT))


def main():
    now = datetime.datetime.now(PT)
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    print("live pass %s Pacific" % now.strftime("%Y-%m-%d %H:%M %Z"))

    weekday = now.weekday() < 5
    history = HISTORY / (now.strftime("%Y-%m-%d") + ".txt")
    if weekday and now.hour >= 5 and not history.exists():
        rc = sh([sys.executable, str(ROOT / "run_scan.py")])
        if rc != 0:
            print("morning scan failed (%s)" % rc, file=sys.stderr)
        elif history.exists() or REPORT.exists():
            push_report(topic)
        publish_local(LOCAL_WATCHLIST, SAVED_WATCHLIST)
    else:
        print("morning scan skipped")
    if DAILY_SIGNAL:
        daily_signal(now, topic)

    # The watchlist has to be in report/ before the buy/sell pass. A later
    # GitHub run only has what the previous run committed.
    restore_local(SAVED_WATCHLIST, LOCAL_WATCHLIST)
    publish_local(LOCAL_WATCHLIST, SAVED_WATCHLIST)
    # Paused 2026-12-15: the intraday rule lost money over 32 live trades and
    # shows no edge in forward logs. Set to True to resume alerts.
    if INTRADAY_ALERTS:
        sh([sys.executable, str(ROOT / "signals.py"), "--once"])
    else:
        print("intraday alerts paused (INTRADAY_ALERTS = False)")
    # After the close, once a day: log what the forward-test rule would have
    # traded. Nothing is alerted. A failure here must never block the alerts
    # above, so it is isolated.
    if weekday and now.time() >= datetime.time(13, 5):
        try:
            import forward
            forward.log_day(now.strftime("%Y-%m-%d"))
        except Exception as exc:
            print("forward log skipped: %s" % exc, file=sys.stderr)
        try:
            import swing
            swing.forward(now.strftime("%Y-%m-%d"))
            swing.score()
        except Exception as exc:
            print("swing log skipped: %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
