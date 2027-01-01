"""Pure, display-independent GUI logic helpers.

These functions are used by the CustomTkinter UI and by headless tests.
They must not import tkinter/customtkinter or create any windows.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Sequence

from src.db import StateDB
from src.fetcher import fetch_recent_emails
from src.notifier import notify_new_emails, prune_old_digests
from src.rules import RuleEngine, _PRIORITY_TIERS

RULE_LIST_KEYS = (
    "sender_contains",
    "subject_keywords",
    "body_keywords",
    "attachment_keywords",
)
ALLOWED_TIER_KEYS = set(RULE_LIST_KEYS) | {"suppress_toast"}


def parse_keyword_input(raw: object) -> list[str]:
    """Parse comma/newline-separated user input into a deduped string list.

    - Splits on commas and newlines.
    - Trims whitespace.
    - Drops empty items (including trailing separators).
    - Dedupes case-insensitively while preserving first-seen order/casing.
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        # Accept already-parsed lists (e.g. from JSON) but normalize entries.
        parts = [str(item) for item in raw]
    else:
        text = str(raw)
        parts = re.split(r"[\n,]+", text)

    seen: set[str] = set()
    out: list[str] = []
    for part in parts:
        value = part.strip()
        if not value:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out


def normalize_rule_tier(tier_name: str, tier_data: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize a single rule tier into the canonical rules.json shape."""
    tier_data = tier_data if isinstance(tier_data, dict) else {}
    normalized: dict[str, Any] = {}
    for key in RULE_LIST_KEYS:
        normalized[key] = parse_keyword_input(tier_data.get(key, []))
    suppress = tier_data.get("suppress_toast", tier_name == "IGNORE")
    normalized["suppress_toast"] = bool(suppress)
    return normalized


def normalize_rules_data(data: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Normalize full rules data for all known tiers."""
    data = data if isinstance(data, dict) else {}
    normalized: dict[str, dict[str, Any]] = {}
    for tier in _PRIORITY_TIERS:
        raw_tier = data.get(tier, {})
        normalized[tier] = normalize_rule_tier(tier, raw_tier if isinstance(raw_tier, dict) else {})
    return normalized


def parse_rules_json_text(raw_text: str) -> dict[str, Any]:
    """Parse rules JSON text and return a dict, or raise a clear ValueError."""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})") from exc
    if not isinstance(data, dict):
        raise ValueError("Rules JSON must be an object.")
    return data


def validate_rules_data(data: object) -> tuple[bool, str]:
    """Validate rules data structure before saving.

    Returns (ok, error_message). error_message is empty on success.
    """
    if not isinstance(data, dict):
        return False, "Rules must be a JSON object."

    missing_tiers = [tier for tier in _PRIORITY_TIERS if tier not in data]
    if missing_tiers:
        return False, f"Missing required tier keys: {', '.join(missing_tiers)}"

    for tier in _PRIORITY_TIERS:
        tier_data = data.get(tier)
        if not isinstance(tier_data, dict):
            return False, f"Tier '{tier}' must be an object."

        unknown = set(tier_data.keys()) - ALLOWED_TIER_KEYS
        if unknown:
            return False, f"Tier '{tier}' has unknown keys: {', '.join(sorted(unknown))}"

        for key in RULE_LIST_KEYS:
            value = tier_data.get(key, [])
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                return False, f"{tier}.{key} must be a list of non-empty strings."

        suppress = tier_data.get("suppress_toast")
        if not isinstance(suppress, bool):
            return False, f"{tier}.suppress_toast must be true or false."

    return True, ""


