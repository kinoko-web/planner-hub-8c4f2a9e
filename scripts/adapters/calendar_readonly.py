"""
STRICTLY READ-ONLY iPhone / iCloud Calendar adapter.

Supported modes:
1. iCloud shared calendar URLs (`webcal://` or `https://` .ics feeds) — HTTP GET only.
2. iCloud CalDAV (`https://caldav.icloud.com/`) with App-Specific Password — PROPFIND/REPORT/GET only.
3. Local `.ics` file path (for offline demos & tests).

SAFETY INVARIANT: Write methods (PUT, POST, DELETE, MKCALENDAR) are strictly forbidden and never implemented.
"""

from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scripts.core.config import JST, get_env

ALLOWED_HTTP_METHODS = frozenset({"GET", "PROPFIND", "REPORT"})

ICS_BYDAY_MAP = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _readonly_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 20,
) -> bytes:
    """Execute an HTTP request while strictly enforcing read-only methods."""
    upper = method.upper()
    if upper not in ALLOWED_HTTP_METHODS:
        raise PermissionError(
            f"Read-only calendar policy violation: HTTP method '{upper}' is forbidden."
        )
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=upper)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _unfold_ics_lines(ics_text: str) -> list[str]:
    """Unfold RFC 5545 folded lines (CRLF/LF followed by space or tab)."""
    normalized = ics_text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _unescape_ics_text(text: str) -> str:
    return (
        text.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _parse_ics_datetime(value: str, params: dict[str, str]) -> tuple[datetime, bool]:
    """Parse DTSTART/DTEND into an Asia/Tokyo datetime and all_day boolean."""
    v = value.strip()
    if params.get("VALUE") == "DATE" or (len(v) == 8 and v.isdigit()):
        d = date(int(v[0:4]), int(v[4:6]), int(v[6:8]))
        return datetime(d.year, d.month, d.day, 0, 0, tzinfo=JST), True

    tzid = params.get("TZID")
    if v.endswith("Z"):
        dt = datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.astimezone(JST), False

    if len(v) >= 15 and "T" in v:
        dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
        if tzid:
            try:
                tz = ZoneInfo(tzid)
            except Exception:
                tz = JST
            return dt.replace(tzinfo=tz).astimezone(JST), False
        return dt.replace(tzinfo=JST), False

    # Fallback date-only
    d = date.fromisoformat(v[:10])
    return datetime(d.year, d.month, d.day, 0, 0, tzinfo=JST), True


def _parse_ics_duration(dur_str: str) -> timedelta:
    m = re.match(r"^[+-]?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", dur_str.strip())
    if not m:
        return timedelta(hours=1)
    weeks = int(m.group(1) or 0)
    days = int(m.group(2) or 0)
    hours = int(m.group(3) or 0)
    mins = int(m.group(4) or 0)
    secs = int(m.group(5) or 0)
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=mins, seconds=secs)


