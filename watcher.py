from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Page


BOOKING_URL = "https://www.tsmcmoi.com/en/bookOnline_pickDate"
GUIDED_TOURS = {2: "Mandarin", 3: "English"}
OTHER_GUIDE_IDS = {1, 4, 5}
DEFAULT_TARGET_DATE = "2027-01-09"
DEFAULT_STATE_FILE = Path(".state/notifications.json")


class WatcherError(RuntimeError):
    pass


def log(message: str, *, error: bool = False) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    stream = sys.stderr if error else sys.stdout
    print(f"[{timestamp}] {message}", file=stream, flush=True)


@dataclass(frozen=True)
class TourSlot:
    time: str
    language: str
    remaining_seats: int


def target_cell_position(
    groups: list[dict[str, Any]], target: date
) -> tuple[int, int] | None:
    month_names = (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    )
    target_month = month_names[target.month - 1]

    for group_index, group in enumerate(groups):
        if group.get("month") != target_month or group.get("year") != target.year:
            continue
        for cell_index, cell in enumerate(group.get("cells", [])):
            if cell.get("day") == str(target.day):
                return (group_index, cell_index) if cell.get("enabled") else None
        raise WatcherError(f"The calendar does not contain {target.isoformat()}.")

    raise WatcherError(
        f"The reservation calendar is not showing {target.strftime('%B %Y')}."
    )


def matching_slots(
    payload: Any, minimum_seats: int = 2
) -> list[TourSlot]:
    if not isinstance(payload, dict) or not isinstance(
        payload.get("availableTime"), dict
    ):
        raise WatcherError("The reservation site returned an unexpected slots response.")

    items = payload["availableTime"].get("items")
    if not isinstance(items, list):
        raise WatcherError("The reservation site returned no valid slot list.")

    slots: list[TourSlot] = []
    for item in items:
        if not isinstance(item, dict):
            raise WatcherError("The reservation site returned a malformed tour slot.")
        try:
            guide_id = int(item["guide"])
        except (KeyError, TypeError, ValueError) as error:
            raise WatcherError("A tour slot has an invalid guide type.") from error

        if guide_id in OTHER_GUIDE_IDS:
            continue
        if guide_id not in GUIDED_TOURS:
            raise WatcherError(f"The site returned an unrecognized guide type: {guide_id}.")

        try:
            remaining_seats = int(item["spaceLeft"])
            slot_time = str(item["time"]).strip()
        except (KeyError, TypeError, ValueError) as error:
            raise WatcherError("A guided tour slot has invalid availability details.") from error

        if not slot_time:
            raise WatcherError("A guided tour slot is missing its time.")
        if remaining_seats >= minimum_seats:
            slots.append(
                TourSlot(
                    time=slot_time,
                    language=GUIDED_TOURS[guide_id],
                    remaining_seats=remaining_seats,
                )
            )
    return slots


def inspect_target_date(page: Page, target: date) -> list[TourSlot]:
    response = page.goto(BOOKING_URL, wait_until="domcontentloaded", timeout=30_000)
    if response is None:
        raise WatcherError("The reservation page did not return an HTTP response.")
    if not response.ok:
        raise WatcherError(
            f"The reservation page returned HTTP {response.status}; "
            "check the site manually before retrying."
        )

    consent_button = page.get_by_role("button", name="Only Necessary", exact=True)
    if consent_button.is_visible():
        consent_button.click()

    calendar = page.locator(".ui-datepicker-group")
    calendar.first.wait_for(state="visible", timeout=15_000)
    groups = calendar.evaluate_all(
        """groups => groups.map(group => ({
            month: group.querySelector(".ui-datepicker-month")?.textContent?.trim(),
            year: Number(group.querySelector(".ui-datepicker-year")?.textContent),
            cells: Array.from(group.querySelectorAll("tbody td")).map(cell => ({
                day: cell.querySelector(".ui-state-default")?.textContent?.trim() || null,
                enabled: Boolean(cell.querySelector("a.ui-state-default"))
            }))
        }))"""
    )
    position = target_cell_position(groups, target)
    if position is None:
        return []

    group_index, cell_index = position
    date_id = target.strftime("%Y%m%d")
    date_cell = (
        calendar.nth(group_index)
        .locator("tbody td")
        .nth(cell_index)
        .locator("a.ui-state-default")
    )
    expected_url_part = f"/res?type=booktime&id={date_id}"
    with page.expect_response(
        lambda candidate: expected_url_part in candidate.url, timeout=20_000
    ) as response_info:
        date_cell.click()

    slots_response = response_info.value
    if not slots_response.ok:
        raise WatcherError(
            f"The reservation site's slots request returned HTTP {slots_response.status}."
        )
    try:
        payload = slots_response.json()
    except ValueError as error:
        raise WatcherError("The reservation site's slots response was not valid JSON.") from error
    return matching_slots(payload)


def notification_already_sent(state_file: Path, target: date) -> bool:
    if not state_file.exists():
        return False
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WatcherError(f"Could not read notification state at {state_file}.") from error
    if not isinstance(state, dict):
        raise WatcherError(f"Notification state at {state_file} is malformed.")
    return state.get("date") == target.isoformat() and state.get("sent") is True


def save_notification_state(state_file: Path, target: date) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = state_file.with_suffix(f"{state_file.suffix}.tmp")
    try:
        temporary_file.write_text(
            json.dumps({"date": target.isoformat(), "sent": True}) + "\n",
            encoding="utf-8",
        )
        temporary_file.replace(state_file)
    except OSError as error:
        raise WatcherError(f"Could not save notification state to {state_file}.") from error


