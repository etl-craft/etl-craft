"""Parse, validate, and translate ``CFG_LOAD_RULES.DATE_FORMAT`` and ``TIME_ZONE``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from etl_craft.core.enums_load_rules import EpochFormat
from etl_craft.core.errors import MetadataError

# Ordered longest-first so HH24 matches before HH, MONTH before MON, FF6 before FF.
FORMAT_TOKENS: tuple[str, ...] = (
    "MONTH",
    "YYYY",
    "HH24",
    "HH12",
    "MON",
    "FF6",
    "FF3",
    "TZH",
    "TZM",
    "MM",
    "DD",
    "HH",
    "MI",
    "SS",
    "FF",
    "US",
    "MS",
    "AM",
    "PM",
    "YY",
)

TIME_TOKENS: frozenset[str] = frozenset(
    {"HH24", "HH12", "HH", "MI", "SS", "FF6", "FF3", "FF", "US", "MS", "AM", "PM"}
)
ZONE_TOKENS: frozenset[str] = frozenset({"TZH", "TZM"})
SEPARATORS: frozenset[str] = frozenset({"-", "/", ":", " ", ".", "T", "Z", ","})

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")

_DIALECT_MAPS: dict[str, dict[str, str]] = {
    "postgres": {
        "YYYY": "YYYY",
        "YY": "YY",
        "MM": "MM",
        "MON": "Mon",
        "MONTH": "Month",
        "DD": "DD",
        "HH24": "HH24",
        "HH12": "HH12",
        "HH": "HH24",
        "MI": "MI",
        "SS": "SS",
        "FF6": "US",
        "FF": "US",
        "US": "US",
        "FF3": "MS",
        "MS": "MS",
        "AM": "AM",
        "PM": "PM",
        "TZH": "TZH",
        "TZM": "TZM",
    },
    "duckdb": {
        "YYYY": "%Y",
        "YY": "%y",
        "MM": "%m",
        "MON": "%b",
        "MONTH": "%B",
        "DD": "%d",
        "HH24": "%H",
        "HH12": "%I",
        "HH": "%H",
        "MI": "%M",
        "SS": "%S",
        "FF6": "%f",
        "FF": "%f",
        "US": "%f",
        "FF3": "%g",
        "MS": "%g",
        "AM": "%p",
        "PM": "%p",
        "TZH": "%z",
        "TZM": "",
    },
    "trino": {
        "YYYY": "%Y",
        "YY": "%y",
        "MM": "%m",
        "MON": "%b",
        "MONTH": "%M",
        "DD": "%d",
        "HH24": "%H",
        "HH12": "%h",
        "HH": "%H",
        "MI": "%i",
        "SS": "%s",
        "FF6": "%f",
        "FF": "%f",
        "US": "%f",
        "FF3": "%f",
        "MS": "%f",
        "AM": "%p",
        "PM": "%p",
        "TZH": "%Z",
        "TZM": "",
    },
    "snowflake": {
        "YYYY": "YYYY",
        "YY": "YY",
        "MM": "MM",
        "MON": "MON",
        "MONTH": "MMMM",
        "DD": "DD",
        "HH24": "HH24",
        "HH12": "HH12",
        "HH": "HH24",
        "MI": "MI",
        "SS": "SS",
        "FF6": "FF6",
        "FF": "FF",
        "US": "FF6",
        "FF3": "FF3",
        "MS": "FF3",
        "AM": "AM",
        "PM": "PM",
        "TZH": "TZH",
        "TZM": "TZM",
    },
    "databricks": {
        "YYYY": "yyyy",
        "YY": "yy",
        "MM": "MM",
        "MON": "MMM",
        "MONTH": "MMMM",
        "DD": "dd",
        "HH24": "HH",
        "HH12": "hh",
        "HH": "HH",
        "MI": "mm",
        "SS": "ss",
        "FF6": "SSSSSS",
        "FF": "SSSSSS",
        "US": "SSSSSS",
        "FF3": "SSS",
        "MS": "SSS",
        "AM": "a",
        "PM": "a",
        "TZH": "XXX",
        "TZM": "",
    },
}

_REGEX_TOKENS: dict[str, str] = {
    "YYYY": r"[0-9]{4}",
    "YY": r"[0-9]{2}",
    "MM": r"(0[1-9]|1[0-2])",
    "MON": r"[A-Za-z]{3}",
    "MONTH": r"[A-Za-z]+",
    "DD": r"(0[1-9]|[12][0-9]|3[01])",
    "HH24": r"([01][0-9]|2[0-3])",
    "HH12": r"(0[1-9]|1[0-2])",
    "HH": r"([01][0-9]|2[0-3])",
    "MI": r"[0-5][0-9]",
    "SS": r"[0-5][0-9]",
    "FF6": r"[0-9]{1,6}",
    "FF": r"[0-9]{1,6}",
    "US": r"[0-9]{1,6}",
    "FF3": r"[0-9]{1,3}",
    "MS": r"[0-9]{1,3}",
    "AM": r"(AM|PM|am|pm)",
    "PM": r"(AM|PM|am|pm)",
    "TZH": r"[+-][0-9]{2}",
    "TZM": r"[0-9]{2}",
}


@dataclass(frozen=True)
class ParsedDateFormat:
    """A validated ``DATE_FORMAT``: either an epoch mode or tokenized pattern."""

    raw: str
    epoch: EpochFormat | None
    parts: tuple[tuple[bool, str], ...]
    """Sequence of ``(is_token, text)`` pairs when ``epoch`` is ``None``."""

    @property
    def has_time(self) -> bool:
        """Whether the pattern parses time-of-day components."""
        return self.epoch is not None or any(
            is_tok and text in TIME_TOKENS for is_tok, text in self.parts
        )

    @property
    def has_zone(self) -> bool:
        """Whether the pattern parses a timezone offset or ``Z``."""
        return any(
            (is_tok and text in ZONE_TOKENS) or (not is_tok and text == "Z")
            for is_tok, text in self.parts
        )

    @property
    def has_yy(self) -> bool:
        """Whether the pattern uses a two-digit year ``YY``."""
        return any(is_tok and text == "YY" for is_tok, text in self.parts)

    def translate(self, family: str) -> str:
        """Translate the tokenized pattern to a warehouse dialect's format string."""
        if self.epoch is not None:
            raise MetadataError(f"DATE_FORMAT={self.raw!r} is an epoch format, not a pattern")
        mapping = _DIALECT_MAPS[family]
        out: list[str] = []
        parts = self.parts
        for idx, (is_tok, text) in enumerate(parts):
            if (
                not is_tok
                and text == ":"
                and family in {"duckdb", "databricks", "trino"}
                and idx > 0
                and idx + 1 < len(parts)
                and parts[idx - 1] == (True, "TZH")
                and parts[idx + 1] == (True, "TZM")
            ):
                continue
            if is_tok:
                out.append(mapping[text])
            elif family == "databricks" and text in ("T", "Z"):
                out.append(f"'{text}'")
            elif family in ("postgres", "snowflake") and text in ("T", "Z"):
                out.append(f'"{text}"')
            else:
                out.append(text)
        return "".join(out)

    def regex(self) -> str:
        """Return a POSIX/PCRE-compatible anchored regex for exact format matching."""
        if self.epoch is not None:
            return r"^[+-]?[0-9]+$"
        out = ["^"]
        for is_tok, text in self.parts:
            out.append(_REGEX_TOKENS[text] if is_tok else re.escape(text))
        out.append("$")
        return "".join(out)


