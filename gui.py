"""Desktop GUI entry point for Uni Mail Watch.

Run with:
    python gui.py

This GUI reuses the existing modules in src/ (config, fetcher, rules, db, notifier)
and does not duplicate IMAP, SQLite, or rule-matching logic.
"""

from src.paths import ensure_default_config
from src.ui.app import main


if __name__ == "__main__":
    # Frozen builds get a local editable rules.json in the data dir on first run.
    try:
        ensure_default_config()
    except OSError:
        pass
    main()
