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
  v1.0 does NOT implement the SMPP wire transport. An SMPP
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
APP_VERSION = "1.0.0"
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
    "smpp": "SMPP (not implemented in v1.0)",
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
        if isinstance(value, int) and 1 <= value <= 9999:
            return str(value), True, False
        return default, False, False
    if kind == "sender_id":
        if isinstance(value, str) and 1 <= len(value.strip()) <= 11:
            return value.strip(), True, False
        return default, False, False
    if kind == "int":
        if isinstance(value, bool):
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
    if "schema_version" in raw and not isinstance(raw["schema_version"], int):
        raise ValueError("'schema_version' must be a whole number")
    if isinstance(raw.get("schema_version"), int) \
            and raw["schema_version"] > SCHEMA_VERSION:
        raise ValueError(
            f"'schema_version' {raw['schema_version']} is newer than "
            f"this app supports (v{SCHEMA_VERSION})")
    if "settings" in raw and not isinstance(raw["settings"], dict):
        raise ValueError("'settings' must be an object")
    for key in ("accounts", "lists", "templates", "campaigns",
                "blacklist", "log", "counts"):
        if key in raw and not isinstance(raw[key], list):
            raise ValueError(f"'{key}' must be a list")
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
    }


# ------------------------------------------------------------------
# Phone numbers: E.164 validation and normalisation
# ------------------------------------------------------------------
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
        "trunk_zero": "Starts with a trunk 0 -- enter the number in international format (+<country code>...) or with the country code.",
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
    """Septets (GSM-7) or characters (UCS-2) the message costs."""
    if detect_encoding(text) == "GSM-7":
        total = 0
        for ch in text:
            total += 2 if ch in GSM7_EXTENDED else 1
        return total
    return len(text)