def send_email(
    target: date, slots: list[TourSlot], *, test_mode: bool = False
) -> None:
    user = os.environ.get("EMAIL_USER")
    recipient = os.environ.get("EMAIL_TO")
    password = os.environ.get("EMAIL_APP_PASSWORD")
    if not user or not recipient or not password:
        message_type = "Test email" if test_mode else "Availability was found"
        raise WatcherError(
            f"{message_type}, but email is not configured. Set EMAIL_USER, "
            "EMAIL_TO, and EMAIL_APP_PASSWORD."
        )

    message = EmailMessage()
    if test_mode:
        message["Subject"] = "TEST: TSMC Museum watcher email"
        message.set_content(
            "This is a test email only. No reservation availability was checked "
            "or found.\n\n"
            f"Sample alert for {target.isoformat()}:\n"
            + "\n".join(
                f"- {slot.time}: {slot.language} tour, "
                f"{slot.remaining_seats} spot(s) remaining"
                for slot in slots
            )
            + f"\n\nReservation page:\n{BOOKING_URL}\n"
        )
    else:
        message["Subject"] = (
            f"TSMC Museum: {target.isoformat()} has 2+ spots available"
        )
        slot_lines = "\n".join(
            f"- {slot.time}: {slot.language} tour, "
            f"{slot.remaining_seats} spot(s) remaining"
            for slot in slots
        )
        message.set_content(
            f"Availability was found for {target.isoformat()} at the TSMC Museum of "
            f"Innovation:\n\n{slot_lines}\n\n"
            f"Please complete the reservation manually:\n{BOOKING_URL}\n"
        )
    message["From"] = user
    message["To"] = recipient

    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    try:
        port = int(os.environ.get("SMTP_PORT", "465"))
    except ValueError as error:
        raise WatcherError("SMTP_PORT must be a valid port number.") from error
    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as smtp:
            smtp.login(user, password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as error:
        raise WatcherError(f"Could not send email using {host}:{port}: {error}") from error


def write_action_output(notification_sent: bool) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as output:
            output.write(f"notification_sent={str(notification_sent).lower()}\n")


def check_once(page: Page, target: date, state_file: Path) -> bool:
    log(f"Checking availability for {target}.")
    slots = inspect_target_date(page, target)
    if not slots:
        log(f"No matching Mandarin/English slots with 2+ seats on {target}.")
        write_action_output(False)
        return False

    for slot in slots:
        log(
            f"{slot.time}: {slot.language} tour, "
            f"{slot.remaining_seats} spot(s) remaining"
        )
    if notification_already_sent(state_file, target):
        log("An availability notification was already sent for this date.")
        write_action_output(False)
        return False

    send_email(target, slots)
    save_notification_state(state_file, target)
    log("Availability email sent.")
    write_action_output(True)
    return True


def run_browser_check(
    playwright: Any, target: date, state_file: Path, *, headless: bool
) -> bool:
    browser = playwright.chromium.launch(headless=headless)
    try:
        page = browser.new_page()
        return check_once(page, target, state_file)
    finally:
        browser.close()


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Monitor TSMC Museum tour availability.")
    parser.add_argument(
        "--target-date",
        default=os.environ.get("TARGET_DATE", DEFAULT_TARGET_DATE),
        help="Visit date in YYYY-MM-DD format (default: 2027-01-09).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=Path(os.environ.get("STATE_FILE", str(DEFAULT_STATE_FILE))),
        help="Path used to prevent duplicate alerts.",
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=int(os.environ.get("CHECK_INTERVAL_MINUTES", "10")),
        help="Delay between checks in continuous mode (default: 10).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one check and exit instead of polling continuously.",
    )
    display_mode = parser.add_mutually_exclusive_group()
    display_mode.add_argument(
        "--headless",
        dest="headless",
        action="store_true",
        help="Run Chromium without opening a window (the default).",
    )
    display_mode.add_argument(
        "--headed",
        dest="headless",
        action="store_false",
        help="Show the Chromium window for debugging.",
    )
    parser.set_defaults(headless=os.environ.get("HEADLESS", "true").lower() == "true")
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Send a labeled sample email without checking the site or saving alert state.",
    )
    arguments = parser.parse_args()
    try:
        arguments.target_date = date.fromisoformat(arguments.target_date)
    except ValueError:
        parser.error("--target-date must use YYYY-MM-DD format.")
    if arguments.interval_minutes < 1:
        parser.error("--interval-minutes must be at least 1.")
    return arguments


def main() -> int:
    arguments = parse_arguments()
    if arguments.test_email:
        try:
            send_email(
                arguments.target_date,
                [TourSlot(time="09:00", language="Mandarin", remaining_seats=2)],
                test_mode=True,
            )
        except WatcherError as error:
            log(f"Watcher error: {error}", error=True)
            return 1
        log(f"Test email sent to {os.environ['EMAIL_TO']}.")
        return 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log(
            "Playwright is required. Install requirements.txt and run "
            "'python -m playwright install chromium'.",
            error=True,
        )
        return 1

    try:
        with sync_playwright() as playwright:
            while True:
                run_browser_check(
                    playwright,
                    arguments.target_date,
                    arguments.state_file,
                    headless=arguments.headless,
                )
                if arguments.once:
                    break
                log(f"Checking again in {arguments.interval_minutes} minutes.")
                time.sleep(arguments.interval_minutes * 60)
    except WatcherError as error:
        log(f"Watcher error: {error}", error=True)
        write_action_output(False)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