def save_rules_file(path: str | Path, data: dict[str, Any]) -> tuple[bool, str]:
    """Validate and atomically-ish save rules JSON (no overwrite on invalid input).

    The file is only written after validation passes. JSON is pretty-printed and
    UTF-8 encoded.
    """
    path = Path(path)
    ok, error = validate_rules_data(data)
    if not ok:
        return False, error

    normalized = normalize_rules_data(data)
    # Ensure parent exists (rules.json lives in repo root normally).
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(normalized, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")

    # Verify it loads with the real RuleEngine (catches structural issues).
    RuleEngine(path)
    return True, ""


def filter_inbox_items(
    items: Sequence[dict[str, Any]],
    *,
    query: str = "",
    priority: str = "ALL",
) -> list[dict[str, Any]]:
    """Filter inbox items by priority/status pill and case-insensitive subject/sender search."""
    needle = (query or "").strip().casefold()
    wanted = (priority or "ALL").strip().upper() or "ALL"
    filtered: list[dict[str, Any]] = []
    for item in items:
        item_priority = str(item.get("priority") or "NORMAL").upper()
        is_new = not bool(int(item.get("reviewed") or 0))
        if wanted == "NEW":
            if not is_new:
                continue
        elif wanted != "ALL" and item_priority != wanted:
            continue
        haystack = f"{item.get('subject', '')} {item.get('sender', '')}".casefold()
        if needle and needle not in haystack:
            continue
        filtered.append(dict(item) if not isinstance(item, dict) else item)
    return filtered


def run_mail_check(
    *,
    config: Any = None,
    config_factory: Callable[[], Any] | None = None,
    rules_path: str | Path,
    digest_dir: str | Path,
    fetch_fn: Callable[..., Sequence[Any]] = fetch_recent_emails,
    notify_fn: Callable[..., Any] = notify_new_emails,
    prune_digests_fn: Callable[..., Any] = prune_old_digests,
) -> dict[str, Any]:
    """Run one mail-check pipeline using injected dependencies.

    This is the display-independent worker core. It opens short-lived DB
    connections (context managers) so it is safe to run in a background thread.
    """
    if config is None:
        if config_factory is None:
            raise ValueError("config or config_factory is required")
        config = config_factory()

    rules_path = Path(rules_path)
    digest_dir = Path(digest_dir)
    rule_engine = RuleEngine(rules_path)

    emails = list(
        fetch_fn(
            config.imap_host,
            config.imap_port,
            config.username,
            config.password,
            config.lookback_days,
        )
    )

    with StateDB(config.db_path) as db:
        new_emails = [email for email in emails if not db.is_seen(email.message_id)]

    digest_path = None
    urgent_found = False
    if new_emails:
        classified = [(email, rule_engine.evaluate(email)) for email in new_emails]
        urgent_found = any(match.priority == "URGENT" for _, match in classified)
        webmail_url = getattr(config, "webmail_url", "")
        if webmail_url:
            digest_path = notify_fn(
                classified, digest_directory=digest_dir, webmail_url=webmail_url
            )
        else:
            digest_path = notify_fn(classified, digest_directory=digest_dir)
        if digest_path is None:
            raise RuntimeError("Notifier did not create a digest for new emails.")

        with StateDB(config.db_path) as db:
            for email in new_emails:
                db.mark_seen(email.message_id, email.subject, email.sender, email.date_str)

    with StateDB(config.db_path) as db:
        pruned_records = db.prune_old_records(config.retention_days)
    pruned_digests = prune_digests_fn(config.retention_days, digest_dir)

    parts = [f"Fetched {len(emails)} message(s), {len(new_emails)} new."]
    if digest_path:
        parts.append(f"Digest: {Path(digest_path).name}.")
    if pruned_records or pruned_digests:
        parts.append(f"Pruned {pruned_records} DB row(s), {len(pruned_digests)} digest(s).")
    if not new_emails:
        parts.append("No new unseen mail.")

    return {
        "message": " ".join(parts),
        "fetched": len(emails),
        "new": len(new_emails),
        "digest_path": str(digest_path) if digest_path else None,
        "urgent_found": urgent_found,
        "pruned_records": pruned_records,
        "pruned_digests": list(pruned_digests) if pruned_digests else [],
    }


def run_mail_check_worker(
    *,
    config: Any = None,
    config_factory: Callable[[], Any] | None = None,
    rules_path: str | Path,
    digest_dir: str | Path,
    fetch_fn: Callable[..., Sequence[Any]] = fetch_recent_emails,
    notify_fn: Callable[..., Any] = notify_new_emails,
    prune_digests_fn: Callable[..., Any] = prune_old_digests,
    on_complete: Callable[[bool, str, dict[str, Any] | None], None],
    state: dict[str, Any] | None = None,
) -> "threading.Thread":
    """Run the mail-check pipeline on a daemon background thread.

    The worker always reports completion via on_complete(ok, message, result)
    and never leaves state['running'] stuck True, even when fetch/check fails.
    """
    import threading

    if state is None:
        state = {"running": False}

    def worker() -> None:
        state["running"] = True
        try:
            result = run_mail_check(
                config=config,
                config_factory=config_factory,
                rules_path=rules_path,
                digest_dir=digest_dir,
                fetch_fn=fetch_fn,
                notify_fn=notify_fn,
                prune_digests_fn=prune_digests_fn,
            )
            on_complete(True, result["message"], result)
        except Exception as exc:
            on_complete(False, f"Error: {exc}", None)
        finally:
            state["running"] = False

    thread = threading.Thread(target=worker, daemon=True, name="mail-check-worker")
    thread.start()
    return thread
