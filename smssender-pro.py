#!/usr/bin/env python3
"""
SMSSender Pro
=============
Copyright (c) 2026 Tetra Technology. Licensed under the Apache
License, Version 2.0.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://www.apache.org/licenses/LICENSE-2.0
Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
implied. See the License for the specific language governing
permissions and limitations under the License.

A Windows / macOS / Linux desktop SMS sender, companion to
MailForge Pro and EmailVerifier Pro. It sends SMS ONLY through
the user's own SMS gateway accounts (HTTP provider APIs), with
official provider caps enforced, rotation across accounts,
contact lists, message templates, campaigns, a
blacklist/suppression list, and reports.

Honesty rules, built into the code, not just the docs:
- No SMS is ever sent without the user's own configured
  gateway credentials. There is no demo account, no built-in
  credential, and no send path that runs without an account.
- An HTTP 2xx with a provider message id means "accepted by
  the gateway" -- delivery is still uncertain unless a
  provider status / delivery receipt says otherwise. The app
  NEVER invents a "delivered" status.
- A non-2xx response is "failed" with the provider's message.
- A timeout or network error is "uncertain" -- it is never
  silently retried as a new send.
 - SMPP-style provider config can be stored and validated, but
  the SMPP wire transport is NOT implemented. An SMPP
  account refuses to send with a clear message. An SMPP send
  is never faked.
- Caps are checked BEFORE sending. When a cap is hit the
  queue stops with a named reason; nothing is sent past a cap.

Requirements: Python 3.9+ only. No pip installs - stdlib only
(tkinter, urllib, json, csv, threading).

Run:  python smssender-pro.py
      (on Windows: double-click RUN.bat, or `py smssender-pro.py`)

Responsible use: send only to numbers you own or have consent
to contact, respect provider terms and local law, and honour
STOP opt-outs. Tetra Technology is not responsible for a
provider blocking a send, or for decisions you make from
delivery reports.
"""
import base64
import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except Exception:  # headless test/CI environments without Tk
    tk = None
    filedialog = messagebox = simpledialog = ttk = None

APP_NAME = "SMSSender Pro"
APP_COPYRIGHT = ("Copyright (c) 2026 Tetra Technology. Licensed under "
                 "the Apache License, Version 2.0.")
APP_OWNER = "Tetra Technology"
APP_VERSION = "1.4.0"
SCHEMA_VERSION = 1
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "smssender_data.json")
DATA_FILE_EXAMPLE = os.path.join(BASE_DIR, "smssender_data.example.json")

# ------------------------------------------------------------------
# Themes (same visual language as MailForge Pro / EmailVerifier
# Pro: full palettes, scrollbars only when needed, empty-state
# guidance, one tooltip per tree).
# ------------------------------------------------------------------
THEMES = {
    "Light": {
        "bg": "#f6f8fa", "surface": "#ffffff", "surface_muted": "#eaeef2",
        "text": "#1f2328", "muted": "#59636e", "border": "#d0d7de",
        "accent": "#0969da", "on_accent": "#ffffff",
        "success": "#1a7f37", "danger": "#cf222e", "warning": "#9a6700",
        "input_bg": "#ffffff", "input_text": "#1f2328",
        "tree_bg": "#ffffff", "tree_text": "#1f2328",
        "tree_sel_bg": "#0969da", "tree_sel_text": "#ffffff",
    },
    "Dark": {
        "bg": "#0d1117", "surface": "#161b22", "surface_muted": "#21262d",
        "text": "#e6edf3", "muted": "#8b949e", "border": "#30363d",
        "accent": "#2f81f7", "on_accent": "#ffffff",
        "success": "#3fb950", "danger": "#f85149", "warning": "#d29922",
        "input_bg": "#0d1117", "input_text": "#e6edf3",
        "tree_bg": "#161b22", "tree_text": "#e6edf3",
        "tree_sel_bg": "#1f6feb", "tree_sel_text": "#ffffff",
    },
}

STATUS_VALUES = ["accepted", "failed", "uncertain", "skipped", "queued"]
STATUS_COLOURS = {
    "accepted": "#1a7f37", "failed": "#cf222e", "uncertain": "#9a6700",
    "skipped": "#59636e", "queued": "#0969da",
}
STATUS_COLOURS_DARK = {
    "accepted": "#3fb950", "failed": "#f85149", "uncertain": "#d29922",
    "skipped": "#8b949e", "queued": "#58a6ff",
}

DEFAULT_SETTINGS = {
    "default_country_code": "1",
    "global_daily_cap": 1000,
    "per_minute_limit": 30,
    "http_timeout": 15,
    "sender_id": "SMSSender",
    "theme": "Light",
    "dry_run_default": True,
}

# Setting validation: (kind, bounds). Used by Store.load to
# coerce-or-reject hand-edited settings instead of crashing
# later at campaign start. Clamping is reported, never silent.
SETTING_SPECS = {
    "default_country_code": ("country_code", None),
    "global_daily_cap": ("int", (0, 100000)),
    "per_minute_limit": ("int", (1, 600)),
    "http_timeout": ("int", (1, 120)),
    "sender_id": ("sender_id", None),
    "theme": ("theme", None),
    "dry_run_default": ("bool", None),
}

PROVIDER_TYPES = ["twilio", "vonage", "generic_json", "generic_form", "smpp"]
PROVIDER_LABELS = {
    "twilio": "Twilio (HTTP)",
    "vonage": "Vonage / Nexmo (HTTP)",
    "generic_json": "Generic HTTP (JSON)",
    "generic_form": "Generic HTTP (form)",
    "smpp": "SMPP (not implemented)",
}

# Provider caps, per calendar day, as documented in
# SEND-LIMITS.txt. These are the documented defaults a new
# account starts with; the user may override per account.
# "None" means the provider publishes no fixed cap -- the app
# still enforces the per-account cap the user sets (0 = no cap
# set, so the global daily cap is the only limit).
PROVIDER_DEFAULT_CAPS = {
    "twilio": 10000,
    "vonage": 10000,
    "generic_json": 0,
    "generic_form": 0,
    "smpp": 0,
}


# The send log is capped at the newest LOG_MAX_ROWS rows
# (v1.2 L9): the log tree renders the last 2,000 rows, and
# Reports counts them all, so past 2,000 rows the two
# disagreed while the data file grew without bound.
LOG_MAX_ROWS = 2000


def _safe_int(value, default=0):
    """int() that never raises: a wrong-typed value (v1.2 M1)
    reads as `default` instead of crashing the caller. The
    load validator refuses such values with a named reason;
    this is defence in depth for direct callers."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_whole_number(value):
    """True for ints and integral floats; False for bools,
    strings, and fractional floats (v1.2 I1/L5)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return value.is_integer()
    return False


def _is_fractional(value):
    """True when a numeric value has a fractional part -- a
    cap or setting of 100.9 (v1.2 L5/I5)."""
    return isinstance(value, float) and not value.is_integer()


def coerce_setting(key, value):
    """Return (coerced_value, is_valid, was_clamped).

    Invalid values fall back to the default for that key. A
    numeric value outside its range is clamped into range and
    reported as clamped -- it is still usable, but the user
    must be told the stored value is not the one they typed.
    """
    default = DEFAULT_SETTINGS[key]
    kind, bounds = SETTING_SPECS[key]
    if kind == "bool":
        if isinstance(value, bool):
            return value, True, False
        return default, False, False
    if kind == "theme":
        if isinstance(value, str) and value in THEMES:
            return value, True, False
        return default, False, False
    if kind == "country_code":
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,3}", value.strip()):
            return value.strip(), True, False
        # isinstance(True, int) is True in Python: a boolean
        # used to become the string "True" and break every
        # national-format number (v1.3 M2).
        if isinstance(value, int) and not isinstance(value, bool) \
                and 1 <= value <= 9999:
            return str(value), True, False
        return default, False, False
    if kind == "sender_id":
        # The global sender ID used to accept any 1-11
        # characters, including "!!!" and emoji (v1.4 M2) --
        # while validate_account refuses exactly those values
        # for a per-account sender ID. And the global value
        # wins for every send (build_payload uses sender_id
        # first), so one bad global value got every send
        # refused by the provider. Apply the same rule here:
        # 1-11 letters/digits, or a valid E.164 number.
        if isinstance(value, str):
            text = value.strip()
            if (re.fullmatch(r"[A-Za-z0-9]{1,11}", text)
                    or re.fullmatch(r"\+[0-9]{7,15}", text)):
                return text, True, False
        return default, False, False
    if kind == "int":
        if isinstance(value, bool):
            return default, False, False
        # A fractional number used to be silently truncated
        # (100.9 -> 100, valid, not clamped -- v1.2 I5). Refuse
        # it instead: the caller names the invalid field.
        if _is_fractional(value):
            return default, False, False
        # A numeric string ("30") used to coerce silently with
        # no warning (v1.3 I10). Refuse it: the caller names
        # the invalid field and the default is used instead.
        if isinstance(value, str):
            return default, False, False
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default, False, False
        low, high = bounds
        coerced = max(low, min(high, number))
        return coerced, True, coerced != number
    return default, False, False


def validate_data_payload(raw):
    """Check a loaded/restored data payload has the right shape.
    Raises ValueError with a human reason when it does not."""
    if not isinstance(raw, dict):
        raise ValueError("data file is not a JSON object")
    # isinstance(True, int) is True in Python, so a boolean
    # used to pass as a whole number (v1.2 I1).
    if "schema_version" in raw and isinstance(raw["schema_version"], bool):
        raise ValueError("'schema_version' must be a whole number, not true/false")
    if "rotator_index" in raw and isinstance(raw["rotator_index"], bool):
        raise ValueError("'rotator_index' must be a whole number, not true/false")
    if "schema_version" in raw and not isinstance(raw["schema_version"], int):
        raise ValueError("'schema_version' must be a whole number")
    if isinstance(raw.get("schema_version"), int) \
            and raw["schema_version"] < 0:
        raise ValueError("'schema_version' cannot be negative")
    # Schema 0 never existed (the app shipped on v1): a file
    # claiming it is hand-edited or corrupt, and a future v2
    # loader must not have to guess what "0" meant (v1.3 I1).
    if raw.get("schema_version") == 0:
        raise ValueError("'schema_version' 0 is not a supported "
                         "schema version (this app uses schema v1)")
    if isinstance(raw.get("schema_version"), int) \
            and raw["schema_version"] > SCHEMA_VERSION:
        raise ValueError(
            f"'schema_version' {raw['schema_version']} is newer than "
            f"this app supports (v{SCHEMA_VERSION})")
    if "settings" in raw and not isinstance(raw["settings"], dict):
        raise ValueError("'settings' must be an object")
    for key in ("accounts", "lists", "templates", "campaigns",
                "blacklist", "log", "counts", "recent_sends"):
        if key in raw and not isinstance(raw[key], list):
            raise ValueError(f"'{key}' must be a list")
    # Item shapes: a list whose item is not an object (e.g. a
    # bare string where a contact dict belongs) used to crash
    # the load loop with a raw AttributeError (v1.1 M1). Refuse
    # it here with a named reason instead.
    for key in ("accounts", "lists", "templates", "campaigns",
                "blacklist", "log", "counts"):
        for item in raw.get(key, []) or []:
            if not isinstance(item, dict):
                raise ValueError(
                    f"'{key}' contains an item that is not an object: "
                    f"{item!r}")
    for lst in raw.get("lists", []) or []:
        if not isinstance(lst.get("contacts", []), list):
            raise ValueError(f"list '{lst.get('name', '')}' contacts "
                             "must be a list")
        for contact in lst.get("contacts", []):
            if not isinstance(contact, dict):
                raise ValueError(
                    f"list '{lst.get('name', '')}' contains a contact "
                    f"that is not an object: {contact!r}")
    if "recent_sends" in raw:
        for stamp in raw["recent_sends"]:
            if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
                raise ValueError("'recent_sends' must contain only numbers")
    if "rotator_index" in raw and not isinstance(raw["rotator_index"], int):
        raise ValueError("'rotator_index' must be a whole number")
    # A negative rotation index is normalised by Python modulo
    # and so never crashed, but it is not a value the app ever
    # writes (v1.3 I2).
    if isinstance(raw.get("rotator_index"), int) \
            and raw["rotator_index"] < 0:
        raise ValueError("'rotator_index' cannot be negative")
    # Scalar types inside the items (v1.2 M1): the shape check
    # above only proves each item is a dict. A counts entry
    # with "segments": "abc", a log row with "segments":
    # "abc", or an account with "daily_cap": "lots" all passed
    # validation, then crashed refresh_all with a raw
    # ValueError -- and because the file loaded cleanly, the
    # v1.1 M1 restore offer never appeared. Refuse them here
    # with a named reason instead.
    for entry in raw.get("counts", []) or []:
        if not _is_whole_number(entry.get("segments", 0)):
            raise ValueError(
                f"counts entry for account {entry.get('account_id', '')!r} "
                f"has 'segments' that is not a whole number: "
                f"{entry.get('segments')!r}")
        # An int account_id is silently ignored by count_for
        # (it counts 0 for the string id), so a hand-edited
        # counts entry would lose its segments with no warning
        # (v1.3 I3).
        if "account_id" in entry \
                and not isinstance(entry["account_id"], str):
            raise ValueError(
                f"counts entry has 'account_id' that is not text: "
                f"{entry.get('account_id')!r}")
        # An int date/month never matches count_for's string
        # period, so the segments vanish silently (v1.4 I1) --
        # the same family as the int account_id above.
        for key in ("date", "month"):
            if key in entry and not isinstance(entry[key], str):
                raise ValueError(
                    f"counts entry for account "
                    f"{entry.get('account_id', '')!r} has '{key}' "
                    f"that is not text: {entry.get(key)!r}")
    for row in raw.get("log", []) or []:
        if not _is_whole_number(row.get("segments", 0)):
            raise ValueError(
                f"log row for {row.get('phone', '')!r} has 'segments' "
                f"that is not a whole number: {row.get('segments')!r}")
    for account in raw.get("accounts", []) or []:
        for key in ("daily_cap", "monthly_cap"):
            if key in account and not _is_whole_number(account[key]):
                raise ValueError(
                    f"account '{account.get('name', '')}' has '{key}' "
                    f"that is not a whole number: {account[key]!r}")
            # A negative cap used to load cleanly and then be
            # treated as "no cap" by enforcement (v1.3 L1):
            # the cap a user set by hand was silently disabled.
            if key in account and _is_whole_number(account[key]) \
                    and account[key] < 0:
                raise ValueError(
                    f"account '{account.get('name', '')}' has '{key}' "
                    f"that is negative: {account[key]!r}")
        # String fields the code strips or regexes (v1.3 M1):
        # a wrong-typed one loaded cleanly, then raised
        # AttributeError/TypeError inside validate_account or
        # render_template -- in the campaign thread, which
        # hung the UI at "Sending..." forever.
        for key in ("name", "endpoint", "smpp_host", "smpp_system_id"):
            if key in account and not isinstance(account[key], str):
                raise ValueError(
                    f"account '{account.get('name', '')}' has '{key}' "
                    f"that is not text: {account[key]!r}")
        # A string "enabled": "false" is truthy, so a
        # hand-edited file disabling an account with the
        # string silently ENABLED it instead (v1.4 L4); the
        # same holds for smpp_tls ("yes" is truthy) and
        # smpp_port: true (int(True) is 1). Refuse the
        # wrong types at load, the way caps are refused.
        for key in ("enabled", "smpp_tls"):
            if key in account and not isinstance(account[key], bool):
                raise ValueError(
                    f"account '{account.get('name', '')}' has '{key}' "
                    f"that is not true/false: {account[key]!r}")
        if "smpp_port" in account and (
                not isinstance(account["smpp_port"], int)
                or isinstance(account["smpp_port"], bool)):
            raise ValueError(
                f"account '{account.get('name', '')}' has 'smpp_port' "
                f"that is not a whole number: {account['smpp_port']!r}")
    # Duplicate list / template names are refused at load
    # (v1.4 L8): the GUI enforces uniqueness, but campaign
    # creation looks lists and templates up BY NAME (first
    # match wins), so a hand-edited file with two lists named
    # "Friends" silently bound the wrong one. Case-insensitive,
    # as the GUI does.
    for key, label in (("lists", "list"), ("templates", "template")):
        seen_names = set()
        for item in raw.get(key, []) or []:
            name = item.get("name", "")
            if not isinstance(name, str):
                continue
            lowered = name.strip().lower()
            if not lowered:
                continue
            if lowered in seen_names:
                raise ValueError(
                    f"duplicate {label} name: {name!r} -- list and "
                    f"template names must be unique")
            seen_names.add(lowered)
    for template in raw.get("templates", []) or []:
        if "text" in template and not isinstance(template["text"], str):
            raise ValueError(
                f"template '{template.get('name', '')}' has 'text' "
                f"that is not text: {template['text']!r}")
    for lst in raw.get("lists", []) or []:
        for contact in lst.get("contacts", []):
            if "phone" in contact \
                    and not isinstance(contact["phone"], str):
                raise ValueError(
                    f"list '{lst.get('name', '')}' contains a contact "
                    f"with 'phone' that is not text: "
                    f"{contact['phone']!r}")
    return True


def default_data():
    return {
        "schema_version": SCHEMA_VERSION,
        "settings": dict(DEFAULT_SETTINGS),
        "accounts": [],
        "lists": [],
        "templates": [],
        "campaigns": [],
        "blacklist": [],
        "log": [],
        "counts": [],
        # Per-minute send timestamps (Unix seconds, pruned to the
        # last 60 s when used). Persisted, so restarting the app
        # or starting a second campaign does NOT reset the
        # per-minute window (v1.1 L6). "rotator_index" keeps
        # round-robin fair across campaigns (v1.1 I3).
        "recent_sends": [],
        "rotator_index": 0,
    }


# ------------------------------------------------------------------
# Phone numbers: E.164 validation and normalisation
# ------------------------------------------------------------------
# Two-digit E.164 country codes (v1.3 L8): a 0 in third position
# after one of these is a trunk zero pasted after the country
# code. Italy (39) is deliberately absent: Italian landlines
# keep the 0 (+39 02... is Milan).
_TWO_DIGIT_COUNTRY_CODES = frozenset((
    "20", "27", "30", "31", "32", "33", "34", "36", "40", "41",
    "43", "44", "45", "46", "47", "48", "49", "51", "52", "53",
    "54", "55", "56", "57", "58", "60", "61", "62", "63", "64",
    "65", "66", "81", "82", "84", "86", "90", "91", "92", "93",
    "94", "95", "98",
))


def normalise_phone(raw, default_country_code="1"):
    """Normalise a phone number to E.164 (+<digits>).

    Returns (normalised_or_None, reason_code_or_None).
    Reason codes: ok, empty, too_short, too_long, bad_char,
    no_digits, leading_zero, trunk_zero.
    """
    if raw is None:
        return None, "empty"
    text = str(raw).strip()
    if not text:
        return None, "empty"
    # Common separators are stripped; anything else is bad.
    cleaned = re.sub(r"[\s\-().]", "", text)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif cleaned.startswith("+"):
        pass
    elif cleaned.startswith("0"):
        # Trunk zero without a country code is ambiguous: refuse
        # with a named reason instead of guessing the country.
        return None, "trunk_zero"
    elif cleaned.isdigit():
        cleaned = "+" + str(default_country_code) + cleaned
    if not re.fullmatch(r"\+[0-9]+", cleaned or ""):
        if re.search(r"[A-Za-z]", text):
            return None, "bad_char"
        return None, "bad_char"
    digits = cleaned[1:]
    if len(digits) < 7:
        return None, "too_short"
    if len(digits) > 15:
        return None, "too_long"
    if digits.startswith("0"):
        return None, "leading_zero"
    # A trunk zero after the country code (v1.3 L8): "+44 020..."
    # or "+1 0123..." is a national number with the country code
    # prepended, not the number it looks like. The country-code
    # length matters: "1" and "7" are the only 1-digit codes, so
    # a 0 right after them is a trunk zero; otherwise a 0 in
    # third position is a trunk zero only when the first two
    # digits are a 2-digit country code (a 3-digit code such as
    # 370 or 420 can legitimately end in 0). Italy (39) is
    # excluded: Italian landlines keep the 0 after the country
    # code (+39 02... is a real Milan number).
    if digits[0] in ("1", "7") and digits[1] == "0":
        return None, "trunk_zero"
    if digits[:2] in _TWO_DIGIT_COUNTRY_CODES and digits[2] == "0":
        return None, "trunk_zero"
    return "+" + digits, "ok"