def _expand_rrule(
    start_dt: datetime,
    duration: timedelta,
    rrule_str: str,
    exdates: set[date],
    win_start: date,
    win_end: date,
) -> list[tuple[datetime, datetime, str]]:
    """Expand common RFC 5545 RRULEs (DAILY, WEEKLY, MONTHLY) into [win_start, win_end]."""
    parts: dict[str, str] = {}
    for kv in rrule_str.split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            parts[k.upper()] = v.upper()

    freq = parts.get("FREQ")
    interval = max(1, int(parts.get("INTERVAL", "1")))
    count_limit = int(parts["COUNT"]) if "COUNT" in parts and parts["COUNT"].isdigit() else None
    until_dt: datetime | None = None
    if "UNTIL" in parts:
        try:
            until_dt, _ = _parse_ics_datetime(parts["UNTIL"], {})
        except Exception:
            until_dt = None

    byday_list: list[int] = []
    if "BYDAY" in parts:
        for token in parts["BYDAY"].split(","):
            code = token[-2:]
            if code in ICS_BYDAY_MAP:
                byday_list.append(ICS_BYDAY_MAP[code])

    occurrences: list[tuple[datetime, datetime, str]] = []
    emitted_total = 0
    max_scan_end = min(until_dt.date(), win_end) if until_dt else win_end

    if freq == "DAILY":
        cur = start_dt
        while cur.date() <= max_scan_end:
            if until_dt and cur > until_dt:
                break
            emitted_total += 1
            if count_limit is not None and emitted_total > count_limit:
                break
            if cur.date() >= win_start and cur.date() not in exdates:
                occurrences.append((cur, cur + duration, cur.strftime("%Y%m%dT%H%M%S")))
            cur += timedelta(days=interval)

    elif freq == "WEEKLY":
        target_wds = sorted(set(byday_list)) if byday_list else [start_dt.weekday()]
        week_monday = start_dt.date() - timedelta(days=start_dt.weekday())
        while week_monday <= max_scan_end:
            for wd in target_wds:
                cand_date = week_monday + timedelta(days=wd)
                if cand_date < start_dt.date():
                    continue
                cand_dt = datetime.combine(cand_date, start_dt.timetz())
                if until_dt and cand_dt > until_dt:
                    return occurrences
                emitted_total += 1
                if count_limit is not None and emitted_total > count_limit:
                    return occurrences
                if win_start <= cand_date <= win_end and cand_date not in exdates:
                    occurrences.append((cand_dt, cand_dt + duration, cand_dt.strftime("%Y%m%dT%H%M%S")))
            week_monday += timedelta(days=7 * interval)

    elif freq == "MONTHLY":
        y, m = start_dt.year, start_dt.month
        while date(y, m, 1) <= max_scan_end:
            try:
                cand_date = date(y, m, start_dt.day)
            except ValueError:
                cand_date = None
            if cand_date and cand_date >= start_dt.date():
                cand_dt = datetime.combine(cand_date, start_dt.timetz())
                if until_dt and cand_dt > until_dt:
                    break
                emitted_total += 1
                if count_limit is not None and emitted_total > count_limit:
                    break
                if win_start <= cand_date <= win_end and cand_date not in exdates:
                    occurrences.append((cand_dt, cand_dt + duration, cand_dt.strftime("%Y%m%dT%H%M%S")))
            total_months = (y * 12 + (m - 1)) + interval
            y, m = divmod(total_months, 12)
            m += 1
    else:
        if win_start <= start_dt.date() <= win_end:
            occurrences.append((start_dt, start_dt + duration, ""))

    return occurrences


