# Setup

## Install (recommended)

1. Download [`UniMailWatch-Setup-v1.0.0.exe`](https://github.com/akashgandhar/uni-mail-watch/releases/latest) from the latest GitHub release.
2. Run the installer.
3. Optional installer tasks:
   - Create a desktop shortcut.
   - Start Uni Mail Watch in the system tray at sign-in.

The installer also registers a scheduled task named `UniMailWatch` that runs the background worker twice daily.

## First-run onboarding

On first launch, open **Settings** in the app and fill in:

| Setting | Example | Notes |
| --- | --- | --- |
| `UNI_IMAP_HOST` | `mail.example.edu` | IMAP server hostname. |
| `UNI_IMAP_PORT` | `993` | IMAP SSL port (default `993`). |
| `UNI_USERNAME` | `user@example.edu` | Mailbox username/login. |
| Password | *(your password)* | Stored in Windows Credential Manager when available. |
| `UNI_WEBMAIL_URL` | `https://mail.example.edu` | Optional. Defaults to `https://<UNI_IMAP_HOST>`. |
| `LOOKBACK_DAYS` | `2` | How many days back to scan. |
| `RETENTION_DAYS` | `30` | Local DB/digest retention window. |

Use **Test Connection** to perform a read-only IMAP login and inbox select. Use **Save Settings** to persist the configuration.

## Password storage (`keyring`)

- Default: the password is stored in Windows Credential Manager via the `keyring` service name `UniMailWatch`.
- When keyring storage succeeds, Uni Mail Watch saves `UNI_PASSWORD=` as blank in `.env` so the plaintext password is not kept in the file.
- Fallback: if keyring is unavailable (or fails), the password is saved to `.env` as `UNI_PASSWORD` for development/CI compatibility.
- Reading precedence is: Windows Credential Manager first, then `.env` / environment variables.

## Running Uni Mail Watch

- **Desktop app**: launch Uni Mail Watch from the Start Menu/Desktop shortcut.
- **System tray**: closing the window hides it to the tray; use the tray menu for **Open Dashboard**, **Check Mail Now**, **Open Digests Folder**, and **Quit**.
- **Manual check**: click **Check Mail Now** in the dashboard.

## Uninstall

1. Uninstall Uni Mail Watch from Windows Settings / Apps.
2. The installer removes the scheduled task (`UniMailWatch`).
3. User data in `%LOCALAPPDATA%\UniMailWatch` (such as `.env`, `rules.json`, `mail_state.db`, digests, and logs) may remain so you can keep local history/config. Delete that folder if you want a full cleanup.