def validate_phone(raw, default_country_code="1"):
    """Return (ok, normalised_or_None, reason_code, human_reason)."""
    normalised, code = normalise_phone(raw, default_country_code)
    reasons = {
        "ok": "Valid E.164 number.",
        "empty": "The number is empty.",
        "too_short": "Too short for an E.164 number (minimum 7 digits).",
        "too_long": "Too long for an E.164 number (maximum 15 digits).",
        "bad_char": "Contains characters that are not digits, +, spaces, dashes or brackets.",
        "no_digits": "Contains no digits.",
        "leading_zero": "Starts with 0 after the country code.",
        "trunk_zero": "Starts with a trunk 0 -- drop the 0 after the country code (e.g. +44 20..., not +44 020...), or enter the number in national format without a country code.",
    }
    return (normalised is not None, normalised, code,
            reasons.get(code, "Invalid number."))


def dedupe_phones(numbers, default_country_code="1"):
    """Dedupe by normalised number. Returns (unique, duplicates,
    invalid) where invalid is a list of (raw, reason_code)."""
    seen = set()
    unique = []
    duplicates = 0
    invalid = []
    for raw in numbers:
        normalised, code = normalise_phone(raw, default_country_code)
        if normalised is None:
            invalid.append((raw, code))
            continue
        if normalised in seen:
            duplicates += 1
            continue
        seen.add(normalised)
        unique.append(normalised)
    return unique, duplicates, invalid


# ------------------------------------------------------------------
# Message encoding: GSM-7 vs UCS-2, segment counting
# ------------------------------------------------------------------
# GSM 7-bit default alphabet (single-shift characters count as 2
# septets). The extension table characters are the usual set.
GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
GSM7_EXTENDED = set("^{}\\[~]|€")


def detect_encoding(text):
    """Return "GSM-7" if every character is in the GSM-7 alphabet
    (basic or extension), else "UCS-2"."""
    for ch in text:
        if ch in GSM7_BASIC or ch in GSM7_EXTENDED:
            continue
        return "UCS-2"
    return "GSM-7"


def message_length_units(text):
    """Septets (GSM-7) or UTF-16 code units (UCS-2) the message costs.

    UCS-2 is counted in UTF-16 code units, not Python code
    points: an emoji is one code point but two UTF-16 units,
    and providers bill by the latter (v1.3 L3)."""
    if detect_encoding(text) == "GSM-7":
        total = 0
        for ch in text:
            total += 2 if ch in GSM7_EXTENDED else 1
        return total
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def count_segments(text):
    """Return (encoding, units, segments, per_segment_limit).

    Single message: 160 GSM-7 septets / 70 UCS-2 units.
    Concatenated: 153 GSM-7 / 67 UCS-2 per segment. UCS-2
    units are UTF-16 code units (v1.3 L3), so an emoji counts
    as 2. Empty message is 0 segments.
    """
    if not text:
        return "GSM-7", 0, 0, 160
    encoding = detect_encoding(text)
    units = message_length_units(text)
    if encoding == "GSM-7":
        if units <= 160:
            return encoding, units, 1, 160
        return encoding, units, -(-units // 153), 153
    if units <= 70:
        return encoding, units, 1, 70
    return encoding, units, -(-units // 67), 67


# ------------------------------------------------------------------
# Secrets: Windows DPAPI when available, obfuscation elsewhere.
# Obfuscation is NOT encryption and the UI/docs say so plainly.
# ------------------------------------------------------------------
def secret_storage_mode():
    """Return ("dpapi", ...) on Windows with DPAPI, else
    ("obfuscated", ...) -- obfuscation, not encryption."""
    if sys.platform.startswith("win"):
        try:
            import ctypes  # noqa: F401  (probe only)
            return "dpapi", "Windows DPAPI encryption"
        except Exception:
            pass
    return "obfuscated", ("obfuscation only -- NOT encryption "
                          "outside Windows DPAPI")


def _dpapi_protect(plaintext):
    import ctypes
    from ctypes import wintypes
    crypt32 = ctypes.windll.crypt32

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    data = plaintext.encode("utf-8")
    blob_in = DATA_BLOB(len(data), (ctypes.c_ubyte * len(data)).from_buffer_copy(data))
    blob_out = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), None, None,
                                    None, None, 0, ctypes.byref(blob_out)):
        raise OSError("DPAPI CryptProtectData failed")
    try:
        protected = bytes(bytearray(blob_out.pbData[:blob_out.cbData]))
    finally:
        crypt32.LocalFree(blob_out.pbData)
    return "dpapi:" + base64.b64encode(protected).decode("ascii")


def _dpapi_unprotect(stored):
    import ctypes
    from ctypes import wintypes
    crypt32 = ctypes.windll.crypt32

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    raw = base64.b64decode(stored[len("dpapi:"):])
    blob_in = DATA_BLOB(len(raw), (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw))
    blob_out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None,
                                      None, None, 0, ctypes.byref(blob_out)):
        raise OSError("DPAPI CryptUnprotectData failed")
    try:
        plain = bytes(bytearray(blob_out.pbData[:blob_out.cbData]))
    finally:
        crypt32.LocalFree(blob_out.pbData)
    return plain.decode("utf-8")


def protect_secret(plaintext):
    """Protect a credential for storage. Empty stays empty."""
    value, _fell_back = protect_secret_warn(plaintext)
    return value


def protect_secret_warn(plaintext):
    """Like protect_secret, but also reports whether the DPAPI
    step failed and the value fell back to obfuscation, so the
    caller can warn the user instead of downgrading silently
    (v1.1 L8). Returns (protected_value, fell_back_to_obfuscation)."""
    if not plaintext:
        return "", False
    mode, _label = secret_storage_mode()
    if mode == "dpapi":
        try:
            return _dpapi_protect(plaintext), False
        except Exception:
            pass  # fall through to obfuscation, honestly labelled
    return ("obf:" + base64.b64encode(plaintext.encode("utf-8")).decode("ascii"),
            mode == "dpapi")


def unprotect_secret_info(stored):
    """Like unprotect_secret, but also reports whether the
    stored value was legacy plain text (no prefix), so the
    caller can warn that it was never protected (v1.1 L8).
    Returns (plaintext, was_plain_text)."""
    if not stored:
        return "", False
    was_plain = not (stored.startswith("dpapi:") or stored.startswith("obf:"))
    return unprotect_secret(stored), was_plain


def unprotect_secret(stored):
    """Reverse protect_secret. Unknown formats are returned
    as-is only when they carry no prefix (legacy plain text);
    anything else that cannot be decoded raises ValueError."""
    if not stored:
        return ""
    if stored.startswith("dpapi:"):
        return _dpapi_unprotect(stored)
    if stored.startswith("obf:"):
        try:
            return base64.b64decode(stored[4:]).decode("utf-8")
        except Exception:
            raise ValueError("stored credential cannot be decoded") from None
    return stored


def is_secret_protected(stored):
    return bool(stored) and (stored.startswith("dpapi:") or stored.startswith("obf:"))


# ------------------------------------------------------------------
# Gateway accounts and provider payloads
# ------------------------------------------------------------------
def new_account(name="", provider_type="twilio", enabled=True):
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "provider_type": provider_type,
        "enabled": bool(enabled),
        "endpoint": "",
        "api_key": "",
        "api_secret": "",
        "sender_id": "",
        "daily_cap": PROVIDER_DEFAULT_CAPS.get(provider_type, 0),
        "monthly_cap": 0,
        "smpp_host": "",
        "smpp_port": 2775,
        "smpp_system_id": "",
        "smpp_password": "",
        "smpp_tls": False,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def validate_account(account):
    """Return a list of human problems with an account. Empty
    means the account is configured enough to attempt a send
    (SMPP accounts are validated but still refuse to send)."""
    problems = []
    # A wrong-typed string field (v1.3 M1) used to raise
    # AttributeError on .strip() here -- inside the campaign
    # thread, that hung the UI. Name the type instead.
    name = account.get("name", "")
    if not isinstance(name, str):
        problems.append("Account name must be text.")
    elif not name.strip():
        problems.append("Account name is empty.")
    ptype = account.get("provider_type")
    if ptype not in PROVIDER_TYPES:
        problems.append(f"Unknown provider type: {ptype!r}.")
        return problems
    if ptype == "smpp":
        smpp_host = account.get("smpp_host", "")
        if not isinstance(smpp_host, str):
            problems.append("SMPP host must be text.")
        elif not smpp_host.strip():
            problems.append("SMPP host is empty.")
        try:
            port = int(account.get("smpp_port", 0))
        except (TypeError, ValueError):
            problems.append("SMPP port is not a number.")
            return problems
        if not 1 <= port <= 65535:
            problems.append("SMPP port must be 1-65535.")
        smpp_system_id = account.get("smpp_system_id", "")
        if not isinstance(smpp_system_id, str):
            problems.append("SMPP system ID must be text.")
        elif not smpp_system_id.strip():
            problems.append("SMPP system ID is empty.")
        if not account.get("smpp_password"):
            problems.append("SMPP password is empty.")
        return problems
    endpoint = account.get("endpoint", "")
    if not isinstance(endpoint, str):
        problems.append("Endpoint URL must be text.")
    elif not endpoint.strip():
        problems.append("Endpoint URL is empty.")
    elif not re.match(r"^https?://", endpoint.strip(), re.IGNORECASE):
        # URI schemes are case-insensitive (RFC 3986, v1.2
        # L12): a pasted HTTPS:// URL is valid.
        problems.append("Endpoint URL must start with http:// or https://.")
    # An API key is required only where the provider needs one.
    # Generic JSON/form providers may be IP-whitelisted or
    # no-auth, and the payload builder already treats the key
    # as optional for them (v1.1 L3).
    if ptype in ("twilio", "vonage"):
        if not account.get("api_key", "").strip():
            problems.append("API key / account SID is empty.")
    # Sender ID: 1-11 alphanumeric characters, or a valid
    # E.164 number (v1.1 L2). Providers reject anything longer
    # per recipient, so refuse it here with a named reason.
    sender = str(account.get("sender_id", "") or "").strip()
    if sender and not (re.fullmatch(r"[A-Za-z0-9]{1,11}", sender)
                       or re.fullmatch(r"\+[0-9]{7,15}", sender)):
        problems.append("Sender ID must be 1-11 letters/digits, or a "
                        "valid E.164 number (e.g. +15551234567).")
    if ptype == "twilio" and not account.get("api_secret"):
        problems.append("Twilio auth token is empty.")
    if ptype == "vonage" and not account.get("api_secret"):
        problems.append("Vonage API secret is empty.")
    # The data-file path refuses bool/string/float caps via
    # _is_whole_number (v1.2 M1); the dialog path used to accept
    # them -- int(True) is 1, int("100") is 100, int(100.0) is
    # 100 -- so a direct-API caller could set a cap the loader
    # would refuse (v1.3 M2). Refuse them here too.
    for key, label in (("daily_cap", "Daily"), ("monthly_cap", "Monthly")):
        raw_cap = account.get(key, 0)
        if isinstance(raw_cap, bool) or isinstance(raw_cap, str) \
                or isinstance(raw_cap, float):
            problems.append(f"{label} cap must be a whole number.")
            continue
        try:
            cap = int(raw_cap)
        except (TypeError, ValueError):
            problems.append(f"{label} cap is not a number.")
        else:
            if cap < 0:
                problems.append(f"{label} cap cannot be negative.")
    return problems


def build_payload(account, to_number, body, sender_id=""):
    """Build the HTTP request for one SMS.

    Returns (url, headers_dict, body_bytes). Raises ValueError
    for SMPP accounts (transport not implemented) and for
    accounts with no usable endpoint. No network is touched.
    """
    ptype = account.get("provider_type")
    if ptype == "smpp":
        raise ValueError(
            "SMPP transport is not implemented -- "
            "use an HTTP gateway account to send.")
    sender = sender_id or account.get("sender_id", "") or ""
    endpoint = (account.get("endpoint") or "").strip()
    if not endpoint:
        raise ValueError("Account has no endpoint URL.")
    if ptype == "twilio":
        # An endpoint that already ends in /Messages.json must
        # not get it appended a second time (v1.1 L2). The
        # check is on the path only: a query string or fragment
        # after /Messages.json used to hide the suffix and the
        # suffix was appended again (v1.2 L4).
        base = endpoint.rstrip("/")
        parts = urllib.parse.urlsplit(base)
        path = parts.path.rstrip("/")
        if not path.endswith("/Messages.json"):
            path += "/Messages.json"
        url = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, path, parts.query, parts.fragment))
        auth = base64.b64encode(
            f"{account.get('api_key', '')}:{account.get('api_secret', '')}".encode()
        ).decode("ascii")
        headers = {"Authorization": f"Basic {auth}",
                   "Content-Type": "application/x-www-form-urlencoded"}
        fields = {"To": to_number, "Body": body}
        if sender:
            fields["From"] = sender
        payload = urllib.parse.urlencode(fields).encode("utf-8")
        return url, headers, payload
    if ptype == "vonage":
        url = endpoint.rstrip("/")
        payload_obj = {"api_key": account.get("api_key", ""),
                       "api_secret": account.get("api_secret", ""),
                       "to": to_number.lstrip("+"),
                       "text": body}
        if sender:
            payload_obj["from"] = sender
        return url, {"Content-Type": "application/json"}, \
            json.dumps(payload_obj).encode("utf-8")
    if ptype == "generic_json":
        payload_obj = {"to": to_number, "message": body}
        if sender:
            payload_obj["from"] = sender
        headers = {"Content-Type": "application/json"}
        if account.get("api_key"):
            headers["Authorization"] = f"Bearer {account.get('api_key')}"
        return endpoint, headers, json.dumps(payload_obj).encode("utf-8")
    if ptype == "generic_form":
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if account.get("api_key"):
            headers["Authorization"] = f"Bearer {account.get('api_key')}"
        fields = {"to": to_number, "message": body}
        if sender:
            fields["from"] = sender
        return endpoint, headers, urllib.parse.urlencode(fields).encode("utf-8")
    raise ValueError(f"Unknown provider type: {ptype!r}.")


def _flatten_error_list(value):
    """Flatten a list-valued error/message to one human string.

    A list of strings and dicts (each flattened recursively)
    joins with "; ". Returns "" when nothing readable is in it."""
    parts = []
    for item in value:
        if isinstance(item, str) and item:
            parts.append(item)
        elif isinstance(item, dict):
            detail = _error_detail(item)
            if detail:
                parts.append(detail)
    return "; ".join(parts)


def _error_detail(parsed):
    """Flatten a provider error body to one human string.

    A nested {"error": {"message": "x"}} used to render as a
    raw Python dict in the reason (v1.1 L1)."""
    if not isinstance(parsed, dict):
        return ""
    for key in ("message", "error_text", "error-text", "text", "detail"):
        value = parsed.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            return _error_detail(value)
        # A list-valued message used to be dropped silently
        # (v1.4 L6): a 4xx whose body carries its message as
        # a list rendered as the bare refusal with no provider
        # detail at all. Flatten it like the error list below.
        if isinstance(value, list):
            flattened = _flatten_error_list(value)
            if flattened:
                return flattened
    error = parsed.get("error")
    if isinstance(error, str) and error:
        return error
    if isinstance(error, dict):
        return _error_detail(error)
    # An error LIST used to be dropped silently (v1.3 I5):
    # flatten its readable items instead.
    if isinstance(error, list):
        flattened = _flatten_error_list(error)
        if flattened:
            return flattened
    code = parsed.get("code")
    if isinstance(code, dict):
        # A dict code used to render as a raw Python dict
        # ("provider code {'a': 1}", v1.3 I5): flatten it.
        nested = _error_detail(code)
        if nested:
            return nested
        return "provider code " + ", ".join(
            f"{key}: {value}" for key, value in code.items())
    if isinstance(code, list):
        parts = [str(item) for item in code if item not in (None, "")]
        if parts:
            return "provider code " + ", ".join(parts)
    if code not in (None, ""):
        return f"provider code {code}"
    return ""


def _retry_after_text(retry_after):
    """Render a Retry-After value honestly (v1.2 I2): a number
    of seconds or an HTTP-date is kept; anything else (e.g.
    "banana") is named as invalid instead of being echoed as
    if it were a real delay."""
    if retry_after is None:
        return ""
    value = str(retry_after).strip()
    if not value:
        return ""
    try:
        seconds = int(value)
        if seconds >= 0:
            return f" (Retry-After: {value})"
    except ValueError:
        pass
    try:
        import email.utils
        parsed_date = email.utils.parsedate_to_datetime(value)
        if parsed_date is not None:
            # An HTTP-date in the PAST used to be surfaced
            # verbatim as if it were a valid future delay
            # (v1.3 I6): a provider asking us to wait until
            # yesterday is not a delay at all.
            from datetime import timezone
            if parsed_date.tzinfo is None:
                parsed_date = parsed_date.replace(tzinfo=timezone.utc)
            if parsed_date <= datetime.now(timezone.utc):
                return (f" (Retry-After date {value!r} is in the past, "
                        "ignored)")
            return f" (Retry-After: {value})"
    except (TypeError, ValueError, OverflowError):
        pass
    return f" (Retry-After value {value!r} is not a valid delay, ignored)"


