import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Pattern

from .fetcher import FetchedEmail
from src.paths import get_rules_path


_PRIORITY_TIERS = ("URGENT", "ACADEMIC", "CLUB", "IGNORE")
_LOGGER = logging.getLogger("uni_mail_watch.rules")


@dataclass
class RuleMatch:
    priority: str = "NORMAL"
    matched_tags: list[str] = field(default_factory=list)
    suppress_toast: bool = False


@dataclass(frozen=True)
class _TierRules:
    sender_contains: tuple[str, ...]
    subject_patterns: tuple[tuple[str, Pattern[str]], ...]
    body_patterns: tuple[tuple[str, Pattern[str]], ...]
    attachment_patterns: tuple[tuple[str, tuple[str, ...]], ...]
    suppress_toast: bool


# Underscores, hyphens, dots and any other punctuation separate the "words" of
# an attachment name, so ``CS2042_Exam_Timetable_2026.pdf`` and
# ``exam-timetable.pdf`` both expose the token ``timetable``.
_ATTACHMENT_SEPARATORS = re.compile(r"[\W_]+")


def _attachment_tokens(value: str) -> tuple[str, ...]:
    """Split an attachment name or keyword into case-folded word tokens."""
    return tuple(
        token for token in _ATTACHMENT_SEPARATORS.split(value.casefold()) if token
    )


def _contains_token_sequence(
    haystack: tuple[str, ...],
    needle: tuple[str, ...],
) -> bool:
    """Return True when ``needle`` appears contiguously in ``haystack``.

    Comparing whole tokens keeps word boundaries intact: ``viva`` matches
    ``viva-group-list.xlsx`` but not ``revival_poster.png``, and ``repeat``
    does not match ``unrepeatable_demo.zip``.
    """
    if not needle or len(needle) > len(haystack):
        return False
    width = len(needle)
    return any(
        haystack[index : index + width] == needle
        for index in range(len(haystack) - width + 1)
    )


def _keyword_pattern(keyword: str) -> Pattern[str]:
    """Compile a case-insensitive matcher requiring whole words at word edges.

    A ``\\b`` anchor is only meaningful next to a word character, so the
    lookarounds are applied per edge. This keeps ``exam`` from matching
    ``example`` while still letting keywords such as ``C++`` or ``moodle@``
    match their literal text.
    """

    starts_with_word = bool(re.match(r"\w", keyword[0]))
    ends_with_word = bool(re.match(r"\w", keyword[-1]))
    prefix = r"(?<!\w)" if starts_with_word else ""
    suffix = r"(?!\w)" if ends_with_word else ""
    return re.compile(prefix + re.escape(keyword) + suffix, re.IGNORECASE)


class RuleEngine:
    def __init__(self, rules_path: str | Path | None = None) -> None:
        self.rules_path = Path(rules_path) if rules_path is not None else get_rules_path()
        self._tiers = self._load_rules()

    def _load_rules(self) -> dict[str, _TierRules]:
        try:
            with self.rules_path.open(encoding="utf-8") as rules_file:
                configured_rules = json.load(rules_file)
        except FileNotFoundError:
            _LOGGER.warning(
                "Rules file %s was not found; emails will use NORMAL priority.",
                self.rules_path,
            )
            return {}

        if not isinstance(configured_rules, dict):
            raise ValueError(f"Rules file {self.rules_path} must contain a JSON object.")

        tiers: dict[str, _TierRules] = {}
        for tier_name in _PRIORITY_TIERS:
            tier_config = configured_rules.get(tier_name, {})
            if not isinstance(tier_config, dict):
                raise ValueError(
                    f"Rule tier {tier_name} in {self.rules_path} must be an object."
                )

            sender_contains = self._string_list(
                tier_name, "sender_contains", tier_config
            )
            subject_keywords = self._string_list(
                tier_name, "subject_keywords", tier_config
            )
            body_keywords = self._string_list(tier_name, "body_keywords", tier_config)
            attachment_keywords = self._string_list(
                tier_name, "attachment_keywords", tier_config
            )
            suppress_toast = tier_config.get("suppress_toast", tier_name == "IGNORE")
            if not isinstance(suppress_toast, bool):
                raise ValueError(
                    f"{tier_name}.suppress_toast in {self.rules_path} must be boolean."
                )

            tiers[tier_name] = _TierRules(
                sender_contains=tuple(value.casefold() for value in sender_contains),
                subject_patterns=tuple(
                    (value, _keyword_pattern(value)) for value in subject_keywords
                ),
                body_patterns=tuple(
                    (value, _keyword_pattern(value)) for value in body_keywords
                ),
                attachment_patterns=tuple(
                    (value, _attachment_tokens(value))
                    for value in attachment_keywords
                ),
                suppress_toast=suppress_toast,
            )
        return tiers

    def _string_list(
        self,
        tier_name: str,
        field_name: str,
        tier_config: dict[str, object],
    ) -> list[str]:
        values = tier_config.get(field_name, [])
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value.strip() for value in values
        ):
            raise ValueError(
                f"{tier_name}.{field_name} in {self.rules_path} "
                "must be a list of non-empty strings."
            )
        return [value.strip() for value in values]

    def evaluate(self, email: FetchedEmail) -> RuleMatch:
        sender = email.sender.casefold()
        # Older or hand-written FetchedEmail values may omit the list entirely.
        attachment_names = getattr(email, "attachments", None) or []
        attachment_tokens = tuple(
            _attachment_tokens(name) for name in attachment_names
        )
        for tier_name in _PRIORITY_TIERS:
            tier_rules = self._tiers.get(tier_name)
            if tier_rules is None:
                continue

            matched_tags: list[str] = []
            matched_tags.extend(
                f"sender:{trigger.lstrip('@')}"
                for trigger in tier_rules.sender_contains
                if trigger in sender
            )
            matched_tags.extend(
                f"subject:{keyword}"
                for keyword, pattern in tier_rules.subject_patterns
                if pattern.search(email.subject)
            )
            matched_tags.extend(
                f"body:{keyword}"
                for keyword, pattern in tier_rules.body_patterns
                if pattern.search(email.snippet)
            )
            matched_tags.extend(
                f"attachment:{keyword}"
                for keyword, tokens in tier_rules.attachment_patterns
                if any(
                    _contains_token_sequence(name_tokens, tokens)
                    for name_tokens in attachment_tokens
                )
            )
            if matched_tags:
                return RuleMatch(
                    priority=tier_name,
                    matched_tags=matched_tags,
                    suppress_toast=tier_rules.suppress_toast,
                )

        return RuleMatch()
