# TSMC Museum visit availability watcher

Checks the TSMC Museum of Innovation reservation calendar for **January 9, 2027** and emails you if a **Mandarin or English guided tour has at least two spots**. It only reads availability; it never submits a reservation.

The watcher uses the site's calendar and the seat counts shown for each time slot. It checks every 10 minutes and sends one email for the target date. The reservation page is the source of truth; on December 7, 2026 it showed no available tours and marked January 9 as full.

## Run on your Mac

Python 3.10 or later is required.

```sh
cd tsmc_visit_availability_watcher
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
```

Set the email credentials in your shell. For Gmail, use an App Password:

```sh
export EMAIL_USER="your-gmail-address"
export EMAIL_TO="address-to-notify"
export EMAIL_APP_PASSWORD="your-gmail-app-password"
```

Start continuous monitoring (Chromium runs headlessly by default, without opening a window):

```sh
python3 watcher.py
```

The browser is closed after each check and while the watcher waits for the next
interval. Log messages include the local timestamp and UTC offset. Pass `--headed`
to show Chromium during a check while debugging.

Run just one check:

```sh
python3 watcher.py --once
```

Test email delivery without checking the reservation site or recording an alert:

```sh
python3 watcher.py --test-email
```

This sends a clearly labeled test message with a sample slot. It requires the same email environment variables as a real alert.

Use `--target-date YYYY-MM-DD` to change the date, or `--interval-minutes 10` to change the local polling interval. The local `.state/notifications.json` file prevents duplicate alerts; it is ignored by Git.

## Run with GitHub Actions

The included workflow checks every 10 minutes and can also be started manually from the Actions tab. On the repository's **Settings → Secrets and variables → Actions** page, add these repository secrets:

- `EMAIL_USER`: Gmail address used to send the alert
- `EMAIL_TO`: recipient address
- `EMAIL_APP_PASSWORD`: Gmail App Password

The workflow defaults to January 9, 2027. To monitor another date, add a repository variable named `TARGET_DATE` with a `YYYY-MM-DD` value. GitHub Actions caches a marker only after it sends the alert, preventing repeat emails for the same target date.

The site must allow access from the selected runner. If it responds with an access-denied status, the check fails visibly rather than attempting to bypass the site's restrictions; run the watcher locally in a normal browser instead.
