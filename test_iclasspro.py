import json
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import app
import iclasspro
import iclasspro_jwt as jwt


class DriverTests(unittest.TestCase):
    def test_python_entry_point_uses_explicit_inputs_and_defaults_to_dry_run(self):
        schedule = [{"Day": "Monday", "Time": "5:45am", "Location": "Pool"}]
        with (
            patch.dict(os.environ, {"ICLASS_COMPLETE_TRANSACTION": "1"}),
            patch.object(jwt, "IClassProAPIClient") as client,
            patch.object(jwt, "clear_cart_before_enrollment") as clear,
            patch.object(jwt, "enroll_from_schedule", return_value=([], None)) as run,
        ):
            result = jwt.enroll(
                schedule,
                email="test@example.com",
                password="test",
                student_id=1,
                portal="test-pool",
                promo_code="test-promo",
            )
        client.assert_called_once_with("test@example.com", "test", "test-pool")
        client.return_value.login.assert_called_once()
        clear.assert_called_once_with(
            "test@example.com", "test", "test-pool", schedule=schedule
        )
        run.assert_called_once_with(
            client.return_value,
            schedule,
            1,
            promo_code="test-promo",
            complete_transaction=False,
        )
        self.assertEqual(result, ([], None))

    def test_non_boolean_checkout_mode_is_rejected_before_login(self):
        with patch.object(jwt, "IClassProAPIClient") as client:
            with self.assertRaises(TypeError):
                jwt.enroll(
                    [{}],
                    email="e",
                    password="p",
                    student_id=1,
                    complete_transaction="false",
                )
        client.assert_not_called()

    def test_cli_uses_explicit_flags_and_dry_run_overrides_submit(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "ICLASS_EMAIL": "env",
                    "ICLASS_PASSWORD": "test",
                    "ICLASS_STUDENT_ID": "2",
                    "ICLASS_COMPLETE_TRANSACTION": "1",
                    "ICLASS_SEND_EMAIL": "0",
                },
                clear=True,
            ),
            patch.object(iclasspro, "load_dotenv"),
            patch.object(iclasspro, "_setup_enrollment_logging"),
            patch.object(iclasspro, "enroll", return_value=([], None)) as run,
        ):
            schedule_path = Path(tmp) / "schedule.json"
            schedule_path.write_text('[{"day": "Monday"}]', encoding="utf-8")
            report_path = Path(tmp) / "report.json"
            for mode, want_submit in (
                (["--dry-run"], False),
                (["--complete-transaction"], True),
                (["--complete-transaction", "--dry-run"], False),
            ):
                with patch.object(
                    sys,
                    "argv",
                    [
                        "iclasspro.py",
                        "--email",
                        "flag",
                        "--driver",
                        "api",
                        "--report-path",
                        str(report_path),
                        "--schedule",
                        str(schedule_path),
                        *mode,
                    ],
                ):
                    self.assertEqual(iclasspro.main(), 0)
                self.assertEqual(run.call_args.kwargs["email"], "flag")
                self.assertEqual(run.call_args.kwargs["student_id"], 2)
                self.assertIs(run.call_args.kwargs["complete_transaction"], want_submit)
                self.assertIs(
                    json.loads(report_path.read_text())["complete_transaction"],
                    want_submit,
                )

    def test_dashboard_modes_still_use_the_cli(self):
        base = {"email": "test@example.com", "password": "test", "student_id": 1}
        with patch.dict(os.environ, {"ICLASS_COMPLETE_TRANSACTION": "1"}):
            for mode, flag in (
                (None, "--dry-run"),
                (False, "--dry-run"),
                (True, "--complete-transaction"),
            ):
                args, env = app._enrollment_launch(
                    {**base, "complete_transaction": mode}, "test.json"
                )
                self.assertEqual(Path(args[0]).name, "iclasspro.py")
                self.assertIn(flag, args)
                self.assertEqual(
                    env["ICLASS_COMPLETE_TRANSACTION"], "1" if mode else "0"
                )

    def test_schedule_uses_first_catalog_match(self):
        schedule = [{"dayNumber": 2, "startTime": "5:45 AM"}]
        rows = [
            {"id": i, "name": "Test Pool: Swim", "schedule": schedule} for i in (98, 12)
        ]
        with patch.object(jwt, "_open_api_fetch_classes_all", return_value=rows):
            self.assertIs(
                jwt._match_open_catalog_row(Mock(portal="test"), "Pool", "5:45am", 2),
                rows[0],
            )

    def test_checkout_requires_matching_promo_and_exact_zero(self):
        client = jwt.IClassProAPIClient("test@example.com", "test", "test")
        for code, due, should_submit in (
            ("test-promo", Decimal("0.01"), False),
            ("wrong-promo", Decimal("0"), False),
            ("TEST-PROMO", Decimal("0.00"), True),
        ):
            state = {"promoCodes": [{"code": code}], "totalCartDueAmount": due}
            with (
                self.subTest(code=code, due=due),
                patch.object(client, "validate_cart", return_value=state),
                patch.object(client, "get_payment_methods", return_value=[]),
                patch.object(client, "_post", return_value={}) as post,
            ):
                client.checkout(1, promo_code="test-promo", complete_transaction=False)
                post.assert_not_called()
                if should_submit:
                    client.checkout(1, promo_code="test-promo")
                    self.assertEqual(post.call_args.args[0], "/process-cart/1")
                    self.assertEqual(post.call_args.args[1]["paymentAmount"], 0)
                    self.assertEqual(post.call_args.args[1]["paymentTotal"], 0)
                else:
                    with self.assertRaises(jwt.IClassProAPIError):
                        client.checkout(1, promo_code="test-promo")
                    post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