def _as_message_id(value):
    """A provider message id as a string, or None.

    Providers may return the id as a number (v1.3 L4): a bare
    {"sid": 12345} used to report "uncertain" even though the
    send happened. Bools are not ids."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def parse_provider_response(provider_type, status_code, body_text,
                            retry_after=None):
    """Map an HTTP response to an honest delivery status.

    Returns (status, provider_message_id_or_None, reason).
    status is "accepted" (gateway took it -- delivery still
    uncertain), "failed", or "uncertain" (a 2xx we cannot
    parse, a 5xx / timeout-shaped response, or a transient
    429/408 refusal -- retryable, so uncertain, not failed).
    `retry_after` is the provider's Retry-After value, if any.
    """
    body_text = body_text or ""
    message_id = None
    try:
        parsed = json.loads(body_text) if body_text.strip().startswith("{") else None
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        # Message-id keys, provider-specific. A bare "id" is
        # only trusted for Twilio/Vonage: a generic provider
        # returning {"id": "order-123"} is an order id, not a
        # message id (v1.1 I8).
        if provider_type == "generic_json" or provider_type == "generic_form":
            id_keys = ("sid", "message-id", "message_id", "messageId", "uuid")
        else:
            id_keys = ("sid", "message-id", "message_id", "id", "messageId",
                       "messages", "uuid")
        for key in id_keys:
            value = parsed.get(key)
            message_id = _as_message_id(value)
            if message_id is not None:
                break
            if isinstance(value, list) and value and isinstance(value[0], dict):
                message_id = _as_message_id(value[0].get("message-id")) \
                    or _as_message_id(value[0].get("id"))
                if message_id is not None:
                    break
        if provider_type == "vonage" and isinstance(parsed.get("messages"), list) \
                and parsed["messages"]:
            first = parsed["messages"][0]
            if isinstance(first, dict) and str(first.get("status")) != "0":
                return "failed", _as_message_id(first.get("message-id")), \
                    f"Vonage refused the message: {first.get('error-text', 'status ' + str(first.get('status')))}"
        if provider_type == "twilio" and isinstance(parsed.get("messages"), list) \
                and parsed["messages"]:
            # A Twilio messages-list error status used to be
            # ignored: a refused message in that shape reported
            # "accepted" because the id was trusted without
            # checking its status (v1.3 L5). Real Twilio returns
            # 201 + sid, so this shape is hypothetical -- but a
            # refused message must never report accepted.
            first = parsed["messages"][0]
            if isinstance(first, dict) and first.get("status") is not None:
                status_text = str(first.get("status")).lower()
                if status_text in ("failed", "undelivered", "error") \
                        or (status_text.isdigit() and status_text != "0"):
                    detail = first.get("error-text") or first.get("error_text") \
                        or ("status " + str(first.get("status")))
                    return "failed", _as_message_id(first.get("message-id")) \
                        or _as_message_id(first.get("id")), \
                        f"Twilio refused the message: {detail}"
    if 200 <= status_code < 300:
        if message_id:
            return "accepted", message_id, \
                "Accepted by the gateway (delivery not confirmed)."
        return "uncertain", None, \
            "Gateway answered 2xx but gave no message id -- accepted, delivery uncertain."
    if status_code in (429, 408):
        # Transient, retryable refusals: uncertain, not failed
        # (v1.1 L1). Nothing was confirmed sent or refused.
        reason = (f"Gateway asked us to slow down (HTTP {status_code}) -- "
                  "retryable, delivery uncertain, not retried automatically")
        reason += _retry_after_text(retry_after)
        detail = _error_detail(parsed)
        if detail:
            reason += f": {detail}"
        return "uncertain", message_id, reason
    if 400 <= status_code < 500:
        detail = _error_detail(parsed)
        reason = f"Gateway refused the message (HTTP {status_code})"
        if detail:
            reason += f": {detail}"
        return "failed", message_id, reason
    detail = _error_detail(parsed)
    reason = (f"Gateway answered HTTP {status_code} -- delivery uncertain, "
              "not retried automatically.")
    if detail:
        reason += f" Provider said: {detail}"
    return "uncertain", message_id, reason


# Provider responses are read with a size cap (v1.2 L10):
# a buggy or hostile gateway returning a very large body
# used to be read in full on every send, growing memory
# without limit.
MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MB


def _read_capped(response, limit=MAX_RESPONSE_BYTES):
    """Read at most `limit` bytes from a response. Returns
    (body_text, too_large). A response whose read() takes no
    size argument falls back to an uncapped read."""
    try:
        raw = response.read(limit + 1)
    except TypeError:
        # Bound the fallback (v1.4 I7): the 1 MB cap used to
        # hold only as a *result* here -- the whole body was
        # read into memory first. Refuse without reading when
        # the size is knowable up front (a Content-Length
        # header, or a .length attribute, over the cap). When
        # the size is not knowable the body must be read in
        # full -- but it is still refused as too_large when it
        # is over the cap.
        known = None
        headers = getattr(response, "headers", None)
        if headers is not None:
            try:
                known = headers.get("Content-Length")
            except Exception:
                known = None
        if known is None:
            known = getattr(response, "length", None)
        try:
            if known is not None and int(known) > limit:
                return "", True
        except (TypeError, ValueError):
            pass
        raw = response.read()
    if isinstance(raw, bytes) and len(raw) > limit:
        return "", True
    return (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw),
            False)


def send_via_http(account, to_number, body, sender_id="", timeout=15,
                  urlopen=None):
    """Send one SMS through an HTTP gateway account.

    Returns a dict: {status, provider_message_id, reason,
    account_id, to, segments}. `urlopen` is injectable so tests
    never touch the network. A timeout / network error is
    "uncertain", never a silent retry.
    """
    _encoding, _units, segments, _limit = count_segments(body)
    if account.get("provider_type") == "smpp":
        return {"status": "failed", "provider_message_id": None,
                "reason": "SMPP transport is not implemented -- "
                          "use an HTTP gateway account to send.",
                "account_id": account.get("id"), "to": to_number,
                "segments": segments}
    # build_payload raises ValueError for a missing endpoint
    # or an unknown provider type (v1.4 I2): it used to be
    # called outside the try, so a direct caller saw a raw
    # raise instead of an honest result dict. The runner
    # caught it, so the GUI path was safe -- return the
    # honest result here instead.
    try:
        url, headers, payload = build_payload(account, to_number, body, sender_id)
    except ValueError as exc:
        return {"status": "failed", "provider_message_id": None,
                "reason": str(exc),
                "account_id": account.get("id"), "to": to_number,
                "segments": segments}
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        response = opener(request, timeout=timeout)
        status_code = getattr(response, "status", None)
        if status_code is None:
            status_code = response.getcode()
        body_text, too_large = _read_capped(response)
        if too_large:
            return {"status": "uncertain", "provider_message_id": None,
                    "reason": "Provider response too large (over 1 MB) -- "
                              "delivery uncertain, not retried.",
                    "account_id": account.get("id"), "to": to_number,
                    "segments": segments}
    except urllib.error.HTTPError as exc:
        try:
            body_text, too_large = _read_capped(exc)
        except Exception:
            body_text, too_large = "", False
        if too_large:
            return {"status": "uncertain", "provider_message_id": None,
                    "reason": "Provider response too large (over 1 MB) -- "
                              "delivery uncertain, not retried.",
                    "account_id": account.get("id"), "to": to_number,
                    "segments": segments}
        retry_after = None
        try:
            headers = getattr(exc, "headers", None)
            if headers is not None:
                retry_after = headers.get("Retry-After")
        except Exception:
            retry_after = None
        status, message_id, reason = parse_provider_response(
            account.get("provider_type"), exc.code, body_text,
            retry_after=retry_after)
        return {"status": status, "provider_message_id": message_id,
                "reason": reason, "account_id": account.get("id"),
                "to": to_number, "segments": segments}
    except Exception as exc:  # timeout, DNS, connection refused, ...
        return {"status": "uncertain", "provider_message_id": None,
                "reason": f"Network error while sending -- delivery "
                          f"uncertain, not retried: {exc}",
                "account_id": account.get("id"), "to": to_number,
                "segments": segments}
    status, message_id, reason = parse_provider_response(
        account.get("provider_type"), status_code, body_text,
        # A 429 delivered as a response object (not raised by
        # urlopen) used to drop its Retry-After header: the
        # success path never read response headers (v1.3 I6).
        # Narrow in practice -- urllib raises HTTPError for
        # 429 -- but a custom opener can return one.
        retry_after=_response_retry_after(response))
    return {"status": status, "provider_message_id": message_id,
            "reason": reason, "account_id": account.get("id"),
            "to": to_number, "segments": segments}


def _response_retry_after(response):
    """Read a Retry-After header off a response object, if any."""
    try:
        headers = getattr(response, "headers", None)
        if headers is not None:
            return headers.get("Retry-After")
    except Exception:
        pass
    return None

# ------------------------------------------------------------------
# Caps: checked BEFORE sending, per account / global / per-minute
# ------------------------------------------------------------------
def today_str(day=None):
    return (day or date.today()).isoformat()


def month_str(day=None):
    return (day or date.today()).strftime("%Y-%m")


def count_for(counts, account_id, kind, period):
    """Sum segments recorded in `counts` for an account/kind/period.
    counts entries: {account_id, date, month, segments}."""
    total = 0
    for entry in counts:
        if entry.get("account_id") != account_id:
            continue
        if kind == "daily" and entry.get("date") != period:
            continue
        if kind == "monthly" and entry.get("month") != period:
            continue
        try:
            total += int(entry.get("segments", 0))
        except (TypeError, ValueError):
            continue
    return total


def global_count_for(counts, kind, period):
    total = 0
    for entry in counts:
        if kind == "daily" and entry.get("date") != period:
            continue
        if kind == "monthly" and entry.get("month") != period:
            continue
        try:
            total += int(entry.get("segments", 0))
        except (TypeError, ValueError):
            continue
    return total


def check_caps(account, counts, settings, segments=1, now=None,
               recent_timestamps=None, day=None):
    """Check every cap BEFORE a send. Returns (ok, reason).

    reason is "" when ok, else a named reason such as
    "daily_cap: account 'X' reached its daily cap of 100".
    A cap of 0 means "no cap set" for that account cap; the
    global daily cap of 0 means no global cap.
    """
    day = day or date.today()
    # A non-numeric cap used to raise a raw ValueError when
    # check_caps was called directly (v1.1 I2). Refuse with a
    # named reason instead; the normal path validates accounts
    # first, so this is a defence, not the happy path.
    # A bool is an int in Python (True == 1), and a negative
    # cap used to be treated as "no cap" (v1.3 L1): refuse
    # both here too, so enforcement never silently disables
    # a cap the user set.
    if isinstance(account.get("daily_cap"), bool):
        return False, (f"daily_cap: account '{account.get('name')}' "
                       "has a daily cap that is not a whole number")
    try:
        daily = int(account.get("daily_cap") or 0)
    except (TypeError, ValueError):
        return False, (f"daily_cap: account '{account.get('name')}' "
                       "has a daily cap that is not a number")
    if _is_fractional(account.get("daily_cap") or 0):
        return False, (f"daily_cap: account '{account.get('name')}' "
                       "has a daily cap that is not a whole number")
    if daily < 0:
        return False, (f"daily_cap: account '{account.get('name')}' "
                       "has a negative daily cap")
    if isinstance(account.get("monthly_cap"), bool):
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       "has a monthly cap that is not a whole number")
    try:
        monthly = int(account.get("monthly_cap") or 0)
    except (TypeError, ValueError):
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       "has a monthly cap that is not a number")
    if _is_fractional(account.get("monthly_cap") or 0):
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       "has a monthly cap that is not a whole number")
    if monthly < 0:
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       "has a negative monthly cap")
    if daily > 0 and count_for(counts, account.get("id"), "daily",
                               today_str(day)) + segments > daily:
        return False, (f"daily_cap: account '{account.get('name')}' "
                       f"reached its daily cap of {daily}")
    if monthly > 0 and count_for(counts, account.get("id"), "monthly",
                                 month_str(day)) + segments > monthly:
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       f"reached its monthly cap of {monthly}")
    try:
        global_cap = int(settings.get("global_daily_cap") or 0)
    except (TypeError, ValueError):
        return False, "global_daily_cap: the global daily cap is not a number"
    if isinstance(settings.get("global_daily_cap"), bool) \
            or _is_fractional(settings.get("global_daily_cap") or 0):
        return False, "global_daily_cap: the global daily cap is not a whole number"
    if global_cap < 0:
        return False, "global_daily_cap: the global daily cap is negative"
    if global_cap > 0 and global_count_for(counts, "daily",
                                           today_str(day)) + segments > global_cap:
        return False, (f"global_daily_cap: reached the global daily "
                       f"cap of {global_cap}")
    try:
        per_minute = int(settings.get("per_minute_limit") or 0)
    except (TypeError, ValueError):
        return False, "rate_limit: the per-minute limit is not a number"
    if isinstance(settings.get("per_minute_limit"), bool) \
            or _is_fractional(settings.get("per_minute_limit") or 0):
        return False, "rate_limit: the per-minute limit is not a whole number"
    if per_minute < 0:
        return False, "rate_limit: the per-minute limit is negative"
    if per_minute > 0 and recent_timestamps is not None:
        now_ts = now if now is not None else time.time()
        # A future stamp (clock skew, v1.3 L2) used to count as
        # recent: now_ts - t is negative, and negative < 60.
        # Only stamps at or before now, inside the window, bind.
        recent = [t for t in recent_timestamps if 0 <= now_ts - t < 60]
        if len(recent) + 1 > per_minute:
            return False, (f"rate_limit: reached {per_minute} sends "
                           f"per minute")
    return True, ""


def record_count(counts, account_id, segments, day=None):
    """Record segments sent today for an account (one entry per
    account per day, merged). Returns the entry."""
    day = day or date.today()
    for entry in counts:
        if entry.get("account_id") == account_id \
                and entry.get("date") == today_str(day):
            entry["segments"] = _safe_int(entry.get("segments", 0)) + segments
            entry["month"] = month_str(day)
            return entry
    entry = {"account_id": account_id, "date": today_str(day),
             "month": month_str(day), "segments": segments}
    counts.append(entry)
    return entry


def cap_summary(account, counts, settings, day=None):
    """Human cap line for the UI, short enough to fit its
    column, e.g. '0/100, 0/1000' (daily, monthly)."""
    day = day or date.today()
    daily = _safe_int(account.get("daily_cap") or 0)
    monthly = _safe_int(account.get("monthly_cap") or 0)
    used_daily = count_for(counts, account.get("id"), "daily", today_str(day))
    used_monthly = count_for(counts, account.get("id"), "monthly", month_str(day))
    daily_txt = f"{used_daily}/{daily}" if daily else f"{used_daily}/-"
    monthly_txt = f"{used_monthly}/{monthly}" if monthly else f"{used_monthly}/-"
    return f"{daily_txt}, {monthly_txt}"


# ------------------------------------------------------------------
# Rotation: round-robin with failover
# ------------------------------------------------------------------
class Rotator:
    """Round-robin across enabled HTTP accounts, skipping
    disabled, SMPP (cannot send), and capped-out accounts.
    Failover: after a failed/uncertain attempt, the next
    account is tried for the next recipient -- never an
    automatic re-send of the same message to the same number
    without the campaign explicitly retrying it as a new
    attempt the user can see."""

    def __init__(self, accounts, start_index=0):
        self.accounts = list(accounts or [])
        # The start index is persisted across campaigns (v1.1
        # I3): a fresh Rotator used to always start at account
        # 0, so the first account took the first recipient of
        # every campaign.
        self._index = int(start_index or 0)

    def usable(self, counts, settings, segments=1, day=None,
               recent_timestamps=None):
        usable = []
        for account in self.accounts:
            if not account.get("enabled", True):
                continue
            if account.get("provider_type") == "smpp":
                continue
            if validate_account(account):
                continue
            ok, _reason = check_caps(account, counts, settings,
                                      segments=segments, day=day,
                                      recent_timestamps=recent_timestamps)
            if ok:
                usable.append(account)
        return usable

    def next_account(self, counts, settings, segments=1, day=None,
                     recent_timestamps=None):
        usable = self.usable(counts, settings, segments=segments,
                             day=day, recent_timestamps=recent_timestamps)
        if not usable:
            # Name the specific reason when one exists (e.g. every
            # account is capped) instead of hiding it behind the
            # generic "no usable account" line.
            for account in self.accounts:
                if not account.get("enabled", True):
                    continue
                if account.get("provider_type") == "smpp":
                    continue
                if validate_account(account):
                    continue
                ok, reason = check_caps(account, counts, settings,
                                        segments=segments, day=day,
                                        recent_timestamps=recent_timestamps)
                if not ok:
                    return None, reason
            return None, "no usable account: every account is disabled, " \
                         "unconfigured, SMPP-only, or capped out"
        account = usable[self._index % len(usable)]
        self._index = (self._index + 1) % len(usable)
        return account, ""


# ------------------------------------------------------------------
# Contacts: CSV import, lists, dedupe
# ------------------------------------------------------------------
def new_list(name, contacts):
    """contacts: list of dicts {phone, first_name, last_name,
    ...}. Normalises phones, dedupes, reports invalid rows."""
    unique = []
    seen = set()
    duplicates = 0
    invalid = []
    for contact in contacts:
        raw = contact.get("phone", "")
        normalised, _code = normalise_phone(raw)
        if normalised is None:
            invalid.append(contact)
            continue
        if normalised in seen:
            duplicates += 1
            continue
        seen.add(normalised)
        row = dict(contact)
        row["phone"] = normalised
        unique.append(row)
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "contacts": unique,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "duplicates_removed": duplicates,
        "invalid_rows": len(invalid),
    }


def parse_contacts_csv(text, default_country_code="1"):
    """Parse CSV text. The phone column is found by header
    (phone, mobile, number, msisdn, telephone, phone number,
    mobile number, contact number, phonenumber) or, without a
    header, the column with the most +-prefixed/digit cells.
    Returns (contacts, invalid_rows, duplicates_removed, notes).
    Delimiters , ; and tab are recognised."""
    if not text or not text.strip():
        return [], 0, 0, ["The file is empty."]
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=[",", ";", "\t"])
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return [], 0, 0, ["The file has no rows."]
    # Headers are matched after stripping spaces and
    # underscores (v1.4 L3): "Phone Number", "Mobile Number",
    # "Contact Number" and "PhoneNumber" are the common
    # real-world variants, and none of them matched the exact
    # list before -- so the import fell back to the no-header
    # heuristic, the header row itself counted as an invalid
    # row, and first_name was never mapped.
    def _norm_header(cell):
        return cell.strip().lower().replace(" ", "").replace("_", "")

    header = [_norm_header(cell) for cell in rows[0]]
    phone_idx = None
    for candidate in ("phone", "mobile", "number", "msisdn", "telephone",
                      "phonenumber", "mobilenumber", "contactnumber"):
        if candidate in header:
            phone_idx = header.index(candidate)
            break
    has_header = phone_idx is not None
    if not has_header:
        # A header row with no phone column (e.g.
        # first_name,first_name) used to be treated as data:
        # the duplicate check was skipped and the header row
        # itself failed as an invalid number (v1.4 I8). A
        # first row holding a known field name, with no cell
        # that looks like a phone number, is a header, not data.
        known_fields = ("firstname", "lastname", "name", "email",
                        "address", "city", "notes", "postcode", "zip")
        first_row_looks_like_phones = any(
            re.match(r"^\+?[0-9][0-9\s\-().]{5,}$", cell.strip())
            for cell in rows[0])
        if not first_row_looks_like_phones and any(
                name in known_fields for name in header if name):
            has_header = True
    if has_header:
        # A duplicate header used to silently overwrite the
        # phone: with "phone,phone,first_name" the second phone
        # column won and a wrong number was imported with
        # invalid = 0 (v1.3 L9). Refuse the file instead. The
        # check runs for any header now, not only when a phone
        # column was found (v1.4 I8).
        seen_names = [name for name in header if name]
        dupes = sorted({name for name in seen_names
                        if seen_names.count(name) > 1})
        if dupes:
            # Report the duplicates in the spelling the file
            # actually uses ("first_name", not the normalised
            # "firstname" the match runs on).
            original = {}
            for cell in rows[0]:
                key = _norm_header(cell)
                if key and key not in original:
                    original[key] = cell.strip()
            shown = sorted({original.get(name, name) for name in dupes})
            return [], 0, 0, [
                "Duplicate column header(s): " + ", ".join(shown) +
                " -- the file was not imported."]
        data_rows = rows[1:]
        field_names = header
        if phone_idx is None:
            # Header without a phone column: find the phone
            # column among the data rows, as in the no-header
            # path below.
            best_idx, best_score = 0, -1
            for idx in range(len(rows[0])):
                score = sum(1 for row in data_rows
                            if len(row) > idx and re.match(r"^\+?[0-9][0-9\s\-().]{5,}$",
                                                           row[idx].strip()))
                if score > best_score:
                    best_idx, best_score = idx, score
            phone_idx = best_idx
    else:
        data_rows = rows
        # No header: pick the column with the most phone-like cells.
        best_idx, best_score = 0, -1
        for idx in range(len(rows[0])):
            score = sum(1 for row in rows
                        if len(row) > idx and re.match(r"^\+?[0-9][0-9\s\-().]{5,}$",
                                                       row[idx].strip()))
            if score > best_score:
                best_idx, best_score = idx, score
        phone_idx = best_idx
        field_names = [f"col{i}" for i in range(len(rows[0]))]
    # A "Name" column is a first name (v1.4 I9): it used to
    # land as the extra field `name`, so {first_name} rendered
    # [missing] for such contacts. Prefer an explicit
    # first_name column when both exist.
    if "firstname" in field_names:
        first_idx = field_names.index("firstname")
    elif "name" in field_names:
        first_idx = field_names.index("name")
    else:
        first_idx = None
    last_idx = field_names.index("lastname") if "lastname" in field_names else None
    contacts = []
    invalid = 0
    for row in data_rows:
        if len(row) <= phone_idx:
            invalid += 1
            continue
        raw_phone = row[phone_idx].strip()
        normalised, _code = normalise_phone(raw_phone, default_country_code)
        if normalised is None:
            invalid += 1
            continue
        contact = {"phone": normalised,
                   "first_name": row[first_idx].strip() if first_idx is not None and len(row) > first_idx else "",
                   "last_name": row[last_idx].strip() if last_idx is not None and len(row) > last_idx else ""}
        for idx, name in enumerate(field_names):
            if idx not in (phone_idx, first_idx, last_idx) and len(row) > idx:
                contact[name] = row[idx].strip()
        contacts.append(contact)
    unique, duplicates, bad = dedupe_phones(
        [c["phone"] for c in contacts], default_country_code)
    unique_set = set(unique)
    deduped = [c for c in contacts if c["phone"] in unique_set]
    # dedupe_phones preserves first occurrence order; keep the
    # first contact per number.
    seen = set()
    final = []
    for contact in deduped:
        if contact["phone"] in seen:
            continue
        seen.add(contact["phone"])
        final.append(contact)
    notes = []
    if invalid:
        notes.append(f"{invalid} row(s) did not look like phone numbers and were skipped.")
    if duplicates:
        notes.append(f"{duplicates} duplicate number(s) removed.")
    return final, invalid, duplicates, notes


# ------------------------------------------------------------------
# Templates: {first_name} / {last_name} / custom fields
# ------------------------------------------------------------------
TEMPLATE_FIELD_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
# A placeholder with a hyphen, e.g. {first-name}, is not a
# valid field name: the field regex above never matches it,
# so it used to be sent literally with no warning (v1.3 I7).
TEMPLATE_HYPHEN_RE = re.compile(r"\{([A-Za-z0-9_-]*-[A-Za-z0-9_-]*)\}")


def hyphenated_placeholders(text):
    """Placeholder names containing a hyphen, e.g. {first-name}.

    Those are never substituted -- use underscores instead."""
    return sorted(set(TEMPLATE_HYPHEN_RE.findall(text or "")))


def template_fields(text):
    return sorted(set(TEMPLATE_FIELD_RE.findall(text or "")))


def render_template(text, contact, fallback="[missing]"):
    """Render a template against a contact dict. Missing fields
    are shown as the fallback, never silently blank, and are
    reported. Returns (rendered, missing_fields). A hyphenated
    placeholder (e.g. {first-name}) is reported as missing too:
    it is never substituted, so it would otherwise be sent
    literally with no warning (v1.3 I7)."""
    missing = []

    def _replace(match):
        field = match.group(1)
        value = contact.get(field, "")
        if value is None or str(value) == "":
            if field not in missing:
                missing.append(field)
            return fallback
        return str(value)

    rendered = TEMPLATE_FIELD_RE.sub(_replace, text or "")
    for field in hyphenated_placeholders(text):
        if field not in missing:
            missing.append(field)
    return rendered, missing


def new_template(name, text):
    # The dialogs refuse an empty name, but the API used to
    # accept one (v1.3 I8): refuse it here too, so a direct
    # caller cannot create a nameless template.
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Template name is empty.")
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "text": text,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


# ------------------------------------------------------------------
# Blacklist / suppression, including STOP opt-outs
# ------------------------------------------------------------------
def is_suppressed(phone, blacklist):
    normalised, _code = normalise_phone(phone)
    if normalised is None:
        return False
    for entry in blacklist:
        entry_phone, _code2 = normalise_phone(entry.get("phone", ""))
        if entry_phone == normalised:
            return True
    return False


def add_suppression(blacklist, phone, reason="manual"):
    normalised, code = normalise_phone(phone)
    if normalised is None:
        return None, code
    for entry in blacklist:
        entry_phone, _code = normalise_phone(entry.get("phone", ""))
        if entry_phone == normalised:
            return entry, "already_suppressed"
    entry = {"id": uuid.uuid4().hex[:12], "phone": normalised,
             "reason": reason,
             "added": datetime.now().strftime("%Y-%m-%d %H:%M")}
    blacklist.append(entry)
    return entry, "ok"


def handle_stop_message(blacklist, phone):
    """An incoming STOP marker suppresses that number. Returns
    (entry_or_None, outcome).

    Note (v1.2 I4): nothing in the app calls this today --
    there is no inbound SMS or webhook path, so STOPs are
    added by hand or by CSV import. The function is kept as
    the one place an inbound receiver would hook in, not as
    a claim that one exists."""
    return add_suppression(blacklist, phone, reason="STOP opt-out")


# ------------------------------------------------------------------
# Campaigns: dry-run, queue, pause/resume/cancel
# ------------------------------------------------------------------
def new_campaign(name, list_id, template_id):
    # As with new_template (v1.3 I8): the dialog refuses an
    # empty name, the API used not to.
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Campaign name is empty.")
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "list_id": list_id,
        "template_id": template_id,
        "status": "draft",
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "recipients": [],
        "results": [],
    }


def build_campaign_recipients(contacts, blacklist):
    """Split contacts into sendable and suppressed. Returns
    (sendable, suppressed) as lists of contact dicts."""
    sendable, suppressed = [], []
    for contact in contacts:
        if is_suppressed(contact.get("phone", ""), blacklist):
            suppressed.append(contact)
        else:
            sendable.append(contact)
    return sendable, suppressed


def dry_run_estimate(contacts, template_text, blacklist,
                     accounts=None, counts=None, settings=None, day=None,
                     recent_timestamps=None):
    """Preview a campaign before anything is sent. Returns a
    dict with recipient counts, segment totals and a per-
    recipient preview (rendered text + segments).

    When accounts/counts/settings are given, the estimate is
    also cap-aware (v1.1 L5): "sendable_within_caps" is how
    many segments the caps actually allow right now, and
    "cap_limited" says whether the caps bind before the list
    runs out. Without them the estimate is the raw count only,
    and cap_limited is False. When recent_timestamps is given
    too, the per-minute limit counts as well (v1.2 L1): the
    estimate used to ignore it, so it could claim 5 segments
    sendable when the per-minute window was already full.
    """
    sendable, suppressed = build_campaign_recipients(contacts, blacklist)
    previews = []
    total_segments = 0
    for contact in sendable:
        rendered, missing = render_template(template_text, contact)
        _enc, _units, segments, _limit = count_segments(rendered)
        total_segments += segments
        previews.append({"phone": contact.get("phone", ""),
                         "rendered": rendered, "segments": segments,
                         "missing_fields": missing})
    sendable_within_caps = total_segments
    cap_limited = False
    rate_limited = False
    rate_limit_note = ""
    if accounts is not None and counts is not None and settings is not None:
        day = day or date.today()
        headroom = None
        for account in accounts:
            if not account.get("enabled", True):
                continue
            if account.get("provider_type") == "smpp":
                continue
            if validate_account(account):
                continue
            daily = _safe_int(account.get("daily_cap") or 0)
            monthly = _safe_int(account.get("monthly_cap") or 0)
            room = None
            if daily > 0:
                room = daily - count_for(counts, account.get("id"),
                                         "daily", today_str(day))
            if monthly > 0:
                monthly_room = monthly - count_for(
                    counts, account.get("id"), "monthly", month_str(day))
                room = monthly_room if room is None else min(room, monthly_room)
            if room is not None:
                headroom = room if headroom is None else headroom + room
        global_cap = _safe_int(settings.get("global_daily_cap") or 0)
        if global_cap > 0:
            global_room = global_cap - global_count_for(
                counts, "daily", today_str(day))
            headroom = global_room if headroom is None else min(headroom, global_room)
        if headroom is not None:
            sendable_within_caps = max(0, min(total_segments, headroom))
            cap_limited = sendable_within_caps < total_segments
        # The per-minute limit binds on sends started, not
        # segments: only `headroom_sends` more recipients can
        # start in the next minute, so the segments sendable
        # now are the first that many previews' segments.
        per_minute = _safe_int(settings.get("per_minute_limit") or 0)
        if per_minute > 0 and recent_timestamps is not None:
            now_ts = time.time()
            # Future stamps (clock skew, v1.3 L2) must not
            # throttle the estimate, as in check_caps.
            recent = [t for t in recent_timestamps if 0 <= now_ts - t < 60]
            headroom_sends = max(0, per_minute - len(recent))
            allowed = sum(p["segments"] for p in previews[:headroom_sends])
            if allowed < sendable_within_caps:
                sendable_within_caps = allowed
                cap_limited = True
            if headroom_sends < len(sendable):
                rate_limited = True
                rate_limit_note = (
                    f"Per-minute limit: {per_minute} sends per minute, "
                    f"{len(recent)} already sent in the last minute -- "
                    f"only {headroom_sends} more recipient(s) can start now.")
    return {
        "recipients": len(sendable),
        "suppressed": len(suppressed),
        "total_segments": total_segments,
        "previews": previews,
        "sendable_within_caps": sendable_within_caps,
        "cap_limited": cap_limited,
        "rate_limited": rate_limited,
        "rate_limit_note": rate_limit_note,
    }


def _is_cap_reason(reason):
    """True when a rotator/check_caps reason names a cap.

    next_account returns (None, reason) both when every
    account is capped and when no account is usable at all
    (disabled, unconfigured, SMPP-only) -- only the first is
    a cap stop (v1.4 L5). Cap reasons carry their cap's name
    as a prefix; the generic reason starts with
    "no usable account".
    """
    return isinstance(reason, str) and reason.startswith(
        ("daily_cap:", "monthly_cap:", "global_daily_cap:",
         "rate_limit:"))


class CampaignRunner:
    """Runs a campaign on a worker thread with pause/resume/
    cancel. `sender` is a callable (account, to, body, sender_id)
    returning a send result dict -- in production it is
    send_via_http; in tests it is a fake. Nothing is sent by
    the runner itself."""

    def __init__(self, campaign, contacts, template_text, accounts,
                 counts, settings, blacklist, sender, on_result=None,
                 on_done=None, recent_timestamps=None, start_index=0):
        self.campaign = campaign
        self.contacts = list(contacts)
        self.template_text = template_text
        self.accounts = list(accounts)
        self.counts = counts
        self.settings = settings
        self.blacklist = blacklist
        self.sender = sender
        self.on_result = on_result
        self.on_done = on_done
        self._pause = threading.Event()
        self._stop = threading.Event()
        self._pause.set()  # set = running; cleared = paused
        self._thread = None
        self.results = []
        # recent_timestamps is a SHARED list (the store's
        # "recent_sends") when the caller passes one, so the
        # per-minute window survives the campaign and the app
        # restart (v1.1 L6). A fresh list keeps tests isolated.
        self.recent_timestamps = recent_timestamps if recent_timestamps is not None else []
        self._rotator = Rotator(accounts, start_index=start_index)
        # Set when the run stopped at a cap (v1.4 L5): the
        # campaign did not complete its list, so it must not
        # be recorded "done".
        self._cap_stopped = False

    def start(self):
        if self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run_guarded, daemon=True)
        self._thread.start()
        return True

    def _run_guarded(self):
        """Run _run, and fail honestly on an unexpected error.

        A wrong-typed record used to kill the worker thread
        silently -- validate_account raising AttributeError on
        an int account name, render_template raising TypeError
        on an int template -- while the UI sat at "Sending..."
        forever: on_done was never called and the campaign
        stayed "running" (v1.3 M1). The load validator now
        refuses those values, but a bad record reaching the
        runner by any other path must still fail the campaign
        with a named reason instead of hanging it.
        """
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001 -- last-resort guard
            self.campaign["status"] = "failed"
            self.campaign["error"] = (
                f"Campaign stopped: {type(exc).__name__}: {exc}")
            self.campaign["results"] = list(self.results)
            if self.on_done:
                self.on_done(self.results)

    def pause(self):
        self._pause.clear()

    def resume(self):
        self._pause.set()

    def cancel(self):
        self._stop.set()
        self._pause.set()

    def _skip_remaining(self, remaining, reason):
        """Append a skipped result for every recipient that
        will not be attempted (v1.1 M3): a cap stop used to
        record one skipped row and break, leaving the rest of
        the queue with no result and no log row at all."""
        for contact in remaining:
            rendered, _missing = render_template(self.template_text, contact)
            _enc, _units, segments, _limit = count_segments(rendered)
            result = {"phone": contact.get("phone", ""), "status": "skipped",
                      "reason": reason,
                      "provider_message_id": None, "account_id": None,
                      "segments": segments}
            self.results.append(result)
            if self.on_result:
                self.on_result(result)

    def _run(self):
        # An empty list used to end "done" with 0 results
        # (v1.3 L7): a campaign that sent nothing was recorded
        # as a completed send. Fail it honestly instead.
        if not self.contacts:
            self.campaign["status"] = "failed"
            self.campaign["error"] = ("No recipients -- the list is empty, "
                                      "nothing was sent.")
            self.campaign["results"] = []
            if self.on_done:
                self.on_done([])
            return
        # An empty template is refused before anything is
        # attempted (v1.1 L14): every recipient would otherwise
        # get one provider-rejected failed row each. It is a
        # failure, not a completion (v1.4 L5): the old code
        # recorded it "done" with one skipped result per
        # recipient, contradicting the v1.3 L7 rationale that
        # an empty list fails honestly.
        if not (self.template_text or "").strip():
            for contact in self.contacts:
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": "Empty message -- the template text is "
                                    "empty, nothing was sent.",
                          "provider_message_id": None, "account_id": None,
                          "segments": 0}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
            self.campaign["status"] = "failed"
            self.campaign["error"] = ("Empty message -- the template text "
                                      "is empty, nothing was sent.")
            self.campaign["results"] = list(self.results)
            if self.on_done:
                self.on_done(self.results)
            return
        sendable, suppressed = build_campaign_recipients(
            self.contacts, self.blacklist)
        for contact in suppressed:
            result = {"phone": contact.get("phone", ""), "status": "skipped",
                      "reason": "Suppressed (blacklist / STOP opt-out).",
                      "provider_message_id": None, "account_id": None,
                      "segments": 0}
            self.results.append(result)
            if self.on_result:
                self.on_result(result)
        for index, contact in enumerate(sendable):
            if self._stop.is_set():
                # Cancelling used to break with no record of the
                # recipients never attempted (v1.2 M2): the cap
                # stop got _skip_remaining in v1.1, the cancel
                # break did not. Same treatment here, and the
                # close path shares it -- _on_close cancels, so
                # the runner records the rest when it next
                # iterates (or when the in-flight send returns).
                self._skip_remaining(
                    sendable[index:], "Cancelled -- not attempted")
                break
            self._pause.wait()
            if self._stop.is_set():
                self._skip_remaining(
                    sendable[index:], "Cancelled -- not attempted")
                break
            # Suppression is re-checked for EVERY recipient
            # immediately before its send (v1.1 M2): a STOP /
            # blacklist entry added mid-campaign must be
            # honoured for the recipients still to come.
            if is_suppressed(contact.get("phone", ""), self.blacklist):
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": "Suppressed mid-campaign "
                                    "(blacklist / STOP opt-out).",
                          "provider_message_id": None, "account_id": None,
                          "segments": 0}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
                continue
            rendered, missing = render_template(self.template_text, contact)
            _enc, _units, segments, _limit = count_segments(rendered)
            if not rendered.strip():
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": "Empty message for this recipient -- "
                                    "the rendered text is empty, nothing was sent.",
                          "provider_message_id": None, "account_id": None,
                          "segments": 0}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
                continue
            # A template that renders to nothing but the
            # placeholder fallback (e.g. "{first_name}" for a
            # contact with no first name) used to SEND the
            # literal text "[missing]" (v1.3 L6). Refuse it
            # per recipient instead: nothing goes out that is
            # only the fallback.
            if "[missing]" in rendered \
                    and not rendered.replace("[missing]", "").strip():
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": "Message would be only the placeholder "
                                    "fallback '[missing]' -- nothing was sent.",
                          "provider_message_id": None, "account_id": None,
                          "segments": 0}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
                continue
            account, cap_reason = self._rotator.next_account(
                self.counts, self.settings, segments=segments,
                recent_timestamps=self.recent_timestamps)
            if account is None:
                # A cap stop (v1.4 L5): the campaign sent
                # fewer than its list, so it is "stopped", not
                # "done". A generic "no usable account" is not
                # a cap stop -- the run is recorded as before.
                if _is_cap_reason(cap_reason):
                    self._cap_stopped = True
                self._skip_remaining(
                    sendable[index:],
                    f"Stopped at cap: {cap_reason}")
                break
            ok, reason = check_caps(account, self.counts, self.settings,
                                    segments=segments,
                                    recent_timestamps=self.recent_timestamps)
            if not ok:
                self._cap_stopped = True
                self._skip_remaining(
                    sendable[index:],
                    f"Stopped at cap: {reason}")
                break
            try:
                send_result = self.sender(account, contact.get("phone", ""),
                                          rendered,
                                          self.settings.get("sender_id", ""))
            except Exception as exc:  # a sender bug must not kill the queue
                send_result = {"status": "uncertain",
                               "provider_message_id": None,
                               "reason": f"Sender raised {exc!r} -- delivery "
                                         "uncertain, not retried.",
                               "account_id": account.get("id"),
                               "to": contact.get("phone", ""),
                               "segments": segments}
            if send_result.get("status") in ("accepted", "uncertain"):
                # Only accepted / uncertain sends consumed provider
                # quota: a failed send was refused, so it counts
                # for nothing. Uncertain may have gone through, so
                # it counts honestly.
                record_count(self.counts, account.get("id"),
                             int(send_result.get("segments", segments)))
                self.recent_timestamps.append(time.time())
            result = {"phone": contact.get("phone", ""),
                      "status": send_result.get("status", "uncertain"),
                      "reason": send_result.get("reason", ""),
                      "provider_message_id": send_result.get("provider_message_id"),
                      "account_id": account.get("id"),
                      "segments": int(send_result.get("segments", segments))}
            self.results.append(result)
            if self.on_result:
                self.on_result(result)
        # A campaign that stopped at a cap sent fewer than
        # its list (v1.4 L5): "done" overclaims completion.
        # Cancelled still wins over stopped -- the user ended
        # the run, whatever the cap state was.
        if self._stop.is_set():
            self.campaign["status"] = "cancelled"
        elif self._cap_stopped:
            self.campaign["status"] = "stopped"
        else:
            self.campaign["status"] = "done"
        self.campaign["results"] = list(self.results)
        if self.on_done:
            self.on_done(self.results)


# ------------------------------------------------------------------
# Storage: JSON data file, atomic saves, rotating backups
# ------------------------------------------------------------------
def csv_safe(value):
    """Neutralise a cell that Excel could read as a formula."""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    stripped = text.lstrip(" \t\r\n\xa0")
    if stripped and stripped[0] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _object_no_duplicate_keys(pairs):
    """object_pairs_hook for json.load: a duplicate key in a
    JSON object is silently last-wins by default (v1.4 I5),
    so a hand-edited file with the same key twice would load
    with one value silently discarded. Refuse it instead."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(
                f"Data file has a duplicate key {key!r} -- JSON "
                "objects must not repeat a key.")
        obj[key] = value
    return obj