def parse_ics_content(
    ics_text: str,
    window_start: date,
    window_end: date,
    default_calendar_name: str = "iPhone",
    source_type: str = "ics",
) -> list[dict[str, Any]]:
    """Parse an iCalendar (.ics) payload into Asia/Tokyo events within [window_start, window_end]."""
    lines = _unfold_ics_lines(ics_text)
    cal_name = default_calendar_name
    in_event = False
    props: list[tuple[str, dict[str, str], str]] = []
    events: list[dict[str, Any]] = []

    def _flush_event(ev_props: list[tuple[str, dict[str, str], str]]) -> None:
        uid = ""
        summary = "(無題の予定)"
        dtstart: tuple[datetime, bool] | None = None
        dtend: tuple[datetime, bool] | None = None
        duration: timedelta | None = None
        rrule: str | None = None
        recurrence_id = ""
        status = ""
        exdates: set[date] = set()

        for name, params, val in ev_props:
            if name == "UID":
                uid = val.strip()
            elif name == "SUMMARY":
                summary = _unescape_ics_text(val.strip()) or "(無題の予定)"
            elif name == "DTSTART":
                dtstart = _parse_ics_datetime(val, params)
            elif name == "DTEND":
                dtend = _parse_ics_datetime(val, params)
            elif name == "DURATION":
                duration = _parse_ics_duration(val)
            elif name == "RRULE":
                rrule = val.strip()
            elif name == "RECURRENCE-ID":
                recurrence_id = val.strip()
            elif name == "STATUS":
                status = val.strip().upper()
            elif name == "EXDATE":
                for piece in val.split(","):
                    try:
                        ex_dt, _ = _parse_ics_datetime(piece, params)
                        exdates.add(ex_dt.date())
                    except Exception:
                        pass

        if status == "CANCELLED" or not dtstart:
            return

        start_dt, all_day = dtstart
        if dtend:
            end_dt = dtend[0]
        elif duration:
            end_dt = start_dt + duration
        else:
            end_dt = start_dt + (timedelta(days=1) if all_day else timedelta(hours=1))

        if end_dt <= start_dt:
            end_dt = start_dt + (timedelta(days=1) if all_day else timedelta(minutes=30))

        ev_uid = uid or hashlib.sha1(f"{summary}|{start_dt.isoformat()}".encode()).hexdigest()[:16]
        ev_dur = end_dt - start_dt

        if rrule and not recurrence_id:
            expanded = _expand_rrule(start_dt, ev_dur, rrule, exdates, window_start, window_end)
            for occ_s, occ_e, rec_id in expanded:
                events.append(
                    {
                        "uid": ev_uid,
                        "recurrence_id": rec_id,
                        "calendar_name": cal_name,
                        "summary": summary,
                        "start_at": occ_s.isoformat(),
                        "end_at": occ_e.isoformat(),
                        "all_day": all_day,
                        "source_type": source_type,
                    }
                )
        else:
            ev_end_date = (end_dt - timedelta(seconds=1)).date()
            if ev_end_date >= window_start and start_dt.date() <= window_end:
                events.append(
                    {
                        "uid": ev_uid,
                        "recurrence_id": recurrence_id,
                        "calendar_name": cal_name,
                        "summary": summary,
                        "start_at": start_dt.isoformat(),
                        "end_at": end_dt.isoformat(),
                        "all_day": all_day,
                        "source_type": source_type,
                    }
                )

    for line in lines:
        if not line:
            continue
        if line == "BEGIN:VEVENT":
            in_event = True
            props = []
            continue
        if line == "END:VEVENT":
            if in_event:
                _flush_event(props)
            in_event = False
            props = []
            continue
        if ":" not in line:
            continue
        left, val = line.split(":", 1)
        parts = left.split(";")
        prop_name = parts[0].upper()
        params: dict[str, str] = {}
        for p in parts[1:]:
            if "=" in p:
                pk, pv = p.split("=", 1)
                params[pk.upper()] = pv.strip('"')

        if not in_event and prop_name == "X-WR-CALNAME" and val.strip():
            cal_name = _unescape_ics_text(val.strip())
        elif in_event:
            props.append((prop_name, params, val))

    return events


