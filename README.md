# iClassPro Enrollment Driver

Find classes through iClassPro's public catalog and enroll through its JWT API. Use the CLI for automation; the local dashboard runs the same CLI.

## Quick start

From the repository root, with Python 3.10 or newer:

```sh
./run_enrollment.sh --help
./run_enrollment.sh --scrape --scrape-days Saturday,Sunday --scrape-locations 'Santa Monica'
./run_enrollment.sh --schedule my-schedule.json --dry-run
```

The wrapper sets up `venv/` and creates `.env` from `.env.example` if needed. For local use, fill in `.env`; for automation, inject `ICLASS_EMAIL`, `ICLASS_PASSWORD`, `ICLASS_STUDENT_ID`, and, if applicable, `ICLASS_PROMO_CODE` from your secret store through the process environment. Don't pass secrets on the command line or commit `.env`. Discovery needs a student ID to build class links but does not log in or touch the cart.

With dependencies installed, `python3 iclasspro.py ...` runs the same CLI directly. `python3 iclasspro_api.py ...` and `--driver api` still work for existing scripts. The older `python3 iclasspro_jwt.py ...` also remains available for enrollment; use `iclasspro.py` for the full CLI.

## Schedule file

Use a UTF-8 JSON array. Each entry can match on day, time, and location, or specify a class-detail URL from discovery:

```json
[
  {"Day": "Monday", "Time": "5:45am", "Location": "El Segundo"},
  {
    "Day": "Sunday",
    "Time": "9:00am",
    "Location": "Santa Monica",
    "url": "https://portal.iclasspro.com/scaq/class-details/12345"
  }
]
```

Replace the example URL with a real class link. `day`, `time`, and `location` also work in lowercase. Use full weekday names and times like `5:45am` or `17:45`. Without a class-detail URL, the driver takes the first catalog entry matching the weekday, time, and location substring; it does not choose a calendar date from the weekday alone. A class-detail URL selects its class ID and takes priority over the match fields. Verify the intended class occurrence before submitting.

## CLI options

For `iclasspro.py` and its wrappers, an explicit flag wins over the process environment, which wins over `.env`, then built-in defaults. Environment booleans accept `1`, `true`, or `yes` (case-insensitive). Always pass `--dry-run` when testing, even if you expect checkout to be off.

| Flag | Environment / default | What it does |
| --- | --- | --- |
| `-h`, `--help` | None | Print help. |
| `--driver api` | Always `api` | Compatibility flag; the only driver is JWT. |
| `--portal SLUG` | `ICLASS_PORTAL`, then the first path segment of `ICLASS_BASE_URL`, then `scaq` | Set the organization for discovery and enrollment. |
| `--base-url URL` | `ICLASS_BASE_URL` or `https://portal.iclasspro.com/scaq/` | Set the base URL recorded in the run report. To choose an organization at the command line, use `--portal`. |
| `--scrape` | Off | List classes from the public catalog instead of enrolling. Read the `CLASSES_JSON:` line for the JSON array. |
| `--scrape-days DAYS` | All days | Discovery only: comma-separated full weekdays, case-insensitive. |
| `--scrape-locations LOCATIONS` | All locations | Discovery only: comma-separated location substrings, case-insensitive. |
| `--schedule PATH` | `ICLASS_SCHEDULE` or `schedules/schedule.json` | Enrollment input. Pass an existing file: the repository ships `schedules/template_schedule.json`, not the default path. |
| `--email EMAIL` | `ICLASS_EMAIL` | Login email; required for enrollment. |
| `--password PASSWORD` | `ICLASS_PASSWORD` | Login password; required for enrollment. Use secret injection instead of the flag. |
| `--student-id ID` | `ICLASS_STUDENT_ID` | Numeric student ID; required for discovery and enrollment. |
| `--promo-code CODE` | `ICLASS_PROMO_CODE` or none | Apply a promo code. An explicit empty string means no promo. |
| `--complete-transaction` | `ICLASS_COMPLETE_TRANSACTION` or off | Submit checkout unless `--dry-run` is set. |
| `--dry-run` | None | Never submit checkout, even if the flag or environment setting above is on. |
| `--send-email` | `ICLASS_SEND_EMAIL` or off | Email the enrollment log to the login email using `ICLASS_SMTP_SERVER`, `ICLASS_SMTP_PORT` (default `587`, STARTTLS), and `ICLASS_EMAIL_APP_PASSWORD`. |
| `--deep-debug` | `ICLASS_DEEP_DEBUG` or off | Enable debug logging for discovery. |
| `--report-path PATH` | `ICLASS_RUN_REPORT` or `run_report.json` | Write the enrollment run report. |

### What to verify after a run

- **Dry run:** Adds classes to the real portal cart but never submits checkout. Enrollment attempts to clear the existing cart first. If classes were added, dry run reports cart totals for the first added location; it doesn't clean up test items afterward. Use a clean cart and remove test items when done.
- **Checkout:** Run `./run_enrollment.sh --schedule my-schedule.json --complete-transaction` only when ready to book. If a promo is supplied, the requested code must be on the cart and the amount due must be exactly $0.00 at checkout. Without a promo, the normal amount can be charged. Successful items can proceed even when another class failed, so check the result before retrying.
- **Automation:** Check the exit status and read a fresh `--report-path` file for class statuses and `critical_error`. `Success` means the class was added to the cart, not that checkout was submitted; `Skipped` can mean already enrolled or a conflicting enrollment. Check the checkout output or portal to verify the booking. The CLI writes `iclasspro.log` separately.

## Python callers

```python
from iclasspro_jwt import enroll

rows, cart_or_checkout = enroll(
    [{"Day": "Monday", "Time": "5:45am", "Location": "El Segundo"}],
    email=email, password=password, student_id=student_id,
    portal="scaq", promo_code=promo_code, complete_transaction=False,
)
```

Pass credentials and config explicitly. `enroll()` does not load `.env`, print a CLI report, or send email. It returns per-class results and a cart or checkout result (or `None` if nothing was added). Login, promo, and checkout errors can raise. Omit `complete_transaction` for a dry run; use `True` only when ready to submit.

## Dashboard

Run `./run_dashboard.sh` and open http://localhost:8000. Enter your iClassPro account details. Build or load a schedule in **Manual Enrollment**, or filter and select classes in **Discover & Enroll**. Leave **Complete Transaction** unchecked while testing. Press Ctrl+C or run `./stop_dashboard.sh` to stop it.

The dashboard saves settings to the local `.env` in plain text. Keep it private and don't expose the dashboard to the internet.