def parse_date_format(raw: str, where: str) -> ParsedDateFormat:
    """Validate ``DATE_FORMAT`` and return its parsed representation."""
    cleaned = raw.strip()
    if not cleaned:
        raise MetadataError(
            f"{where}: DATE_FORMAT={raw!r}; expected a date format such as "
            "'DD/MM/YYYY HH24:MI:SS', 'EPOCH_SECONDS', or 'EPOCH_MILLIS'; "
            "set a valid DATE_FORMAT or leave it empty"
        )
    upper = cleaned.upper()
    if upper in {e.value for e in EpochFormat}:
        return ParsedDateFormat(cleaned, EpochFormat(upper), ())
    parts: list[tuple[bool, str]] = []
    pos = 0
    found_token = False
    while pos < len(cleaned):
        ch = cleaned[pos]
        if ch in SEPARATORS and not (
            (ch == "T" and cleaned[pos:].upper().startswith(("TZH", "TZM")))
            or (ch == "Z" and pos + 1 < len(cleaned) and cleaned[pos + 1].isalpha())
        ):
            parts.append((False, ch))
            pos += 1
            continue
        matched = None
        for token in FORMAT_TOKENS:
            if cleaned[pos : pos + len(token)].upper() == token:
                after = pos + len(token)
                # Ensure a shorter token doesn't match the prefix of an unknown word like 'DDD'.
                if (
                    after < len(cleaned)
                    and cleaned[after].isalpha()
                    and not any(cleaned[after:].upper().startswith(t) for t in FORMAT_TOKENS)
                    and cleaned[after] not in SEPARATORS
                ):
                    continue
                matched = token
                pos = after
                break
        if matched is not None:
            parts.append((True, matched))
            found_token = True
            continue
        bad = _WORD.match(cleaned[pos:])
        snippet = bad.group(0) if bad else cleaned[pos]
        raise MetadataError(
            f"{where}: DATE_FORMAT={raw!r} contains unknown format element {snippet!r}; "
            f"expected elements from {', '.join(FORMAT_TOKENS)}, EPOCH_SECONDS, or EPOCH_MILLIS; "
            "correct DATE_FORMAT in load_rules.csv"
        )
    if not found_token:
        raise MetadataError(
            f"{where}: DATE_FORMAT={raw!r} has no format elements; "
            f"expected elements from {', '.join(FORMAT_TOKENS)}, EPOCH_SECONDS, or EPOCH_MILLIS; "
            "correct DATE_FORMAT in load_rules.csv"
        )
    return ParsedDateFormat(cleaned, None, tuple(parts))


def validate_time_zone(raw: str, where: str) -> str:
    """Validate an IANA ``TIME_ZONE`` name such as ``UTC`` or ``Asia/Kolkata``."""
    cleaned = raw.strip()
    if not cleaned:
        raise MetadataError(
            f"{where}: TIME_ZONE={raw!r}; expected an IANA time zone name such as 'UTC' or "
            "'Asia/Kolkata'; set a valid TIME_ZONE or leave it empty"
        )
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as error:
        raise MetadataError(
            f"{where}: TIME_ZONE={raw!r} is not a known IANA time zone; "
            "expected a zone such as 'UTC', 'America/New_York', or 'Asia/Kolkata'; "
            "correct TIME_ZONE in load_rules.csv"
        ) from error
    return cleaned