def count_segments(text):
    """Return (encoding, units, segments, per_segment_limit).

    Single message: 160 GSM-7 septets / 70 UCS-2 chars.
    Concatenated: 153 GSM-7 / 67 UCS-2 per segment.
    Empty message is 0 segments.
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
    if not plaintext:
        return ""
    mode, _label = secret_storage_mode()
    if mode == "dpapi":
        try:
            return _dpapi_protect(plaintext)
        except Exception:
            pass  # fall through to obfuscation, honestly labelled
    return "obf:" + base64.b64encode(plaintext.encode("utf-8")).decode("ascii")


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
    if not account.get("name", "").strip():
        problems.append("Account name is empty.")
    ptype = account.get("provider_type")
    if ptype not in PROVIDER_TYPES:
        problems.append(f"Unknown provider type: {ptype!r}.")
        return problems
    if ptype == "smpp":
        if not account.get("smpp_host", "").strip():
            problems.append("SMPP host is empty.")
        try:
            port = int(account.get("smpp_port", 0))
        except (TypeError, ValueError):
            problems.append("SMPP port is not a number.")
            return problems
        if not 1 <= port <= 65535:
            problems.append("SMPP port must be 1-65535.")
        if not account.get("smpp_system_id", "").strip():
            problems.append("SMPP system ID is empty.")
        if not account.get("smpp_password"):
            problems.append("SMPP password is empty.")
        return problems
    if not account.get("endpoint", "").strip():
        problems.append("Endpoint URL is empty.")
    elif not re.match(r"^https?://", account["endpoint"].strip()):
        problems.append("Endpoint URL must start with http:// or https://.")
    if ptype in ("twilio", "vonage", "generic_json", "generic_form"):
        if not account.get("api_key", "").strip():
            problems.append("API key / account SID is empty.")
    if ptype == "twilio" and not account.get("api_secret"):
        problems.append("Twilio auth token is empty.")
    if ptype == "vonage" and not account.get("api_secret"):
        problems.append("Vonage API secret is empty.")
    try:
        daily = int(account.get("daily_cap", 0))
    except (TypeError, ValueError):
        problems.append("Daily cap is not a number.")
    else:
        if daily < 0:
            problems.append("Daily cap cannot be negative.")
    try:
        monthly = int(account.get("monthly_cap", 0))
    except (TypeError, ValueError):
        problems.append("Monthly cap is not a number.")
    else:
        if monthly < 0:
            problems.append("Monthly cap cannot be negative.")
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
            "SMPP transport is not implemented in v1.0 -- "
            "use an HTTP gateway account to send.")
    sender = sender_id or account.get("sender_id", "") or ""
    endpoint = (account.get("endpoint") or "").strip()
    if not endpoint:
        raise ValueError("Account has no endpoint URL.")
    if ptype == "twilio":
        url = endpoint.rstrip("/") + "/Messages.json"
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


def parse_provider_response(provider_type, status_code, body_text):
    """Map an HTTP response to an honest delivery status.

    Returns (status, provider_message_id_or_None, reason).
    status is "accepted" (gateway took it -- delivery still
    uncertain), "failed", or "uncertain" (a 2xx we cannot
    parse, or a 5xx / timeout-shaped response).
    """
    body_text = body_text or ""
    message_id = None
    try:
        parsed = json.loads(body_text) if body_text.strip().startswith("{") else None
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        for key in ("sid", "message-id", "message_id", "id", "messageId",
                    "messages", "uuid"):
            value = parsed.get(key)
            if isinstance(value, str) and value:
                message_id = value
                break
            if isinstance(value, list) and value and isinstance(value[0], dict):
                message_id = value[0].get("message-id") or value[0].get("id")
                break
        if provider_type == "vonage" and isinstance(parsed.get("messages"), list) \
                and parsed["messages"]:
            first = parsed["messages"][0]
            if isinstance(first, dict) and str(first.get("status")) != "0":
                return "failed", first.get("message-id"), \
                    f"Vonage refused the message: {first.get('error-text', 'status ' + str(first.get('status')))}"
    if 200 <= status_code < 300:
        if message_id:
            return "accepted", message_id, \
                "Accepted by the gateway (delivery not confirmed)."
        return "uncertain", None, \
            "Gateway answered 2xx but gave no message id -- accepted, delivery uncertain."
    if 400 <= status_code < 500:
        detail = ""
        if isinstance(parsed, dict):
            detail = str(parsed.get("message") or parsed.get("error") or "")
        reason = f"Gateway refused the message (HTTP {status_code})"
        if detail:
            reason += f": {detail}"
        return "failed", message_id, reason
    return "uncertain", message_id, \
        f"Gateway answered HTTP {status_code} -- delivery uncertain, not retried automatically."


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
                "reason": "SMPP transport is not implemented in v1.0 -- "
                          "use an HTTP gateway account to send.",
                "account_id": account.get("id"), "to": to_number,
                "segments": segments}
    url, headers, payload = build_payload(account, to_number, body, sender_id)
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        response = opener(request, timeout=timeout)
        status_code = getattr(response, "status", None)
        if status_code is None:
            status_code = response.getcode()
        raw = response.read()
        body_text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
            body_text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            body_text = ""
        status, message_id, reason = parse_provider_response(
            account.get("provider_type"), exc.code, body_text)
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
        account.get("provider_type"), status_code, body_text)
    return {"status": status, "provider_message_id": message_id,
            "reason": reason, "account_id": account.get("id"),
            "to": to_number, "segments": segments}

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
    daily = int(account.get("daily_cap") or 0)
    monthly = int(account.get("monthly_cap") or 0)
    if daily > 0 and count_for(counts, account.get("id"), "daily",
                               today_str(day)) + segments > daily:
        return False, (f"daily_cap: account '{account.get('name')}' "
                       f"reached its daily cap of {daily}")
    if monthly > 0 and count_for(counts, account.get("id"), "monthly",
                                 month_str(day)) + segments > monthly:
        return False, (f"monthly_cap: account '{account.get('name')}' "
                       f"reached its monthly cap of {monthly}")
    global_cap = int(settings.get("global_daily_cap") or 0)
    if global_cap > 0 and global_count_for(counts, "daily",
                                           today_str(day)) + segments > global_cap:
        return False, (f"global_daily_cap: reached the global daily "
                       f"cap of {global_cap}")
    per_minute = int(settings.get("per_minute_limit") or 0)
    if per_minute > 0 and recent_timestamps is not None:
        now_ts = now if now is not None else time.time()
        recent = [t for t in recent_timestamps if now_ts - t < 60]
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
            entry["segments"] = int(entry.get("segments", 0)) + segments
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
    daily = int(account.get("daily_cap") or 0)
    monthly = int(account.get("monthly_cap") or 0)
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

    def __init__(self, accounts):
        self.accounts = list(accounts or [])
        self._index = 0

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
    (phone, mobile, number, msisdn, telephone) or, without a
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
    header = [cell.strip().lower() for cell in rows[0]]
    phone_idx = None
    for candidate in ("phone", "mobile", "number", "msisdn", "telephone", "phone_number"):
        if candidate in header:
            phone_idx = header.index(candidate)
            break
    data_rows = rows
    field_names = []
    if phone_idx is not None:
        data_rows = rows[1:]
        field_names = header
    else:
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
    first_idx = field_names.index("first_name") if "first_name" in field_names else None
    last_idx = field_names.index("last_name") if "last_name" in field_names else None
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


def template_fields(text):
    return sorted(set(TEMPLATE_FIELD_RE.findall(text or "")))


def render_template(text, contact, fallback="[missing]"):
    """Render a template against a contact dict. Missing fields
    are shown as the fallback, never silently blank, and are
    reported. Returns (rendered, missing_fields)."""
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
    return rendered, missing


def new_template(name, text):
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
    entry = {"phone": normalised, "reason": reason,
             "added": datetime.now().strftime("%Y-%m-%d %H:%M")}
    blacklist.append(entry)
    return entry, "ok"


def handle_stop_message(blacklist, phone):
    """An incoming STOP marker suppresses that number. Returns
    (entry_or_None, outcome)."""
    return add_suppression(blacklist, phone, reason="STOP opt-out")


# ------------------------------------------------------------------
# Campaigns: dry-run, queue, pause/resume/cancel
# ------------------------------------------------------------------
def new_campaign(name, list_id, template_id):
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


def dry_run_estimate(contacts, template_text, blacklist):
    """Preview a campaign before anything is sent. Returns a
    dict with recipient counts, segment totals and a per-
    recipient preview (rendered text + segments)."""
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
    return {
        "recipients": len(sendable),
        "suppressed": len(suppressed),
        "total_segments": total_segments,
        "previews": previews,
    }


class CampaignRunner:
    """Runs a campaign on a worker thread with pause/resume/
    cancel. `sender` is a callable (account, to, body, sender_id)
    returning a send result dict -- in production it is
    send_via_http; in tests it is a fake. Nothing is sent by
    the runner itself."""

    def __init__(self, campaign, contacts, template_text, accounts,
                 counts, settings, blacklist, sender, on_result=None,
                 on_done=None):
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
        self.recent_timestamps = []
        self._rotator = Rotator(accounts)

    def start(self):
        if self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def pause(self):
        self._pause.clear()

    def resume(self):
        self._pause.set()

    def cancel(self):
        self._stop.set()
        self._pause.set()

    def _run(self):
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
        for contact in sendable:
            if self._stop.is_set():
                break
            self._pause.wait()
            if self._stop.is_set():
                break
            rendered, missing = render_template(self.template_text, contact)
            _enc, _units, segments, _limit = count_segments(rendered)
            account, cap_reason = self._rotator.next_account(
                self.counts, self.settings, segments=segments,
                recent_timestamps=self.recent_timestamps)
            if account is None:
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": f"Stopped at cap: {cap_reason}",
                          "provider_message_id": None, "account_id": None,
                          "segments": segments}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
                break
            ok, reason = check_caps(account, self.counts, self.settings,
                                    segments=segments,
                                    recent_timestamps=self.recent_timestamps)
            if not ok:
                result = {"phone": contact.get("phone", ""), "status": "skipped",
                          "reason": f"Stopped at cap: {reason}",
                          "provider_message_id": None,
                          "account_id": account.get("id"), "segments": segments}
                self.results.append(result)
                if self.on_result:
                    self.on_result(result)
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
        self.campaign["status"] = "cancelled" if self._stop.is_set() else "done"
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


class Store:
    """Loads / saves smssender_data.json. Settings are coerced
    with clamping reported in `load_warning`; secrets are
    stored protected (DPAPI on Windows, obfuscated elsewhere)."""

    def __init__(self, path=None):
        self.path = path or DATA_FILE
        self.data = default_data()
        self.load_warning = ""
        self.load()

    def load(self):
        self.load_warning = ""
        if not os.path.exists(self.path):
            self.data = default_data()
            return self.data
        with open(self.path, encoding="utf-8") as fh:
            raw = json.load(fh)
        validate_data_payload(raw)
        data = default_data()
        data.update({k: v for k, v in raw.items() if k in data})
        warnings = []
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
                                "uncertain": 0, "skipped": 0, "segments": 0})
        by_day[day][row.get("status", "uncertain")] = \
            by_day[day].get(row.get("status", "uncertain"), 0) + 1
        by_day[day]["segments"] += int(row.get("segments", 0) or 0)
        account = row.get("account_id") or "(none)"
        by_account.setdefault(account, {"accepted": 0, "failed": 0,
                                        "uncertain": 0, "skipped": 0,
                                        "segments": 0})
        by_account[account][row.get("status", "uncertain")] = \
            by_account[account].get(row.get("status", "uncertain"), 0) + 1
        by_account[account]["segments"] += int(row.get("segments", 0) or 0)
        campaign = row.get("campaign") or "(none)"
        by_campaign.setdefault(campaign, {"accepted": 0, "failed": 0,
                                          "uncertain": 0, "skipped": 0,
                                          "segments": 0})
        by_campaign[campaign][row.get("status", "uncertain")] = \
            by_campaign[campaign].get(row.get("status", "uncertain"), 0) + 1
        by_campaign[campaign]["segments"] += int(row.get("segments", 0) or 0)
    return {"by_day": by_day, "by_account": by_account,
            "by_campaign": by_campaign}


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
        self.store = Store(store_path)
        self.store.load()
        self.settings = self.store.data["settings"]
        self._theme = self.settings.get("theme", "Light")
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("980x640")
        self.minsize(860, 540)
        self._runner = None
        self._setting_vars = {}
        self._theme_var = tk.StringVar(value=self._theme)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()
        self._apply_theme()
        self.refresh_all()
        if self.store.load_warning:
            self._set_status(f"Load warning: {self.store.load_warning}")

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
        always last in either direction."""
        rows = [(tree.set(item, key), item) for item in tree.get_children("")]
        reverse = tree.heading(key)["text"].endswith("\u25b2")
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
            label = tk.Label(win, text=value, background="#ffffe0",
                             foreground="#1f2328", relief="solid",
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
        self.status_label = ttk.Label(self, text="Ready.", anchor="w")
        self.status_label.pack(fill="x", padx=6, pady=(0, 4))
        self.bind("<Control-t>", lambda _e: self._toggle_theme())
        self.bind("<Control-T>", lambda _e: self._toggle_theme())
        self.bind("<F5>", lambda _e: self.refresh_all())

    def _set_status(self, text):
        self.status_label.configure(text=text)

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
        ttk.Label(self.tab_dash,
                  text="First-run checklist: 1) add a gateway account in "
                       "Accounts, 2) import contacts, 3) write a template, "
                       "4) dry-run a campaign before sending.",
                  wraplength=900, justify="left").pack(anchor="w", pady=4)
        self.dash_total_label = ttk.Label(self.tab_dash, text="Messages sent: 0")
        self.dash_total_label.pack(anchor="w")
        self.dash_caps_label = ttk.Label(self.tab_dash, text="Caps: none set")
        self.dash_caps_label.pack(anchor="w")
        self.dash_stats_text = tk.Text(self.tab_dash, height=8, wrap="word")
        self.dash_stats_text.pack(fill="both", expand=True, pady=4)
        self._toolbar(self.tab_dash, [
            ("Refresh", self.refresh_all),
            ("Backup data", self._backup_data),
            ("About", self._show_about),
        ])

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
                                {"endpoint": "endpoint", "name": "name"})
        self.account_tree.bind("<Double-1>", lambda _e: self._edit_account())

    def _selected_account(self):
        selection = self.account_tree.selection()
        if not selection:
            messagebox.showinfo("No account", "Select an account first.")
            return None
        index = self.account_tree.index(selection[0])
        return self.store.data["accounts"][index]

    def _account_dialog(self, account=None):
        dialog = tk.Toplevel(self)
        dialog.title("Edit account" if account else "Add account")
        dialog.geometry("520x560")
        dialog.transient(self)
        dialog.grab_set()
        fields = {}
        values = account or new_account()
        row = 0
        for key, label in (("name", "Name"), ("endpoint", "Endpoint URL"),
                           ("api_key", "API key / account SID"),
                           ("api_secret", "API secret / auth token"),
                           ("sender_id", "Sender ID"),
                           ("smpp_host", "SMPP host"),
                           ("smpp_system_id", "SMPP system ID"),
                           ("smpp_password", "SMPP password")):
            ttk.Label(dialog, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=3)
            entry = ttk.Entry(dialog, width=40)
            entry.insert(0, str(values.get(key, "") or ""))
            entry.grid(row=row, column=1, sticky="ew", padx=6, pady=3)
            fields[key] = entry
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
        ttk.Label(dialog,
                  text="SMPP accounts store config only in v1.0 -- "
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
            except ValueError:
                messagebox.showwarning("Bad cap", "Caps must be whole numbers.")
                return
            # Secrets are protected at rest, never stored plain.
            for secret_key in ("api_secret", "smpp_password"):
                if data.get(secret_key) and not is_secret_protected(data[secret_key]):
                    data[secret_key] = protect_secret(data[secret_key])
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
        if messagebox.askyesno("Delete account",
                               f"Delete account '{account.get('name')}'?"):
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
            ("duplicates", "Duplicates removed", 140, "e", False),
            ("invalid", "Invalid rows", 100, "e", False),
            ("created", "Created", 140, "w", False),
        ])
        self._bind_cell_tooltip(self.list_tree, {"name": "name"})

    def _selected_list(self):
        selection = self.list_tree.selection()
        if not selection:
            messagebox.showinfo("No list", "Select a list first.")
            return None
        index = self.list_tree.index(selection[0])
        return self.store.data["lists"][index]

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
            self.store.data["lists"].append(new_list(name.strip(), []))
            self.store.save()
            self.refresh_all()

    def _delete_list(self):
        lst = self._selected_list()
        if lst is None:
            return
        if messagebox.askyesno("Delete list", f"Delete list '{lst.get('name')}'?"):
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
                                {"text": "text", "name": "name"})

    def _selected_template(self):
        selection = self.template_tree.selection()
        if not selection:
            messagebox.showinfo("No template", "Select a template first.")
            return None
        index = self.template_tree.index(selection[0])
        return self.store.data["templates"][index]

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
        if messagebox.askyesno("Delete template",
                               f"Delete template '{template.get('name')}'?"):
            self.store.data["templates"].remove(template)
            self.store.save()
            self.refresh_all()

    def _preview_template(self):
        template = self._selected_template()
        if template is None:
            return
        lists = self.store.data["lists"]
        contact = {}
        if lists and lists[0].get("contacts"):
            contact = lists[0]["contacts"][0]
        rendered, missing = render_template(template.get("text", ""), contact)
        encoding, units, segments, _limit = count_segments(rendered)
        note = f"\nMissing fields shown as [missing]: {', '.join(missing)}" if missing else ""
        messagebox.showinfo("Template preview",
                            f"{rendered}\n\n{encoding}, {units} units, "
                            f"{segments} segment(s){note}")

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
        self._bind_cell_tooltip(self.campaign_tree, {"name": "name"})
        self.campaign_progress = ttk.Progressbar(self.tab_campaigns, mode="determinate")
        self.campaign_progress.pack(fill="x", pady=4)
        self.campaign_status_label = ttk.Label(self.tab_campaigns, text="Idle.")
        self.campaign_status_label.pack(anchor="w")

    def _selected_campaign(self):
        selection = self.campaign_tree.selection()
        if not selection:
            messagebox.showinfo("No campaign", "Select a campaign first.")
            return None
        index = self.campaign_tree.index(selection[0])
        return self.store.data["campaigns"][index]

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

    def _dry_run_campaign(self):
        campaign = self._selected_campaign()
        if campaign is None:
            return
        lst, template = self._campaign_parts(campaign)
        if lst is None or template is None:
            messagebox.showwarning("Campaign incomplete",
                                   "The campaign's list or template is missing.")
            return
        estimate = dry_run_estimate(lst.get("contacts", []),
                                    template.get("text", ""),
                                    self.store.data["blacklist"])
        messagebox.showinfo(
            "Dry run -- nothing sent",
            f"Campaign '{campaign.get('name')}'\n"
            f"Recipients: {estimate['recipients']}\n"
            f"Suppressed: {estimate['suppressed']}\n"
            f"Total segments: {estimate['total_segments']}\n"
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
        if not any(a.get("enabled", True) and a.get("provider_type") != "smpp"
                   for a in self.store.data["accounts"]):
            messagebox.showwarning(
                "No HTTP account",
                "Add and enable an HTTP gateway account first. "
                "SMPP accounts cannot send in v1.0.")
            return
        if self._runner is not None and self._runner._thread is not None \
                and self._runner._thread.is_alive():
            messagebox.showinfo("Already running", "A campaign is already running.")
            return
        if not messagebox.askyesno(
                "Send campaign",
                f"Send campaign '{campaign.get('name')}' to "
                f"{len(lst.get('contacts', []))} contacts? "
                "Suppressed numbers are skipped. Caps are enforced."):
            return
        campaign["status"] = "running"
        self.campaign_status_label.configure(text="Sending...")
        self._runner = CampaignRunner(
            campaign, lst.get("contacts", []), template.get("text", ""),
            self.store.data["accounts"], self.store.data["counts"],
            self.settings, self.store.data["blacklist"],
            sender=lambda a, to, body, sid: send_via_http(
                a, to, body, sid, timeout=int(self.settings.get("http_timeout", 15))),
            on_result=self._on_campaign_result,
            on_done=self._on_campaign_done)
        self._runner.start()

    def _on_campaign_result(self, result):
        campaign = self._runner.campaign if self._runner else None
        self.store.data["log"].append(_log_row(
            result.get("phone", ""), result.get("status", "uncertain"),
            result.get("reason", ""), account_id=result.get("account_id"),
            campaign=campaign.get("name", "") if campaign else "",
            segments=result.get("segments", 0),
            provider_message_id=result.get("provider_message_id")))
        self.after(0, self.refresh_all)

    def _on_campaign_done(self, _results):
        self.after(0, self._campaign_finished)

    def _campaign_finished(self):
        self._finish_campaign_on_close()
        self.store.save()
        self.refresh_all()
        self.campaign_status_label.configure(text="Done.")
        self._set_status("Campaign finished.")

    def _finish_campaign_on_close(self):
        """Merge runner results that arrived after the last
        on_result callback (close path). Results already in the
        log (same phone + status in the tail) are not added
        twice."""
        if self._runner is None or not self._runner.results:
            return
        campaign = self._runner.campaign
        for result in self._runner.results:
            tail = self.store.data["log"][-len(self._runner.results):]
            if any(r.get("phone") == result.get("phone")
                   and r.get("status") == result.get("status")
                   for r in tail):
                continue
            self.store.data["log"].append(_log_row(
                result.get("phone", ""), result.get("status", "uncertain"),
                result.get("reason", ""), account_id=result.get("account_id"),
                campaign=campaign.get("name", "") if campaign else "",
                segments=result.get("segments", 0),
                provider_message_id=result.get("provider_message_id")))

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
        self._bind_cell_tooltip(self.blacklist_tree, {"reason": "reason"})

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
        index = self.blacklist_tree.index(selection[0])
        entry = self.store.data["blacklist"][index]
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
        contacts, _invalid, _dupes, _notes = parse_contacts_csv(text)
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
        self._bind_cell_tooltip(self.log_tree, {"reason": "reason"})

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
        scrollbar = ttk.Scrollbar(self.tab_settings, orient="vertical",
                                  command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        inner = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind_all("<MouseWheel>",
                        lambda e: canvas.yview_scroll(-1 * (e.delta // 120), "units"),
                        add="+")
        specs = [
            ("default_country_code", "Default country code (e.g. 1 for +1)"),
            ("global_daily_cap", "Global daily cap in segments (0 = no cap)"),
            ("per_minute_limit", "Per-minute rate limit"),
            ("http_timeout", "HTTP timeout (seconds)"),
            ("sender_id", "Default sender ID (max 11 chars)"),
        ]
        for key, label in specs:
            ttk.Label(inner, text=label).pack(anchor="w", padx=6, pady=2)
            var = tk.StringVar(value=str(self.settings.get(key, "")))
            entry = ttk.Entry(inner, textvariable=var, width=30)
            entry.pack(anchor="w", padx=6)
            entry.bind("<MouseWheel>",
                       lambda e: canvas.yview_scroll(-1 * (e.delta // 120), "units"),
                       add="+")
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

    def _save_settings(self):
        clamped = []
        invalid = []
        for key, var in self._setting_vars.items():
            raw = var.get()
            coerced, valid, was_clamped = coerce_setting(key, raw)
            if not valid:
                invalid.append(key)
                continue
            if was_clamped:
                clamped.append(f"{key} ({raw} -> {coerced})")
            self.settings[key] = coerced
            var.set(str(coerced))
        self.settings["dry_run_default"] = bool(self._dry_run_var.get())
        new_theme = self._theme_var.get()
        if new_theme in THEMES and new_theme != self._theme:
            self._theme = new_theme
            self.settings["theme"] = new_theme
            self._apply_theme()
        if invalid:
            messagebox.showwarning(
                "Settings not saved",
                "These settings could not be read as numbers/text: "
                + ", ".join(invalid) + ". Fix them and save again.")
            return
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
            "SMPP transport is not implemented in v1.0.")

    # -- refresh ----------------------------------------------------
    def refresh_all(self):
        data = self.store.data
        total_segments = sum(int(e.get("segments", 0) or 0)
                             for e in data.get("counts", []))
        self.dash_total_label.configure(text=f"Segments sent: {total_segments}")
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
            lines.append(f"{day}: accepted {row['accepted']}, failed {row['failed']}, "
                         f"uncertain {row['uncertain']}, skipped {row['skipped']}, "
                         f"segments {row['segments']}")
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
            for a in data.get("accounts", [])])
        self._refresh_tree(self.list_tree, [
            (lst.get("name", ""), str(len(lst.get("contacts", []))),
             str(lst.get("duplicates_removed", 0)),
             str(lst.get("invalid_rows", 0)), lst.get("created", ""))
            for lst in data.get("lists", [])])
        self._refresh_tree(self.template_tree, [
            (t.get("name", ""), t.get("text", ""),
             ", ".join(template_fields(t.get("text", ""))))
            for t in data.get("templates", [])])
        self._refresh_tree(self.campaign_tree, [
            (c.get("name", ""),
             (self._list_by_id(c.get("list_id", "")) or {}).get("name", "-"),
             (self._template_by_id(c.get("template_id", "")) or {}).get("name", "-"),
             c.get("status", ""), c.get("created", ""))
            for c in data.get("campaigns", [])])
        self._refresh_tree(self.blacklist_tree, [
            (e.get("phone", ""), e.get("reason", ""), e.get("added", ""))
            for e in data.get("blacklist", [])])
        self._refresh_tree(self.log_tree, [
            (row.get("at", ""), row.get("phone", ""), row.get("campaign", ""),
             row.get("status", ""), str(row.get("segments", "")),
             row.get("reason", ""))
            for row in data.get("log", [])[-2000:]])
        for tree in (self.log_tree, self.account_tree):
            for item in tree.get_children(""):
                status = tree.set(item, "status") if "status" in tree["columns"] else ""
                if status in STATUS_COLOURS:
                    tag = status
                    tree.tag_configure(tag, foreground=STATUS_COLOURS[status])
                    tree.item(item, tags=(tag,))
        self.report_text.configure(state="normal")
        self.report_text.delete("1.0", "end")
        report_lines = ["Per day:"]
        for day in sorted(report["by_day"]):
            row = report["by_day"][day]
            report_lines.append(
                f"  {day}: accepted {row['accepted']}, failed {row['failed']}, "
                f"uncertain {row['uncertain']}, skipped {row['skipped']}")
        report_lines.append("Per account:")
        for account in sorted(report["by_account"]):
            row = report["by_account"][account]
            report_lines.append(
                f"  {account}: accepted {row['accepted']}, failed {row['failed']}, "
                f"uncertain {row['uncertain']}, skipped {row['skipped']}")
        self.report_text.insert("1.0", "\n".join(report_lines))
        self.report_text.configure(state="disabled")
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
    def _refresh_tree(tree, rows):
        tree.delete(*tree.get_children(""))
        for row in rows:
            tree.insert("", "end", values=row)

    # -- close ------------------------------------------------------
    def _on_close(self):
        try:
            if self._runner is not None and self._runner._thread is not None \
                    and self._runner._thread.is_alive():
                self._runner.cancel()
                self._runner._thread.join(timeout=5)
            self._finish_campaign_on_close()
            self.store.save()
        except Exception:
            pass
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
              "No send is available from the command line in v1.0.")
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
