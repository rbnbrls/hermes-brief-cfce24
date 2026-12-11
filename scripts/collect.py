#!/usr/bin/env python3
"""Collect today's calendar events + unread email candidates for the daily brief.

Prints a JSON object to stdout:
  {
    "date": "2026-12-11",
    "weekday": "Friday",
    "calendar": {"events": [...], "error": null}   # error set if unavailable
    "unread_emails": [ {id, from, subject, date, has_attachment}, ... ]
  }
"""
import json
import subprocess
from datetime import date, timedelta

CALENDAR_SCRIPT = r'''
set now to current date
set todayStart to now - (time of now)
set tomorrowStart to todayStart + 1 * days
tell application "Calendar"
    set output to ""
    repeat with c in calendars
        try
            set theEvents to (every event of c whose start date < tomorrowStart and end date > todayStart)
            repeat with e in theEvents
                set loc to ""
                try
                    set loc to location of e
                end try
                set s to ((start date of e) as «class isot») as string
                set en to ((end date of e) as «class isot») as string
                set output to output & (summary of e) & "||" & s & "||" & en & "||" & loc & linefeed
            end repeat
        end try
    end repeat
end tell
return output
'''


def get_calendar():
    try:
        r = subprocess.run(
            ["osascript", "-e", CALENDAR_SCRIPT],
            capture_output=True, text=True, timeout=90,
        )
    except subprocess.TimeoutExpired:
        return {"events": [], "error": "Calendar.app timed out"}
    if r.returncode != 0:
        err = r.stderr.strip()
        if "-1743" in err or "Not authorised" in err:
            return {"events": [], "error": "Calendar permission not granted"}
        return {"events": [], "error": f"Calendar.app error: {err}"}
    events, seen = [], set()
    for line in r.stdout.strip().splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("||")]
        if len(parts) < 3:
            continue
        summary, start, end = parts[0], parts[1], parts[2]
        location = parts[3] if len(parts) > 3 else ""
        key = (summary, start)
        if key in seen:
            continue
        seen.add(key)
        events.append({
            "summary": summary,
            "start": start,
            "end": end,
            "location": location,
            "all_day": "T00:00" in start,
        })
    events.sort(key=lambda e: e["start"])
    return {"events": events, "error": None}


def get_unread_emails(max_count=40, lookback_days=2):
    cutoff = (date.today() - timedelta(days=lookback_days)).isoformat()
    query = f"not flag seen and after {cutoff}"
    try:
        r = subprocess.run(
            ["himalaya", "envelope", "search", "--json", "-s", str(max_count), query],
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return [], "himalaya timed out"
    if r.returncode != 0:
        return [], f"himalaya error: {r.stderr.strip()[:300]}"
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        return [], "could not parse himalaya output"
    emails = []
    for env in data.get("envelopes", []):
        sender = env.get("from") or [{}]
        s0 = sender[0] if sender else {}
        name = s0.get("name") or ""
        addr = s0.get("email") or ""
        emails.append({
            "id": env.get("id"),
            "from_name": name,
            "from_email": addr,
            "subject": env.get("subject") or "(no subject)",
            "date": env.get("date"),
            "has_attachment": bool(env.get("has-attachment")),
        })
    return emails, None


def main():
    today = date.today()
    calendar = get_calendar()
    emails, email_err = get_unread_emails()
    out = {
        "date": today.isoformat(),
        "weekday": today.strftime("%A"),
        "calendar": calendar,
        "unread_emails": emails,
        "email_error": email_err,
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()