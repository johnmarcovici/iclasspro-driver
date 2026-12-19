#!/usr/bin/env python3
from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL")

import argparse
import json
import logging
import os
import sys
import smtplib
from typing import Any, Optional
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

from dotenv import load_dotenv

from iclasspro_catalog import (
    _default_portal_slug,
    _open_api_fetch_classes_all,
    _open_row_to_discovery,
)
from iclasspro_jwt import enroll

logger = logging.getLogger(__name__)


def send_log_email(
    log_file_path,
    to_addr,
    from_addr,
    app_password,
    smtp_server,
    smtp_port,
    summary_data=None,
):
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


def scrape_classes_open(
    portal_slug: str,
    student_id: int,
    days: Optional[list] = None,
    locations: Optional[list] = None,
) -> list:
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
    _setup_logging_http(logging.DEBUG if args.deep_debug else logging.INFO)

    if not args.student_id:
        logger.error("--student-id required (or ICLASS_STUDENT_ID env var).")
        return 1

    portal_slug = args.portal or _default_portal_slug()

    days = (
        [d.strip() for d in args.scrape_days.split(",")] if args.scrape_days else None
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


def _setup_enrollment_logging(log_file: str = "iclasspro.log") -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s - %(levelname)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)
    file_handler = logging.FileHandler(log_file, mode="w")
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root_logger.addHandler(stream_handler)


def _api_summary_to_report_rows(summary: list) -> list:
    return [
        {
            "class": {
                "day": row.get("day", ""),
                "time": row.get("time", ""),
                "location": row.get("location", ""),
            },
            "status": row.get("status", "Unknown"),
            "error": row.get("details", "") if row.get("status") != "Success" else "",
        }
        for row in summary
    ]


def _finalize_api_enrollment_run(
    args: argparse.Namespace,
    summary: list,
    *,
    run_started_at: str,
    main_exception: Optional[Exception] = None,
    log_file: str = "iclasspro.log",
) -> None:
    summary_data = _api_summary_to_report_rows(summary)
    report_path = getattr(args, "report_path", None) or os.getenv(
        "ICLASS_RUN_REPORT", "run_report.json"
    )
    try:
        counts = {
            "total": len(summary_data),
            "success": sum(1 for r in summary_data if r.get("status") == "Success"),
            "skipped": sum(1 for r in summary_data if r.get("status") == "Skipped"),
            "failed": sum(1 for r in summary_data if r.get("status") == "Failed"),
        }
        report = {
            "mode": "enrollment",
            "driver": "api",
            "started_at": run_started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "base_url": getattr(args, "base_url", None),
            "schedule_path": getattr(args, "schedule", None),
            "complete_transaction": (args.complete_transaction and not args.dry_run),
            "summary": counts,
            "results": summary_data,
            "critical_error": str(main_exception) if main_exception else None,
        }
        with open(report_path, "w", encoding="utf-8") as rf:
            json.dump(report, rf, indent=2)
        logger.info("Run report written to %s.", report_path)
    except Exception as report_err:
        logger.warning("Failed to write run report: %s", report_err)

    if getattr(args, "send_email", False):
        logger.info("Email sending is enabled. Checking credentials...")
        to_addr = args.email
        from_addr = args.email
        app_password = os.getenv("ICLASS_EMAIL_APP_PASSWORD")
        smtp_server = os.getenv("ICLASS_SMTP_SERVER")
        smtp_port = int(os.getenv("ICLASS_SMTP_PORT", "587"))
        if all([to_addr, from_addr, app_password, smtp_server]):
            send_log_email(
                log_file,
                to_addr,
                from_addr,
                app_password,
                smtp_server,
                smtp_port,
                summary_data=summary_data,
            )
        else:
            logger.warning(
                "Cannot send log email. Missing one or more required environment variables."
            )


def run_enrollment_cli(args: argparse.Namespace) -> int:
    if not all([args.email, args.password, args.student_id]):
        logger.error(
            "Missing required environment variables or arguments: "
            "ICLASS_EMAIL, ICLASS_PASSWORD, ICLASS_STUDENT_ID"
        )
        return 1
    if not args.schedule:
        logger.error("--schedule required for enrollment.")
        return 1

    log_file = "iclasspro.log"
    _setup_enrollment_logging(log_file)

    run_started_at = datetime.now(timezone.utc).isoformat()
    logger.info("Starting iClassPro API enrollment for email: %s", args.email)
    logger.info("Student ID: %s", args.student_id)
    logger.info(
        "Send email enabled (effective): %s", bool(getattr(args, "send_email", False))
    )

    portal_slug = args.portal or _default_portal_slug()
    summary: list = []
    main_exception: Optional[Exception] = None
    exit_code = 1

    try:
        student_id = int(args.student_id)
        with open(args.schedule, encoding="utf-8") as fh:
            schedule = json.load(fh)

        effective_complete = args.complete_transaction and not args.dry_run
        if args.dry_run and args.complete_transaction:
            logger.info("Dry-run flag enabled; overriding complete-transaction.")

        summary, checkout_result = enroll(
            schedule,
            email=args.email,
            password=args.password,
            student_id=student_id,
            portal=portal_slug,
            promo_code=args.promo_code,
            complete_transaction=effective_complete,
        )

        print("\n=== Enrollment Run Report ===")
        for row in summary:
            icon = {"Success": "\u2714", "Skipped": "\u27f3", "Failed": "\u2718"}.get(
                row.get("status"), "?"
            )
            print(f"  {icon} [{row.get('status', '?'):8s}] {row.get('label', '')}")
            if row.get("details") and row.get("status") != "Success":
                print(f"             {row['details']}")

        if checkout_result is not None:
            print("\n=== Checkout ===")
            print(json.dumps(checkout_result, indent=2, default=str)[:2000])

        failed = sum(1 for r in summary if r.get("status") == "Failed")
        print(
            f"\nSummary: "
            f"{sum(1 for r in summary if r.get('status') == 'Success')} added, "
            f"{sum(1 for r in summary if r.get('status') == 'Skipped')} skipped, "
            f"{failed} failed."
        )
        exit_code = 0 if failed == 0 else 1
    except Exception as exc:
        main_exception = exc
        logger.critical("A critical error occurred: %s", exc)
    finally:
        _finalize_api_enrollment_run(
            args,
            summary,
            run_started_at=run_started_at,
            main_exception=main_exception,
            log_file=log_file,
        )

    return exit_code


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="iClassPro Enrollment Bot")
    parser.add_argument("--driver", choices=["api"], help=argparse.SUPPRESS)
    parser.add_argument(
        "--portal",
        type=str,
        default=os.getenv("ICLASS_PORTAL"),
        help="Organization slug for discovery and enrollment (default: scaq).",
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.getenv("ICLASS_BASE_URL", "https://portal.iclasspro.com/scaq/"),
        help="Portal base URL recorded in the enrollment report.",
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

    return run_enrollment_cli(args)


if __name__ == "__main__":
    sys.exit(main())
