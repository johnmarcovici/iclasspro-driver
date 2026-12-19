# iClassPro Enrollment Driver

Find classes through iClassPro's public catalog and enroll through its JWT API, from a local dashboard or the command line.

## Dashboard

Run `./run_dashboard.sh` and open http://localhost:8000. The script installs dependencies on first run.

1. Enter your iClassPro email, password, student ID, and a promo code if you have one.
2. Build or load a schedule in **Manual Enrollment**, or filter the catalog in **Discover & Enroll** and select classes from the results.
3. Leave **Complete Transaction** unchecked while testing. Then run the schedule or enroll the selected classes.

Settings are saved to the local `.env` file in plain text. Keep it private and don't expose the dashboard to the internet.

## Command line

Set your account details in `.env` using `.env.example` as a guide. Replace `your-schedule.json` with the schedule you want to test.

```sh
./run_enrollment.sh --schedule your-schedule.json --dry-run
./run_enrollment.sh --scrape --scrape-days Saturday,Sunday
./run_enrollment.sh --help
```

`iclasspro_api.py` and `--driver api` still work for existing scripts.

## Dry runs and checkout

- A dry run adds classes to the portal cart so you can check the result, but doesn't submit checkout. Existing cart contents may be cleared at the start. Review the cart after testing.
- To finalize from the CLI, use `--complete-transaction` or set `ICLASS_COMPLETE_TRANSACTION=1`. `--dry-run` overrides either setting.
- When you supply a promo code, checkout requires the matching code to be applied and the amount due to be exactly $0.00. If either check fails, the driver stops before checkout. Without a promo code, checkout can charge the normal amount.
