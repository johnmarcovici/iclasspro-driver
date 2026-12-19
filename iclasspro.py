#!/usr/bin/env python3
from __future__ import annotations

import warnings

# Must run before any urllib3 import (including NotOpenSSLWarning).
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

import argparse
import json
import logging
import os
import re
import sys
import smtplib
from typing import Any, Optional
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote, urlparse

import requests

from dotenv import load_dotenv


# --- Basic Setup ---
# Load environment variables from .env file
load_dotenv(override=True)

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
logger = logging.getLogger(__name__)


# --- Email Function ---
def send_log_email(
    log_file_path,
    to_addr,
    from_addr,
    app_password,
    smtp_server,
    smtp_port,
    summary_data=None,
):
    """Reads the log file, prepends a summary, and sends its content in an email."""
    try:
        with open(log_file_path, "r") as f:
            log_content = f.read()

            success_count = sum(
                1 for item in summary_data if item.get("status") == "Success"
            )
            skipped_count = sum(
                1 for item in summary_data if item.get("status") == "Skipped"
            )
            total_count = len(summary_data)
            if success_count + skipped_count == total_count:
                subject_text = f"Added {success_count} of {total_count} classes" + (
                    f" ({skipped_count} skipped)" if skipped_count else ""
                )
            else:
                subject_text = (
                    f"Enrollment Report: {success_count}/{total_count} Successful"
                    + (f", {skipped_count} skipped" if skipped_count else "")
                )

            msg = MIMEMultipart("alternative")
            msg["Subject"] = f"iClassPro: {subject_text}"
            msg["From"] = from_addr
            msg["To"] = to_addr

            text_content = f"iClassPro: {subject_text}\n\n"
            html_content = f"<h2>iClassPro: {subject_text}</h2>"

        if summary_data:
            text_content += "Summary:\n"
            html_content += (
                "<h3>Summary:</h3>"
                "<table border='1' cellpadding='5' style='border-collapse: collapse;'>"
                "<tr><th>Day</th><th>Time</th><th>Location</th><th>Status</th><th>Error</th></tr>"
            )
            for item in summary_data:
                cls = {k.lower(): v for k, v in item.get("class", {}).items()}
                status = item.get("status", "Unknown")
                error = item.get("error", "")
                day = cls.get("day", "")
                time_str = cls.get("time", "")
                location = cls.get("location", "")
                text_content += f"- {day} {time_str} at {location}: {status} {error}\n"
                html_content += f"<tr><td>{day}</td><td>{time_str}</td><td>{location}</td><td>{status}</td><td>{error}</td></tr>"

            text_content += "\n\nFull Log:\n"
            html_content += "</table><h3>Full Log:</h3>"

        text_content += log_content
        html_content += (
            f"<pre style='background: #f4f4f4; padding: 10px;'>{log_content}</pre>"
        )

        msg.attach(MIMEText(text_content, "plain"))
        msg.attach(MIMEText(html_content, "html"))

        logger.info("Connecting to SMTP server to send log email...")
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(from_addr, app_password)
            server.send_message(msg)
        logger.info("Log email sent successfully.")

    except Exception as e:
        logger.error(f"Failed to send log email: {e}")


# =============================================================================
# Open API — class discovery (public catalog; no authentication)
# =============================================================================

OPEN_API_BASE = "https://app.iclasspro.com/api/open/v1"

_PLAIN_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(am|pm)", re.IGNORECASE)
_OPEN_PLAIN_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*([AP]M)$", re.IGNORECASE)


def _default_portal_slug() -> str:
    """Org slug (first path segment of the portal URL), e.g. ``scaq`` for ``/scaq/classes``."""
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


# ---------------------------------------------------------------------------
# Time helpers (Open API schedule strings)
# ---------------------------------------------------------------------------
def _http_normalize_schedule_time(raw: str) -> str:
    """Normalise a time string to canonical 'H:MMam' form."""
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
    """Convert Open API times like '10:30AM' to schedule-friendly '10:30am'."""
    raw = (raw or "").strip()
    m = _OPEN_PLAIN_TIME_RE.match(raw.replace(" ", ""))
    if m:
        h, mn, ap = int(m.group(1)), m.group(2), m.group(3).lower()
        return f"{h}:{mn}{ap}"
    return _http_normalize_schedule_time(raw)


# ---------------------------------------------------------------------------
# Open API (no authentication — used for class discovery / scrape)
# ---------------------------------------------------------------------------
def _open_api_fetch_classes_all(org_slug: str) -> list:
    """Paginate GET ``/api/open/v1/{slug}/classes``."""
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
    """Map one Open API class row to the shape emitted by iclasspro.py scrape + UI."""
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


