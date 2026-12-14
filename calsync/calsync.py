#!/usr/bin/env python3
"""Mirror busy blocks between two Google calendars using the gws CLI.

Every busy, timed, non-declined event on calendar A gets a private "Busy (A)"
event on calendar B, and vice versa. Mirrors are tagged with private extended
properties so they are never re-mirrored and are removed when the source goes
away. Runs as the default gws account, which has writer access to both.

    calsync.py [--dry-run]

Copy calsync.example.json to calsync.json and fill in your two calendars.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

GWS = os.environ.get("GWS_BIN") or shutil.which("gws") or "gws"
# {"calendar id": "label"}, read from calsync.json (gitignored) or $CALSYNC_CONFIG.
# See calsync.example.json.
CONFIG = os.environ.get("CALSYNC_CONFIG") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "calsync.json")
with open(CONFIG) as f:
    CALENDARS = json.load(f)["calendars"]
PROP_SRC = "calsyncSource"
PROP_ID = "calsyncSourceId"
DAYS_BACK = 1
DAYS_FWD = 90
DRY_RUN = "--dry-run" in sys.argv


def gws(*args, params=None, body=None):
    cmd = [GWS, *args, "--format", "json"]
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body)]
    cwd = None
    if "delete" in args:  # gws 0.22.x errors on empty delete responses unless -o is given
        cmd += ["-o", "delete.out"]
        cwd = tempfile.gettempdir()
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"gws {' '.join(args)} failed: {r.stderr.strip()}")
    out = r.stdout.strip()
    return json.loads(out) if out else {}


def list_events(cal, t_min, t_max):
    params = {
        "calendarId": cal,
        "timeMin": t_min,
        "timeMax": t_max,
        "singleEvents": True,
        "maxResults": 2500,
        "fields": "nextPageToken,items(id,summary,start,end,status,transparency,"
                  "eventType,attendees(self,responseStatus),extendedProperties)",
    }
    items = []
    while True:
        page = gws("calendar", "events", "list", params=params)
        items += page.get("items", [])
        token = page.get("nextPageToken")
        if not token:
            return items
        params["pageToken"] = token


def props(e):
    return e.get("extendedProperties", {}).get("private", {})


def is_mirror(e):
    return PROP_SRC in props(e)


def is_busy(e):
    if e.get("status") != "confirmed":
        return False
    if "dateTime" not in e.get("start", {}):
        return False  # all-day
    if e.get("transparency") == "transparent":
        return False
    if e.get("eventType") in ("workingLocation", "birthday"):
        return False
    for a in e.get("attendees", []):
        if a.get("self") and a.get("responseStatus") == "declined":
            return False
    return True


def utc(s):
    return datetime.fromisoformat(s).astimezone(timezone.utc).isoformat()


def span(e):
    return (utc(e["start"]["dateTime"]), utc(e["end"]["dateTime"]))


def act(label, *args, **kw):
    print(label)
    if not DRY_RUN:
        gws(*args, **kw)


def sync(src, dst, t_min, t_max):
    src_events = [e for e in list_events(src, t_min, t_max) if is_busy(e) and not is_mirror(e)]
    dst_events = list_events(dst, t_min, t_max)
    mirrors = {props(e)[PROP_ID]: e for e in dst_events if props(e).get(PROP_SRC) == src}
    native_spans = {span(e) for e in dst_events if is_busy(e) and not is_mirror(e)}

    wanted = {e["id"]: e for e in src_events if span(e) not in native_spans}
    label = f"Busy ({CALENDARS[src]})"

    for eid, e in wanted.items():
        m = mirrors.get(eid)
        when = f"{e['start']['dateTime']} -> {e['end']['dateTime']}"
        if m is None:
            body = {
                "summary": label,
                "start": e["start"],
                "end": e["end"],
                "visibility": "private",
                "transparency": "opaque",
                "reminders": {"useDefault": False, "overrides": []},
                "extendedProperties": {"private": {PROP_SRC: src, PROP_ID: eid}},
            }
            act(f"  + {dst}: {label} {when}  [{e.get('summary', '')}]",
                "calendar", "events", "insert", params={"calendarId": dst}, body=body)
        elif span(m) != span(e):
            act(f"  ~ {dst}: {label} {when}  [{e.get('summary', '')}]",
                "calendar", "events", "patch",
                params={"calendarId": dst, "eventId": m["id"]},
                body={"start": e["start"], "end": e["end"]})

    for eid, m in mirrors.items():
        if eid not in wanted:
            act(f"  - {dst}: {label} {m['start']['dateTime']} -> {m['end']['dateTime']}",
                "calendar", "events", "delete",
                params={"calendarId": dst, "eventId": m["id"]})


def main():
    now = datetime.now(timezone.utc)
    t_min = (now - timedelta(days=DAYS_BACK)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_max = (now + timedelta(days=DAYS_FWD)).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"calsync {now:%Y-%m-%d %H:%M}Z window {t_min}..{t_max}{' (dry run)' if DRY_RUN else ''}")
    cals = list(CALENDARS)
    for src, dst in ((cals[0], cals[1]), (cals[1], cals[0])):
        print(f"{src} -> {dst}")
        sync(src, dst, t_min, t_max)


if __name__ == "__main__":
    main()
