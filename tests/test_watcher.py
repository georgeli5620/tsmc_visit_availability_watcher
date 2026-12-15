from datetime import date
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from watcher import (
    TourSlot,
    WatcherError,
    matching_slots,
    notification_already_sent,
    parse_arguments,
    run_browser_check,
    save_notification_state,
    send_email,
    target_cell_position,
)


class MatchingSlotsTests(unittest.TestCase):
    def test_accepts_either_guided_language_with_at_least_two_spots(self) -> None:
        payload = {
            "availableTime": {
                "items": [
                    {"guide": "2", "spaceLeft": "2", "time": "09:00"},
                    {"guide": 3, "spaceLeft": 5, "time": "13:00"},
                    {"guide": 2, "spaceLeft": 1, "time": "15:00"},
                    {"guide": 5, "spaceLeft": 12, "time": "10:00"},
                ]
            }
        }

        self.assertEqual(
            [
                (slot.language, slot.time, slot.remaining_seats)
                for slot in matching_slots(payload)
            ],
            [("Mandarin", "09:00", 2), ("English", "13:00", 5)],
        )

    def test_rejects_malformed_slot_response(self) -> None:
        with self.assertRaises(WatcherError):
            matching_slots({"availableTime": {"items": None}})


class TargetCellPositionTests(unittest.TestCase):
    def test_finds_enabled_target_day(self) -> None:
        groups = [
            {
                "month": "December",
                "year": 2026,
                "cells": [{"day": "9", "enabled": False}],
            },
            {
                "month": "January",
                "year": 2027,
                "cells": [{"day": "9", "enabled": True}],
            },
        ]

        self.assertEqual(target_cell_position(groups, date(2027, 1, 9)), (1, 0))

    def test_returns_none_for_unavailable_target_day(self) -> None:
        groups = [
            {
                "month": "January",
                "year": 2027,
                "cells": [{"day": "9", "enabled": False}],
            }
        ]

        self.assertIsNone(target_cell_position(groups, date(2027, 1, 9)))

    def test_errors_when_target_month_is_not_shown(self) -> None:
        with self.assertRaises(WatcherError):
            target_cell_position([], date(2027, 1, 9))


class NotificationStateTests(unittest.TestCase):
    def test_records_notification_for_target_date_only(self) -> None:
        with TemporaryDirectory() as directory:
            state_file = Path(directory) / "notifications.json"
            target = date(2027, 1, 9)

            self.assertFalse(notification_already_sent(state_file, target))
            save_notification_state(state_file, target)

            self.assertTrue(notification_already_sent(state_file, target))
            self.assertFalse(
                notification_already_sent(state_file, date(2027, 1, 10))
            )


class EmailTests(unittest.TestCase):
    @patch.dict(
        os.environ,
        {
            "EMAIL_USER": "sender@gmail.com",
            "EMAIL_TO": "recipient@example.com",
            "EMAIL_APP_PASSWORD": "test-app-password",
        },
    )
    @patch("watcher.smtplib.SMTP_SSL")
    def test_sends_labeled_test_email(self, smtp_ssl) -> None:
        smtp = smtp_ssl.return_value.__enter__.return_value

        send_email(
            date(2027, 1, 9),
            [TourSlot(time="09:00", language="Mandarin", remaining_seats=2)],
            test_mode=True,
        )

        smtp.login.assert_called_once_with("sender@gmail.com", "test-app-password")
        email = smtp.send_message.call_args.args[0]
        self.assertEqual(email["To"], "recipient@example.com")
        self.assertIn("TEST:", email["Subject"])
        self.assertIn("This is a test email only", email.get_content())
        self.assertIn("No reservation availability was checked", email.get_content())


class ArgumentParsingTests(unittest.TestCase):
    @patch("sys.argv", ["watcher.py"])
    @patch.dict(os.environ, {}, clear=True)
    def test_headless_mode_is_the_default(self) -> None:
        self.assertTrue(parse_arguments().headless)

    @patch("sys.argv", ["watcher.py", "--headed"])
    @patch.dict(os.environ, {}, clear=True)
    def test_headed_mode_can_be_enabled_for_debugging(self) -> None:
        self.assertFalse(parse_arguments().headless)


class BrowserLifecycleTests(unittest.TestCase):
    @patch("watcher.check_once", return_value=False)
    def test_closes_browser_after_unavailable_result(self, check_once) -> None:
        playwright = MagicMock()

        result = run_browser_check(
            playwright, date(2027, 1, 9), Path("state.json"), headless=False
        )

        self.assertFalse(result)
        playwright.chromium.launch.assert_called_once_with(headless=False)
        check_once.assert_called_once()
        playwright.chromium.launch.return_value.close.assert_called_once()

    @patch("watcher.check_once", return_value=True)
    def test_closes_browser_after_available_result(self, check_once) -> None:
        playwright = MagicMock()

        result = run_browser_check(
            playwright, date(2027, 1, 9), Path("state.json"), headless=False
        )

        self.assertTrue(result)
        check_once.assert_called_once()
        playwright.chromium.launch.return_value.close.assert_called_once()

    @patch("watcher.check_once", side_effect=RuntimeError("test failure"))
    def test_closes_browser_when_check_raises(self, check_once) -> None:
        playwright = MagicMock()

        with self.assertRaisesRegex(RuntimeError, "test failure"):
            run_browser_check(
                playwright, date(2027, 1, 9), Path("state.json"), headless=True
            )

        check_once.assert_called_once()
        playwright.chromium.launch.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