class Store:
    """Loads / saves smssender_data.json. Settings are coerced
    with clamping reported in `load_warning`; secrets are
    stored protected (DPAPI on Windows, obfuscated elsewhere)."""

    def __init__(self, path=None, raise_on_error=True):
        self.path = path or DATA_FILE
        self.data = default_data()
        self.load_warning = ""
        # load_error is set when the data file could not be
        # loaded and raise_on_error is False (the GUI path,
        # v1.1 M1): the app can then offer a restore instead of
        # crashing at startup with a raw traceback.
        self.load_error = ""
        if raise_on_error:
            self.load()
        else:
            try:
                self.load()
            except ValueError as exc:
                self.load_error = str(exc)
                self.load_warning = str(exc)
                self.data = default_data()

    def restore_from_backup(self):
        """Restore the data file from the newest backup.

        Tries smssender_data.json.bak, then the newest file in
        backups/. Returns (ok, message). The corrupt file is
        left untouched until a good backup is confirmed, so a
        failed restore never destroys the only copy.
        """
        candidates = []
        bak = self.path + ".bak"
        if os.path.exists(bak):
            candidates.append(bak)
        backup_dir = os.path.join(os.path.dirname(os.path.abspath(self.path)),
                                  "backups")
        if os.path.isdir(backup_dir):
            # Newest first: the docstring promises .bak, then
            # the newest file in backups/ -- the old code built
            # the list oldest-first and iterated it reversed,
            # so an older backups/ file beat the newer .bak
            # (v1.2 L2).
            for name in sorted((n for n in os.listdir(backup_dir)
                                if n.startswith("smssender-backup-")),
                               reverse=True):
                candidates.append(os.path.join(backup_dir, name))
        if not candidates:
            return False, "No backup was found to restore from."
        for candidate in candidates:
            try:
                with open(candidate, encoding="utf-8") as fh:
                    raw = json.load(fh)
                validate_data_payload(raw)
            except (ValueError, OSError, UnicodeDecodeError):
                continue
            try:
                shutil.copyfile(candidate, self.path)
                self.load_error = ""
                self.load()
                return True, f"Restored from {os.path.basename(candidate)}."
            except (ValueError, OSError) as exc:
                return False, f"Restore failed: {exc}"
        return False, "No usable backup was found to restore from."

    def load(self):
        self.load_warning = ""
        if not os.path.exists(self.path):
            self.data = default_data()
            return self.data
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh, object_pairs_hook=_object_no_duplicate_keys)
        except json.JSONDecodeError as exc:
            # Named refusal, not a raw traceback (v1.1 M1).
            # The file is left in place; the caller decides
            # whether to restore from a backup or start fresh.
            raise ValueError(
                f"Data file is corrupt (not valid JSON at line "
                f"{exc.lineno}, column {exc.colno}: {exc.msg}). "
                "Restore from a backup (smssender_data.json.bak or "
                "backups/) or start fresh -- the corrupt file was "
                "not changed.") from None
        except ValueError as exc:
            # The duplicate-key hook above raises ValueError
            # with its own named reason (v1.4 I5); pass it
            # through as the load error, not a raw traceback.
            raise ValueError(str(exc)) from None
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Data file is not valid UTF-8 text ({exc}). Restore "
                "from a backup or start fresh -- the corrupt file "
                "was not changed.") from None
        validate_data_payload(raw)
        data = default_data()
        # Unknown top-level fields are warned about, not
        # dropped silently (v1.1 I1).
        unknown = [k for k in raw if k not in data]
        data.update({k: v for k, v in raw.items() if k in data})
        warnings = []
        if unknown:
            warnings.append("unknown data fields ignored: " + ", ".join(sorted(unknown)))
        clamped = []
        for key, value in list(data.get("settings", {}).items()):
            if key not in DEFAULT_SETTINGS:
                warnings.append(f"unknown setting '{key}' ignored")
                data["settings"].pop(key, None)
                continue
            coerced, valid, was_clamped = coerce_setting(key, value)
            if not valid:
                warnings.append(
                    f"{key} ({value!r} invalid -- reset to default {coerced!r})")
            elif was_clamped:
                clamped.append(f"{key} ({value!r} -> {coerced!r})")
            data["settings"][key] = coerced
        for key, default in DEFAULT_SETTINGS.items():
            data["settings"].setdefault(key, default)
        if clamped:
            warnings.append("clamped: " + ", ".join(clamped))
        # Normalise stored contacts / blacklist numbers on load.
        for lst in data.get("lists", []):
            for contact in lst.get("contacts", []):
                normalised, _code = normalise_phone(contact.get("phone", ""))
                if normalised is not None:
                    contact["phone"] = normalised
        # Blacklist entries created before v1.1 have no id; give
        # them one so selection-by-id works (v1.1 H1).
        for entry in data.get("blacklist", []):
            if not entry.get("id"):
                entry["id"] = uuid.uuid4().hex[:12]
        # Legacy plain-text secrets are warned about, not
        # silently accepted (v1.1 L8): re-saving the account
        # protects them.
        for account in data.get("accounts", []):
            for key in ("api_key", "api_secret", "smpp_password"):
                value = account.get(key, "")
                if value and not is_secret_protected(value):
                    warnings.append(
                        f"account '{account.get('name', '')}' {key} is "
                        "stored unprotected -- open and re-save the "
                        "account to protect it")
        # Prune per-minute timestamps older than the window --
        # and future ones (v1.3 L2): a stamp 30 days ahead used
        # to survive load and throttle sends for days.
        now = time.time()
        data["recent_sends"] = [t for t in data.get("recent_sends", [])
                                if 0 <= now - float(t) < 3600]
        # Cap the stored send log (v1.2 L9): the tree renders
        # the last 2,000 rows and Reports counts them all, so
        # an unbounded log made the two disagree while the
        # data file grew without bound.
        if len(data.get("log", [])) > LOG_MAX_ROWS:
            removed = len(data["log"]) - LOG_MAX_ROWS
            data["log"] = data["log"][-LOG_MAX_ROWS:]
            warnings.append(
                f"send log trimmed to the newest {LOG_MAX_ROWS} rows "
                f"({removed} older rows removed)")
        self.load_warning = "; ".join(warnings)
        self.data = data
        return self.data

    def save(self):
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".smssender-",
                                        suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2, sort_keys=True)
                fh.write("\n")
            if os.path.exists(self.path):
                shutil.copyfile(self.path, self.path + ".bak")
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def backup(self, backup_dir=None):
        backup_dir = backup_dir or os.path.join(BASE_DIR, "backups")
        os.makedirs(backup_dir, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        target = os.path.join(backup_dir, f"smssender-backup-{stamp}.json")
        shutil.copyfile(self.path, target)
        backups = sorted(f for f in os.listdir(backup_dir)
                         if f.startswith("smssender-backup-"))
        for old in backups[:-7]:
            try:
                os.unlink(os.path.join(backup_dir, old))
            except OSError:
                pass
        return target


# ------------------------------------------------------------------
# Reports
# ------------------------------------------------------------------
def report_rows(log, campaigns=None):
    """Per-day / per-account / per-campaign counts from the log.
    log rows: {phone, status, account_id, campaign, segments,
    at, reason}."""
    by_day = {}
    by_account = {}
    by_campaign = {}
    for row in log:
        day = str(row.get("at", ""))[:10]
        by_day.setdefault(day, {"accepted": 0, "failed": 0,
                                "uncertain": 0, "skipped": 0, "queued": 0,
                                "segments": 0})
        by_day[day][row.get("status", "uncertain")] = \
            by_day[day].get(row.get("status", "uncertain"), 0) + 1
        by_day[day]["segments"] += _safe_int(row.get("segments", 0) or 0)
        account = row.get("account_id") or "(none)"
        by_account.setdefault(account, {"accepted": 0, "failed": 0,
                                        "uncertain": 0, "skipped": 0,
                                        "queued": 0, "segments": 0})
        by_account[account][row.get("status", "uncertain")] = \
            by_account[account].get(row.get("status", "uncertain"), 0) + 1
        by_account[account]["segments"] += _safe_int(row.get("segments", 0) or 0)
        campaign = row.get("campaign") or "(none)"
        by_campaign.setdefault(campaign, {"accepted": 0, "failed": 0,
                                          "uncertain": 0, "skipped": 0,
                                          "queued": 0, "segments": 0})
        by_campaign[campaign][row.get("status", "uncertain")] = \
            by_campaign[campaign].get(row.get("status", "uncertain"), 0) + 1
        by_campaign[campaign]["segments"] += _safe_int(row.get("segments", 0) or 0)
    return {"by_day": by_day, "by_account": by_account,
            "by_campaign": by_campaign}


def report_row_line(row):
    """One human line for a report_rows row dict.

    Unknown statuses (e.g. "delivered" in a hand-edited log)
    used to be counted in the dict and in the segment totals
    but never displayed, so the breakdown disagreed with the
    totals (v1.3 I4). They are shown as "other" now.
    """
    text = (f"accepted {row['accepted']}, failed {row['failed']}, "
            f"uncertain {row['uncertain']}, skipped {row['skipped']}")
    if row.get("queued"):
        text += f", queued {row['queued']}"
    other = sum(value for key, value in row.items()
                if key not in ("accepted", "failed", "uncertain",
                               "skipped", "queued", "segments"))
    if other:
        text += f", other {other}"
    return text + f", segments {row['segments']}"


def log_to_csv(rows):
    """Export log rows to CSV text (formula-safe)."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["at", "phone", "campaign", "account_id", "status",
                     "segments", "provider_message_id", "reason"])
    for row in rows:
        writer.writerow([csv_safe(row.get("at", "")),
                         csv_safe(row.get("phone", "")),
                         csv_safe(row.get("campaign", "")),
                         csv_safe(row.get("account_id", "")),
                         csv_safe(row.get("status", "")),
                         csv_safe(row.get("segments", "")),
                         csv_safe(row.get("provider_message_id") or ""),
                         csv_safe(row.get("reason", ""))])
    return output.getvalue()


def _log_row(phone, status, reason, account_id=None, campaign="",
             segments=0, provider_message_id=None):
    return {
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "phone": phone, "status": status, "reason": reason,
        "account_id": account_id, "campaign": campaign,
        "segments": segments, "provider_message_id": provider_message_id,
    }


def prune_log(log):
    """Keep only the newest LOG_MAX_ROWS rows, in place.
    Returns how many rows were removed (v1.2 L9)."""
    if len(log) > LOG_MAX_ROWS:
        removed = len(log) - LOG_MAX_ROWS
        del log[:-LOG_MAX_ROWS]
        return removed
    return 0

# ------------------------------------------------------------------
# GUI
# ------------------------------------------------------------------
if tk is not None:
    class _AutoScrollbar(ttk.Scrollbar):
        """A scrollbar that hides itself when the content fits,
        so tables never show dead scrollbar tracks (MailForge
        v2.7 L1)."""

        def set(self, lo, hi):
            if float(lo) <= 0.0 and float(hi) >= 1.0:
                self.grid_remove()
            else:
                self.grid()
            ttk.Scrollbar.set(self, lo, hi)


def cell_text_fits(text, width_px):
    """Rough check: does `text` fit in a column `width_px` wide
    at ~7 px per character? Used by the tooltip helper."""
    return len(str(text)) * 7 <= width_px


_TkBase = tk.Tk if tk is not None else object


class App(_TkBase):
    def __init__(self, store_path=None):
        super().__init__()
        # A corrupt data file must not lock the user out at
        # startup (v1.1 M1): load with raise_on_error=False and
        # offer a restore / fresh start below, after the window
        # exists so a dialog can be shown.
        self.store = Store(store_path, raise_on_error=False)
        self.load_error = self.store.load_error
        self.settings = self.store.data["settings"]
        # Log appends happen on the worker thread while saves
        # happen on the main thread (v1.1 I7): guard them.
        self._log_lock = threading.Lock()
        # Results already written to the log, so the close-path
        # merge appends only the remainder by index, never by
        # phone+status matching (v1.1 I9).
        self._logged_results = 0
        self._theme = self.settings.get("theme", "Light")
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("980x640")
        self.minsize(860, 540)
        self._runner = None
        self._close_pending = False
        self._setting_vars = {}
        self._theme_var = tk.StringVar(value=self._theme)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()
        self._apply_theme()
        self.refresh_all()
        if self.load_error:
            self._handle_load_error()
        elif self.store.load_warning:
            self._set_status(f"Load warning: {self.store.load_warning}")

    def _handle_load_error(self):
        """Offer a restore after a corrupt data file (v1.1 M1).

        The corrupt file was left untouched by Store.load. Yes
        = restore from the newest backup; No = start fresh with
        an empty store (the corrupt file stays on disk, named
        in the status line, so nothing is silently lost)."""
        message = (f"The data file could not be loaded:\n{self.load_error}\n\n"
                   "Restore from the newest backup?")
        if messagebox.askyesno("Data file could not be loaded", message):
            ok, note = self.store.restore_from_backup()
            if ok:
                self.settings = self.store.data["settings"]
                self._theme = self.settings.get("theme", "Light")
                # A Dark-themed backup used to restore Dark in
                # settings but leave the whole window Light until
                # restart: the theme was never applied, and the
                # theme combobox still showed the old theme
                # (v1.3 L11). Apply it and sync the variable.
                self._theme_var.set(self._theme)
                # The Settings entries were never synced (v1.4
                # M1): they still showed the pre-restore
                # defaults, and clicking "Save settings" then
                # silently overwrote the just-restored settings
                # with those defaults -- the restore undone for
                # every setting. Sync every entry and the
                # dry-run checkbox from the restored settings.
                for key, var in self._setting_vars.items():
                    var.set(str(self.settings.get(key, "")))
                self._dry_run_var.set(
                    bool(self.settings.get("dry_run_default", True)))
                self._apply_theme()
                self.refresh_all()
                self._set_status(f"Data restored: {note}")
                return
            messagebox.showwarning("Restore failed",
                                   f"{note} Starting with an empty store. "
                                   "The corrupt file was not changed.")
        self._set_status(
            f"Started with an empty store -- data file could not be "
            f"loaded ({self.store.path}). Restore a backup over it "
            "and reopen the app to recover your data.")

    # -- theme ------------------------------------------------------
    def _apply_theme(self):
        theme = THEMES[self._theme]
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background=theme["bg"])
        style.configure("TLabel", background=theme["bg"], foreground=theme["text"])
        style.configure("TButton", background=theme["surface"],
                        foreground=theme["text"])
        style.configure("TNotebook", background=theme["bg"])
        style.configure("TNotebook.Tab", background=theme["surface_muted"],
                        foreground=theme["text"])
        style.configure("Treeview", background=theme["tree_bg"],
                        foreground=theme["tree_text"],
                        fieldbackground=theme["tree_bg"])
        style.map("Treeview", background=[("selected", theme["tree_sel_bg"])],
                  foreground=[("selected", theme["tree_sel_text"])])
        style.configure("TEntry", fieldbackground=theme["input_bg"],
                        foreground=theme["input_text"])
        style.configure("TCombobox", fieldbackground=theme["input_bg"],
                        foreground=theme["input_text"])
        # The clam layout draws the readonly combobox field
        # from the style MAP, not the configured fieldbackground:
        # the default map leaves the readonly field light grey
        # (#dcdad5) in Dark mode, so "Dark" was barely readable
        # (v1.2 L6). Map every state to the theme input colour.
        style.map("TCombobox",
                  fieldbackground=[("readonly", theme["input_bg"]),
                                   ("!readonly", theme["input_bg"])],
                  foreground=[("readonly", theme["input_text"]),
                              ("!readonly", theme["input_text"])],
                  selectbackground=[("readonly", theme["surface_muted"])],
                  selectforeground=[("readonly", theme["input_text"])])
        style.configure("TCheckbutton", background=theme["bg"],
                        foreground=theme["text"])
        style.map("TCheckbutton",
                  background=[("active", theme["bg"])])
        # Dark theme used to leave the notebook tabs, tree
        # headings and status strip light (v1.1 L12).
        style.configure("Treeview.Heading", background=theme["surface_muted"],
                        foreground=theme["text"])
        style.map("TNotebook.Tab",
                  background=[("selected", theme["surface"]),
                              ("!selected", theme["surface_muted"])],
                  foreground=[("selected", theme["text"]),
                              ("!selected", theme["muted"])])
        style.configure("Status.TLabel", background=theme["surface_muted"],
                        foreground=theme["text"])
        self.configure(background=theme["bg"])
        for widget in self.winfo_children():
            self._theme_widget(widget, theme)

    def _theme_widget(self, widget, theme):
        try:
            cls = widget.winfo_class()
        except Exception:
            return
        if cls in ("Frame", "LabelFrame", "TFrame"):
            try:
                widget.configure(background=theme["bg"])
            except Exception:
                pass
        if cls == "Canvas":
            # The Settings canvas is a raw tk.Canvas: it kept
            # its default light background in Dark theme (v1.1 L12).
            try:
                widget.configure(background=theme["bg"],
                                 highlightbackground=theme["bg"])
            except Exception:
                pass
        if cls == "Label":
            try:
                widget.configure(background=theme["bg"], foreground=theme["text"])
            except Exception:
                pass
        if cls == "Text":
            try:
                widget.configure(bg=theme["surface"], fg=theme["text"],
                                 insertbackground=theme["text"])
            except Exception:
                pass
        for child in widget.winfo_children():
            self._theme_widget(child, theme)

    def _toggle_theme(self):
        self._theme = "Dark" if self._theme == "Light" else "Light"
        self.settings["theme"] = self._theme
        self._theme_var.set(self._theme)
        try:
            self.store.save()
        except OSError:
            pass
        self._apply_theme()
        self.refresh_all()

    # -- tables -----------------------------------------------------
    def _make_tree(self, parent, columns):
        """columns: list of (key, heading, width, anchor, stretch).
        Returns (frame, tree). Scrollbars auto-hide when the
        content fits, so no dead tracks are shown."""
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=[c[0] for c in columns],
                            show="headings", selectmode="browse")
        for key, heading, width, anchor, stretch in columns:
            tree.heading(key, text=heading,
                         command=lambda k=key: self._sort_tree(tree, k))
            tree.column(key, width=width, anchor=anchor, stretch=stretch)
        vsb = _AutoScrollbar(frame, orient="vertical", command=tree.yview)
        hsb = _AutoScrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        tree._vsb = vsb
        tree._hsb = hsb
        return frame, tree

    def _sort_tree(self, tree, key):
        """Stable sort: numeric when every present value parses
        as a number (a trailing % is stripped); blanks and '-'
        always last in either direction. The sort is recorded
        on the tree so a refresh rebuilds the rows in the same
        order instead of silently unsorting them while the
        arrow stays (v1.2 L3)."""
        reverse = tree.heading(key)["text"].endswith("\u25b2")
        tree._sort_key = key
        tree._sort_reverse = reverse
        self._apply_tree_sort(tree, key, reverse)

    @staticmethod
    def _apply_tree_sort(tree, key, reverse):
        rows = [(tree.set(item, key), item) for item in tree.get_children("")]
        blanks = [r for r in rows if r[0] in ("", "-")]
        values = [r for r in rows if r[0] not in ("", "-")]

        def _num(value):
            try:
                return float(str(value).rstrip("%"))
            except ValueError:
                return None

        if values and all(_num(v[0]) is not None for v in values):
            values.sort(key=lambda r: _num(r[0]), reverse=reverse)
        else:
            values.sort(key=lambda r: str(r[0]).lower(), reverse=reverse)
        ordered = values + blanks
        for index, (_value, item) in enumerate(ordered):
            tree.move(item, "", index)
        arrow = "\u25bc" if reverse else "\u25b2"
        for col in tree["columns"]:
            text = tree.heading(col)["text"].rstrip("\u25b2\u25bc")
            if col == key:
                tree.heading(col, text=text + arrow)
            else:
                tree.heading(col, text=text)

    def _bind_cell_tooltip(self, tree, column_map):
        """One binding set per tree, one shared tip window:
        column_map maps column key -> row-value key. Hover and
        selection show at most one tip (MailForge v2.6 L1)."""
        tip = {"win": None}

        def _hide():
            if tip["win"] is not None:
                try:
                    tip["win"].destroy()
                except Exception:
                    pass
                tip["win"] = None

        def _show_at(row, column, x, y):
            _hide()
            if row not in tree.get_children(""):
                return
            value = tree.set(row, column_map[column])
            width = tree.column(column, "width")
            if cell_text_fits(value, width):
                return
            win = tk.Toplevel(tree)
            win.wm_overrideredirect(True)
            win.wm_geometry(f"+{x}+{y}")
            # The tooltip window used to be hardcoded light
            # (#ffffe0) in Dark mode (v1.2 I3): theme it like
            # the rest of the UI.
            theme = THEMES.get(self._theme, THEMES["Light"])
            label = tk.Label(win, text=value, background=theme["surface"],
                             foreground=theme["text"], relief="solid",
                             borderwidth=1, wraplength=400, justify="left")
            label.pack()
            tip["win"] = win

        def _on_motion(event):
            row = tree.identify_row(event.y)
            column = tree.identify_column(event.x)
            if not row or not column.startswith("#"):
                _hide()
                return
            col_index = int(column[1:]) - 1
            columns = list(tree["columns"])
            if col_index >= len(columns) or columns[col_index] not in column_map:
                _hide()
                return
            _show_at(row, columns[col_index],
                     event.x_root + 12, event.y_root + 12)

        def _on_select(_event):
            selection = tree.selection()
            if not selection:
                return
            row = selection[0]
            bbox = tree.bbox(row, column="#1")
            if not bbox:
                return
            for column in tree["columns"]:
                if column in column_map:
                    _show_at(row, column, bbox[0] + 12, bbox[1] + bbox[3] + 12)
                    return

        tree.bind("<Motion>", _on_motion, add="+")
        tree.bind("<Leave>", lambda _e: _hide(), add="+")
        tree.bind("<ButtonPress>", lambda _e: _hide(), add="+")
        tree.bind("<<TreeviewSelect>>", _on_select, add="+")
        tree._tooltip_tip = tip

    # -- layout -----------------------------------------------------
    def _build(self):
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=6, pady=6)
        self.tab_dash = ttk.Frame(self.nb)
        self.tab_accounts = ttk.Frame(self.nb)
        self.tab_contacts = ttk.Frame(self.nb)
        self.tab_templates = ttk.Frame(self.nb)
        self.tab_campaigns = ttk.Frame(self.nb)
        self.tab_blacklist = ttk.Frame(self.nb)
        self.tab_reports = ttk.Frame(self.nb)
        self.tab_settings = ttk.Frame(self.nb)
        for tab, title in ((self.tab_dash, "Dashboard"),
                           (self.tab_accounts, "Accounts"),
                           (self.tab_contacts, "Contacts"),
                           (self.tab_templates, "Templates"),
                           (self.tab_campaigns, "Campaigns"),
                           (self.tab_blacklist, "Blacklist"),
                           (self.tab_reports, "Reports"),
                           (self.tab_settings, "Settings")):
            self.nb.add(tab, text=title)
        self._build_dashboard()
        self._build_accounts()
        self._build_contacts()
        self._build_templates()
        self._build_campaigns()
        self._build_blacklist()
        self._build_reports()
        self._build_settings()
        self.status_label = ttk.Label(self, text="Ready.", anchor="w",
                                      style="Status.TLabel")
        self.status_label.pack(fill="x", padx=6, pady=(0, 4))
        # Long load warnings are truncated in the one-line
        # status bar with no way to read them (v1.2 L7): a
        # click shows the full text in a dialog, hovering shows
        # it in a tooltip.
        self.status_label.bind("<Button-1>",
                               lambda _e: self._show_status_details())
        self._bind_status_tooltip()
        self.bind("<Control-t>", lambda _e: self._toggle_theme())
        self.bind("<Control-T>", lambda _e: self._toggle_theme())
        self.bind("<F5>", lambda _e: self.refresh_all())

    def _set_status(self, text):
        # Keep the full text (v1.2 L7): the label shows one
        # truncated line, the dialog/tooltip show all of it.
        self._status_text = text
        self.status_label.configure(text=text)

    def _show_status_details(self):
        """Show the full status text in a dialog (v1.2 L7)."""
        text = getattr(self, "_status_text", "") or self.status_label.cget("text")
        messagebox.showinfo("Status", text)

    def _bind_status_tooltip(self):
        """Hovering the status bar shows the full status text
        in a themed tooltip (v1.2 L7)."""
        tip = {"win": None}

        def _hide():
            if tip["win"] is not None:
                try:
                    tip["win"].destroy()
                except Exception:
                    pass
                tip["win"] = None

        def _show(event):
            text = getattr(self, "_status_text", "") or ""
            if not text:
                return
            if cell_text_fits(text, self.status_label.winfo_width() or 900):
                return
            _hide()
            theme = THEMES.get(self._theme, THEMES["Light"])
            win = tk.Toplevel(self.status_label)
            win.wm_overrideredirect(True)
            win.wm_geometry(f"+{event.x_root + 12}+{event.y_root - 40}")
            label = tk.Label(win, text=text, background=theme["surface"],
                             foreground=theme["text"], relief="solid",
                             borderwidth=1, wraplength=700, justify="left")
            label.pack()
            tip["win"] = win

        self.status_label.bind("<Enter>", _show, add="+")
        self.status_label.bind("<Leave>", lambda _e: _hide(), add="+")
        self._status_tip = tip

    def _toolbar(self, parent, buttons):
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(0, 4))
        for label, command in buttons:
            ttk.Button(bar, text=label, command=command).pack(side="left", padx=2)
        return bar

    def _empty_label(self, parent, text):
        label = ttk.Label(parent, text=text, foreground=THEMES[self._theme]["muted"])
        label.pack(fill="x", pady=2)
        return label

    # -- Dashboard --------------------------------------------------
    def _build_dashboard(self):
        ttk.Label(self.tab_dash, text=f"{APP_NAME} v{APP_VERSION}",
                  font=("", 13, "bold")).pack(anchor="w", pady=(4, 2))
        mode, label = secret_storage_mode()
        ttk.Label(self.tab_dash,
                  text=f"Credentials are stored with: {label}.",
                  foreground=THEMES[self._theme]["muted"]).pack(anchor="w")
        self.dash_checklist_label = ttk.Label(
            self.tab_dash,
            text="First-run checklist: 1) add a gateway account in "
                 "Accounts, 2) import contacts, 3) write a template, "
                 "4) dry-run a campaign before sending.",
            wraplength=900, justify="left")
        self.dash_checklist_label.pack(anchor="w", pady=4)
        # The checklist used to wrap at a fixed 900px, wider
        # than the 860px minimum window, so at minimum size its
        # tail ran off the right edge with no scrollbar (v1.3
        # L13). Track the window width instead. The binding is
        # on the window, not the tab: a hidden notebook tab gets
        # no Configure event on resize, so a tab binding would
        # leave the wraplength stale whenever another tab was
        # selected.
        self.bind("<Configure>", self._resize_checklist, add="+")
        self.dash_total_label = ttk.Label(self.tab_dash, text="Messages sent: 0")
        self.dash_total_label.pack(anchor="w")
        # The caps line has the same fixed-width problem the
        # checklist had (v1.3 L13): with a long account name
        # it ran off the right edge at 900x600 (v1.4 L1).
        # Track the window width like the checklist does.
        self.dash_caps_label = ttk.Label(self.tab_dash, text="Caps: none set",
                                         wraplength=900, justify="left")
        self.dash_caps_label.pack(anchor="w")
        self.dash_stats_text = tk.Text(self.tab_dash, height=8, wrap="word")
        self.dash_stats_text.pack(fill="both", expand=True, pady=4)
        self._toolbar(self.tab_dash, [
            ("Refresh", self.refresh_all),
            ("Backup data", self._backup_data),
            ("About", self._show_about),
        ])

    def _resize_checklist(self, event):
        """Keep the Dashboard checklist and caps line inside
        the window.

        Both labels wrap at `wraplength`; tracking the window
        width (minus the notebook/tab padding) keeps their
        tails readable at the 860px minimum instead of running
        off the edge (checklist v1.3 L13, caps line v1.4 L1)."""
        width = max(200, event.width - 40)
        self.dash_checklist_label.configure(wraplength=width)
        self.dash_caps_label.configure(wraplength=width)

    # -- Accounts ---------------------------------------------------
    def _build_accounts(self):
        self._toolbar(self.tab_accounts, [
            ("Add account", self._add_account),
            ("Edit account", self._edit_account),
            ("Delete account", self._delete_account),
            ("Toggle enabled", self._toggle_account),
        ])
        self._accounts_empty_label = self._empty_label(
            self.tab_accounts, "No gateway accounts yet. Add one to send SMS.")
        _frame, self.account_tree = self._make_tree(self.tab_accounts, [
            ("name", "Name", 140, "w", False),
            ("provider", "Provider", 130, "w", False),
            ("endpoint", "Endpoint / host", 150, "w", True),
            ("enabled", "Enabled", 70, "center", False),
            ("caps", "Caps", 120, "w", False),
            ("sender", "Sender ID", 110, "w", False),
        ])
        self._bind_cell_tooltip(self.account_tree,
                                {"endpoint": "endpoint", "name": "name",
                                 "caps": "caps", "sender": "sender",
                                 "provider": "provider", "enabled": "enabled"})
        self.account_tree.bind("<Double-1>", lambda _e: self._edit_account())

    def _selected_account(self):
        selection = self.account_tree.selection()
        if not selection:
            messagebox.showinfo("No account", "Select an account first.")
            return None
        for account in self.store.data["accounts"]:
            if account.get("id") == selection[0]:
                return account
        messagebox.showinfo("No account",
                            "That account no longer exists -- refresh and try again.")
        return None

    def _account_dialog(self, account=None):
        dialog = tk.Toplevel(self)
        dialog.title("Edit account" if account else "Add account")
        dialog.geometry("520x660")
        dialog.transient(self)
        dialog.grab_set()
        fields = {}
        values = account or new_account()
        row = 0
        # Secret fields are masked, and editing an account shows
        # a blank secret field instead of the stored obf:/dpapi:
        # gibberish (v1.1 L8). A blank secret on save keeps the
        # stored value.
        secret_keys = ("api_key", "api_secret", "smpp_password")
        for key, label in (("name", "Name"), ("endpoint", "Endpoint URL"),
                           ("api_key", "API key / account SID"),
                           ("api_secret", "API secret / auth token"),
                           ("sender_id", "Sender ID"),
                           ("smpp_host", "SMPP host"),
                           ("smpp_system_id", "SMPP system ID"),
                           ("smpp_password", "SMPP password")):
            ttk.Label(dialog, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=3)
            entry = ttk.Entry(dialog, width=40,
                              show="*" if key in secret_keys else "")
            stored = str(values.get(key, "") or "")
            if key in secret_keys and is_secret_protected(stored):
                stored = ""
            entry.insert(0, stored)
            entry.grid(row=row, column=1, sticky="ew", padx=6, pady=3)
            fields[key] = entry
            row += 1
        ttk.Label(dialog,
                  text="Secret fields are masked. Leave a secret blank "
                       "to keep the stored value.",
                  wraplength=480, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", padx=6, pady=3)
        row += 1
        ttk.Label(dialog, text="Provider").grid(row=row, column=0, sticky="w", padx=6, pady=3)
        ptype_var = tk.StringVar(value=values.get("provider_type", "twilio"))
        ttk.Combobox(dialog, textvariable=ptype_var, values=PROVIDER_TYPES,
                     state="readonly").grid(row=row, column=1, sticky="ew", padx=6, pady=3)
        row += 1
        ttk.Label(dialog, text="Daily cap (0 = no cap)").grid(
            row=row, column=0, sticky="w", padx=6, pady=3)
        daily_var = tk.StringVar(value=str(values.get("daily_cap", 0)))
        ttk.Entry(dialog, textvariable=daily_var, width=12).grid(
            row=row, column=1, sticky="w", padx=6, pady=3)
        row += 1
        ttk.Label(dialog, text="Monthly cap (0 = no cap)").grid(
            row=row, column=0, sticky="w", padx=6, pady=3)
        monthly_var = tk.StringVar(value=str(values.get("monthly_cap", 0)))
        ttk.Entry(dialog, textvariable=monthly_var, width=12).grid(
            row=row, column=1, sticky="w", padx=6, pady=3)
        row += 1
        # SMPP port and TLS were not editable in v1.0 (v1.1 L10):
        # the port was stuck at the 2775 default.
        ttk.Label(dialog, text="SMPP port").grid(
            row=row, column=0, sticky="w", padx=6, pady=3)
        smpp_port_var = tk.StringVar(value=str(values.get("smpp_port", 2775)))
        ttk.Entry(dialog, textvariable=smpp_port_var, width=12).grid(
            row=row, column=1, sticky="w", padx=6, pady=3)
        row += 1
        smpp_tls_var = tk.BooleanVar(value=bool(values.get("smpp_tls", False)))
        ttk.Checkbutton(dialog, text="SMPP TLS", variable=smpp_tls_var).grid(
            row=row, column=1, sticky="w", padx=6, pady=3)
        row += 1
        ttk.Label(dialog,
                  text="SMPP accounts store config only -- "
                       "they refuse to send.",
                  wraplength=480, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", padx=6, pady=6)
        row += 1

        def _save():
            data = dict(values)
            for key, entry in fields.items():
                data[key] = entry.get()
            data["provider_type"] = ptype_var.get()
            try:
                data["daily_cap"] = int(daily_var.get() or 0)
                data["monthly_cap"] = int(monthly_var.get() or 0)
                data["smpp_port"] = int(smpp_port_var.get() or 2775)
            except ValueError:
                messagebox.showwarning("Bad number",
                                       "Caps and the SMPP port must be whole numbers.")
                return
            data["smpp_tls"] = bool(smpp_tls_var.get())
            # Secrets are protected at rest, never stored plain.
            # api_key is protected too: for a generic profile it
            # IS the Bearer token (v1.1 L8). A blank secret keeps
            # the stored value; a typed one is protected, and a
            # DPAPI failure that falls back to obfuscation is
            # warned about instead of downgrading silently.
            fell_back = []
            for secret_key in ("api_key", "api_secret", "smpp_password"):
                entered = data.get(secret_key, "")
                if entered and not is_secret_protected(entered):
                    protected, did_fall_back = protect_secret_warn(entered)
                    data[secret_key] = protected
                    if did_fall_back:
                        fell_back.append(secret_key)
                elif not entered and account is not None:
                    data[secret_key] = account.get(secret_key, "")
            problems = validate_account(data)
            if problems:
                messagebox.showwarning("Account incomplete", "\n".join(problems))
                return
            if account is None:
                self.store.data["accounts"].append(data)
            else:
                account.update(data)
            self.store.save()
            self.refresh_all()
            dialog.destroy()
            if fell_back:
                messagebox.showwarning(
                    "Secret stored obfuscated, not encrypted",
                    "Windows DPAPI failed for: " + ", ".join(fell_back) +
                    ". Those secrets are stored obfuscated only -- "
                    "not encrypted -- until DPAPI works again.")
            self._set_status(f"Account '{data['name']}' saved.")

        ttk.Button(dialog, text="Save", command=_save).grid(
            row=row, column=1, sticky="e", padx=6, pady=8)
        dialog.wait_window()

    def _add_account(self):
        self._account_dialog()

    def _edit_account(self):
        account = self._selected_account()
        if account is not None:
            self._account_dialog(account)

    def _delete_account(self):
        account = self._selected_account()
        if account is None:
            return
        # Unlike lists and templates, campaigns do not bind an
        # account by id -- they rotate across every enabled
        # account -- so any campaign may use this one (v1.3 I12).
        # Say so instead of deleting silently from the pool.
        text = f"Delete account '{account.get('name')}'?"
        if self.store.data["campaigns"]:
            count = len(self.store.data["campaigns"])
            text += (f"\nWarning: {count} campaign(s) exist and rotate "
                     "across all enabled accounts -- deleting this "
                     "account removes it from the rotation pool.")
        if messagebox.askyesno("Delete account", text):
            self.store.data["accounts"].remove(account)
            self.store.save()
            self.refresh_all()

    def _toggle_account(self):
        account = self._selected_account()
        if account is None:
            return
        account["enabled"] = not account.get("enabled", True)
        self.store.save()
        self.refresh_all()

    # -- Contacts ---------------------------------------------------
    def _build_contacts(self):
        self._toolbar(self.tab_contacts, [
            ("Import CSV", self._import_contacts),
            ("New list", self._new_list),
            ("Delete list", self._delete_list),
            ("View contacts", self._view_list_contacts),
        ])
        self._lists_empty_label = self._empty_label(
            self.tab_contacts, "No contact lists yet. Import a CSV to start.")
        _frame, self.list_tree = self._make_tree(self.tab_contacts, [
            ("name", "List", 180, "w", True),
            ("count", "Contacts", 80, "e", False),
            ("duplicates", "Duplicates", 100, "e", False),
            ("invalid", "Invalid rows", 100, "e", False),
            ("created", "Created", 140, "w", False),
        ])
        self._bind_cell_tooltip(self.list_tree,
                                {"name": "name", "count": "count",
                                 "duplicates": "duplicates",
                                 "invalid": "invalid", "created": "created"})

    def _selected_list(self):
        selection = self.list_tree.selection()
        if not selection:
            messagebox.showinfo("No list", "Select a list first.")
            return None
        for lst in self.store.data["lists"]:
            if lst.get("id") == selection[0]:
                return lst
        messagebox.showinfo("No list",
                            "That list no longer exists -- refresh and try again.")
        return None

    def _import_contacts(self):
        path = filedialog.askopenfilename(
            title="Import contacts CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
        contacts, invalid, duplicates, notes = parse_contacts_csv(
            text, self.settings.get("default_country_code", "1"))
        name = os.path.splitext(os.path.basename(path))[0]
        lst = new_list(name, contacts)
        lst["invalid_rows"] = invalid
        lst["duplicates_removed"] = duplicates
        self.store.data["lists"].append(lst)
        self.store.save()
        self.refresh_all()
        summary = f"Imported {len(lst['contacts'])} contacts into '{name}'."
        if notes:
            summary += "\n" + "\n".join(notes)
        messagebox.showinfo("Import complete", summary)

    def _new_list(self):
        name = simpledialog.askstring("New list", "List name:")
        if name:
            name = name.strip()
            # Campaigns bind lists by name (first match wins),
            # so two lists must not share a name (v1.1 L17).
            if any(lst.get("name", "").strip().lower() == name.lower()
                   for lst in self.store.data["lists"]):
                messagebox.showwarning(
                    "Duplicate list name",
                    f"A list named '{name}' already exists. "
                    "List names must be unique.")
                return
            self.store.data["lists"].append(new_list(name, []))
            self.store.save()
            self.refresh_all()

    def _delete_list(self):
        lst = self._selected_list()
        if lst is None:
            return
        using = [c.get("name", "") for c in self.store.data["campaigns"]
                 if c.get("list_id") == lst.get("id")]
        text = f"Delete list '{lst.get('name')}'?"
        if using:
            # Warn instead of leaving a campaign pointing at a
            # deleted list (v1.1 L13).
            text += (f"\nWarning: {len(using)} campaign(s) use this list: "
                     + ", ".join(using) + ".")
        if messagebox.askyesno("Delete list", text):
            self.store.data["lists"].remove(lst)
            self.store.save()
            self.refresh_all()

    def _view_list_contacts(self):
        lst = self._selected_list()
        if lst is None:
            return
        dialog = tk.Toplevel(self)
        dialog.title(f"Contacts -- {lst.get('name')}")
        dialog.geometry("640x420")
        frame, tree = self._make_tree(dialog, [
            ("phone", "Phone", 150, "w", False),
            ("first_name", "First name", 130, "w", True),
            ("last_name", "Last name", 130, "w", True),
        ])
        for contact in lst.get("contacts", []):
            tree.insert("", "end", values=(contact.get("phone", ""),
                                            contact.get("first_name", ""),
                                            contact.get("last_name", "")))
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(pady=4)

    # -- Templates --------------------------------------------------
    def _build_templates(self):
        self._toolbar(self.tab_templates, [
            ("New template", self._new_template),
            ("Edit template", self._edit_template),
            ("Delete template", self._delete_template),
            ("Preview", self._preview_template),
        ])
        self._templates_empty_label = self._empty_label(
            self.tab_templates, "No templates yet. Write one with {first_name} fields.")
        _frame, self.template_tree = self._make_tree(self.tab_templates, [
            ("name", "Name", 180, "w", True),
            ("text", "Text", 420, "w", True),
            ("fields", "Fields", 150, "w", False),
        ])
        self._bind_cell_tooltip(self.template_tree,
                                {"text": "text", "name": "name",
                                 "fields": "fields"})

    def _selected_template(self):
        selection = self.template_tree.selection()
        if not selection:
            messagebox.showinfo("No template", "Select a template first.")
            return None
        for template in self.store.data["templates"]:
            if template.get("id") == selection[0]:
                return template
        messagebox.showinfo("No template",
                            "That template no longer exists -- refresh and try again.")
        return None

    def _template_dialog(self, template=None):
        dialog = tk.Toplevel(self)
        dialog.title("Edit template" if template else "New template")
        dialog.geometry("560x380")
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text="Name").pack(anchor="w", padx=6, pady=2)
        name_entry = ttk.Entry(dialog, width=50)
        name_entry.pack(fill="x", padx=6)
        if template:
            name_entry.insert(0, template.get("name", ""))
        ttk.Label(dialog, text="Text (use {first_name}, {last_name} or custom fields)").pack(
            anchor="w", padx=6, pady=2)
        text_widget = tk.Text(dialog, height=10, wrap="word")
        text_widget.pack(fill="both", expand=True, padx=6)
        if template:
            text_widget.insert("1.0", template.get("text", ""))
        self._count_label = ttk.Label(dialog, text="")
        self._count_label.pack(anchor="w", padx=6)

        def _update_count(_event=None):
            text = text_widget.get("1.0", "end-1c")
            encoding, units, segments, _limit = count_segments(text)
            self._count_label.configure(
                text=f"{encoding}, {units} units, {segments} segment(s)")

        text_widget.bind("<KeyRelease>", _update_count)
        _update_count()

        def _save():
            name = name_entry.get().strip()
            text = text_widget.get("1.0", "end-1c")
            if not name:
                messagebox.showwarning("No name", "Give the template a name.")
                return
            # Duplicate template names are refused: campaigns
            # bind templates by name, first match wins (v1.1 L17).
            if any(t.get("name", "").strip().lower() == name.lower()
                   and t is not template
                   for t in self.store.data["templates"]):
                messagebox.showwarning(
                    "Duplicate template name",
                    f"A template named '{name}' already exists. "
                    "Template names must be unique.")
                return
            # An empty message is refused before it can be sent
            # (v1.1 L14).
            if not text.strip():
                messagebox.showwarning(
                    "Empty template",
                    "The template text is empty -- nothing would be "
                    "sent. Write a message first.")
                return
            if template is None:
                self.store.data["templates"].append(new_template(name, text))
            else:
                template["name"] = name
                template["text"] = text
            self.store.save()
            self.refresh_all()
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=_save).pack(pady=6)
        dialog.wait_window()

    def _new_template(self):
        self._template_dialog()

    def _edit_template(self):
        template = self._selected_template()
        if template is not None:
            self._template_dialog(template)

    def _delete_template(self):
        template = self._selected_template()
        if template is None:
            return
        using = [c.get("name", "") for c in self.store.data["campaigns"]
                 if c.get("template_id") == template.get("id")]
        text = f"Delete template '{template.get('name')}'?"
        if using:
            text += (f"\nWarning: {len(using)} campaign(s) use this template: "
                     + ", ".join(using) + ".")
        if messagebox.askyesno("Delete template", text):
            self.store.data["templates"].remove(template)
            self.store.save()
            self.refresh_all()

    def _preview_template(self):
        template = self._selected_template()
        if template is None:
            return
        lists = self.store.data["lists"]
        contact = {}
        list_name = ""
        # Preview against the list selected in Contacts when
        # there is one, else the first list that has contacts
        # (v1.1 L15): the first list's first contact was used
        # even when it was empty and another list had contacts.
        selected = self.list_tree.selection()
        ordered = list(lists)
        if selected:
            ordered.sort(key=lambda lst: 0 if lst.get("id") == selected[0] else 1)
        for lst in ordered:
            if lst.get("contacts"):
                contact = lst["contacts"][0]
                list_name = lst.get("name", "")
                break
        rendered, missing = render_template(template.get("text", ""), contact)
        encoding, units, segments, _limit = count_segments(rendered)
        note = f"\nMissing fields shown as [missing]: {', '.join(missing)}" if missing else ""
        source = f"\nPreview contact from list '{list_name}'." if list_name else ""
        messagebox.showinfo("Template preview",
                            f"{rendered}\n\n{encoding}, {units} units, "
                            f"{segments} segment(s){note}{source}")

    # -- Campaigns --------------------------------------------------
    def _build_campaigns(self):
        self._toolbar(self.tab_campaigns, [
            ("New campaign", self._new_campaign),
            ("Dry run", self._dry_run_campaign),
            ("Send campaign", self._send_campaign),
            ("Pause", self._pause_campaign),
            ("Resume", self._resume_campaign),
            ("Cancel", self._cancel_campaign),
        ])
        self._campaigns_empty_label = self._empty_label(
            self.tab_campaigns, "No campaigns yet. Create one from a list + template.")
        _frame, self.campaign_tree = self._make_tree(self.tab_campaigns, [
            ("name", "Campaign", 180, "w", True),
            ("list", "List", 130, "w", False),
            ("template", "Template", 130, "w", False),
            ("status", "Status", 90, "w", False),
            ("created", "Created", 140, "w", False),
        ])
        self._bind_cell_tooltip(self.campaign_tree,
                                {"name": "name", "list": "list",
                                 "template": "template", "status": "status",
                                 "created": "created"})
        self.campaign_progress = ttk.Progressbar(self.tab_campaigns, mode="determinate")
        self.campaign_progress.pack(fill="x", pady=4)
        self.campaign_status_label = ttk.Label(self.tab_campaigns, text="Idle.")
        self.campaign_status_label.pack(anchor="w")

    def _selected_campaign(self):
        selection = self.campaign_tree.selection()
        if not selection:
            messagebox.showinfo("No campaign", "Select a campaign first.")
            return None
        for campaign in self.store.data["campaigns"]:
            if campaign.get("id") == selection[0]:
                return campaign
        messagebox.showinfo("No campaign",
                            "That campaign no longer exists -- refresh and try again.")
        return None

    def _list_by_id(self, list_id):
        for lst in self.store.data["lists"]:
            if lst.get("id") == list_id:
                return lst
        return None

    def _template_by_id(self, template_id):
        for template in self.store.data["templates"]:
            if template.get("id") == template_id:
                return template
        return None

    def _new_campaign(self):
        if not self.store.data["lists"]:
            messagebox.showinfo("No lists", "Import a contact list first.")
            return
        if not self.store.data["templates"]:
            messagebox.showinfo("No templates", "Write a template first.")
            return
        dialog = tk.Toplevel(self)
        dialog.title("New campaign")
        dialog.geometry("420x220")
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(dialog, text="Name").pack(anchor="w", padx=6, pady=2)
        name_entry = ttk.Entry(dialog, width=40)
        name_entry.pack(fill="x", padx=6)
        ttk.Label(dialog, text="List").pack(anchor="w", padx=6, pady=2)
        list_var = tk.StringVar(value=self.store.data["lists"][0].get("name", ""))
        ttk.Combobox(dialog, textvariable=list_var,
                     values=[lst.get("name", "") for lst in self.store.data["lists"]],
                     state="readonly").pack(fill="x", padx=6)
        ttk.Label(dialog, text="Template").pack(anchor="w", padx=6, pady=2)
        template_var = tk.StringVar(value=self.store.data["templates"][0].get("name", ""))
        ttk.Combobox(dialog, textvariable=template_var,
                     values=[t.get("name", "") for t in self.store.data["templates"]],
                     state="readonly").pack(fill="x", padx=6)

        def _save():
            name = name_entry.get().strip()
            if not name:
                messagebox.showwarning("No name", "Give the campaign a name.")
                return
            lst = next((x for x in self.store.data["lists"]
                        if x.get("name") == list_var.get()), None)
            template = next((x for x in self.store.data["templates"]
                             if x.get("name") == template_var.get()), None)
            self.store.data["campaigns"].append(
                new_campaign(name, lst.get("id") if lst else "",
                             template.get("id") if template else ""))
            self.store.save()
            self.refresh_all()
            dialog.destroy()

        ttk.Button(dialog, text="Create", command=_save).pack(pady=8)
        dialog.wait_window()

    def _campaign_parts(self, campaign):
        lst = self._list_by_id(campaign.get("list_id", ""))
        template = self._template_by_id(campaign.get("template_id", ""))
        if lst is None or template is None:
            return None, None
        return lst, template

    def _estimate_for(self, lst, template):
        """Cap-aware dry-run estimate for a campaign's parts."""
        return dry_run_estimate(
            lst.get("contacts", []), template.get("text", ""),
            self.store.data["blacklist"],
            accounts=self.store.data["accounts"],
            counts=self.store.data["counts"], settings=self.settings,
            # The per-minute window is the store's persisted
            # list (v1.2 L1): without it the dry run ignored
            # the per-minute limit entirely.
            recent_timestamps=self.store.data["recent_sends"])

    def _dry_run_campaign(self):
        campaign = self._selected_campaign()
        if campaign is None:
            return
        lst, template = self._campaign_parts(campaign)
        if lst is None or template is None:
            messagebox.showwarning("Campaign incomplete",
                                   "The campaign's list or template is missing.")
            return
        estimate = self._estimate_for(lst, template)
        cap_note = ""
        if estimate["cap_limited"]:
            cap_note = (f"\nCaps allow only "
                        f"{estimate['sendable_within_caps']} of "
                        f"{estimate['total_segments']} segments right now.")
        if estimate.get("rate_limit_note"):
            cap_note += f"\n{estimate['rate_limit_note']}"
        messagebox.showinfo(
            "Dry run -- nothing sent",
            f"Campaign '{campaign.get('name')}'\n"
            f"Recipients: {estimate['recipients']}\n"
            f"Suppressed: {estimate['suppressed']}\n"
            f"Total segments: {estimate['total_segments']}\n"
            f"Sendable within caps: {estimate['sendable_within_caps']} segments"
            f"{cap_note}\n"
            f"First message preview:\n"
            f"{estimate['previews'][0]['rendered'] if estimate['previews'] else '(no recipients)'}")

    def _send_campaign(self):
        campaign = self._selected_campaign()
        if campaign is None:
            return
        lst, template = self._campaign_parts(campaign)
        if lst is None or template is None:
            messagebox.showwarning("Campaign incomplete",
                                   "The campaign's list or template is missing.")
            return
        # An empty template is refused before anything is sent
        # (v1.1 L14).
        if not (template.get("text", "") or "").strip():
            messagebox.showwarning(
                "Empty template",
                "The campaign's template text is empty -- nothing "
                "would be sent. Write a message first.")
            return
        if not any(a.get("enabled", True) and a.get("provider_type") != "smpp"
                   for a in self.store.data["accounts"]):
            messagebox.showwarning(
                "No HTTP account",
                "Add and enable an HTTP gateway account first. "
                "SMPP accounts cannot send.")
            return
        if self._runner is not None and self._runner._thread is not None \
                and self._runner._thread.is_alive():
            messagebox.showinfo("Already running", "A campaign is already running.")
            return
        estimate = self._estimate_for(lst, template)
        # A campaign with no sendable recipients used to be
        # confirmed and then recorded "done" having sent nothing
        # (v1.3 L7). Refuse it before anything starts.
        if estimate["recipients"] == 0:
            messagebox.showwarning(
                "No recipients",
                "This campaign has no sendable recipients -- the "
                "list is empty or every number is suppressed. "
                "Nothing was sent.")
            return
        # A template that renders to nothing but the placeholder
        # fallback for every recipient (v1.3 L6) is refused the
        # same way; the runner still refuses it per recipient
        # as defence in depth.
        if estimate["previews"] and all(
                not p["rendered"].replace("[missing]", "").strip()
                for p in estimate["previews"]):
            messagebox.showwarning(
                "Nothing to send",
                "Every message would be only the placeholder "
                "fallback '[missing]' -- the template's fields "
                "are empty for all recipients. Nothing was sent.")
            return
        # The confirm now uses the dry-run numbers (v1.1 L4):
        # sendable / suppressed / segments, not the raw list
        # size (which counted suppressed numbers too).
        confirm_text = (
            f"Send campaign '{campaign.get('name')}'?\n"
            f"Sendable recipients: {estimate['recipients']}\n"
            f"Suppressed (skipped): {estimate['suppressed']}\n"
            f"Total segments: {estimate['total_segments']}\n"
            f"Sendable within caps: {estimate['sendable_within_caps']} segments")
        if estimate["cap_limited"]:
            confirm_text += ("\nCaps will stop the campaign before the "
                             "list runs out.")
        if campaign.get("status") in ("done", "stopped"):
            # Re-running a finished campaign re-sends to
            # everyone (v1.1 L4): warn, do not hide it. A
            # "stopped" campaign sent some of its list too
            # (v1.4 L5), so the same warning applies there.
            confirm_text += ("\nWarning: this campaign has already been "
                             f"sent (status '{campaign['status']}'). "
                             "Sending again re-sends to the whole list.")
        if self.settings.get("dry_run_default", True):
            # dry_run_default was a dead setting in v1.0 (v1.1
            # M4): when it is on, the dry run IS the confirm --
            # nothing sends until the user confirms the estimate.
            if not messagebox.askyesno("Dry run -- send after confirming",
                                       confirm_text + "\n\nSend now?"):
                return
        elif not messagebox.askyesno("Send campaign", confirm_text):
            return
        campaign["status"] = "running"
        self.campaign_status_label.configure(text="Sending...")
        self._logged_results = 0
        self._runner = CampaignRunner(
            campaign, lst.get("contacts", []), template.get("text", ""),
            self.store.data["accounts"], self.store.data["counts"],
            self.settings, self.store.data["blacklist"],
            sender=lambda a, to, body, sid: send_via_http(
                a, to, body, sid, timeout=int(self.settings.get("http_timeout", 15))),
            on_result=self._on_campaign_result,
            on_done=self._on_campaign_done,
            # The per-minute window is the store's persisted
            # list (v1.1 L6) and rotation continues from the
            # persisted index (v1.1 I3).
            recent_timestamps=self.store.data["recent_sends"],
            start_index=int(self.store.data.get("rotator_index", 0) or 0))
        self._runner.start()

    def _on_campaign_result(self, result):
        campaign = self._runner.campaign if self._runner else None
        # The worker thread appends while the main thread saves
        # (v1.1 I7): guard the log with the lock, and count the
        # rows written so the close-path merge knows where to
        # resume (v1.1 I9).
        with self._log_lock:
            self.store.data["log"].append(_log_row(
                result.get("phone", ""), result.get("status", "uncertain"),
                result.get("reason", ""), account_id=result.get("account_id"),
                campaign=campaign.get("name", "") if campaign else "",
                segments=result.get("segments", 0),
                provider_message_id=result.get("provider_message_id")))
            self._logged_results += 1
            prune_log(self.store.data["log"])
        # Coalesced refresh (v1.2 I6): refresh_all rebuilds
        # every tree and re-runs report_rows over the whole
        # log, so one refresh per recipient made a large
        # campaign O(n^2) in refresh work. Schedule at most
        # one refresh per event-loop turn instead.
        self._schedule_refresh()

    def _schedule_refresh(self):
        """Schedule refresh_all once; further calls before the
        turn runs are coalesced (v1.2 I6)."""
        if getattr(self, "_refresh_pending", False):
            return
        self._refresh_pending = True
        # after() needs the main loop: in the smoke harness
        # there is none, so a worker-thread after() raises
        # RuntimeError there. Degrade to "refresh on the next
        # manual refresh" instead of a traceback (v1.1).
        try:
            self.after(0, self._refresh_soon)
        except RuntimeError:
            self._refresh_pending = False

    def _refresh_soon(self):
        self._refresh_pending = False
        self.refresh_all()

    def _on_campaign_done(self, _results):
        try:
            self.after(0, self._campaign_finished)
        except RuntimeError:
            pass

    def _campaign_finished(self):
        self._finish_campaign_on_close()
        if self._runner is not None:
            self.store.data["rotator_index"] = self._runner._rotator._index
        self.store.save()
        if getattr(self, "_close_pending", False):
            # The user closed mid-send (v1.3 L12): the window
            # was hidden while the in-flight send finished, so
            # its record is saved -- now exit for real.
            try:
                self.destroy()
            except Exception:
                pass
            return
        self.refresh_all()
        # The finish label used to say "Done." for every
        # outcome (v1.4 L5): a campaign that stopped at a cap
        # or failed is not done. Say what actually happened.
        _finished_text = {
            "stopped": "Stopped at cap.",
            "failed": "Failed.",
            "cancelled": "Cancelled.",
        }.get(self._runner.campaign.get("status", "")
              if self._runner is not None else "", "Done.")
        self.campaign_status_label.configure(text=_finished_text)
        self._set_status("Campaign finished.")

    def _finish_campaign_on_close(self):
        """Merge runner results that arrived after the last
        on_result callback (close path). Results are merged by
        INDEX, not by phone+status matching (v1.1 I9): the old
        match dropped a genuinely identical second result.
        Only results beyond _logged_results are appended."""
        if self._runner is None or not self._runner.results:
            return
        campaign = self._runner.campaign
        with self._log_lock:
            for result in self._runner.results[self._logged_results:]:
                self.store.data["log"].append(_log_row(
                    result.get("phone", ""), result.get("status", "uncertain"),
                    result.get("reason", ""), account_id=result.get("account_id"),
                    campaign=campaign.get("name", "") if campaign else "",
                    segments=result.get("segments", 0),
                    provider_message_id=result.get("provider_message_id")))
            prune_log(self.store.data["log"])
            self._logged_results = len(self._runner.results)

    def _pause_campaign(self):
        if self._runner is not None:
            self._runner.pause()
            self.campaign_status_label.configure(text="Paused.")

    def _resume_campaign(self):
        if self._runner is not None:
            self._runner.resume()
            self.campaign_status_label.configure(text="Sending...")

    def _cancel_campaign(self):
        if self._runner is not None:
            self._runner.cancel()
            self.campaign_status_label.configure(text="Cancelling...")

    # -- Blacklist --------------------------------------------------
    def _build_blacklist(self):
        self._toolbar(self.tab_blacklist, [
            ("Add number", self._add_blacklist),
            ("Remove number", self._remove_blacklist),
            ("Import CSV", self._import_blacklist),
            ("Export CSV", self._export_blacklist),
        ])
        self._blacklist_empty_label = self._empty_label(
            self.tab_blacklist, "No suppressed numbers. STOP opt-outs land here automatically.")
        _frame, self.blacklist_tree = self._make_tree(self.tab_blacklist, [
            ("phone", "Phone", 170, "w", False),
            ("reason", "Reason", 220, "w", True),
            ("added", "Added", 150, "w", False),
        ])
        self._bind_cell_tooltip(self.blacklist_tree,
                                {"reason": "reason", "phone": "phone",
                                 "added": "added"})

    def _add_blacklist(self):
        raw = simpledialog.askstring("Suppress a number",
                                     "Phone number to suppress:")
        if not raw:
            return
        entry, outcome = add_suppression(self.store.data["blacklist"], raw)
        if entry is None:
            messagebox.showwarning("Invalid number",
                                   f"Could not suppress {raw!r}: {outcome}.")
            return
        if outcome == "already_suppressed":
            messagebox.showinfo("Already suppressed",
                                f"{entry.get('phone')} is already suppressed.")
            return
        self.store.save()
        self.refresh_all()

    def _remove_blacklist(self):
        selection = self.blacklist_tree.selection()
        if not selection:
            messagebox.showinfo("No number", "Select a number first.")
            return
        entry = None
        for candidate in self.store.data["blacklist"]:
            if candidate.get("id") == selection[0]:
                entry = candidate
                break
        if entry is None:
            messagebox.showinfo("No number",
                                "That entry no longer exists -- refresh and try again.")
            return
        if messagebox.askyesno("Remove suppression",
                               f"Stop suppressing {entry.get('phone')}?"):
            self.store.data["blacklist"].remove(entry)
            self.store.save()
            self.refresh_all()

    def _import_blacklist(self):
        path = filedialog.askopenfilename(
            title="Import suppression CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
        contacts, _invalid, _dupes, _notes = parse_contacts_csv(
            text, self.settings.get("default_country_code", "1"))
        added = 0
        for contact in contacts:
            entry, outcome = add_suppression(self.store.data["blacklist"],
                                             contact.get("phone", ""), reason="import")
            if outcome == "ok":
                added += 1
        self.store.save()
        self.refresh_all()
        messagebox.showinfo("Import complete", f"Suppressed {added} number(s).")

    def _export_blacklist(self):
        path = filedialog.asksaveasfilename(
            title="Export suppression list",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        with open(path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["phone", "reason", "added"])
            for entry in self.store.data["blacklist"]:
                writer.writerow([csv_safe(entry.get("phone", "")),
                                 csv_safe(entry.get("reason", "")),
                                 csv_safe(entry.get("added", ""))])
        self._set_status(f"Exported suppression list to {path}.")

    # -- Reports ----------------------------------------------------
    def _build_reports(self):
        self._toolbar(self.tab_reports, [
            ("Export log CSV", self._export_log),
            ("Clear log", self._clear_log),
        ])
        self.report_text = tk.Text(self.tab_reports, height=12, wrap="word")
        self.report_text.pack(fill="both", expand=True, pady=4)
        _frame, self.log_tree = self._make_tree(self.tab_reports, [
            ("at", "When", 140, "w", False),
            ("phone", "Phone", 140, "w", False),
            ("campaign", "Campaign", 120, "w", False),
            ("status", "Status", 90, "w", False),
            ("segments", "Segs", 50, "e", False),
            ("reason", "Reason", 220, "w", True),
        ])
        self._bind_cell_tooltip(self.log_tree,
                                {"reason": "reason", "at": "at",
                                 "phone": "phone", "campaign": "campaign",
                                 "status": "status", "segments": "segments"})

    def _export_log(self):
        path = filedialog.asksaveasfilename(
            title="Export send log",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(log_to_csv(self.store.data["log"]))
        self._set_status(f"Exported send log to {path}.")

    def _clear_log(self):
        if messagebox.askyesno("Clear log", "Clear the send log? This cannot be undone."):
            self.store.data["log"] = []
            self.store.save()
            self.refresh_all()

    # -- Settings ---------------------------------------------------
    def _build_settings(self):
        canvas = tk.Canvas(self.tab_settings)
        self._settings_canvas = canvas
        # The scrollbar is shown only when the content overflows
        # (v1.1 L18): a permanent track was shown even when the
        # settings fit at 900x600.
        scrollbar = ttk.Scrollbar(self.tab_settings, orient="vertical",
                                  command=canvas.yview)
        self._settings_scrollbar = scrollbar
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda _e: (canvas.configure(scrollregion=canvas.bbox("all")),
                               self._update_settings_scrollbar()))
        # The wheel binding used to be bind_all, so it scrolled
        # the settings canvas even with the mouse over another
        # tab (v1.1 L18). It now fires only while Settings is
        # the selected tab.
        def _on_settings_wheel(event):
            if self.nb.select() != str(self.tab_settings):
                return
            canvas.yview_scroll(-1 * (event.delta // 120), "units")
        canvas.bind_all("<MouseWheel>", _on_settings_wheel, add="+")
        self._update_settings_scrollbar()
        specs = [
            ("default_country_code", "Default country code (e.g. 1 for +1)"),
            ("global_daily_cap", "Global daily cap in segments (0 = no cap)"),
            ("per_minute_limit", "Per-minute rate limit"),
            ("http_timeout", "HTTP timeout (seconds)"),
            ("sender_id", "Default sender ID (1-11 letters/digits, or an E.164 number)"),
        ]
        for key, label in specs:
            ttk.Label(inner, text=label).pack(anchor="w", padx=6, pady=2)
            var = tk.StringVar(value=str(self.settings.get(key, "")))
            entry = ttk.Entry(inner, textvariable=var, width=30)
            entry.pack(anchor="w", padx=6)
            self._setting_vars[key] = var
        self._dry_run_var = tk.BooleanVar(value=bool(self.settings.get("dry_run_default", True)))
        ttk.Checkbutton(inner, text="Dry-run by default for new campaigns",
                        variable=self._dry_run_var).pack(anchor="w", padx=6, pady=4)
        self._theme_var = tk.StringVar(value=self._theme)
        ttk.Label(inner, text="Theme").pack(anchor="w", padx=6, pady=2)
        ttk.Combobox(inner, textvariable=self._theme_var,
                     values=["Light", "Dark"], state="readonly").pack(anchor="w", padx=6)
        mode, label = secret_storage_mode()
        ttk.Label(inner, text=f"Secret storage: {label}.",
                  wraplength=700, justify="left").pack(anchor="w", padx=6, pady=6)
        button_bar = ttk.Frame(self.tab_settings)
        button_bar.pack(fill="x", pady=4)
        self._settings_save_btn = ttk.Button(button_bar, text="Save settings",
                                             command=self._save_settings)
        self._settings_save_btn.pack(side="left", padx=4)
        ttk.Button(button_bar, text="Backup data",
                   command=self._backup_data).pack(side="left", padx=4)
        ttk.Button(button_bar, text="Toggle theme",
                   command=self._toggle_theme).pack(side="left", padx=4)

    def _update_settings_scrollbar(self):
        """Show the settings scrollbar only when the content
        overflows the canvas (v1.1 L18)."""
        canvas = getattr(self, "_settings_canvas", None)
        scrollbar = getattr(self, "_settings_scrollbar", None)
        if canvas is None or scrollbar is None:
            return
        try:
            region = canvas.bbox("all")
            if not region or region[3] - region[1] <= canvas.winfo_height():
                scrollbar.pack_forget()
            else:
                scrollbar.pack(side="right", fill="y")
        except Exception:
            pass

    def _save_settings(self):
        # Validate EVERYTHING first (v1.1 L9): the old code
        # applied valid values in memory and changed the theme
        # before discovering an invalid field, then returned
        # without saving -- so the in-memory settings differed
        # from the file until restart, when they vanished.
        clamped = []
        invalid = []
        pending = {}
        for key, var in self._setting_vars.items():
            raw = var.get()
            # Settings entries are text by nature: an int
            # setting typed as "30" must be parsed here, because
            # coerce_setting refuses numeric strings from the
            # data file (v1.3 I10 -- a JSON string where a number
            # belongs is a type error, but a dialog box can only
            # hold text).
            if SETTING_SPECS[key][0] == "int":
                try:
                    raw = int(str(raw).strip())
                except (TypeError, ValueError):
                    invalid.append(key)
                    continue
            coerced, valid, was_clamped = coerce_setting(key, raw)
            if not valid:
                invalid.append(key)
                continue
            if was_clamped:
                clamped.append(f"{key} ({raw} -> {coerced})")
            pending[key] = coerced
        if invalid:
            messagebox.showwarning(
                "Settings not saved",
                "Nothing was saved. These settings could not be read "
                "as numbers/text: " + ", ".join(invalid) +
                ". Fix them and save again.")
            return
        for key, coerced in pending.items():
            self.settings[key] = coerced
            self._setting_vars[key].set(str(coerced))
        self.settings["dry_run_default"] = bool(self._dry_run_var.get())
        new_theme = self._theme_var.get()
        if new_theme in THEMES and new_theme != self._theme:
            self._theme = new_theme
            self.settings["theme"] = new_theme
            self._apply_theme()
        self.store.save()
        self.refresh_all()
        if clamped:
            messagebox.showinfo(
                "Settings saved (clamped)",
                "Settings saved. These values were clamped into range: "
                + "; ".join(clamped) + ".")
        else:
            messagebox.showinfo("Settings saved", "Settings saved.")

    def _backup_data(self):
        try:
            self.store.save()
            target = self.store.backup()
        except OSError as exc:
            messagebox.showwarning("Backup failed", str(exc))
            return
        messagebox.showinfo("Backup complete", f"Backup saved to:\n{target}")

    def _show_about(self):
        messagebox.showinfo(
            "About SMSSender Pro",
            f"{APP_NAME} v{APP_VERSION}\n{APP_COPYRIGHT}\n\n"
            "Sends SMS only through your own gateway accounts. "
            "Accepted by the gateway is not the same as delivered -- "
            "delivery is uncertain unless a provider receipt says otherwise. "
            "SMPP transport is not implemented.")

    # -- refresh ----------------------------------------------------
    def refresh_all(self):
        data = self.store.data
        total_segments = sum(_safe_int(e.get("segments", 0) or 0)
                             for e in data.get("counts", []))
        # "Segments sent" is caps-records derived; the Reports
        # text is log-derived -- label the source so the two
        # can never silently disagree (v1.1 I4).
        self.dash_total_label.configure(
            text=f"Segments sent: {total_segments} (caps records)")
        caps_lines = []
        for account in data.get("accounts", []):
            caps_lines.append(f"{account.get('name')}: "
                              f"{cap_summary(account, data.get('counts', []), self.settings)}")
        self.dash_caps_label.configure(
            text="Caps: " + ("; ".join(caps_lines) if caps_lines else "no accounts yet"))
        report = report_rows(data.get("log", []))
        lines = []
        for day in sorted(report["by_day"]):
            row = report["by_day"][day]
            # Build the day line with report_row_line, the
            # same function Reports uses (v1.4 L2): the
            # hand-built version omitted queued and "other"
            # rows, so the Dashboard disagreed with Reports
            # for the same day.
            lines.append(f"{day}: {report_row_line(row)}")
        self.dash_stats_text.configure(state="normal")
        self.dash_stats_text.delete("1.0", "end")
        self.dash_stats_text.insert("1.0", "\n".join(lines) if lines else "No sends yet.")
        self.dash_stats_text.configure(state="disabled")
        self._refresh_tree(self.account_tree, [
            (a.get("name", ""), PROVIDER_LABELS.get(a.get("provider_type"), a.get("provider_type", "")),
             a.get("endpoint") or a.get("smpp_host", ""),
             "Yes" if a.get("enabled", True) else "No",
             cap_summary(a, data.get("counts", []), self.settings),
             a.get("sender_id", ""))
            for a in data.get("accounts", [])],
            ids=[a.get("id", "") for a in data.get("accounts", [])])
        self._refresh_tree(self.list_tree, [
            (lst.get("name", ""), str(len(lst.get("contacts", []))),
             str(lst.get("duplicates_removed", 0)),
             str(lst.get("invalid_rows", 0)), lst.get("created", ""))
            for lst in data.get("lists", [])],
            ids=[lst.get("id", "") for lst in data.get("lists", [])])
        self._refresh_tree(self.template_tree, [
            (t.get("name", ""), t.get("text", ""),
             ", ".join(template_fields(t.get("text", ""))))
            for t in data.get("templates", [])],
            ids=[t.get("id", "") for t in data.get("templates", [])])
        self._refresh_tree(self.campaign_tree, [
            (c.get("name", ""),
             (self._list_by_id(c.get("list_id", "")) or {}).get("name", "-"),
             (self._template_by_id(c.get("template_id", "")) or {}).get("name", "-"),
             c.get("status", ""), c.get("created", ""))
            for c in data.get("campaigns", [])],
            ids=[c.get("id", "") for c in data.get("campaigns", [])])
        self._refresh_tree(self.blacklist_tree, [
            (e.get("phone", ""), e.get("reason", ""), e.get("added", ""))
            for e in data.get("blacklist", [])],
            ids=[e.get("id", "") or e.get("phone", "")
                 for e in data.get("blacklist", [])])
        self._refresh_tree(self.log_tree, [
            (row.get("at", ""), row.get("phone", ""), row.get("campaign", ""),
             row.get("status", ""), str(row.get("segments", "")),
             row.get("reason", ""))
            for row in data.get("log", [])[-2000:]])
        for tree in (self.log_tree, self.account_tree):
            # The dark palette was defined but never used: the
            # light colours were applied in Dark mode too, where
            # "accepted" green and "skipped" grey are dim against
            # the near-black tree background (v1.3 L10).
            colours = (STATUS_COLOURS_DARK if self._theme == "Dark"
                       else STATUS_COLOURS)
            for item in tree.get_children(""):
                status = tree.set(item, "status") if "status" in tree["columns"] else ""
                if status in colours:
                    tag = status
                    tree.tag_configure(tag, foreground=colours[status])
                    tree.item(item, tags=(tag,))
        self.report_text.configure(state="normal")
        self.report_text.delete("1.0", "end")
        # Per-campaign counts were computed and then discarded
        # in v1.0 (v1.1 L7); account rows showed a raw hex id.
        # Both are rendered now, with account names (falling
        # back to the id only for deleted accounts), and queued
        # counts are shown too (v1.1 I10).
        account_names = {a.get("id", ""): a.get("name", "")
                         for a in data.get("accounts", [])}
        def _row_line(row):
            return report_row_line(row)
        report_lines = ["Per day:"]
        for day in sorted(report["by_day"]):
            report_lines.append(f"  {day}: {_row_line(report['by_day'][day])}")
        report_lines.append("Per campaign:")
        for campaign in sorted(report["by_campaign"]):
            report_lines.append(
                f"  {campaign}: {_row_line(report['by_campaign'][campaign])}")
        report_lines.append("Per account:")
        for account in sorted(report["by_account"]):
            name = account_names.get(account) or account
            report_lines.append(
                f"  {name}: {_row_line(report['by_account'][account])}")
        log_segments = sum(_safe_int(r.get("segments", 0) or 0)
                           for r in data.get("log", []))
        if log_segments != total_segments:
            # Dashboard (caps records) and Reports (send log)
            # can legitimately differ -- say so, and say why,
            # instead of letting the two disagree silently
            # (v1.1 I4).
            report_lines.append(
                f"Note: caps records total {total_segments} segments; "
                f"the send log totals {log_segments} segments. The two "
                "differ when a log row was cleared, a counts entry "
                "was hand-edited, or a send was recorded in one "
                "place only.")
        # The log is capped at the newest LOG_MAX_ROWS rows
        # (v1.2 L9): say so where the totals are shown, so a
        # capped log is never mistaken for a complete history.
        if len(data.get("log", [])) >= LOG_MAX_ROWS:
            report_lines.append(
                f"Note: the send log keeps only the newest "
                f"{LOG_MAX_ROWS} rows; older rows were dropped, so "
                "these totals cover the kept window only.")
        self.report_text.insert("1.0", "\n".join(report_lines))
        self.report_text.configure(state="disabled")
        self._update_settings_scrollbar()
        for label, rows in ((self._accounts_empty_label, data.get("accounts", [])),
                            (self._lists_empty_label, data.get("lists", [])),
                            (self._templates_empty_label, data.get("templates", [])),
                            (self._campaigns_empty_label, data.get("campaigns", [])),
                            (self._blacklist_empty_label, data.get("blacklist", []))):
            if rows:
                label.pack_forget()
            elif not label.winfo_ismapped():
                label.pack(fill="x", pady=2)
        self._set_status(
            f"Ready. Accounts: {len(data.get('accounts', []))}, "
            f"lists: {len(data.get('lists', []))}, "
            f"campaigns: {len(data.get('campaigns', []))}, "
            f"suppressed: {len(data.get('blacklist', []))}.")

    @staticmethod
    def _refresh_tree(tree, rows, ids=None):
        """Rebuild a tree. When `ids` is given, each row's tree
        item id IS the record id, so selection looks the record
        up by id and never by visual row index (v1.1 H1: sorting
        a table then selecting a row acted on the wrong record)."""
        tree.delete(*tree.get_children(""))
        for index, row in enumerate(rows):
            if ids is not None:
                tree.insert("", "end", iid=ids[index], values=row)
            else:
                tree.insert("", "end", values=row)
        # Re-apply the recorded sort (v1.2 L3): a refresh used
        # to rebuild the rows in data order while the heading
        # arrow still claimed the table was sorted.
        sort_key = getattr(tree, "_sort_key", None)
        if sort_key is not None and sort_key in tree["columns"]:
            App._apply_tree_sort(tree, sort_key,
                                 getattr(tree, "_sort_reverse", False))

    # -- close ------------------------------------------------------
    def _save_failure_warning(self, exc):
        """Warn that the close-time save failed (v1.4 L7) and
        keep the window open: the results and log rows that
        are only in memory are gone if the app is destroyed
        with no message. Returns True when shown."""
        messagebox.showwarning(
            "Could not save data",
            f"Your data could not be saved ({exc}). The app is "
            "staying open -- fix the problem (for example, free "
            "disk space) and close again. Nothing was sent.")
        return True

    def _on_close(self):
        if self._runner is not None and self._runner._thread is not None \
                and self._runner._thread.is_alive():
            self._runner.cancel()
            self._runner._thread.join(timeout=5)
            if self._runner._thread.is_alive():
                # A slow in-flight send has not returned yet
                # (the HTTP timeout can be up to 120s). Saving
                # now would lose its record: the accepted send
                # would exist nowhere on disk (v1.3 L12).
                # Hide the window and finish closing when the
                # runner calls back with the result saved; the
                # failsafe below bounds the wait at 150s.
                self._close_pending = True
                self.withdraw()
                try:
                    # Poll from the main thread: the runner's
                    # on_done callback schedules the finish
                    # with after(), which a worker thread
                    # cannot reliably do when there is no
                    # main loop running (and the smoke
                    # harness has none). Polling every 500ms
                    # closes the app as soon as the thread
                    # is done, in every case.
                    self.after(500, self._check_close_done)
                    self.after(150000, self._force_close)
                except Exception:
                    pass
                return
        try:
            self._finish_campaign_on_close()
            self.store.save()
        except Exception as exc:
            # A save failure used to be swallowed by a bare
            # `except: pass` and the app destroyed anyway, so
            # the in-memory results and log rows vanished with
            # no message (v1.4 L7). Warn and stay open instead.
            self._save_failure_warning(exc)
            return
        try:
            self.destroy()
        except Exception:
            pass

    def _check_close_done(self):
        """Main-thread poll for a close deferred on a slow send
        (v1.3 L12): once the runner thread is done, merge its
        results, save, and exit. Re-schedules itself while the
        send is still in flight."""
        if not getattr(self, "_close_pending", False):
            return
        if self._runner is not None and self._runner._thread is not None \
                and self._runner._thread.is_alive():
            try:
                self.after(500, self._check_close_done)
            except Exception:
                pass
            return
        try:
            self._finish_campaign_on_close()
            self.store.save()
        except Exception as exc:
            # Same warning as _on_close (v1.4 L7): the window
            # was hidden while the send finished, so bring it
            # back and stay open instead of exiting silently
            # with the results unsaved.
            self._close_pending = False
            try:
                self.deiconify()
            except Exception:
                pass
            self._save_failure_warning(exc)
            return
        try:
            self.destroy()
        except Exception:
            pass

    def _force_close(self):
        """Failsafe for a close deferred on a slow send (v1.3
        L12): if the runner never calls back, save whatever
        results exist and exit anyway instead of lingering
        hidden forever."""
        if not getattr(self, "_close_pending", False):
            return
        try:
            self._finish_campaign_on_close()
            self.store.save()
        except Exception as exc:
            self._close_pending = False
            try:
                self.deiconify()
            except Exception:
                pass
            self._save_failure_warning(exc)
            return
        try:
            self.destroy()
        except Exception:
            pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv or "-v" in argv:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    if "--help" in argv or "-h" in argv:
        print(f"{APP_NAME} {APP_VERSION}\n"
              "Usage: python smssender-pro.py [--version] [--help]\n"
              "Sends SMS only through your own gateway accounts.\n"
              "No send is available from the command line.")
        return 0
    if tk is None:
        print("Tkinter is not available. Install Python with Tkinter "
              "and run: python smssender-pro.py", file=sys.stderr)
        return 1
    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