def scrape_classes_open(
    portal_slug: str,
    student_id: int,
    days: Optional[list] = None,
    locations: Optional[list] = None,
) -> list:
    """Discover classes via the public Open API (no JWT login required)."""
    days_norm = [d.strip().lower() for d in (days or []) if d.strip()]
    locs_norm = [l.strip().lower() for l in (locations or []) if l.strip()]

    logger.info("Fetching class catalog from Open API (org=%s)...", portal_slug)
    rows = _open_api_fetch_classes_all(portal_slug)
    seen: set[Any] = set()
    results = []

    for row in rows:
        cid = row.get("id")
        if not (row.get("schedule") or []):
            logger.debug("Skipping class id=%s (no schedule)", cid)
            continue
        entry = _open_row_to_discovery(row, portal_slug, student_id)

        if days_norm and entry["Day"].lower() not in days_norm:
            continue
        if locs_norm:
            loc_l = entry["Location"].lower()
            if not any(lf in loc_l for lf in locs_norm):
                continue

        if cid in seen:
            continue
        seen.add(cid)
        results.append(entry)
        print(
            f"  [{entry['Day']}] {entry['Location']} at {entry['Time']}"
            f"  (id={cid}, instructor={entry['Instructor']})"
        )

    return results


def _setup_logging_http(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )


def open_api_discovery_cli(args: argparse.Namespace) -> int:
    """Discover classes via the public Open API (``--scrape``)."""
    _setup_logging_http(logging.DEBUG if args.deep_debug else logging.INFO)

    if not args.student_id:
        logger.error("--student-id required (or ICLASS_STUDENT_ID env var).")
        return 1

    portal_slug = args.portal or _default_portal_slug()

    days = (
        [d.strip() for d in args.scrape_days.split(",")]
        if args.scrape_days
        else None
    )
    locations = (
        [l.strip() for l in args.scrape_locations.split(",")]
        if args.scrape_locations
        else None
    )
    print("\n=== Available Classes ===")
    try:
        found = scrape_classes_open(
            portal_slug, args.student_id, days=days, locations=locations
        )
    except requests.HTTPError as exc:
        logger.error("Open API request failed: %s", exc)
        if exc.response is not None:
            logger.error("Response: %s", exc.response.text[:500])
        return 1
    print(f"CLASSES_JSON:{json.dumps(found)}", flush=True)
    print(f"\nFound {len(found)} class(es) matching filters.")
    return 0


def main():
    """Main execution function."""
    parser = argparse.ArgumentParser(description="iClassPro Enrollment Bot")
    # Keep explicit --driver api invocations working for existing scripts.
    parser.add_argument("--driver", choices=["api"], help=argparse.SUPPRESS)
    parser.add_argument(
        "--portal",
        type=str,
        default=os.getenv("ICLASS_PORTAL"),
        help="Org slug for Open API discovery (--scrape); optional if ICLASS_BASE_URL is set.",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.getenv("ICLASS_BASE_URL", "https://portal.iclasspro.com/scaq/"),
        help="Portal base URL",
    )
    parser.add_argument(
        "--scrape",
        action="store_true",
        default=False,
        help="Discover classes via the public Open API and print JSON (no browser).",
    )
    parser.add_argument(
        "--scrape-days",
        type=str,
        default="",
        help=(
            "Comma-separated list of days to include during scrape "
            "(e.g. 'Sunday,Monday').  Empty means all days."
        ),
    )
    parser.add_argument(
        "--scrape-locations",
        type=str,
        default="",
        help=(
            "Comma-separated list of locations to include during scrape "
            "(e.g. 'Culver,El Segundo').  Empty means all locations."
        ),
    )
    parser.add_argument(
        "--schedule",
        type=str,
        default=os.getenv("ICLASS_SCHEDULE", "schedules/schedule.json"),
        help="Path to schedule JSON file",
    )
    parser.add_argument(
        "--email", type=str, default=os.getenv("ICLASS_EMAIL"), help="Login email"
    )
    parser.add_argument(
        "--password",
        type=str,
        default=os.getenv("ICLASS_PASSWORD"),
        help="Login password",
    )
    parser.add_argument(
        "--student-id",
        type=int,
        default=os.getenv("ICLASS_STUDENT_ID"),
        help="Student ID",
    )
    parser.add_argument(
        "--promo-code",
        type=str,
        default=os.getenv("ICLASS_PROMO_CODE", ""),
        help="Promo code",
    )
    parser.add_argument(
        "--complete-transaction",
        action="store_true",
        default=os.getenv("ICLASS_COMPLETE_TRANSACTION", "0").lower()
        in ("1", "true", "yes"),
        help="If set, submit the transaction.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Force dry-run mode (never submit the transaction).",
    )
    parser.add_argument(
        "--send-email",
        action="store_true",
        default=os.getenv("ICLASS_SEND_EMAIL", "0").lower() in ("1", "true", "yes"),
        help="If set, send the log file via email after completion.",
    )
    parser.add_argument(
        "--deep-debug",
        action="store_true",
        default=os.getenv("ICLASS_DEEP_DEBUG", "0").lower() in ("1", "true", "yes"),
        help="Enable debug logging for class discovery.",
    )
    parser.add_argument(
        "--report-path",
        type=str,
        default=os.getenv("ICLASS_RUN_REPORT", "run_report.json"),
        help="Path to write the structured run report JSON.",
    )
    args = parser.parse_args()
    if args.scrape:
        return open_api_discovery_cli(args)

    from iclasspro_jwt import run_api_enrollment

    return run_api_enrollment(args)



if __name__ == "__main__":
    sys.exit(main())
