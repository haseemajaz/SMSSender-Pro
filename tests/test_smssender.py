"""Unit tests for SMSSender Pro v1.0.0.

Stdlib unittest only. No network, no GUI, no SMS is ever
sent: every send path is exercised with fakes.
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "smssender", os.path.join(ROOT, "smssender-pro.py"))
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)


def _account(**overrides):
    account = ss.new_account(name="Test", provider_type="twilio")
    account.update({
        "endpoint": "https://api.example.com/2010-04-01/Accounts/AC123",
        "api_key": "AC123",
        "api_secret": "tok123",
        "sender_id": "+15551230000",
        "daily_cap": 0,
        "monthly_cap": 0,
    })
    account.update(overrides)
    return account


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def getcode(self):
        return self.status


class PhoneTests(unittest.TestCase):
    def test_e164_passthrough(self):
        ok, number, code, _r = ss.validate_phone("+15551234567")
        self.assertTrue(ok)
        self.assertEqual(number, "+15551234567")
        self.assertEqual(code, "ok")

    def test_national_gets_default_country_code(self):
        ok, number, _c, _r = ss.validate_phone("5551234567", "1")
        self.assertTrue(ok)
        self.assertEqual(number, "+15551234567")

    def test_uk_default_country_code(self):
        ok, number, _c, _r = ss.validate_phone("7700900123", "44")
        self.assertTrue(ok)
        self.assertEqual(number, "+447700900123")

    def test_double_zero_prefix_becomes_plus(self):
        ok, number, _c, _r = ss.validate_phone("0015551234567")
        self.assertTrue(ok)
        self.assertEqual(number, "+15551234567")

    def test_separators_stripped(self):
        ok, number, _c, _r = ss.validate_phone("+1 (555) 123-4567")
        self.assertTrue(ok)
        self.assertEqual(number, "+15551234567")

    def test_empty(self):
        ok, _n, code, reason = ss.validate_phone("")
        self.assertFalse(ok)
        self.assertEqual(code, "empty")
        self.assertIn("empty", reason.lower())

    def test_none_is_empty(self):
        ok, _n, code, _r = ss.validate_phone(None)
        self.assertFalse(ok)
        self.assertEqual(code, "empty")

    def test_too_short(self):
        ok, _n, code, _r = ss.validate_phone("+123456")
        self.assertFalse(ok)
        self.assertEqual(code, "too_short")

    def test_too_long(self):
        ok, _n, code, _r = ss.validate_phone("+1234567890123456")
        self.assertFalse(ok)
        self.assertEqual(code, "too_long")

    def test_letters_are_bad_char(self):
        ok, _n, code, _r = ss.validate_phone("+1555ABC4567")
        self.assertFalse(ok)
        self.assertEqual(code, "bad_char")

    def test_trunk_zero_refused_with_named_reason(self):
        ok, _n, code, reason = ss.validate_phone("07700900123")
        self.assertFalse(ok)
        self.assertEqual(code, "trunk_zero")
        self.assertIn("trunk", reason.lower())

    def test_leading_zero_after_country(self):
        ok, _n, code, _r = ss.validate_phone("+0123456789")
        self.assertFalse(ok)
        self.assertEqual(code, "leading_zero")

    def test_max_15_digits_ok(self):
        ok, number, _c, _r = ss.validate_phone("+123456789012345")
        self.assertTrue(ok)
        self.assertEqual(number, "+123456789012345")

    def test_min_7_digits_ok(self):
        ok, number, _c, _r = ss.validate_phone("+1234567")
        self.assertTrue(ok)
        self.assertEqual(number, "+1234567")

    def test_dedupe_phones(self):
        unique, dupes, invalid = ss.dedupe_phones(
            ["+15551234567", "5551234567", "+15551234567", "bad", "+447700900123"])
        self.assertEqual(unique, ["+15551234567", "+447700900123"])
        self.assertEqual(dupes, 2)
        self.assertEqual(len(invalid), 1)
        self.assertEqual(invalid[0][1], "bad_char")

    def test_dedupe_empty(self):
        unique, dupes, invalid = ss.dedupe_phones([])
        self.assertEqual((unique, dupes, invalid), ([], 0, []))

    def test_normalise_returns_none_for_bad(self):
        number, code = ss.normalise_phone("not a number")
        self.assertIsNone(number)
        self.assertEqual(code, "bad_char")

    def test_whitespace_only_is_empty(self):
        ok, _n, code, _r = ss.validate_phone("   ")
        self.assertFalse(ok)
        self.assertEqual(code, "empty")


class EncodingTests(unittest.TestCase):
    def test_ascii_is_gsm7(self):
        self.assertEqual(ss.detect_encoding("Hello world 123!"), "GSM-7")

    def test_euro_is_gsm7_extended(self):
        self.assertEqual(ss.detect_encoding("Price: 5€"), "GSM-7")

    def test_emoji_is_ucs2(self):
        self.assertEqual(ss.detect_encoding("Hello 😀"), "UCS-2")

    def test_arabic_is_ucs2(self):
        self.assertEqual(ss.detect_encoding("مرحبا"), "UCS-2")

    def test_empty_is_gsm7(self):
        self.assertEqual(ss.detect_encoding(""), "GSM-7")

    def test_extended_chars_cost_two(self):
        self.assertEqual(ss.message_length_units("€"), 2)
        self.assertEqual(ss.message_length_units("ab"), 2)

    def test_single_gsm7_segment(self):
        enc, units, segments, limit = ss.count_segments("x" * 160)
        self.assertEqual((enc, units, segments, limit), ("GSM-7", 160, 1, 160))

    def test_gsm7_concatenated(self):
        enc, units, segments, limit = ss.count_segments("x" * 161)
        self.assertEqual((enc, segments, limit), ("GSM-7", 2, 153))

    def test_gsm7_three_segments(self):
        _enc, _u, segments, _l = ss.count_segments("x" * 307)
        self.assertEqual(segments, 3)

    def test_ucs2_single(self):
        # A BMP character is one UTF-16 unit: 70 of them fit
        # in one segment. ("é" would not work here -- it is in
        # the GSM-7 alphabet.)
        enc, units, segments, limit = ss.count_segments("م" * 70)
        self.assertEqual((enc, units, segments, limit), ("UCS-2", 70, 1, 70))

    def test_ucs2_counts_utf16_units(self):
        # An emoji is one code point but TWO UTF-16 code units
        # (v1.3 L3): 70 emoji cost 140 units, i.e. 3 segments,
        # not the 1 segment code-point counting claimed.
        enc, units, segments, limit = ss.count_segments("😀" * 70)
        self.assertEqual((enc, units, segments, limit), ("UCS-2", 140, 3, 67))

    def test_ucs2_concatenated(self):
        enc, units, segments, limit = ss.count_segments("😀" * 71)
        self.assertEqual((enc, segments, limit), ("UCS-2", 3, 67))

    def test_ucs2_bmp_boundary(self):
        # 36 emoji cost 72 UTF-16 units: 2 segments, not 1.
        _enc, units, segments, _l = ss.count_segments("😀" * 36)
        self.assertEqual(units, 72)
        self.assertEqual(segments, 2)

    def test_empty_message_zero_segments(self):
        self.assertEqual(ss.count_segments(""), ("GSM-7", 0, 0, 160))

    def test_extended_char_pushes_over_boundary(self):
        # 159 plain + 1 extended (2 units) = 161 units -> 2 segments.
        _enc, units, segments, _l = ss.count_segments("x" * 159 + "€")
        self.assertEqual(units, 161)
        self.assertEqual(segments, 2)

    def test_newline_is_gsm7(self):
        self.assertEqual(ss.detect_encoding("line1\nline2"), "GSM-7")


class SettingsTests(unittest.TestCase):
    def test_coerce_int_in_range(self):
        value, valid, clamped = ss.coerce_setting("http_timeout", 30)
        self.assertEqual((value, valid, clamped), (30, True, False))

    def test_coerce_int_clamped_high(self):
        value, valid, clamped = ss.coerce_setting("http_timeout", 9999)
        self.assertEqual((value, valid, clamped), (120, True, True))

    def test_coerce_int_clamped_low(self):
        value, valid, clamped = ss.coerce_setting("http_timeout", 0)
        self.assertEqual((value, valid, clamped), (1, True, True))

    def test_coerce_int_invalid_string(self):
        value, valid, clamped = ss.coerce_setting("http_timeout", "abc")
        self.assertEqual((value, valid, clamped), (15, False, False))

    def test_coerce_bool_rejects_string(self):
        value, valid, clamped = ss.coerce_setting("dry_run_default", "yes")
        self.assertEqual((value, valid, clamped), (True, False, False))

    def test_coerce_bool_accepts(self):
        value, valid, clamped = ss.coerce_setting("dry_run_default", False)
        self.assertEqual((value, valid, clamped), (False, True, False))

    def test_coerce_theme_valid(self):
        value, valid, clamped = ss.coerce_setting("theme", "Dark")
        self.assertEqual((value, valid, clamped), ("Dark", True, False))

    def test_coerce_theme_invalid(self):
        value, valid, clamped = ss.coerce_setting("theme", "Blue")
        self.assertEqual((value, valid, clamped), ("Light", False, False))

    def test_coerce_country_code(self):
        value, valid, clamped = ss.coerce_setting("default_country_code", "44")
        self.assertEqual((value, valid, clamped), ("44", True, False))

    def test_coerce_country_code_invalid(self):
        value, valid, clamped = ss.coerce_setting("default_country_code", "0")
        self.assertEqual((value, valid, clamped), ("1", False, False))

    def test_coerce_sender_id_too_long(self):
        value, valid, clamped = ss.coerce_setting("sender_id", "TOO-LONG-SENDER")
        self.assertEqual((value, valid, clamped), ("SMSSender", False, False))

    def test_coerce_global_cap_zero_allowed(self):
        value, valid, clamped = ss.coerce_setting("global_daily_cap", 0)
        self.assertEqual((value, valid, clamped), (0, True, False))

    def test_coerce_per_minute_clamped(self):
        value, valid, clamped = ss.coerce_setting("per_minute_limit", 9999)
        self.assertEqual((value, valid, clamped), (600, True, True))

    def test_default_settings_keys(self):
        self.assertEqual(set(ss.DEFAULT_SETTINGS),
                         set(ss.SETTING_SPECS))


class PayloadTests(unittest.TestCase):
    def test_twilio_url_and_auth(self):
        url, headers, payload = ss.build_payload(
            _account(), "+15551234567", "Hello", "+15550000000")
        self.assertTrue(url.endswith("/Messages.json"))
        self.assertIn("Basic ", headers["Authorization"])
        self.assertIn("To=%2B15551234567", payload.decode())
        self.assertIn("Body=Hello", payload.decode())

    def test_twilio_auth_decodes_to_key_and_secret(self):
        import base64
        _url, headers, _p = ss.build_payload(_account(), "+15551234567", "Hi")
        encoded = headers["Authorization"].split(" ", 1)[1]
        self.assertEqual(base64.b64decode(encoded).decode(), "AC123:tok123")

    def test_vonage_payload_shape(self):
        account = _account(provider_type="vonage",
                           endpoint="https://rest.nexmo.com/sms/json")
        url, headers, payload = ss.build_payload(account, "+447700900123", "Hi", "Acme")
        self.assertEqual(url, "https://rest.nexmo.com/sms/json")
        body = json.loads(payload.decode())
        self.assertEqual(body["to"], "447700900123")
        self.assertEqual(body["text"], "Hi")
        self.assertEqual(body["from"], "Acme")
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_generic_json_payload(self):
        account = _account(provider_type="generic_json",
                           endpoint="https://sms.example.com/send",
                           api_key="key-1")
        _url, headers, payload = ss.build_payload(account, "+15551234567", "Hi", "Shop")
        body = json.loads(payload.decode())
        self.assertEqual(body, {"to": "+15551234567", "message": "Hi", "from": "Shop"})
        self.assertEqual(headers["Authorization"], "Bearer key-1")

    def test_generic_json_no_sender_omits_from(self):
        account = _account(provider_type="generic_json",
                           endpoint="https://sms.example.com/send",
                           sender_id="")
        _url, _h, payload = ss.build_payload(account, "+15551234567", "Hi", "")
        self.assertNotIn("from", json.loads(payload.decode()))

    def test_generic_form_payload(self):
        account = _account(provider_type="generic_form",
                           endpoint="https://sms.example.com/send")
        _url, headers, payload = ss.build_payload(account, "+15551234567", "Hi")
        self.assertEqual(headers["Content-Type"],
                         "application/x-www-form-urlencoded")
        self.assertIn("to=%2B15551234567", payload.decode())

    def test_smpp_build_payload_refuses(self):
        account = _account(provider_type="smpp")
        with self.assertRaises(ValueError) as ctx:
            ss.build_payload(account, "+15551234567", "Hi")
        self.assertIn("SMPP transport is not implemented", str(ctx.exception))

    def test_missing_endpoint_refuses(self):
        with self.assertRaises(ValueError):
            ss.build_payload(_account(endpoint=""), "+15551234567", "Hi")

    def test_unknown_provider_refuses(self):
        with self.assertRaises(ValueError):
            ss.build_payload(_account(provider_type="pigeon"),
                             "+15551234567", "Hi")

    def test_twilio_endpoint_trailing_slash(self):
        account = _account(endpoint="https://api.example.com/x/")
        url, _h, _p = ss.build_payload(account, "+15551234567", "Hi")
        self.assertNotIn("//Messages", url)
        self.assertTrue(url.endswith("/Messages.json"))


class ResponseMappingTests(unittest.TestCase):
    def test_twilio_201_accepted_with_sid(self):
        status, mid, reason = ss.parse_provider_response(
            "twilio", 201, '{"sid": "SM123", "status": "queued"}')
        self.assertEqual(status, "accepted")
        self.assertEqual(mid, "SM123")
        self.assertIn("Accepted by the gateway", reason)

    def test_generic_200_no_id_is_uncertain(self):
        status, mid, reason = ss.parse_provider_response(
            "generic_json", 200, '{"ok": true}')
        self.assertEqual(status, "uncertain")
        self.assertIsNone(mid)
        self.assertIn("no message id", reason)

    def test_400_is_failed_with_detail(self):
        status, _mid, reason = ss.parse_provider_response(
            "generic_json", 400, '{"message": "Bad phone number"}')
        self.assertEqual(status, "failed")
        self.assertIn("Bad phone number", reason)
        self.assertIn("400", reason)

    def test_401_is_failed(self):
        status, _m, _r = ss.parse_provider_response(
            "twilio", 401, '{"code": 20003, "message": "Authenticate"}')
        self.assertEqual(status, "failed")

    def test_429_is_uncertain_retryable(self):
        # v1.1 L1: a 429 is a transient, retryable refusal --
        # uncertain, not failed, with Retry-After honoured.
        status, _m, reason = ss.parse_provider_response(
            "vonage", 429, '{"message": "slow"}', retry_after="120")
        self.assertEqual(status, "uncertain")
        self.assertIn("Retry-After: 120", reason)

    def test_408_is_uncertain_retryable(self):
        status, _m, _r = ss.parse_provider_response("twilio", 408, "")
        self.assertEqual(status, "uncertain")

    def test_500_keeps_provider_detail(self):
        status, _m, reason = ss.parse_provider_response(
            "generic_json", 500, '{"message": "boom"}')
        self.assertEqual(status, "uncertain")
        self.assertIn("boom", reason)

    def test_nested_error_dict_is_flattened(self):
        status, _m, reason = ss.parse_provider_response(
            "generic_json", 400, '{"error": {"message": "x"}}')
        self.assertEqual(status, "failed")
        self.assertIn("x", reason)
        self.assertNotIn("{'message'", reason)

    def test_generic_bare_id_is_not_a_message_id(self):
        # v1.1 I8: {"id": "order-123"} from a generic provider
        # is an order id, not a message id.
        status, mid, _r = ss.parse_provider_response(
            "generic_json", 200, '{"id": "order-123"}')
        self.assertEqual(status, "uncertain")
        self.assertIsNone(mid)

    def test_500_is_uncertain(self):
        status, _m, reason = ss.parse_provider_response(
            "generic_json", 500, "Internal error")
        self.assertEqual(status, "uncertain")
        self.assertIn("not retried", reason)

    def test_503_is_uncertain(self):
        status, _m, _r = ss.parse_provider_response("twilio", 503, "")
        self.assertEqual(status, "uncertain")

    def test_vonage_nonzero_status_is_failed(self):
        status, _m, reason = ss.parse_provider_response(
            "vonage", 200,
            '{"messages": [{"status": "2", "error-text": "Missing params"}]}')
        self.assertEqual(status, "failed")
        self.assertIn("Missing params", reason)

    def test_vonage_zero_status_accepted(self):
        status, mid, _r = ss.parse_provider_response(
            "vonage", 200,
            '{"messages": [{"status": "0", "message-id": "abc123"}]}')
        self.assertEqual(status, "accepted")
        self.assertEqual(mid, "abc123")

    def test_non_json_2xx_is_uncertain(self):
        status, _m, _r = ss.parse_provider_response(
            "generic_form", 200, "OK")
        self.assertEqual(status, "uncertain")

    def test_never_reports_delivered(self):
        for code, body in ((200, '{"sid": "SM1"}'), (201, '{"id": "x"}'),
                           (500, ""), (400, '{"message": "no"}')):
            status, _m, reason = ss.parse_provider_response("twilio", code, body)
            self.assertNotEqual(status, "delivered")
            self.assertNotIn("delivered", reason.lower())


class SendViaHttpTests(unittest.TestCase):
    def _fake(self, status, body):
        def _open(request, timeout=None):
            return _FakeResponse(status, body)
        return _open

    def test_accepted_via_fake(self):
        result = ss.send_via_http(
            _account(), "+15551234567", "Hi",
            urlopen=self._fake(201, '{"sid": "SM9"}'))
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["provider_message_id"], "SM9")
        self.assertEqual(result["segments"], 1)

    def test_failed_via_fake_400(self):
        result = ss.send_via_http(
            _account(), "+15551234567", "Hi",
            urlopen=self._fake(400, '{"message": "Bad number"}'))
        self.assertEqual(result["status"], "failed")
        self.assertIn("Bad number", result["reason"])

    def test_uncertain_on_http_error_500(self):
        def _open(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://example.com", 500, "Server Error", {}, None)
        result = ss.send_via_http(_account(), "+15551234567", "Hi", urlopen=_open)
        self.assertEqual(result["status"], "uncertain")

    def test_uncertain_on_timeout_never_retried(self):
        calls = []

        def _open(request, timeout=None):
            calls.append(request)
            raise TimeoutError("timed out")

        result = ss.send_via_http(_account(), "+15551234567", "Hi", urlopen=_open)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(calls), 1)
        self.assertIn("not retried", result["reason"])

    def test_smpp_send_refuses_without_network(self):
        calls = []

        def _open(request, timeout=None):
            calls.append(request)
            return _FakeResponse(200, "{}")

        account = _account(provider_type="smpp")
        result = ss.send_via_http(account, "+15551234567", "Hi", urlopen=_open)
        self.assertEqual(result["status"], "failed")
        self.assertIn("SMPP transport is not implemented", result["reason"])
        self.assertEqual(calls, [])

    def test_long_message_segments_reported(self):
        result = ss.send_via_http(
            _account(), "+15551234567", "x" * 200,
            urlopen=self._fake(201, '{"sid": "SM2"}'))
        self.assertEqual(result["segments"], 2)

    def test_request_is_post_with_body(self):
        seen = []

        def _open(request, timeout=None):
            seen.append(request)
            return _FakeResponse(201, '{"sid": "SM3"}')

        ss.send_via_http(_account(), "+15551234567", "Hello", urlopen=_open)
        self.assertEqual(seen[0].get_method(), "POST")
        self.assertTrue(seen[0].data)


class AccountValidationTests(unittest.TestCase):
    def test_valid_twilio_has_no_problems(self):
        self.assertEqual(ss.validate_account(_account()), [])

    def test_empty_name(self):
        problems = ss.validate_account(_account(name=""))
        self.assertTrue(any("name" in p.lower() for p in problems))

    def test_missing_endpoint(self):
        problems = ss.validate_account(_account(endpoint=""))
        self.assertTrue(any("Endpoint" in p for p in problems))

    def test_non_http_endpoint(self):
        problems = ss.validate_account(_account(endpoint="ftp://example.com"))
        self.assertTrue(any("http" in p for p in problems))

    def test_missing_api_key(self):
        problems = ss.validate_account(_account(api_key=""))
        self.assertTrue(any("API key" in p for p in problems))

    def test_twilio_missing_secret(self):
        problems = ss.validate_account(_account(api_secret=""))
        self.assertTrue(any("auth token" in p for p in problems))

    def test_unknown_provider(self):
        problems = ss.validate_account(_account(provider_type="smoke"))
        self.assertTrue(any("Unknown provider" in p for p in problems))

    def test_negative_daily_cap(self):
        problems = ss.validate_account(_account(daily_cap=-5))
        self.assertTrue(any("Daily cap" in p for p in problems))

    def test_smpp_valid_config_has_no_problems(self):
        account = ss.new_account(name="SMPP", provider_type="smpp")
        account.update({"smpp_host": "smpp.example.com", "smpp_port": 2775,
                        "smpp_system_id": "user1", "smpp_password": "pw"})
        self.assertEqual(ss.validate_account(account), [])

    def test_smpp_missing_host(self):
        account = ss.new_account(name="SMPP", provider_type="smpp")
        account.update({"smpp_system_id": "u", "smpp_password": "pw"})
        problems = ss.validate_account(account)
        self.assertTrue(any("SMPP host" in p for p in problems))

    def test_smpp_bad_port(self):
        account = ss.new_account(name="SMPP", provider_type="smpp")
        account.update({"smpp_host": "h", "smpp_port": 99999,
                        "smpp_system_id": "u", "smpp_password": "pw"})
        problems = ss.validate_account(account)
        self.assertTrue(any("SMPP port" in p for p in problems))

    def test_new_account_defaults(self):
        account = ss.new_account(name="A", provider_type="vonage")
        self.assertTrue(account["enabled"])
        self.assertEqual(account["provider_type"], "vonage")
        self.assertEqual(account["daily_cap"], 10000)

    def test_provider_labels_cover_all_types(self):
        for ptype in ss.PROVIDER_TYPES:
            self.assertIn(ptype, ss.PROVIDER_LABELS)


class CapsTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(ss.DEFAULT_SETTINGS)
        self.day = __import__("datetime").date(2026, 12, 20)

    def test_no_caps_means_ok(self):
        ok, reason = ss.check_caps(_account(), [], self.settings, day=self.day)
        self.assertTrue(ok)
        self.assertEqual(reason, "")

    def test_daily_cap_blocks(self):
        account = _account(daily_cap=2)
        counts = [{"account_id": account["id"], "date": "2026-12-20",
                   "month": "2026-12", "segments": 2}]
        ok, reason = ss.check_caps(account, counts, self.settings, day=self.day)
        self.assertFalse(ok)
        self.assertIn("daily_cap", reason)
        self.assertIn("2", reason)

    def test_daily_cap_allows_one_more_below_cap(self):
        account = _account(daily_cap=2)
        counts = [{"account_id": account["id"], "date": "2026-12-20",
                   "month": "2026-12", "segments": 1}]
        ok, _r = ss.check_caps(account, counts, self.settings, day=self.day)
        self.assertTrue(ok)

    def test_yesterday_does_not_count(self):
        account = _account(daily_cap=1)
        counts = [{"account_id": account["id"], "date": "2026-12-19",
                   "month": "2026-12", "segments": 5}]
        ok, _r = ss.check_caps(account, counts, self.settings, day=self.day)
        self.assertTrue(ok)

    def test_monthly_cap_blocks(self):
        account = _account(monthly_cap=3)
        counts = [{"account_id": account["id"], "date": "2026-12-01",
                   "month": "2026-12", "segments": 3}]
        ok, reason = ss.check_caps(account, counts, self.settings, day=self.day)
        self.assertFalse(ok)
        self.assertIn("monthly_cap", reason)

    def test_global_daily_cap_blocks(self):
        account = _account()
        other = _account(name="Other")
        settings = dict(self.settings, global_daily_cap=2)
        counts = [{"account_id": other["id"], "date": "2026-12-20",
                   "month": "2026-12", "segments": 2}]
        ok, reason = ss.check_caps(account, counts, settings, day=self.day)
        self.assertFalse(ok)
        self.assertIn("global_daily_cap", reason)

    def test_per_minute_rate_limit_blocks(self):
        settings = dict(self.settings, per_minute_limit=2)
        now = time.time()
        ok, reason = ss.check_caps(_account(), [], settings, now=now,
                                   recent_timestamps=[now - 10, now - 20],
                                   day=self.day)
        self.assertFalse(ok)
        self.assertIn("rate_limit", reason)

    def test_per_minute_old_timestamps_do_not_count(self):
        settings = dict(self.settings, per_minute_limit=2)
        now = time.time()
        ok, _r = ss.check_caps(_account(), [], settings, now=now,
                               recent_timestamps=[now - 61, now - 120],
                               day=self.day)
        self.assertTrue(ok)

    def test_multi_segment_send_counts_segments(self):
        account = _account(daily_cap=3)
        counts = [{"account_id": account["id"], "date": "2026-12-20",
                   "month": "2026-12", "segments": 2}]
        ok, reason = ss.check_caps(account, counts, self.settings,
                                   segments=2, day=self.day)
        self.assertFalse(ok)
        self.assertIn("daily_cap", reason)

    def test_record_count_merges_same_day(self):
        account = _account()
        counts = []
        ss.record_count(counts, account["id"], 2, day=self.day)
        ss.record_count(counts, account["id"], 3, day=self.day)
        self.assertEqual(len(counts), 1)
        self.assertEqual(counts[0]["segments"], 5)

    def test_count_for_ignores_other_accounts(self):
        account = _account()
        counts = [{"account_id": "other", "date": "2026-12-20",
                   "month": "2026-12", "segments": 9}]
        self.assertEqual(ss.count_for(counts, account["id"], "daily", "2026-12-20"), 0)

    def test_cap_summary_text(self):
        account = _account(daily_cap=100, monthly_cap=1000)
        text = ss.cap_summary(account, [], self.settings, day=self.day)
        self.assertEqual(text, "0/100, 0/1000")

    def test_cap_summary_no_cap(self):
        text = ss.cap_summary(_account(), [], self.settings, day=self.day)
        self.assertEqual(text, "0/-, 0/-")


class RotatorTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(ss.DEFAULT_SETTINGS)
        self.day = __import__("datetime").date(2026, 12, 20)

    def test_round_robin_alternates(self):
        a, b = _account(name="A"), _account(name="B")
        rotator = ss.Rotator([a, b])
        first, _ = rotator.next_account([], self.settings, day=self.day)
        second, _ = rotator.next_account([], self.settings, day=self.day)
        third, _ = rotator.next_account([], self.settings, day=self.day)
        self.assertEqual([first["name"], second["name"], third["name"]],
                         ["A", "B", "A"])

    def test_disabled_account_skipped(self):
        a = _account(name="A", enabled=False)
        b = _account(name="B")
        rotator = ss.Rotator([a, b])
        account, _ = rotator.next_account([], self.settings, day=self.day)
        self.assertEqual(account["name"], "B")

    def test_smpp_account_skipped(self):
        smpp = _account(name="SMPP", provider_type="smpp")
        http = _account(name="HTTP")
        rotator = ss.Rotator([smpp, http])
        account, _ = rotator.next_account([], self.settings, day=self.day)
        self.assertEqual(account["name"], "HTTP")

    def test_unconfigured_account_skipped(self):
        bad = _account(name="Bad", endpoint="")
        good = _account(name="Good")
        rotator = ss.Rotator([bad, good])
        account, _ = rotator.next_account([], self.settings, day=self.day)
        self.assertEqual(account["name"], "Good")

    def test_capped_account_skipped(self):
        capped = _account(name="Capped", daily_cap=1)
        counts = [{"account_id": capped["id"], "date": "2026-12-20",
                   "month": "2026-12", "segments": 1}]
        free = _account(name="Free")
        rotator = ss.Rotator([capped, free])
        account, _ = rotator.next_account(counts, self.settings, day=self.day)
        self.assertEqual(account["name"], "Free")

    def test_no_usable_account_returns_reason(self):
        rotator = ss.Rotator([_account(name="A", enabled=False)])
        account, reason = rotator.next_account([], self.settings, day=self.day)
        self.assertIsNone(account)
        self.assertIn("no usable account", reason)

    def test_empty_pool(self):
        rotator = ss.Rotator([])
        account, reason = rotator.next_account([], self.settings, day=self.day)
        self.assertIsNone(account)
        self.assertIn("no usable account", reason)

    def test_usable_lists_only_usable(self):
        rotator = ss.Rotator([_account(name="A"), _account(name="B", enabled=False)])
        self.assertEqual(len(rotator.usable([], self.settings, day=self.day)), 1)


class ContactsTests(unittest.TestCase):
    def test_parse_simple_csv_with_header(self):
        text = "phone,first_name,last_name\n+15551234567,Sara,Ahmed\n+447700900123,Ali,Khan\n"
        contacts, invalid, dupes, _notes = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 2)
        self.assertEqual(contacts[0]["first_name"], "Sara")
        self.assertEqual(invalid, 0)
        self.assertEqual(dupes, 0)

    def test_parse_semicolon_csv(self):
        text = "phone;first_name\n+15551234567;Sara\n"
        contacts, _i, _d, _n = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 1)
        self.assertEqual(contacts[0]["first_name"], "Sara")

    def test_parse_no_header_detects_phone_column(self):
        text = "Sara,+15551234567\nAli,+447700900123\n"
        contacts, invalid, _d, _n = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 2)
        self.assertEqual(invalid, 0)

    def test_parse_invalid_rows_counted(self):
        text = "phone,first_name\nnot-a-number,Sara\n+15551234567,Ali\n"
        contacts, invalid, _d, _n = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 1)
        self.assertEqual(invalid, 1)

    def test_parse_dedupes(self):
        text = "phone\n+15551234567\n5551234567\n+15551234567\n"
        contacts, _i, dupes, _n = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 1)
        self.assertEqual(dupes, 2)

    def test_parse_empty_file(self):
        contacts, _i, _d, notes = ss.parse_contacts_csv("")
        self.assertEqual(contacts, [])
        self.assertTrue(notes)

    def test_parse_mobile_header(self):
        text = "mobile,first_name\n+15551234567,Sara\n"
        contacts, _i, _d, _n = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 1)

    def test_new_list_dedupes_and_counts_invalid(self):
        lst = ss.new_list("Friends", [
            {"phone": "+15551234567", "first_name": "Sara"},
            {"phone": "5551234567", "first_name": "Sara"},
            {"phone": "bad", "first_name": "Nope"},
        ])
        self.assertEqual(len(lst["contacts"]), 1)
        self.assertEqual(lst["duplicates_removed"], 1)
        self.assertEqual(lst["invalid_rows"], 1)
        self.assertEqual(lst["name"], "Friends")

    def test_new_list_normalises_phones(self):
        lst = ss.new_list("X", [{"phone": "5551234567"}])
        self.assertEqual(lst["contacts"][0]["phone"], "+15551234567")

    def test_parse_custom_field_preserved(self):
        text = "phone,city\n+15551234567,Karachi\n"
        contacts, _i, _d, _n = ss.parse_contacts_csv(text)
        self.assertEqual(contacts[0]["city"], "Karachi")


class TemplateTests(unittest.TestCase):
    def test_render_simple(self):
        rendered, missing = ss.render_template(
            "Hi {first_name} {last_name}!", {"first_name": "Sara", "last_name": "Ahmed"})
        self.assertEqual(rendered, "Hi Sara Ahmed!")
        self.assertEqual(missing, [])

    def test_missing_field_shows_fallback_never_blank(self):
        rendered, missing = ss.render_template(
            "Hi {first_name}, code {code}", {"first_name": "Sara"})
        self.assertEqual(rendered, "Hi Sara, code [missing]")
        self.assertEqual(missing, ["code"])

    def test_missing_field_listed_once(self):
        _r, missing = ss.render_template("{code} and {code}", {})
        self.assertEqual(missing, ["code"])

    def test_template_fields(self):
        self.assertEqual(ss.template_fields("Hi {first_name}, {code} {first_name}"),
                         ["code", "first_name"])

    def test_no_fields(self):
        rendered, missing = ss.render_template("Hello!", {})
        self.assertEqual((rendered, missing), ("Hello!", []))

    def test_custom_field(self):
        rendered, _m = ss.render_template("Your city is {city}.", {"city": "Lahore"})
        self.assertEqual(rendered, "Your city is Lahore.")

    def test_new_template_shape(self):
        template = ss.new_template("Welcome", "Hi {first_name}")
        self.assertEqual(template["name"], "Welcome")
        self.assertEqual(template["text"], "Hi {first_name}")
        self.assertTrue(template["id"])

    def test_empty_template_renders_empty(self):
        rendered, missing = ss.render_template("", {"first_name": "Sara"})
        self.assertEqual((rendered, missing), ("", []))


class BlacklistTests(unittest.TestCase):
    def test_add_and_check(self):
        blacklist = []
        entry, outcome = ss.add_suppression(blacklist, "+15551234567")
        self.assertEqual(outcome, "ok")
        self.assertTrue(ss.is_suppressed("+15551234567", blacklist))
        self.assertTrue(ss.is_suppressed("5551234567", blacklist))

    def test_not_suppressed(self):
        self.assertFalse(ss.is_suppressed("+15551234567", []))

    def test_duplicate_suppression(self):
        blacklist = []
        ss.add_suppression(blacklist, "+15551234567")
        _entry, outcome = ss.add_suppression(blacklist, "5551234567")
        self.assertEqual(outcome, "already_suppressed")
        self.assertEqual(len(blacklist), 1)

    def test_invalid_number_cannot_be_suppressed(self):
        blacklist = []
        entry, outcome = ss.add_suppression(blacklist, "not-a-number")
        self.assertIsNone(entry)
        self.assertEqual(outcome, "bad_char")

    def test_stop_message_suppresses(self):
        blacklist = []
        entry, outcome = ss.handle_stop_message(blacklist, "+447700900123")
        self.assertEqual(outcome, "ok")
        self.assertEqual(entry["reason"], "STOP opt-out")
        self.assertTrue(ss.is_suppressed("+447700900123", blacklist))

    def test_stop_twice_is_idempotent(self):
        blacklist = []
        ss.handle_stop_message(blacklist, "+447700900123")
        _e, outcome = ss.handle_stop_message(blacklist, "+447700900123")
        self.assertEqual(outcome, "already_suppressed")
        self.assertEqual(len(blacklist), 1)

    def test_suppression_reason_kept(self):
        blacklist = []
        entry, _o = ss.add_suppression(blacklist, "+15551234567", reason="complaint")
        self.assertEqual(entry["reason"], "complaint")


class CampaignTests(unittest.TestCase):
    def _campaign_setup(self):
        contacts = [
            {"phone": "+15551234567", "first_name": "Sara"},
            {"phone": "+447700900123", "first_name": "Ali"},
            {"phone": "+15550009999", "first_name": "Blocked"},
        ]
        blacklist = []
        ss.add_suppression(blacklist, "+15550009999")
        return contacts, blacklist

    def test_dry_run_counts_and_suppressed(self):
        contacts, blacklist = self._campaign_setup()
        estimate = ss.dry_run_estimate(contacts, "Hi {first_name}", blacklist)
        self.assertEqual(estimate["recipients"], 2)
        self.assertEqual(estimate["suppressed"], 1)
        self.assertEqual(estimate["total_segments"], 2)
        self.assertEqual(estimate["previews"][0]["rendered"], "Hi Sara")

    def test_dry_run_empty(self):
        estimate = ss.dry_run_estimate([], "Hi", [])
        self.assertEqual(estimate["recipients"], 0)
        self.assertEqual(estimate["suppressed"], 0)
        self.assertEqual(estimate["total_segments"], 0)
        self.assertEqual(estimate["previews"], [])
        self.assertEqual(estimate["sendable_within_caps"], 0)
        self.assertFalse(estimate["cap_limited"])

    def test_dry_run_long_message_segments(self):
        contacts = [{"phone": "+15551234567", "first_name": "Sara"}]
        estimate = ss.dry_run_estimate(contacts, "x" * 200, [])
        self.assertEqual(estimate["total_segments"], 2)

    def test_dry_run_missing_field_preview(self):
        contacts = [{"phone": "+15551234567"}]
        estimate = ss.dry_run_estimate(contacts, "Code {code}", [])
        self.assertEqual(estimate["previews"][0]["rendered"], "Code [missing]")
        self.assertEqual(estimate["previews"][0]["missing_fields"], ["code"])

    def test_build_recipients_splits(self):
        contacts, blacklist = self._campaign_setup()
        sendable, suppressed = ss.build_campaign_recipients(contacts, blacklist)
        self.assertEqual(len(sendable), 2)
        self.assertEqual(len(suppressed), 1)

    def test_new_campaign_shape(self):
        campaign = ss.new_campaign("Launch", "list1", "tpl1")
        self.assertEqual(campaign["status"], "draft")
        self.assertEqual(campaign["name"], "Launch")

    def _run_campaign(self, contacts, sender, accounts=None, counts=None,
                      settings=None, blacklist=None):
        campaign = ss.new_campaign("T", "l", "t")
        runner = ss.CampaignRunner(
            campaign, contacts, "Hi {first_name}",
            accounts if accounts is not None else [_account()],
            counts if counts is not None else [],
            settings if settings is not None else dict(ss.DEFAULT_SETTINGS),
            blacklist if blacklist is not None else [],
            sender=sender)
        runner._run()
        return campaign, runner

    def test_runner_sends_with_fake_and_records(self):
        def sender(account, to, body, sid):
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "Accepted by the gateway", "account_id": account["id"],
                    "to": to, "segments": 1}
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567", "first_name": "Sara"}], sender)
        self.assertEqual(campaign["status"], "done")
        self.assertEqual(len(runner.results), 1)
        self.assertEqual(runner.results[0]["status"], "accepted")

    def test_runner_skips_suppressed(self):
        def sender(account, to, body, sid):
            raise AssertionError("suppressed number must never be sent to")
        contacts, blacklist = self._campaign_setup()
        campaign, runner = self._run_campaign(contacts, sender, blacklist=blacklist)
        statuses = [r["status"] for r in runner.results]
        self.assertEqual(statuses.count("skipped"), 1)
        self.assertEqual(campaign["status"], "done")

    def test_runner_stops_at_daily_cap(self):
        def sender(account, to, body, sid):
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"], "to": to, "segments": 1}
        account = _account(daily_cap=1)
        counts = []
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"}],
            sender, accounts=[account], counts=counts)
        self.assertEqual([r["status"] for r in runner.results],
                         ["accepted", "skipped"])
        self.assertIn("daily_cap", runner.results[1]["reason"])

    def test_runner_failover_to_next_account(self):
        used = []

        def sender(account, to, body, sid):
            used.append(account["name"])
            if account["name"] == "A":
                return {"status": "failed", "provider_message_id": None,
                        "reason": "Gateway refused", "account_id": account["id"],
                        "to": to, "segments": 1}
            return {"status": "accepted", "provider_message_id": "SM2",
                    "reason": "ok", "account_id": account["id"], "to": to, "segments": 1}
        a = _account(name="A")
        b = _account(name="B")
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"}],
            sender, accounts=[a, b])
        self.assertEqual(used, ["A", "B"])
        self.assertEqual([r["status"] for r in runner.results],
                         ["failed", "accepted"])

    def test_runner_cancel_stops_queue(self):
        def sender(account, to, body, sid):
            time.sleep(0.05)
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"], "to": to, "segments": 1}
        campaign = ss.new_campaign("T", "l", "t")
        contacts = [{"phone": f"+1555000000{i}"} for i in range(10)]
        runner = ss.CampaignRunner(campaign, contacts, "Hi", [_account()], [],
                                   dict(ss.DEFAULT_SETTINGS), [], sender)
        runner.start()
        time.sleep(0.12)
        runner.cancel()
        runner._thread.join(timeout=5)
        self.assertEqual(campaign["status"], "cancelled")
        # Cancelling stops the sends (not all 10 are accepted)
        # but every recipient still gets a result (v1.2 M2):
        # the ones never attempted are recorded as skipped,
        # not left unaccounted for.
        self.assertEqual(len(runner.results), 10)
        statuses = [r["status"] for r in runner.results]
        self.assertIn("skipped", statuses)
        self.assertLess(statuses.count("accepted"), 10)
        self.assertTrue(all("Cancelled" in r["reason"]
                            for r in runner.results
                            if r["status"] == "skipped"))

    def test_runner_sender_exception_is_uncertain_not_crash(self):
        def sender(account, to, body, sid):
            raise RuntimeError("boom")
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}], sender)
        self.assertEqual(runner.results[0]["status"], "uncertain")
        self.assertIn("boom", runner.results[0]["reason"])

    def test_runner_smpp_only_pool_skips_all(self):
        def sender(account, to, body, sid):
            raise AssertionError("SMPP must never be sent to")
        smpp = _account(name="SMPP", provider_type="smpp")
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}], sender, accounts=[smpp])
        self.assertEqual(runner.results[0]["status"], "skipped")
        self.assertIn("no usable account", runner.results[0]["reason"])

    def test_failed_send_does_not_consume_cap(self):
        def sender(account, to, body, sid):
            return {"status": "failed", "provider_message_id": None,
                    "reason": "refused", "account_id": account["id"],
                    "to": to, "segments": 1}
        account = _account(daily_cap=1)
        counts = []
        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"}],
            sender, accounts=[account], counts=counts)
        # Both attempted: the failed first send did not consume the cap.
        self.assertEqual([r["status"] for r in runner.results],
                         ["failed", "failed"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "smssender_data.json")

    def test_load_missing_file_gives_defaults(self):
        store = ss.Store(self.path)
        store.load()
        self.assertEqual(store.data["schema_version"], 1)
        self.assertEqual(store.data["settings"]["theme"], "Light")
        self.assertEqual(store.data["accounts"], [])

    def test_save_and_reload_round_trip(self):
        store = ss.Store(self.path)
        store.load()
        store.data["accounts"].append(_account(name="Saved"))
        store.data["lists"].append(ss.new_list("Friends", [
            {"phone": "+15551234567", "first_name": "Sara"}]))
        store.save()
        reopened = ss.Store(self.path)
        reopened.load()
        self.assertEqual(reopened.data["accounts"][0]["name"], "Saved")
        self.assertEqual(reopened.data["lists"][0]["contacts"][0]["phone"],
                         "+15551234567")

    def test_save_is_atomic_and_creates_backup(self):
        store = ss.Store(self.path)
        store.load()
        store.save()
        store.data["settings"]["theme"] = "Dark"
        store.save()
        self.assertTrue(os.path.exists(self.path + ".bak"))
        reopened = ss.Store(self.path)
        reopened.load()
        self.assertEqual(reopened.data["settings"]["theme"], "Dark")

    def test_load_clamped_setting_reports_warning(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1,
                       "settings": {"http_timeout": 9999},
                       "accounts": [], "lists": [], "templates": [],
                       "campaigns": [], "blacklist": [], "log": [],
                       "counts": []}, fh)
        store = ss.Store(self.path)
        store.load()
        self.assertEqual(store.data["settings"]["http_timeout"], 120)
        self.assertIn("http_timeout", store.load_warning)
        self.assertIn("9999", store.load_warning)

    def test_load_invalid_setting_resets_with_warning(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1,
                       "settings": {"http_timeout": "not-a-number"},
                       "accounts": [], "lists": [], "templates": [],
                       "campaigns": [], "blacklist": [], "log": [],
                       "counts": []}, fh)
        store = ss.Store(self.path)
        store.load()
        self.assertEqual(store.data["settings"]["http_timeout"], 15)
        self.assertIn("http_timeout", store.load_warning)

    def test_load_unknown_setting_ignored_with_warning(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1,
                       "settings": {"mystery": 1},
                       "accounts": [], "lists": [], "templates": [],
                       "campaigns": [], "blacklist": [], "log": [],
                       "counts": []}, fh)
        store = ss.Store(self.path)
        store.load()
        self.assertNotIn("mystery", store.data["settings"])
        self.assertIn("mystery", store.load_warning)

    def test_load_newer_schema_refused(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 99, "settings": {}}, fh)
        with self.assertRaises(ValueError):
            ss.Store(self.path)

    def test_load_corrupt_json_raises(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        with self.assertRaises(ValueError):
            ss.Store(self.path)

    def test_load_normalises_stored_phones(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1, "settings": {},
                       "lists": [{"id": "l1", "name": "X", "contacts": [
                           {"phone": "5551234567", "first_name": "Sara"}],
                           "created": "", "duplicates_removed": 0,
                           "invalid_rows": 0}],
                       "accounts": [], "templates": [], "campaigns": [],
                       "blacklist": [], "log": [], "counts": []}, fh)
        store = ss.Store(self.path)
        store.load()
        self.assertEqual(store.data["lists"][0]["contacts"][0]["phone"],
                         "+15551234567")

    def test_backup_keeps_seven(self):
        store = ss.Store(self.path)
        store.load()
        store.save()
        backup_dir = os.path.join(self.tmp, "backups")
        for _i in range(9):
            store.backup(backup_dir)
            time.sleep(0.02)
        kept = [f for f in os.listdir(backup_dir)
                if f.startswith("smssender-backup-")]
        self.assertEqual(len(kept), 7)

    def test_validate_payload_rejects_non_object(self):
        with self.assertRaises(ValueError):
            ss.validate_data_payload([])

    def test_validate_payload_rejects_bad_lists(self):
        with self.assertRaises(ValueError):
            ss.validate_data_payload({"lists": "nope"})

    def test_validate_payload_accepts_minimal(self):
        self.assertTrue(ss.validate_data_payload({"schema_version": 1}))

    def test_default_data_shape(self):
        data = ss.default_data()
        self.assertEqual(set(data), {"schema_version", "settings", "accounts",
                                    "lists", "templates", "campaigns",
                                    "blacklist", "log", "counts",
                                    "recent_sends", "rotator_index"})


class SecretTests(unittest.TestCase):
    def test_protect_and_unprotect_round_trip(self):
        protected = ss.protect_secret("tok-123-secret")
        self.assertNotEqual(protected, "tok-123-secret")
        self.assertTrue(ss.is_secret_protected(protected))
        self.assertEqual(ss.unprotect_secret(protected), "tok-123-secret")

    def test_empty_secret_stays_empty(self):
        self.assertEqual(ss.protect_secret(""), "")
        self.assertEqual(ss.unprotect_secret(""), "")

    def test_plain_text_is_not_protected(self):
        self.assertFalse(ss.is_secret_protected("plain-token"))

    def test_unprotect_bad_obf_raises(self):
        with self.assertRaises(ValueError):
            ss.unprotect_secret("obf:!!!not-base64!!!")

    def test_mode_is_honest(self):
        mode, label = ss.secret_storage_mode()
        self.assertIn(mode, ("dpapi", "obfuscated"))
        if mode == "obfuscated":
            self.assertIn("NOT encryption", label)

    def test_protected_value_differs_each_platform(self):
        protected = ss.protect_secret("same-value")
        self.assertTrue(protected.startswith(("obf:", "dpapi:")))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.log = [
            {"at": "2026-12-20 10:00:00", "phone": "+15551234567",
             "status": "accepted", "account_id": "a1", "campaign": "Launch",
             "segments": 1, "reason": "ok", "provider_message_id": "SM1"},
            {"at": "2026-12-20 11:00:00", "phone": "+447700900123",
             "status": "failed", "account_id": "a1", "campaign": "Launch",
             "segments": 2, "reason": "refused", "provider_message_id": None},
            {"at": "2026-12-19 09:00:00", "phone": "+15550000000",
             "status": "uncertain", "account_id": "a2", "campaign": "Other",
             "segments": 1, "reason": "timeout", "provider_message_id": None},
        ]

    def test_report_by_day(self):
        report = ss.report_rows(self.log)
        self.assertEqual(report["by_day"]["2026-12-20"]["accepted"], 1)
        self.assertEqual(report["by_day"]["2026-12-20"]["failed"], 1)
        self.assertEqual(report["by_day"]["2026-12-20"]["segments"], 3)
        self.assertEqual(report["by_day"]["2026-12-19"]["uncertain"], 1)

    def test_report_by_account(self):
        report = ss.report_rows(self.log)
        self.assertEqual(report["by_account"]["a1"]["accepted"], 1)
        self.assertEqual(report["by_account"]["a2"]["uncertain"], 1)

    def test_report_by_campaign(self):
        report = ss.report_rows(self.log)
        self.assertEqual(report["by_campaign"]["Launch"]["segments"], 3)
        self.assertEqual(report["by_campaign"]["Other"]["uncertain"], 1)

    def test_report_empty_log(self):
        report = ss.report_rows([])
        self.assertEqual(report, {"by_day": {}, "by_account": {},
                                  "by_campaign": {}})

    def test_log_csv_has_header_and_rows(self):
        text = ss.log_to_csv(self.log)
        lines = text.strip().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("at,phone,campaign"))

    def test_log_csv_formula_safe(self):
        rows = [{"at": "2026-12-20 10:00:00", "phone": "+1555",
                 "status": "failed", "account_id": "a1", "campaign": "C",
                 "segments": 1, "reason": "=EVIL()", "provider_message_id": None}]
        text = ss.log_to_csv(rows)
        self.assertIn("'=EVIL()", text)

    def test_csv_safe_neutralises(self):
        self.assertEqual(ss.csv_safe("=1+1"), "'=1+1")
        self.assertEqual(ss.csv_safe("+123"), "'+123")
        self.assertEqual(ss.csv_safe("@x"), "'@x")
        self.assertEqual(ss.csv_safe("plain"), "plain")
        self.assertEqual(ss.csv_safe("  =x"), "'  =x")

    def test_log_row_shape(self):
        row = ss._log_row("+15551234567", "accepted", "ok",
                          account_id="a1", campaign="Launch", segments=2,
                          provider_message_id="SM1")
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["segments"], 2)
        self.assertEqual(row["provider_message_id"], "SM1")
        self.assertTrue(row["at"].startswith("20"))


class MiscTests(unittest.TestCase):
    def test_app_version(self):
        self.assertEqual(ss.APP_VERSION, "1.4.0")
        self.assertEqual(ss.SCHEMA_VERSION, 1)

    def test_copyright(self):
        self.assertIn("Tetra Technology", ss.APP_COPYRIGHT)
        self.assertIn("2026", ss.APP_COPYRIGHT)

    def test_cli_version(self):
        import contextlib
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ss.main(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("1.4.0", output.getvalue())

    def test_cli_help(self):
        import contextlib
        import io as _io
        output = _io.StringIO()
        with contextlib.redirect_stdout(output):
            code = ss.main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("Usage", output.getvalue())
        self.assertIn("No send is available", output.getvalue())

    def test_provider_default_caps(self):
        self.assertEqual(ss.PROVIDER_DEFAULT_CAPS["twilio"], 10000)
        self.assertEqual(ss.PROVIDER_DEFAULT_CAPS["generic_json"], 0)

    def test_status_values(self):
        for status in ("accepted", "failed", "uncertain", "skipped", "queued"):
            self.assertIn(status, ss.STATUS_VALUES)
        self.assertNotIn("delivered", ss.STATUS_VALUES)

    def test_themes_have_both(self):
        self.assertEqual(set(ss.THEMES), {"Light", "Dark"})
        for theme in ss.THEMES.values():
            for key in ("bg", "surface", "text", "accent"):
                self.assertIn(key, theme)


class V11GatewayTests(unittest.TestCase):
    def test_sender_id_too_long_refused(self):
        account = _account(sender_id="+15550000000-LONG-SENDER")
        problems = ss.validate_account(account)
        self.assertTrue(any("Sender ID" in p for p in problems))

    def test_sender_id_11_chars_ok(self):
        self.assertEqual(ss.validate_account(_account(sender_id="SMSSender")), [])

    def test_sender_id_e164_ok(self):
        self.assertEqual(
            ss.validate_account(_account(sender_id="+15551234567")), [])

    def test_twilio_full_messages_url_not_doubled(self):
        account = _account(endpoint="https://api.example.com/Messages.json")
        url, _h, _p = ss.build_payload(account, "+15551234567", "Hi")
        self.assertEqual(url, "https://api.example.com/Messages.json")
        self.assertNotIn("Messages.json/Messages.json", url)

    def test_generic_no_auth_account_is_valid(self):
        account = ss.new_account(name="NoAuth", provider_type="generic_json")
        account.update({"endpoint": "https://gw.example.com/sms"})
        self.assertEqual(ss.validate_account(account), [])

    def test_generic_form_no_auth_account_is_valid(self):
        account = ss.new_account(name="NoAuth", provider_type="generic_form")
        account.update({"endpoint": "https://gw.example.com/sms"})
        self.assertEqual(ss.validate_account(account), [])


class V11CapsTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(ss.DEFAULT_SETTINGS)
        self.day = __import__("datetime").date(2026, 12, 20)

    def test_check_caps_non_numeric_daily_is_named_refusal(self):
        account = _account(daily_cap="not-a-number")
        ok, reason = ss.check_caps(account, [], self.settings, day=self.day)
        self.assertFalse(ok)
        self.assertIn("not a number", reason)

    def test_dry_run_is_cap_aware(self):
        account = _account(daily_cap=1)
        contacts = [{"phone": "+15551234567"}, {"phone": "+447700900123"},
                    {"phone": "+15550001111"}]
        estimate = ss.dry_run_estimate(contacts, "Hi", [],
                                       accounts=[account], counts=[],
                                       settings=self.settings, day=self.day)
        self.assertEqual(estimate["total_segments"], 3)
        self.assertEqual(estimate["sendable_within_caps"], 1)
        self.assertTrue(estimate["cap_limited"])

    def test_dry_run_without_accounts_is_not_cap_limited(self):
        estimate = ss.dry_run_estimate([{"phone": "+15551234567"}], "Hi", [])
        self.assertFalse(estimate["cap_limited"])
        self.assertEqual(estimate["sendable_within_caps"], 1)

    def test_rotator_start_index_is_honoured(self):
        a = _account(name="A")
        b = _account(name="B")
        rotator = ss.Rotator([a, b], start_index=1)
        account, _reason = rotator.next_account([], self.settings, day=self.day)
        self.assertEqual(account["name"], "B")


class V11RunnerTests(unittest.TestCase):
    def _run_campaign(self, contacts, sender, accounts=None, counts=None,
                      blacklist=None, template_text="Hi", recent=None):
        campaign = ss.new_campaign("T", "l", "t")
        runner = ss.CampaignRunner(
            campaign, contacts, template_text,
            accounts if accounts is not None else [_account()],
            counts if counts is not None else [],
            dict(ss.DEFAULT_SETTINGS), blacklist if blacklist is not None else [], sender,
            recent_timestamps=recent)
        runner._run()
        return campaign, runner

    def test_mid_campaign_stop_is_honoured(self):
        # v1.1 M2: a STOP added after the first send must skip
        # the second recipient, not send to it.
        blacklist = []
        state = {"sent": 0}

        def sender(account, to, body, sid):
            state["sent"] += 1
            if state["sent"] == 1:
                ss.add_suppression(blacklist, "+15551234568", "STOP opt-out")
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+15551234568"}],
            sender, blacklist=blacklist)
        self.assertEqual(state["sent"], 1)
        self.assertEqual([r["status"] for r in runner.results],
                         ["accepted", "skipped"])
        self.assertIn("mid-campaign", runner.results[1]["reason"])

    def test_cap_stop_accounts_every_remaining_recipient(self):
        # v1.1 M3: a cap stop must leave a result for every
        # recipient, not one skipped row and silence.
        def sender(account, to, body, sid):
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"},
             {"phone": "+15550001111"}],
            sender, accounts=[_account(daily_cap=1)], counts=[])
        self.assertEqual([r["status"] for r in runner.results],
                         ["accepted", "skipped", "skipped"])
        self.assertEqual(len(runner.results), 3)
        self.assertIn("daily_cap", runner.results[2]["reason"])

    def test_empty_template_sends_nothing(self):
        # v1.1 L14.
        def sender(account, to, body, sid):
            raise AssertionError("empty template must never be sent")

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"}],
            sender, template_text="   ")
        self.assertEqual([r["status"] for r in runner.results],
                         ["skipped", "skipped"])
        self.assertIn("Empty message", runner.results[0]["reason"])

    def test_placeholder_only_message_is_refused(self):
        # v1.3 L6: a template that renders to nothing but the
        # placeholder fallback used to SEND the literal text
        # "[missing]". The recipient with no first name is now
        # skipped; the one with a name still sends.
        def sender(account, to, body, sid):
            self.assertNotIn("[missing]", body)
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567", "first_name": ""},
             {"phone": "+447700900123", "first_name": "Bo"}],
            sender, template_text="{first_name}")
        self.assertEqual([r["status"] for r in runner.results],
                         ["skipped", "accepted"])
        self.assertIn("[missing]", runner.results[0]["reason"])

    def test_partial_missing_field_still_sends(self):
        # Only a message that is NOTHING but the fallback is
        # refused (v1.3 L6): "Hi [missing]" still goes out,
        # with the missing field shown, never silently blank.
        def sender(account, to, body, sid):
            if to == "+15551234567":
                self.assertIn("[missing]", body)
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567", "first_name": ""},
             {"phone": "+447700900123", "first_name": "Bo"}],
            sender, template_text="Hi {first_name}")
        self.assertEqual([r["status"] for r in runner.results],
                         ["accepted", "accepted"])

    def test_per_minute_window_is_shared_across_runners(self):
        # v1.1 L6: a shared recent_timestamps list keeps the
        # per-minute window across campaign runs.
        shared = []
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 1
        day = __import__("datetime").date(2026, 12, 20)

        def sender(account, to, body, sid):
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign, runner = self._run_campaign(
            [{"phone": "+15551234567"}], sender,
            accounts=[_account()], counts=[], recent=shared)
        self.assertEqual(len(shared), 1)
        ok, reason = ss.check_caps(_account(), [], settings,
                                   recent_timestamps=shared, day=day)
        self.assertFalse(ok)
        self.assertIn("rate_limit", reason)


class V11StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "smssender_data.json")

    def _write(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_corrupt_json_is_named_refusal(self):
        self._write("{not json")
        with self.assertRaises(ValueError) as ctx:
            ss.Store(self.path)
        self.assertIn("corrupt", str(ctx.exception).lower())
        self.assertIn("backup", str(ctx.exception).lower())

    def test_truncated_json_is_named_refusal(self):
        self._write('{"schema_version": 1, "settings": {"theme": "Dar')
        with self.assertRaises(ValueError):
            ss.Store(self.path)

    def test_contact_that_is_not_an_object_is_refused(self):
        self._write(json.dumps({"schema_version": 1,
                                "lists": [{"id": "l1", "name": "X",
                                           "contacts": ["not-a-dict"]}]}))
        with self.assertRaises(ValueError) as ctx:
            ss.Store(self.path)
        self.assertIn("contact", str(ctx.exception).lower())

    def test_negative_schema_version_refused(self):
        with self.assertRaises(ValueError):
            ss.validate_data_payload({"schema_version": -1})

    def test_unknown_top_level_field_warned_not_silent(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1, "mystery_field": 1}, fh)
        store = ss.Store(self.path)
        self.assertIn("mystery_field", store.load_warning)

    def test_load_error_path_starts_fresh_and_restores(self):
        # v1.1 M1 recovery: a corrupt file loads empty with a
        # named error, and restore_from_backup brings back the
        # good .bak copy.
        store = ss.Store(self.path)
        store.data["accounts"].append(_account(name="Saved"))
        store.save()
        # A second save creates the .bak copy the restore needs.
        store.data["settings"]["theme"] = "Dark"
        store.save()
        self._write("{not json")
        broken = ss.Store(self.path, raise_on_error=False)
        self.assertTrue(broken.load_error)
        self.assertEqual(broken.data["accounts"], [])
        ok, note = broken.restore_from_backup()
        self.assertTrue(ok, note)
        self.assertEqual(broken.data["accounts"][0]["name"], "Saved")

    def test_legacy_plain_secret_warned_on_load(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1,
                       "accounts": [_account(api_key="plain-token")]}, fh)
        store = ss.Store(self.path)
        self.assertIn("unprotected", store.load_warning)

    @unittest.skipIf(sys.platform.startswith("win"),
                      "off-Windows scope: on Windows DPAPI may fall "
                      "back honestly when the service account has no "
                      "loaded profile, so fell_back may be True there")
    def test_protect_warn_reports_no_fallback_off_windows(self):
        _value, fell_back = ss.protect_secret_warn("tok-123")
        self.assertFalse(fell_back)

    def test_protect_warn_dpapi_success_no_fallback_on_windows(self):
        # v1.1 Windows CI fix: the guarded test above no longer
        # covers Windows, so simulate it — DPAPI success must
        # report no fallback and a dpapi: value.
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(ss, "_dpapi_protect",
                                  return_value="dpapi:AAAA"):
            value, fell_back = ss.protect_secret_warn("tok-123")
        self.assertFalse(fell_back)
        self.assertTrue(value.startswith("dpapi:"))

    def test_protect_warn_dpapi_failure_falls_back_on_windows(self):
        # v1.1 Windows CI fix: DPAPI raising on Windows (e.g. the
        # CI service account, profile not loaded) must fall back
        # to obfuscation and REPORT the fallback honestly.
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(
                    ss, "_dpapi_protect",
                    side_effect=OSError("DPAPI CryptProtectData failed")):
            value, fell_back = ss.protect_secret_warn("tok-123")
        self.assertTrue(fell_back)
        self.assertTrue(value.startswith("obf:"))

    def test_unprotect_info_flags_plain_text(self):
        _value, was_plain = ss.unprotect_secret_info("plain-token")
        self.assertTrue(was_plain)
        _value, was_plain = ss.unprotect_secret_info(
            ss.protect_secret("tok-123"))
        self.assertFalse(was_plain)


class V11ReportTests(unittest.TestCase):
    def test_report_rows_counts_queued(self):
        log = [ss._log_row("+15551234567", "queued", "waiting",
                           account_id="a1", campaign="C", segments=1)]
        report = ss.report_rows(log)
        self.assertEqual(report["by_campaign"]["C"]["queued"], 1)
        self.assertEqual(report["by_account"]["a1"]["queued"], 1)
        day = list(report["by_day"])[0]
        self.assertEqual(report["by_day"][day]["queued"], 1)


class V12StoreTests(unittest.TestCase):
    def _payload(self, **overrides):
        payload = ss.default_data()
        payload.update(overrides)
        return payload

    def test_wrong_typed_counts_segments_refused(self):
        # v1.2 M1: "segments": "abc" in a counts entry used to
        # load with no load_error and crash refresh_all.
        payload = self._payload(counts=[{"account_id": "a", "date": "2026-12-24",
                                         "month": "2026-12", "segments": "abc"}])
        with self.assertRaises(ValueError):
            ss.validate_data_payload(payload)

    def test_wrong_typed_log_segments_refused(self):
        payload = self._payload(log=[{"phone": "+1555", "status": "accepted",
                                      "account_id": "a", "campaign": "c",
                                      "segments": "abc", "at": "2026-12-24 00:00:00"}])
        with self.assertRaises(ValueError):
            ss.validate_data_payload(payload)

    def test_wrong_typed_account_cap_refused(self):
        account = _account(daily_cap="lots")
        payload = self._payload(accounts=[account])
        with self.assertRaises(ValueError):
            ss.validate_data_payload(payload)

    def test_bool_schema_version_refused(self):
        # v1.2 I1: isinstance(True, int) is True in Python.
        with self.assertRaises(ValueError):
            ss.validate_data_payload({"schema_version": True})

    def test_bool_rotator_index_refused(self):
        with self.assertRaises(ValueError):
            ss.validate_data_payload({"rotator_index": True})

    def test_report_rows_tolerates_bad_segments(self):
        # v1.2 M1 defence in depth: report_rows must not crash
        # on a bad row even when called directly.
        log = [ss._log_row("+15551234567", "accepted", "ok",
                           account_id="a1", campaign="C", segments="abc")]
        report = ss.report_rows(log)
        self.assertEqual(report["by_account"]["a1"]["segments"], 0)
        self.assertEqual(report["by_account"]["a1"]["accepted"], 1)

    def test_cap_summary_tolerates_bad_cap(self):
        # v1.2 M1: cap_summary must not crash on a non-numeric cap.
        account = _account(daily_cap="lots", monthly_cap="lots")
        self.assertIsInstance(ss.cap_summary(account, [], dict(ss.DEFAULT_SETTINGS)), str)

    def test_restore_prefers_bak_over_older_backup_dir(self):
        # v1.2 L2: the docstring promises .bak first, then the
        # newest file in backups/ -- the code did the opposite.
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "smssender_data.json")
        newest = ss.default_data()
        newest["lists"] = [{"id": "1", "name": "NEWEST", "contacts": [], "created": "x"}]
        with open(path + ".bak", "w", encoding="utf-8") as fh:
            json.dump(newest, fh)
        os.makedirs(os.path.join(tmp, "backups"))
        older = ss.default_data()
        older["lists"] = [{"id": "2", "name": "OLDER", "contacts": [], "created": "x"}]
        with open(os.path.join(tmp, "backups",
                               "smssender-backup-2026-12-20_000000_000000.json"),
                  "w", encoding="utf-8") as fh:
            json.dump(older, fh)
        store = ss.Store(path, raise_on_error=False)
        ok, _note = store.restore_from_backup()
        self.assertTrue(ok)
        self.assertEqual(store.data["lists"][0]["name"], "NEWEST")

    def test_log_is_capped_on_load_with_a_warning(self):
        # v1.2 L9: the stored log must not grow without bound;
        # the tree shows the last 2,000 rows and Reports counts
        # them all, so past 2,000 rows the two disagreed.
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "smssender_data.json")
        payload = ss.default_data()
        payload["log"] = [ss._log_row(f"+1555000{i % 10:04d}", "accepted", "ok",
                                      segments=1) for i in range(2500)]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        store = ss.Store(path)
        self.assertEqual(len(store.data["log"]), ss.LOG_MAX_ROWS)
        self.assertIn("trimmed", store.load_warning)

    def test_log_cap_constant_matches_tree_window(self):
        self.assertEqual(ss.LOG_MAX_ROWS, 2000)


class V12RunnerTests(unittest.TestCase):
    def test_cancel_accounts_every_remaining_recipient(self):
        # v1.2 M2: the cap stop got _skip_remaining in v1.1;
        # the cancel break did not, so the trailing recipients
        # had no result and no log row.
        contacts = [{"phone": f"+1555000000{i}"} for i in range(5)]

        def sender(account, to, body, sid):
            time.sleep(0.2)
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}

        campaign = ss.new_campaign("T", "l", "t")
        runner = ss.CampaignRunner(campaign, contacts, "Hi", [_account()],
                                   [], dict(ss.DEFAULT_SETTINGS), [], sender)
        runner.start()
        time.sleep(0.25)
        runner.cancel()
        runner._thread.join(timeout=10)
        self.assertFalse(runner._thread.is_alive())
        self.assertEqual(len(runner.results), 5)
        self.assertEqual(campaign["status"], "cancelled")
        trailing = runner.results[2:]
        self.assertTrue(all(r["status"] == "skipped" for r in trailing))
        self.assertTrue(all("Cancelled" in r["reason"] for r in trailing))


class V12CapsTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(ss.DEFAULT_SETTINGS)
        self.day = __import__("datetime").date(2026, 12, 24)

    def test_fractional_daily_cap_refused(self):
        # v1.2 L5: 100.9 was silently truncated to 100.
        problems = ss.validate_account(_account(daily_cap=100.9))
        self.assertTrue(any("whole number" in p for p in problems))

    def test_fractional_monthly_cap_refused(self):
        problems = ss.validate_account(_account(monthly_cap=100.9))
        self.assertTrue(any("whole number" in p for p in problems))

    def test_fractional_cap_is_named_refusal_in_check_caps(self):
        ok, reason = ss.check_caps(_account(daily_cap=100.9), [], self.settings,
                                   day=self.day)
        self.assertFalse(ok)
        self.assertIn("whole number", reason)

    def test_fractional_setting_is_invalid(self):
        # v1.2 I5: coerce_setting truncated 100.9 to 100 silently.
        coerced, valid, _clamped = ss.coerce_setting("global_daily_cap", 100.9)
        self.assertFalse(valid)
        self.assertEqual(coerced, ss.DEFAULT_SETTINGS["global_daily_cap"])

    def test_dry_run_counts_per_minute_headroom(self):
        # v1.2 L1: with per_minute_limit=2 and two sends already
        # inside the window, the dry run must say 0 sendable,
        # not 5 -- check_caps refuses the very next send.
        contacts = [{"phone": f"+1555000000{i}"} for i in range(5)]
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 2
        now = time.time()
        estimate = ss.dry_run_estimate(contacts, "Hi", [], accounts=[_account()],
                                       counts=[], settings=settings, day=self.day,
                                       recent_timestamps=[now - 10, now - 20])
        self.assertEqual(estimate["sendable_within_caps"], 0)
        self.assertTrue(estimate["cap_limited"])
        self.assertTrue(estimate["rate_limited"])

    def test_dry_run_partial_per_minute_headroom(self):
        contacts = [{"phone": f"+1555000000{i}"} for i in range(5)]
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 2
        now = time.time()
        estimate = ss.dry_run_estimate(contacts, "Hi", [], accounts=[_account()],
                                       counts=[], settings=settings, day=self.day,
                                       recent_timestamps=[now - 10])
        self.assertEqual(estimate["sendable_within_caps"], 1)
        self.assertTrue(estimate["cap_limited"])
        self.assertTrue(estimate["rate_limited"])

    def test_dry_run_without_recent_timestamps_is_unchanged(self):
        contacts = [{"phone": f"+1555000000{i}"} for i in range(5)]
        estimate = ss.dry_run_estimate(contacts, "Hi", [], accounts=[_account()],
                                       counts=[], settings=self.settings, day=self.day)
        self.assertEqual(estimate["sendable_within_caps"], 5)
        self.assertFalse(estimate["cap_limited"])
        self.assertFalse(estimate.get("rate_limited", False))

    def test_uppercase_scheme_endpoint_is_valid(self):
        # v1.2 L12: URI schemes are case-insensitive (RFC 3986).
        self.assertEqual(
            ss.validate_account(_account(endpoint="HTTPS://api.example.com/x")), [])


class V12GatewayTests(unittest.TestCase):
    def test_twilio_query_string_endpoint_not_doubled(self):
        # v1.2 L4: the suffix check saw "?x=1" after
        # /Messages.json and appended it a second time.
        account = _account(endpoint="https://api.example.com/Messages.json?x=1")
        url, _h, _p = ss.build_payload(account, "+15551234567", "Hi")
        self.assertEqual(url, "https://api.example.com/Messages.json?x=1")
        self.assertEqual(url.count("/Messages.json"), 1)

    def test_twilio_fragment_endpoint_not_doubled(self):
        account = _account(endpoint="https://api.example.com/Messages.json#frag")
        url, _h, _p = ss.build_payload(account, "+15551234567", "Hi")
        self.assertEqual(url.count("/Messages.json"), 1)

    def test_oversized_response_is_uncertain(self):
        # v1.2 L10: send_via_http read the whole body with no
        # size cap; a 5 MB body was read in full and parsed.
        class _BigBody:
            status = 200

            def read(self, size=-1):
                return b"x" * (5 * 1024 * 1024)

            def getcode(self):
                return 200

        result = ss.send_via_http(_account(), "+15551234567", "Hi",
                                  urlopen=lambda req, timeout=15: _BigBody())
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("too large", result["reason"])

    def test_invalid_retry_after_is_not_echoed_as_valid(self):
        # v1.2 I2: Retry-After: banana was echoed verbatim as
        # if it were a real delay.
        _status, _mid, reason = ss.parse_provider_response(
            "twilio", 429, "{}", retry_after="banana")
        self.assertNotIn("(Retry-After: banana)", reason)
        self.assertIn("not a valid", reason)

    def test_numeric_retry_after_is_kept(self):
        _status, _mid, reason = ss.parse_provider_response(
            "twilio", 429, "{}", retry_after="120")
        self.assertIn("(Retry-After: 120)", reason)

    def test_http_date_retry_after_is_kept(self):
        _status, _mid, reason = ss.parse_provider_response(
            "twilio", 429, "{}", retry_after="Wed, 21 Oct 2015 07:28:00 GMT")
        self.assertIn("Wed, 21 Oct 2015 07:28:00 GMT", reason)

    def test_no_v10_in_user_facing_strings(self):
        # v1.2 L11: user-facing strings still said "v1.0" while
        # the app is v1.2.0.
        self.assertNotIn("v1.0", ss.PROVIDER_LABELS["smpp"])
        with self.assertRaises(ValueError) as ctx:
            ss.build_payload(ss.new_account(name="S", provider_type="smpp"),
                             "+15551234567", "Hi")
        self.assertNotIn("v1.0", str(ctx.exception))
        result = ss.send_via_http(ss.new_account(name="S", provider_type="smpp"),
                                  "+15551234567", "Hi")
        self.assertNotIn("v1.0", result["reason"])
        output = io.StringIO()
        with mock.patch.object(sys, "stdout", output):
            self.assertEqual(ss.main(["--help"]), 0)
        self.assertNotIn("v1.0", output.getvalue())


class V13StoreTests(unittest.TestCase):
    def _payload(self, **overrides):
        data = ss.default_data()
        data.update(overrides)
        return data

    def test_validator_refuses_int_account_name(self):
        data = self._payload(accounts=[dict(
            ss.new_account(name="A", provider_type="twilio"),
            name=123)])
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(data)
        self.assertIn("not text", str(ctx.exception))

    def test_validator_refuses_int_endpoint(self):
        account = ss.new_account(name="A", provider_type="twilio")
        account["endpoint"] = 123
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("endpoint", str(ctx.exception))

    def test_validator_refuses_int_smpp_fields(self):
        account = ss.new_account(name="S", provider_type="smpp")
        account["smpp_host"] = 123
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("smpp_host", str(ctx.exception))
        account["smpp_host"] = "h.example.com"
        account["smpp_system_id"] = 7
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("smpp_system_id", str(ctx.exception))

    def test_validator_refuses_int_template_text(self):
        template = ss.new_template("T", "Hi")
        template["text"] = 123
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(templates=[template]))
        self.assertIn("not text", str(ctx.exception))

    def test_validator_refuses_int_contact_phone(self):
        lst = ss.new_list("L", [])
        lst["contacts"] = [{"phone": 12345, "first_name": "A"}]
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(lists=[lst]))
        self.assertIn("not text", str(ctx.exception))

    def test_validator_refuses_negative_caps(self):
        account = ss.new_account(name="A", provider_type="twilio")
        account["daily_cap"] = -5
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("negative", str(ctx.exception))
        account["daily_cap"] = 0
        account["monthly_cap"] = -1
        with self.assertRaises(ValueError):
            ss.validate_data_payload(self._payload(accounts=[account]))

    def test_validator_refuses_schema_version_zero(self):
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(schema_version=0))
        self.assertIn("schema_version", str(ctx.exception))

    def test_validator_refuses_negative_rotator_index(self):
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(rotator_index=-1))
        self.assertIn("rotator_index", str(ctx.exception))

    def test_validator_refuses_int_counts_account_id(self):
        data = self._payload(counts=[{"account_id": 7, "date": "2026-12-26",
                                      "month": "2026-12", "segments": 3}])
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(data)
        self.assertIn("account_id", str(ctx.exception))

    def test_store_load_drops_future_recent_sends(self):
        import tempfile
        now = time.time()
        data = self._payload(recent_sends=[now - 30, now + 3600,
                                           now + 30 * 86400, now - 4000])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "smssender_data.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            store = ss.Store(path)
        # Only the 30s-old stamp survives: the future stamps
        # are dropped and the 4000s-old one is outside the
        # 3600s prune window.
        self.assertEqual(store.data["recent_sends"], [now - 30])

    def test_store_load_bool_country_code_resets_with_warning(self):
        import tempfile
        data = self._payload()
        data["settings"]["default_country_code"] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "smssender_data.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            store = ss.Store(path)
        self.assertEqual(store.data["settings"]["default_country_code"], "1")
        self.assertIn("default_country_code", store.load_warning)


class V13SettingsTests(unittest.TestCase):
    def test_coerce_country_code_rejects_bool(self):
        value, valid, clamped = ss.coerce_setting("default_country_code", True)
        self.assertEqual((value, valid, clamped), ("1", False, False))

    def test_coerce_country_code_int_still_works(self):
        value, valid, clamped = ss.coerce_setting("default_country_code", 44)
        self.assertEqual((value, valid, clamped), ("44", True, False))

    def test_coerce_int_refuses_numeric_string(self):
        value, valid, clamped = ss.coerce_setting("per_minute_limit", "30")
        self.assertEqual((value, valid, clamped), (30, False, False))

    def test_validate_account_refuses_bool_string_float_caps(self):
        for bad in (True, "100", 100.0):
            problems = ss.validate_account(_account(daily_cap=bad))
            self.assertTrue(any("whole number" in p for p in problems),
                            f"daily_cap={bad!r} was accepted")
            problems = ss.validate_account(_account(monthly_cap=bad))
            self.assertTrue(any("whole number" in p for p in problems),
                            f"monthly_cap={bad!r} was accepted")

    def test_validate_account_refuses_int_name(self):
        problems = ss.validate_account(_account(name=123))
        self.assertTrue(any("must be text" in p for p in problems))


class V13CapsTests(unittest.TestCase):
    def test_check_caps_refuses_negative_cap(self):
        ok, reason = ss.check_caps(_account(daily_cap=-5), [], dict(ss.DEFAULT_SETTINGS))
        self.assertFalse(ok)
        self.assertIn("negative", reason)

    def test_check_caps_ignores_future_stamps(self):
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 1
        now = time.time()
        for stamp in (now + 3600, now + 30 * 86400):
            ok, _reason = ss.check_caps(
                _account(), [], settings, recent_timestamps=[stamp], now=now)
            self.assertTrue(ok, f"future stamp {stamp - now}s ahead throttled")

    def test_check_caps_recent_stamp_still_binds(self):
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 1
        now = time.time()
        ok, reason = ss.check_caps(
            _account(), [], settings, recent_timestamps=[now - 10], now=now)
        self.assertFalse(ok)
        self.assertIn("rate_limit", reason)

    def test_dry_run_ignores_future_stamps(self):
        settings = dict(ss.DEFAULT_SETTINGS)
        settings["per_minute_limit"] = 1
        contacts = [{"phone": "+15551234567", "first_name": "Sara"}]
        estimate = ss.dry_run_estimate(
            contacts, "Hi", [], accounts=[_account()], counts=[], settings=settings,
            recent_timestamps=[time.time() + 3600])
        self.assertEqual(estimate["sendable_within_caps"], 1)
        self.assertFalse(estimate["rate_limited"])


class V13GatewayTests(unittest.TestCase):
    def test_numeric_generic_message_id_trusted(self):
        status, mid, _reason = ss.parse_provider_response(
            "generic_json", 200, '{"sid": 12345}')
        self.assertEqual(status, "accepted")
        self.assertEqual(mid, "12345")

    def test_numeric_twilio_message_id_trusted(self):
        status, mid, _reason = ss.parse_provider_response(
            "twilio", 201, '{"sid": 98765}')
        self.assertEqual(status, "accepted")
        self.assertEqual(mid, "98765")

    def test_send_via_http_numeric_id_accepted(self):
        def fake_open(request, timeout=15):
            return _FakeResponse(201, '{"sid": 98765}')
        result = ss.send_via_http(
            _account(), "+15551234567", "Hi", urlopen=fake_open)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["provider_message_id"], "98765")

    def test_twilio_messages_list_error_status_refused(self):
        status, mid, reason = ss.parse_provider_response(
            "twilio", 200,
            '{"messages": [{"status": "1", "error-text": "bad number", '
            '"message-id": "SMx"}]}')
        self.assertEqual(status, "failed")
        self.assertEqual(mid, "SMx")
        self.assertIn("bad number", reason)

    def test_twilio_messages_list_ok_status_accepted(self):
        status, mid, _reason = ss.parse_provider_response(
            "twilio", 200,
            '{"messages": [{"status": "sent", "message-id": "SMok"}]}')
        self.assertEqual(status, "accepted")
        self.assertEqual(mid, "SMok")

    def test_error_detail_flattens_dict_code(self):
        self.assertIn("a", ss._error_detail({"code": {"a": 1}}))
        self.assertNotIn("{'a': 1}", ss._error_detail({"code": {"a": 1}}))

    def test_error_detail_flattens_error_list(self):
        self.assertEqual(ss._error_detail({"error": ["bad number", "retry"]}),
                         "bad number; retry")

    def test_past_http_date_retry_after_is_invalid(self):
        _status, _mid, reason = ss.parse_provider_response(
            "twilio", 429, "{}",
            retry_after="Wed, 21 Oct 2015 07:28:00 GMT")
        self.assertIn("in the past", reason)

    def test_future_http_date_retry_after_is_kept(self):
        _status, _mid, reason = ss.parse_provider_response(
            "twilio", 429, "{}",
            retry_after="Wed, 21 Oct 2099 07:28:00 GMT")
        self.assertIn("(Retry-After: Wed, 21 Oct 2099", reason)

    def test_success_path_429_keeps_retry_after(self):
        class _Resp(_FakeResponse):
            headers = {"Retry-After": "45"}
        result = ss.send_via_http(
            _account(), "+15551234567", "Hi",
            urlopen=lambda *a, **k: _Resp(429, "{}"))
        self.assertEqual(result["status"], "uncertain")
        self.assertIn("Retry-After: 45", result["reason"])


class V13PhoneTests(unittest.TestCase):
    def test_trunk_zero_after_uk_country_code(self):
        ok, _n, code, _r = ss.validate_phone("+44 020 7946 0958")
        self.assertFalse(ok)
        self.assertEqual(code, "trunk_zero")

    def test_trunk_zero_after_us_country_code(self):
        ok, _n, code, _r = ss.validate_phone("+1 0123456789")
        self.assertFalse(ok)
        self.assertEqual(code, "trunk_zero")

    def test_us_area_code_starting_with_zero_digit_ok(self):
        # +1 202... is Washington DC: the 0 is in the area
        # code, not a trunk zero after the 1-digit code.
        ok, number, _c, _r = ss.validate_phone("+1 202 555 0123")
        self.assertTrue(ok)
        self.assertEqual(number, "+12025550123")

    def test_italian_number_keeps_zero(self):
        # +39 02... is a real Milan landline: Italy keeps
        # the 0 after the country code.
        ok, number, _c, _r = ss.validate_phone("+39 02 1234567")
        self.assertTrue(ok)
        self.assertEqual(number, "+39021234567")


class V13ContactsTests(unittest.TestCase):
    def test_duplicate_phone_header_refused(self):
        contacts, invalid, dupes, notes = ss.parse_contacts_csv(
            "phone,phone,first_name\n+15551234567,+15559876543,Sara\n")
        self.assertEqual(contacts, [])
        self.assertTrue(any("Duplicate" in n for n in notes))

    def test_duplicate_other_header_refused(self):
        contacts, _i, _d, notes = ss.parse_contacts_csv(
            "phone,first_name,first_name\n+15551234567,Sara,Bo\n")
        self.assertEqual(contacts, [])
        self.assertTrue(any("first_name" in n for n in notes))

    def test_single_phone_header_still_works(self):
        contacts, invalid, _d, _n = ss.parse_contacts_csv(
            "phone,first_name\n+15551234567,Sara\n")
        self.assertEqual(len(contacts), 1)
        self.assertEqual(invalid, 0)


class V13TemplateTests(unittest.TestCase):
    def test_hyphenated_placeholder_reported_missing(self):
        rendered, missing = ss.render_template("{first-name} hi", {})
        self.assertEqual(rendered, "{first-name} hi")
        self.assertIn("first-name", missing)

    def test_new_template_refuses_empty_name(self):
        with self.assertRaises(ValueError):
            ss.new_template("", "Hi")
        with self.assertRaises(ValueError):
            ss.new_template("   ", "Hi")

    def test_new_campaign_refuses_empty_name(self):
        with self.assertRaises(ValueError):
            ss.new_campaign("", "l", "t")


class V13RunnerTests(unittest.TestCase):
    def _runner(self, contacts, template_text, accounts=None, sender=None):
        campaign = ss.new_campaign("T", "l", "t")
        done = []
        runner = ss.CampaignRunner(
            campaign, contacts, template_text,
            accounts if accounts is not None else [_account()],
            [], dict(ss.DEFAULT_SETTINGS), [],
            sender=sender or (lambda *a: {"status": "accepted"}))
        runner.on_done = lambda results: done.append(results)
        return campaign, runner, done

    def test_empty_list_campaign_fails_honestly(self):
        campaign, runner, done = self._runner([], "Hi")
        runner._run()
        self.assertEqual(campaign["status"], "failed")
        self.assertIn("empty", campaign.get("error", ""))
        self.assertEqual(runner.results, [])
        self.assertEqual(len(done), 1)

    def test_int_template_fails_honestly_not_hang(self):
        # v1.3 M1: an int template used to kill the worker
        # thread with TypeError and hang the UI at
        # "Sending..." forever. The guard fails the campaign
        # with a named reason and still calls on_done.
        campaign, runner, done = self._runner(
            [{"phone": "+15551234567"}], 123)
        runner.start()
        runner._thread.join(timeout=5)
        self.assertFalse(runner._thread.is_alive())
        self.assertEqual(campaign["status"], "failed")
        self.assertIn("AttributeError", campaign.get("error", ""))
        self.assertEqual(len(done), 1)

    def test_int_account_name_skips_honestly(self):
        # validate_account now names the type instead of
        # raising, so the runner records skips instead of
        # dying in the thread.
        account = _account(name=123)
        sent = []
        campaign, runner, done = self._runner(
            [{"phone": "+15551234567", "first_name": "Sara"}], "Hi",
            accounts=[account],
            sender=lambda *a: sent.append(a) or {"status": "accepted"})
        runner._run()
        self.assertEqual(campaign["status"], "done")
        self.assertEqual([r["status"] for r in runner.results], ["skipped"])
        self.assertEqual(sent, [])

    def test_placeholder_only_skipped_per_recipient(self):
        campaign, runner, done = self._runner(
            [{"phone": "+15551234567"}, {"phone": "+447700900123"}],
            "{first_name} {last_name}")
        runner._run()
        self.assertEqual([r["status"] for r in runner.results],
                         ["skipped", "skipped"])
        self.assertTrue(all("[missing]" in r["reason"]
                            for r in runner.results))


class V13ReportTests(unittest.TestCase):
    def test_unknown_status_shown_as_other(self):
        rows = ss.report_rows([
            {"phone": "+1", "status": "delivered", "account_id": "a",
             "campaign": "C", "segments": 2, "at": "2026-12-26"},
            {"phone": "+2", "status": "accepted", "account_id": "a",
             "campaign": "C", "segments": 1, "at": "2026-12-26"},
        ])
        line = ss.report_row_line(rows["by_day"]["2026-12-26"])
        self.assertIn("other 1", line)
        self.assertIn("segments 3", line)


class V14SettingsTests(unittest.TestCase):
    def test_global_sender_id_bang_refused(self):
        # v1.4 M2: the global sender ID accepted anything up
        # to 11 chars, while validate_account refuses exactly
        # these values -- and the global value wins for every
        # send, so one bad value got every send refused.
        value, valid, _clamped = ss.coerce_setting("sender_id", "!!!")
        self.assertFalse(valid)
        self.assertEqual(value, ss.DEFAULT_SETTINGS["sender_id"])

    def test_global_sender_id_space_and_emoji_refused(self):
        for bad in ("hello world", "🎉🎉", "a-b", "", "TOOLONGSENDERID"):
            _value, valid, _clamped = ss.coerce_setting("sender_id", bad)
            self.assertFalse(valid, f"{bad!r} was accepted as a sender ID")

    def test_global_sender_id_alphanumeric_and_e164_ok(self):
        for good in ("Tetra", "SMSSender", "A1", "+15551234567"):
            value, valid, _clamped = ss.coerce_setting("sender_id", good)
            self.assertTrue(valid, f"{good!r} was refused as a sender ID")
            self.assertEqual(value, good)


class V14StoreTests(unittest.TestCase):
    def _payload(self, **overrides):
        data = ss.default_data()
        data.update(overrides)
        return data

    def test_string_enabled_refused_at_load(self):
        # v1.4 L4: "enabled": "false" is truthy, so a
        # hand-edited file disabling an account with the
        # string silently ENABLED it instead.
        account = _account(enabled="false")
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("enabled", str(ctx.exception))

    def test_string_smpp_tls_and_bool_port_refused_at_load(self):
        account = _account(provider_type="smpp", smpp_tls="yes")
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("smpp_tls", str(ctx.exception))
        account = _account(provider_type="smpp", smpp_port=True)
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(accounts=[account]))
        self.assertIn("smpp_port", str(ctx.exception))
        account = _account(provider_type="smpp", smpp_port=2775.0)
        with self.assertRaises(ValueError):
            ss.validate_data_payload(self._payload(accounts=[account]))

    def test_bool_enabled_and_int_port_load(self):
        account = _account(enabled=False)
        self.assertTrue(ss.validate_data_payload(
            self._payload(accounts=[account])))
        account = _account(provider_type="smpp", smpp_port=2775)
        self.assertTrue(ss.validate_data_payload(
            self._payload(accounts=[account])))

    def test_duplicate_list_names_refused_at_load(self):
        # v1.4 L8: campaign creation looks lists up BY NAME
        # (first match wins), so two lists named "Friends"
        # silently bound the wrong one.
        lists = [ss.new_list("Friends", []), ss.new_list("friends", [])]
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(lists=lists))
        self.assertIn("duplicate list name", str(ctx.exception))

    def test_duplicate_template_names_refused_at_load(self):
        templates = [ss.new_template("Welcome", "Hi"),
                     ss.new_template("WELCOME", "Hello")]
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(templates=templates))
        self.assertIn("duplicate template name", str(ctx.exception))

    def test_int_counts_date_and_month_refused_at_load(self):
        # v1.4 I1: an int date/month never matches count_for's
        # string period, so the segments vanished silently.
        counts = [{"account_id": "a", "date": 20261231,
                   "month": "2026-12", "segments": 5}]
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(counts=counts))
        self.assertIn("date", str(ctx.exception))
        counts = [{"account_id": "a", "date": "2026-12-31",
                   "month": 202612, "segments": 5}]
        with self.assertRaises(ValueError) as ctx:
            ss.validate_data_payload(self._payload(counts=counts))
        self.assertIn("month", str(ctx.exception))

    def test_duplicate_json_keys_refused_at_load(self):
        # v1.4 I5: json.loads is silently last-wins for a
        # duplicate key, so one value was discarded unseen.
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "smssender_data.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"schema_version": 1, "schema_version": 1, '
                     '"settings": {}, "accounts": []}')
        store = ss.Store(path, raise_on_error=False)
        self.assertTrue(store.load_error)
        self.assertIn("duplicate key", store.load_error)


class V14GatewayTests(unittest.TestCase):
    def test_error_detail_flattens_list_message(self):
        # v1.4 L6: a list-valued "message" was dropped, so a
        # provider failure showed no detail at all.
        self.assertEqual(
            ss._error_detail({"message": ["bad number", "retry"]}),
            "bad number; retry")
        self.assertEqual(
            ss._error_detail({"message": [{"code": 1}]}),
            "provider code 1")

    def test_send_via_http_no_endpoint_returns_failed_not_raise(self):
        # v1.4 I2: build_payload raises ValueError for a
        # missing endpoint; a direct caller saw a raw raise.
        account = _account(endpoint="")
        result = ss.send_via_http(account, "+15551234567", "Hi")
        self.assertEqual(result["status"], "failed")
        self.assertIn("endpoint", result["reason"])

    def test_read_capped_no_arg_read_with_big_content_length(self):
        # v1.4 I7: a no-arg read() response used to be read in
        # full before the 1 MB cap refused it. With a
        # Content-Length over the cap, refuse without reading.
        class BigResponse:
            def __init__(self):
                self.read_called = False
                self.headers = {"Content-Length": str(2 * 1024 * 1024)}

            def read(self):
                self.read_called = True
                return b"x" * (2 * 1024 * 1024)

        response = BigResponse()
        _text, too_large = ss._read_capped(response)
        self.assertTrue(too_large)
        self.assertFalse(response.read_called,
                         "over-cap body was read before refusing it")

    def test_read_capped_no_arg_read_small_body_works(self):
        class SmallResponse:
            def __init__(self):
                self.headers = {"Content-Length": "5"}

            def read(self):
                return b"hello"

        text, too_large = ss._read_capped(SmallResponse())
        self.assertFalse(too_large)
        self.assertEqual(text, "hello")


class V14RunnerTests(unittest.TestCase):
    def _runner(self, contacts, template_text, accounts=None, sender=None,
                counts=None):
        campaign = ss.new_campaign("T", "l", "t")
        done = []
        runner = ss.CampaignRunner(
            campaign, contacts, template_text,
            accounts if accounts is not None else [_account()],
            counts if counts is not None else [],
            dict(ss.DEFAULT_SETTINGS), [],
            sender=sender or (lambda *a: {"status": "accepted"}))
        runner.on_done = lambda results: done.append(results)
        return campaign, runner, done

    def test_empty_template_campaign_fails_honestly(self):
        # v1.4 L5: an empty template ended "done" with one
        # skipped result per recipient, contradicting the v1.3
        # L7 rationale that an empty list fails honestly.
        campaign, runner, done = self._runner(
            [{"phone": "+15551234567"}], "   ")
        runner._run()
        self.assertEqual(campaign["status"], "failed")
        self.assertIn("Empty message", campaign.get("error", ""))
        self.assertEqual(len(done), 1)

    def test_cap_stop_campaign_is_stopped_not_done(self):
        # v1.4 L5: a campaign that sent 1 of 5 before the cap
        # was recorded "done" -- completed -- with the rest
        # skipped.
        def sender(account, to, body, sid):
            return {"status": "accepted", "provider_message_id": "SM1",
                    "reason": "ok", "account_id": account["id"],
                    "to": to, "segments": 1}
        account = _account(daily_cap=1)
        contacts = [{"phone": f"+1555000000{i}"} for i in range(5)]
        campaign, runner, done = self._runner(
            contacts, "Hi", accounts=[account], sender=sender)
        runner._run()
        self.assertEqual(campaign["status"], "stopped")
        self.assertEqual([r["status"] for r in runner.results],
                         ["accepted", "skipped", "skipped", "skipped",
                          "skipped"])
        self.assertEqual(len(done), 1)

    def test_no_usable_account_stays_done(self):
        # A generic "no usable account" stop is not a cap
        # stop (v1.4 L5): the run is recorded as before.
        account = _account(name=123)
        campaign, runner, done = self._runner(
            [{"phone": "+15551234567", "first_name": "Sara"}], "Hi",
            accounts=[account],
            sender=lambda *a: {"status": "accepted"})
        runner._run()
        self.assertEqual(campaign["status"], "done")
        self.assertEqual([r["status"] for r in runner.results], ["skipped"])


class V14ContactsTests(unittest.TestCase):
    def test_phone_number_header_recognised(self):
        # v1.4 L3: "Phone Number" was not recognised, so the
        # header row itself counted as an invalid row and
        # first_name was never mapped.
        text = ("Name,Phone Number\nSara,+15551234567\n"
                "Bob,+15559876543\n")
        contacts, invalid, _dupes, _notes = ss.parse_contacts_csv(text)
        self.assertEqual(len(contacts), 2)
        self.assertEqual(invalid, 0)
        self.assertEqual(contacts[0]["first_name"], "Sara")
        self.assertEqual(contacts[1]["first_name"], "Bob")

    def test_spaced_and_concatenated_phone_headers(self):
        for header in ("Mobile Number", "Contact Number", "PhoneNumber",
                       "phone_number", "PHONE NUMBER"):
            text = f"{header},first_name\n+15551234567,Sara\n"
            contacts, invalid, _d, _n = ss.parse_contacts_csv(text)
            self.assertEqual(len(contacts), 1, f"header {header!r} failed")
            self.assertEqual(invalid, 0, f"header {header!r} counted invalid")

    def test_name_column_maps_to_first_name(self):
        # v1.4 I9: a "Name" column landed as the extra field
        # `name`, so {first_name} rendered [missing].
        contacts, _i, _d, _n = ss.parse_contacts_csv(
            "Name,phone\nSara,+15551234567\n")
        self.assertEqual(contacts[0]["first_name"], "Sara")
        self.assertNotIn("name", contacts[0])
        rendered, missing = ss.render_template(
            "Hi {first_name}", contacts[0])
        self.assertEqual(rendered, "Hi Sara")
        self.assertEqual(missing, [])

    def test_duplicate_header_without_phone_column_refused(self):
        # v1.4 I8: with no phone column the duplicate check
        # was skipped entirely and the rows just failed as
        # invalid numbers.
        contacts, _i, _d, notes = ss.parse_contacts_csv(
            "first_name,first_name\nSara,Bo\n")
        self.assertEqual(contacts, [])
        self.assertTrue(any("Duplicate" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
