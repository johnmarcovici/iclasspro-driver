from __future__ import annotations

import json
import os
import re
from urllib.parse import quote, urlparse

import requests

WEEK_DAYS = [
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
]
DAY_TO_QUERY_INDEX = {name.lower(): idx for idx, name in enumerate(WEEK_DAYS, start=1)}


OPEN_API_BASE = "https://app.iclasspro.com/api/open/v1"

_PLAIN_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(am|pm)", re.IGNORECASE)
_OPEN_PLAIN_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*([AP]M)$", re.IGNORECASE)


def _default_portal_slug() -> str:
    env_portal = (os.getenv("ICLASS_PORTAL") or "").strip()
    if env_portal:
        return env_portal
    base = (os.getenv("ICLASS_BASE_URL") or "").strip()
    if base:
        try:
            path = urlparse(base).path.strip("/")
            if path:
                return path.split("/")[0]
        except Exception:
            pass
    return "scaq"


def _http_normalize_schedule_time(raw: str) -> str:
    raw = raw.strip().lower().replace(" ", "")
    m = _PLAIN_TIME_RE.match(raw)
    if m:
        h, mn, period = int(m.group(1)), m.group(2), m.group(3).lower()
        return f"{h}:{mn}{period}"
    if ":" in raw and len(raw) == 5:
        h_str, mn = raw.split(":")
        h = int(h_str)
        period = "am" if h < 12 else "pm"
        if h == 0:
            h = 12
        elif h > 12:
            h -= 12
        return f"{h}:{mn}{period}"
    return raw


def _normalize_open_time(raw: str) -> str:
    raw = (raw or "").strip()
    m = _OPEN_PLAIN_TIME_RE.match(raw.replace(" ", ""))
    if m:
        h, mn, ap = int(m.group(1)), m.group(2), m.group(3).lower()
        return f"{h}:{mn}{ap}"
    return _http_normalize_schedule_time(raw)


def _open_api_fetch_classes_all(org_slug: str) -> list:
    slug = org_slug.strip().strip("/")
    url = f"{OPEN_API_BASE}/{slug}/classes"
    out: list = []
    page = 1
    limit = 80
    while True:
        resp = requests.get(url, params={"limit": limit, "page": page}, timeout=45)
        resp.raise_for_status()
        body = resp.json()
        rows = body.get("data") or []
        out.extend(rows)
        total = int(body.get("totalRecords") or 0)
        if not rows or page * limit >= total:
            break
        page += 1
    return out


def _open_row_to_discovery(row: dict, portal_slug: str, student_id: int) -> dict:
    name = (row.get("name") or "").strip()
    sched_list = row.get("schedule") or []
    sched = sched_list[0] if sched_list else {}
    day_num = int(sched.get("dayNumber") or 0)
    day_name = WEEK_DAYS[day_num - 1] if 1 <= day_num <= 7 else ""
    time_str = _normalize_open_time(str(sched.get("startTime") or ""))

    location = ""
    colon = name.find(":")
    if colon > 0:
        location = name[:colon].strip()

    instructors = row.get("instructors") or []
    instructor = str(instructors[0]).strip() if instructors else ""

    cid = row.get("id")
    filters_json = json.dumps({"students": str(student_id), "days": str(day_num)})
    base = f"https://portal.iclasspro.com/{portal_slug.strip('/').strip()}/"
    class_url = ""
    if cid is not None:
        class_url = (
            f"{base.rstrip('/')}/class-details/{cid}"
            f"?selectedStudents={student_id}&filters={quote(filters_json)}"
        )

    return {
        "name": name,
        "Location": location,
        "Day": day_name,
        "Time": time_str,
        "url": class_url,
        "Instructor": instructor,
    }
