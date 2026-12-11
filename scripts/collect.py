#!/usr/bin/env python3
"""Collect today's calendar events (from ICS feeds) + unread email candidates.

Calendar config: ~/.hermes/brief-calendars.json (override with $BRIEF_CAL_CONFIG)
  {"calendars": [{"name": "Personal", "url": "https://.../basic"}, ...]}
URLs may be http(s), file://, or plain local paths (for testing).
Events are expanded (RRULE) for the current local day.

Prints JSON to stdout:
  {date, weekday, calendar: {events: [...], error: null|str}, unread_emails: [...], email_error}
"""
import json
import os
import subprocess
import urllib.request
from datetime import date, datetime, time, timedelta

LOCAL_TZ = datetime.now().astimezone().tzinfo
CONFIG_PATH = os.environ.get(
    "BRIEF_CAL_CONFIG",
    os.path.expanduser("~/.hermes/brief-calendars.json"),
)

# ---------------------------------------------------------------- calendar --

def _fetch(url):
    if url.startswith("file://"):
        url = url[7:]
    elif "://" not in url:
        url = os.path.abspath(os.path.expanduser(url))
    if url.startswith(("http://", "https://")):
        req = urllib.request.Request(url, headers={"User-Agent": "hermes-daily-brief/1.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read()
    with open(url, "rb") as fh:
        return fh.read()


def _to_date(val):
    """Normalize a icalendar dt prop value to (datetime, is_date_only)."""
    if isinstance(val, datetime):
        return val, False
    if isinstance(val, date):
        return datetime.combine(val, time.min, tzinfo=LOCAL_TZ), True
    return None, False


def _event_occurrences_today(event, day_start, day_end, override_keys=frozenset()):
    """Return list of (start, end, all_day) for this VEVENT overlapping today.

    override_keys: set of (uid, naive_local_start) — original occurrences that
    have been individually modified (RECURRENCE-ID) elsewhere and must be skipped.
    """
    from dateutil.rrule import rrulestr

    dtstart_prop = event.get("dtstart")
    if dtstart_prop is None:
        return []
    dtstart, is_date = _to_date(dtstart_prop.dt)
    if dtstart is None:
        return []
    if dtstart.tzinfo is None:
        dtstart = dtstart.replace(tzinfo=LOCAL_TZ)

    # End: DTEND, else DURATION, else start (all-day → +1 day).
    dtend = None
    dtend_prop = event.get("dtend")
    if dtend_prop is not None and dtend_prop.dt is not None:
        dtend, _ = _to_date(dtend_prop.dt)
        if dtend is not None and dtend.tzinfo is None:
            dtend = dtend.replace(tzinfo=LOCAL_TZ)
    dur = event.get("duration")
    if dur is not None:
        dtend = dtstart + dur.dt
    if dtend is None:
        dtend = dtstart + timedelta(days=1 if is_date else 0)

    # Modified single instance of a recurring series → treat as standalone.
    if event.get("recurrence-id") is not None:
        if dtstart < day_end and dtend > day_start:
            return [(dtstart, dtend, is_date)]
        return []

    rrule_prop = event.get("rrule")
    if rrule_prop is None:
        if dtstart < day_end and dtend > day_start:  # one-off overlapping today
            return [(dtstart, dtend, is_date)]
        return []

    # Recurring: expand within today's window.
    try:
        rule = rrulestr(rrule_prop.to_ical().decode("utf-8"), dtstart=dtstart)
    except Exception:
        if dtstart < day_end and dtend > day_start:
            return [(dtstart, dtend, is_date)]
        return []

    exdates = set()
    exdate_prop = event.get("exdate")
    if exdate_prop is not None:
        dts = getattr(exdate_prop, "dts", None)
        if dts is None:
            dts = exdate_prop.dt if isinstance(exdate_prop.dt, list) else [exdate_prop.dt]
        for ex in dts:
            ex_val, _ = _to_date(getattr(ex, "dt", ex))
            if ex_val is not None:
                exdates.add(ex_val.astimezone(LOCAL_TZ).replace(tzinfo=None))

    out = []
    uid = str(event.get("uid") or "")
    for occ in rule.between(day_start, day_end - timedelta(microseconds=1), inc=True):
        naive = occ.astimezone(LOCAL_TZ).replace(tzinfo=None)
        if naive in exdates:
            continue
        if (uid, naive) in override_keys:
            continue
        occ_end = occ + (dtend - dtstart)
        if occ_end <= day_start or occ >= day_end:
            continue
        out.append((occ, occ_end, is_date))
    return out


def get_calendar():
    """Read configured ICS feeds and return events overlapping today."""
    if not os.path.exists(CONFIG_PATH):
        return {"events": [],
                "error": f"no calendar feeds configured ({CONFIG_PATH})"}
    try:
        with open(CONFIG_PATH) as fh:
            cfg = json.load(fh)
    except (json.JSONDecodeError, OSError) as exc:
        return {"events": [], "error": f"cannot read calendar config: {exc}"}

    feeds = cfg.get("calendars") or []
    if not feeds:
        return {"events": [], "error": "calendar config has no feeds"}

    from icalendar import Calendar

    now = datetime.now(LOCAL_TZ)
    day_start = datetime.combine(now.date(), time.min, tzinfo=LOCAL_TZ)
    day_end = day_start + timedelta(days=1)

    events, errors = [], []
    seen = set()
    for feed in feeds:
        name = feed.get("name") or feed.get("url", "?")
        url = feed.get("url", "")
        try:
            raw = _fetch(url)
            cal = Calendar.from_ical(raw)
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        count = 0
        # Pass 1: collect individually-modified instances (RECURRENCE-ID) so the
        # original series occurrences they replace can be suppressed.
        override_keys = set()
        for component in cal.walk("VEVENT"):
            rid = component.get("recurrence-id")
            if rid is not None and rid.dt is not None and isinstance(rid.dt, datetime):
                uid = str(component.get("uid") or "")
                val = rid.dt
                if val.tzinfo is None:
                    val = val.replace(tzinfo=LOCAL_TZ)
                override_keys.add((uid, val.astimezone(LOCAL_TZ).replace(tzinfo=None)))
        # Pass 2: emit today's occurrences.
        for component in cal.walk("VEVENT"):
            for start, end, all_day in _event_occurrences_today(
                component, day_start, day_end, override_keys
            ):
                summary = str(component.get("summary") or "(no title)")
                location = str(component.get("location") or "")
                key = (summary, start.isoformat())
                if key in seen:
                    continue
                seen.add(key)
                if all_day:
                    start_s, end_s = start.date().isoformat(), end.date().isoformat()
                else:
                    start_s = start.astimezone(LOCAL_TZ).isoformat()
                    end_s = end.astimezone(LOCAL_TZ).isoformat()
                events.append({"summary": summary, "start": start_s, "end": end_s,
                               "location": location, "all_day": all_day, "source": name})
                count += 1
        if count == 0:
            errors.append(f"{name}: no events today")

    events.sort(key=lambda e: e["start"])
    error = None
    if errors and not events:
        error = "; ".join(errors)[:500]
    elif errors:
        error = "partial: " + "; ".join(errors)[:400]
    return {"events": events, "error": error}


# ------------------------------------------------------------------- email --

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
        emails.append({
            "id": env.get("id"),
            "from_name": s0.get("name") or "",
            "from_email": s0.get("email") or "",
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