# Uni Mail Watch

Uni Mail Watch is a local-first, zero-LLM background email monitor for Windows. It connects to your university mailbox over IMAP in read-only mode, classifies new messages with local JSON rules, and notifies you with Windows toasts and Markdown digests.

## Key features

- **Read-only IMAP monitoring**: messages are opened with `BODY.PEEK[]` and the inbox is selected read-only. Uni Mail Watch does not mark mail as read, move messages, or send mail.
- **Zero LLM / no cloud processing**: classification is deterministic and local, driven by `rules.json`.
- **Windows Credential Manager by default**: the mailbox password is stored in Windows Credential Manager via `keyring` when available. `.env` is kept as a development/CI fallback.
- **Local SQLite deduplication**: seen message IDs are stored in a local `mail_state.db` so the same mail is not reported twice.
- **Toast notifications + Markdown digests**: new matches can raise a Windows toast and are always written to a local daily digest in `digests/`.
- **Runs quietly on Windows**: use the desktop app/tray, or register the scheduled task for twice-daily checks.

## Quick links

- [Download the latest Windows installer](https://github.com/akashgandhar/uni-mail-watch/releases/latest) (`UniMailWatch-Setup-v1.0.0.exe`)
- [Setup guide](setup.md)
- [Rules guide](rules.md)
- [Development guide](development.md)

## How it works

1. Uni Mail Watch reads configuration from Settings / `.env`.
2. It connects to the configured IMAP server using SSL and fetches recent messages.
3. Rules are evaluated locally in fixed priority order.
4. New unseen messages are recorded in SQLite, a digest is written, and a toast is shown (unless suppressed by the matching rule).