def fetch_ics_url_readonly(
    url: str,
    window_start: date,
    window_end: date,
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch a shared iCloud `webcal://` or `https://` .ics feed using HTTP GET only."""
    http_url = re.sub(r"^webcal://", "https://", url.strip(), flags=re.IGNORECASE)
    raw = _readonly_request(
        http_url,
        method="GET",
        headers={"User-Agent": "PlannerHubReadOnlySync/1.0"},
    )
    text = raw.decode("utf-8", errors="replace")
    source_key = "ics:" + hashlib.sha256(http_url.encode("utf-8")).hexdigest()[:12]
    events = parse_ics_content(text, window_start, window_end, source_type="ics")
    return source_key, events


def fetch_local_ics_readonly(
    file_path: str | Path,
    window_start: date,
    window_end: date,
) -> tuple[str, list[dict[str, Any]]]:
    """Read a local `.ics` file for offline testing / demos."""
    p = Path(file_path)
    text = p.read_text(encoding="utf-8", errors="replace")
    source_key = f"file:{p.name}"
    events = parse_ics_content(text, window_start, window_end, source_type="ics_file")
    return source_key, events


def _caldav_auth_header(username: str, app_password: str) -> str:
    token = base64.b64encode(f"{username}:{app_password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _extract_href(xml_bytes: bytes, tag_suffix: str) -> str | None:
    root = ET.fromstring(xml_bytes)
    for elem in root.iter():
        if elem.tag.endswith(tag_suffix):
            for child in elem.iter():
                if child.tag.endswith("href") and child.text:
                    return child.text.strip()
    return None


def fetch_caldav_readonly(
    window_start: date,
    window_end: date,
    base_url: str | None = None,
    username: str | None = None,
    app_password: str | None = None,
    include_names: list[str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """
    Fetch events from iCloud CalDAV using strictly read-only PROPFIND & REPORT queries.
    Requires an Apple Account App-Specific Password.
    """
    base = (base_url or get_env("ICLOUD_CALDAV_URL", "https://caldav.icloud.com/")).rstrip("/") + "/"
    user = username or get_env("ICLOUD_CALDAV_USERNAME")
    pwd = app_password or get_env("ICLOUD_CALDAV_APP_PASSWORD")
    if not user or not pwd:
        raise ValueError("ICLOUD_CALDAV_USERNAME and ICLOUD_CALDAV_APP_PASSWORD are required for CalDAV sync.")

    auth = _caldav_auth_header(user, pwd)
    common_headers = {
        "Authorization": auth,
        "Content-Type": "application/xml; charset=utf-8",
        "User-Agent": "PlannerHubReadOnlyCalDAV/1.0",
    }

    # Step 1: Discover current-user-principal (PROPFIND Depth: 0)
    principal_body = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
    )
    resp1 = _readonly_request(base, method="PROPFIND", headers={**common_headers, "Depth": "0"}, body=principal_body)
    principal_href = _extract_href(resp1, "current-user-principal")
    if not principal_href:
        raise RuntimeError("CalDAV: could not discover current-user-principal.")
    principal_url = urllib.parse.urljoin(base, principal_href)

    # Step 2: Discover calendar-home-set (PROPFIND Depth: 0)
    home_body = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        b'<d:prop><c:calendar-home-set/></d:prop></d:propfind>'
    )
    resp2 = _readonly_request(principal_url, method="PROPFIND", headers={**common_headers, "Depth": "0"}, body=home_body)
    home_href = _extract_href(resp2, "calendar-home-set")
    if not home_href:
        raise RuntimeError("CalDAV: could not discover calendar-home-set.")
    home_url = urllib.parse.urljoin(principal_url, home_href)

    # Step 3: List calendar collections (PROPFIND Depth: 1)
    list_body = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        b'<d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>'
    )
    resp3 = _readonly_request(home_url, method="PROPFIND", headers={**common_headers, "Depth": "1"}, body=list_body)
    root3 = ET.fromstring(resp3)

    calendars: list[tuple[str, str]] = []
    for resp_el in root3.iter():
        if not resp_el.tag.endswith("response"):
            continue
        href = ""
        name = "iCloud"
        is_cal = False
        for child in resp_el.iter():
            if child.tag.endswith("href") and child.text and not href:
                href = child.text.strip()
            elif child.tag.endswith("displayname") and child.text:
                name = child.text.strip()
            elif child.tag.endswith("calendar"):
                is_cal = True
        if is_cal and href:
            if include_names and name not in include_names:
                continue
            calendars.append((urllib.parse.urljoin(home_url, href), name))

    # Step 4: REPORT calendar-query for [window_start, window_end]
    utc_start = datetime(window_start.year, window_start.month, window_start.day, 0, 0, tzinfo=JST).astimezone(timezone.utc)
    utc_end = datetime(window_end.year, window_end.month, window_end.day, 23, 59, 59, tzinfo=JST).astimezone(timezone.utc)
    report_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range start="{utc_start.strftime("%Y%m%dT%H%M%SZ")}" '
        f'end="{utc_end.strftime("%Y%m%dT%H%M%SZ")}"/>'
        '</c:comp-filter></c:comp-filter></c:filter>'
        '</c:calendar-query>'
    ).encode("utf-8")

    all_events: list[dict[str, Any]] = []
    for cal_url, cal_name in calendars:
        try:
            resp4 = _readonly_request(
                cal_url,
                method="REPORT",
                headers={**common_headers, "Depth": "1"},
                body=report_body,
            )
        except Exception:
            continue
        root4 = ET.fromstring(resp4)
        for el in root4.iter():
            if el.tag.endswith("calendar-data") and el.text:
                all_events.extend(
                    parse_ics_content(
                        el.text,
                        window_start=window_start,
                        window_end=window_end,
                        default_calendar_name=cal_name,
                        source_type="caldav",
                    )
                )

    source_key = "caldav:" + hashlib.sha256(user.encode("utf-8")).hexdigest()[:12]
    return source_key, all_events
