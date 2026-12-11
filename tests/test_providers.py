import base64
import json
import tempfile
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError

from ration_dashboard.providers import (
    claude_windows_from_payload,
    codex_windows_from_payload,
    collect_codex_windows,
    fetch_codex_usage_payload,
    fetch_claude_usage_payload,
    load_codex_oauth_state,
    load_claude_oauth_token,
    collect_claude_windows,
    collect_kimi_windows,
    fetch_kimi_usage_payload,
    load_kimi_oauth_token,
    kimi_windows_from_payload,
    collect_minimax_windows,
    fetch_minimax_usage_payload,
    load_minimax_subscription_key,
    minimax_windows_from_payload,
    collect_gemini_windows,
    fetch_gemini_usage_payload,
    load_gemini_oauth_token,
    gemini_windows_from_payload,
    collect_grok_windows,
    fetch_grok_usage_payload,
    load_grok_oauth_token,
    grok_windows_from_payload,
    collect_grokbot_windows,
    load_grokbot_usage_payload,
    grokbot_windows_from_payload,
)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class ClaudeProviderTests(unittest.TestCase):
    def test_reads_only_access_token_from_claude_credentials_file(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "credentials.json"
            credentials.write_text(
                json.dumps(
                    {
                        "claudeAiOauth": {
                            "accessToken": "test-access-token",
                            "refreshToken": "must-not-be-returned",
                        }
                    }
                ),
                encoding="utf-8",
            )

            self.assertEqual(load_claude_oauth_token(credentials), "test-access-token")

    def test_rejects_unexpectedly_large_credentials_file(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "credentials.json"
            credentials.write_text("x" * 1_000_001, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "too large"):
                load_claude_oauth_token(credentials)

    def test_collects_windows_without_exposing_credential_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "credentials.json"
            credentials.write_text(
                json.dumps({"claudeAiOauth": {"accessToken": "test-access-token"}}),
                encoding="utf-8",
            )
            received = []

            def fetcher(token):
                received.append(token)
                return {"five_hour": {"utilization": 12}}

            windows = collect_claude_windows(credentials, fetcher, now_epoch=0)

        self.assertEqual(received, ["test-access-token"])
        self.assertEqual(windows[0].provider, "Claude")
        self.assertEqual(windows[0].used_percent, 12)

    def test_fetch_uses_oauth_usage_endpoint_and_does_not_send_token_in_url(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"five_hour": {"utilization": 42}})

        payload = fetch_claude_usage_payload("secret-token", opener=opener)

        self.assertEqual(payload["five_hour"]["utilization"], 42)
        self.assertEqual(len(requests), 1)
        request, timeout = requests[0]
        self.assertEqual(request.full_url, "https://api.anthropic.com/api/oauth/usage")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        self.assertEqual(request.get_header("Anthropic-beta"), "oauth-2025-04-20")
        self.assertNotIn("secret-token", request.full_url)
        self.assertEqual(timeout, 15)

    def test_fetch_retries_one_transient_connection_failure(self):
        attempts = []
        sleeps = []

        def opener(request, timeout):
            attempts.append((request, timeout))
            if len(attempts) == 1:
                raise URLError("temporary connection failure")
            return _Response({"five_hour": {"utilization": 42}})

        payload = fetch_claude_usage_payload(
            "secret-token", opener=opener, sleeper=sleeps.append
        )

        self.assertEqual(payload["five_hour"]["utilization"], 42)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(sleeps, [0.5])

    def test_fetch_retries_one_rate_limit_response(self):
        attempts = []

        def opener(request, timeout):
            attempts.append(request)
            if len(attempts) == 1:
                raise HTTPError(
                    request.full_url,
                    429,
                    "Too Many Requests",
                    {},
                    BytesIO(),
                )
            return _Response({"five_hour": {"utilization": 42}})

        payload = fetch_claude_usage_payload(
            "secret-token", opener=opener, sleeper=lambda _delay: None
        )

        self.assertEqual(payload["five_hour"]["utilization"], 42)
        self.assertEqual(len(attempts), 2)

    def test_fetch_retries_several_transient_failures_with_backoff(self):
        attempts = []
        sleeps = []

        def opener(request, timeout):
            attempts.append(request)
            if len(attempts) <= 3:
                raise URLError("temporary connection failure")
            return _Response({"five_hour": {"utilization": 42}})

        payload = fetch_claude_usage_payload(
            "secret-token", opener=opener, sleeper=sleeps.append
        )

        self.assertEqual(payload["five_hour"]["utilization"], 42)
        # First attempt plus three retries, each backing off geometrically.
        self.assertEqual(len(attempts), 4)
        self.assertEqual(sleeps, [0.5, 1.0, 2.0])

    def test_fetch_gives_up_after_exhausting_retry_budget(self):
        attempts = []

        def opener(request, timeout):
            attempts.append(request)
            raise URLError("persistent connection failure")

        with self.assertRaises(URLError):
            fetch_claude_usage_payload(
                "secret-token", opener=opener, sleeper=lambda _delay: None
            )

        # Bounded: first attempt plus the fixed retry budget, then it raises.
        self.assertEqual(len(attempts), 4)

    def test_fetch_does_not_retry_authentication_failure(self):
        attempts = []

        def opener(request, timeout):
            attempts.append(request)
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, BytesIO())

        with self.assertRaises(HTTPError):
            fetch_claude_usage_payload(
                "expired-token", opener=opener, sleeper=lambda _delay: None
            )

        self.assertEqual(len(attempts), 1)


class CodexProviderTests(unittest.TestCase):
    def test_reads_only_access_token_and_optional_account_id(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "auth.json"
            credentials.write_text(
                json.dumps(
                    {
                        "tokens": {
                            "access_token": "test-codex-token",
                            "refresh_token": "must-not-be-returned",
                            "account_id": "acct-test",
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                load_codex_oauth_state(credentials),
                ("test-codex-token", "acct-test"),
            )

    def test_fetch_uses_codex_oauth_header_without_putting_token_in_url(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"rate_limit": {}})

        payload = fetch_codex_usage_payload("secret-token", "acct-test", opener=opener)

        self.assertEqual(payload, {"rate_limit": {}})
        request, timeout = requests[0]
        self.assertEqual(request.full_url, "https://chatgpt.com/backend-api/wham/usage")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        self.assertEqual(request.get_header("Chatgpt-account-id"), "acct-test")
        self.assertNotIn("secret-token", request.full_url)
        self.assertEqual(timeout, 15)

    def test_fetch_retries_transient_failures_with_backoff(self):
        attempts = []
        sleeps = []

        def opener(request, timeout):
            attempts.append(request)
            if len(attempts) <= 2:
                raise URLError("temporary connection failure")
            return _Response({"rate_limit": {}})

        payload = fetch_codex_usage_payload(
            "secret-token", "acct-test", opener=opener, sleeper=sleeps.append
        )

        self.assertEqual(payload, {"rate_limit": {}})
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_fetch_does_not_retry_authentication_failure(self):
        attempts = []

        def opener(request, timeout):
            attempts.append(request)
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, BytesIO())

        with self.assertRaises(HTTPError):
            fetch_codex_usage_payload(
                "expired-token", "acct-test", opener=opener, sleeper=lambda _delay: None
            )

        self.assertEqual(len(attempts), 1)

    def test_collects_weekly_quota_window_from_primary(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "auth.json"
            credentials.write_text(
                json.dumps({"tokens": {"access_token": "test-codex-token"}}),
                encoding="utf-8",
            )
            windows = collect_codex_windows(
                credentials,
                fetcher=lambda _token, _account: {
                    "rate_limit": {
                        "primary_window": {"used_percent": 68, "reset_at": 86_400},
                    }
                },
                now_epoch=0,
            )

        self.assertEqual([window.label for window in windows], ["weekly"])
        self.assertEqual([window.used_percent for window in windows], [68])
        self.assertEqual([window.source for window in windows], ["codex_oauth"])
        self.assertEqual(windows[0].resets_in, "1d 0h")

    def test_returns_no_windows_when_primary_window_missing(self):
        from ration_dashboard.providers import codex_windows_from_payload
        windows = codex_windows_from_payload(
            {"rate_limit": {"secondary_window": {"used_percent": 40}}},
            now_epoch=0,
        )
        self.assertEqual(windows, [])


class KimiProviderTests(unittest.TestCase):
    def test_reads_only_access_token_from_kimi_credentials_file(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "kimi-code.json"
            credentials.write_text(
                json.dumps(
                    {
                        "access_token": "test-kimi-token",
                        "refresh_token": "must-not-be-returned",
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(load_kimi_oauth_token(credentials), "test-kimi-token")

    def test_returns_unexpired_access_token_without_refreshing(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "kimi-code.json"
            future = datetime.now(timezone.utc).timestamp() + 3600
            credentials.write_text(
                json.dumps(
                    {
                        "access_token": "still-valid-token",
                        "refresh_token": "refresh-me",
                        "expires_at": future,
                    }
                ),
                encoding="utf-8",
            )

            def opener(request, timeout):  # pragma: no cover - must not be called
                raise AssertionError("refresh endpoint should not be called")

            self.assertEqual(
                load_kimi_oauth_token(credentials, opener=opener), "still-valid-token"
            )

    def test_refreshes_expired_access_token_and_persists_rotated_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "kimi-code.json"
            past = datetime.now(timezone.utc).timestamp() - 10
            credentials.write_text(
                json.dumps(
                    {
                        "access_token": "stale-token",
                        "refresh_token": "old-refresh",
                        "expires_at": past,
                    }
                ),
                encoding="utf-8",
            )
            requests = []

            def opener(request, timeout):
                requests.append(request)
                return _Response(
                    {
                        "access_token": "fresh-token",
                        "refresh_token": "new-refresh",
                        "expires_in": 900,
                    }
                )

            token = load_kimi_oauth_token(credentials, opener=opener)

            self.assertEqual(token, "fresh-token")
            request = requests[0]
            self.assertEqual(
                request.full_url, "https://auth.kimi.com/api/oauth/token"
            )
            body = dict(
                pair.split("=", 1) for pair in request.data.decode("utf-8").split("&")
            )
            self.assertEqual(body["grant_type"], "refresh_token")
            self.assertEqual(body["refresh_token"], "old-refresh")
            persisted = json.loads(credentials.read_text(encoding="utf-8"))
            self.assertEqual(persisted["access_token"], "fresh-token")
            self.assertEqual(persisted["refresh_token"], "new-refresh")
            self.assertGreater(
                persisted["expires_at"], datetime.now(timezone.utc).timestamp()
            )

    def test_expired_token_without_refresh_token_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "kimi-code.json"
            past = datetime.now(timezone.utc).timestamp() - 10
            credentials.write_text(
                json.dumps({"access_token": "stale-token", "expires_at": past}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_kimi_oauth_token(credentials)

    def test_falls_back_to_migrated_credentials_path(self):
        """When the legacy ~/.kimi-code path is given but missing, try ~/.kimi."""
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / ".kimi-code" / "credentials" / "kimi-code.json"
            migrated = Path(directory) / ".kimi" / "credentials" / "kimi-code.json"
            migrated.parent.mkdir(parents=True)
            migrated.write_text(
                json.dumps({"access_token": "migrated-token"}),
                encoding="utf-8",
            )
            # Patch Path.home() so the fallback logic uses our temp directory.
            import unittest.mock
            with unittest.mock.patch.object(Path, "home", return_value=Path(directory)):
                self.assertEqual(load_kimi_oauth_token(legacy), "migrated-token")

    def test_falls_back_to_legacy_credentials_path(self):
        """When the new ~/.kimi path is given but missing, try ~/.kimi-code."""
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / ".kimi-code" / "credentials" / "kimi-code.json"
            migrated = Path(directory) / ".kimi" / "credentials" / "kimi-code.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text(
                json.dumps({"access_token": "legacy-token"}),
                encoding="utf-8",
            )
            import unittest.mock
            with unittest.mock.patch.object(Path, "home", return_value=Path(directory)):
                self.assertEqual(load_kimi_oauth_token(migrated), "legacy-token")

    def test_fetch_uses_bearer_header_and_usages_path(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"usage": {}, "limits": []})

        payload = fetch_kimi_usage_payload("secret-token", opener=opener)

        self.assertEqual(payload, {"usage": {}, "limits": []})
        request, timeout = requests[0]
        self.assertEqual(request.full_url, "https://api.kimi.com/coding/v1/usages")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        self.assertNotIn("secret-token", request.full_url)
        self.assertEqual(timeout, 15)

    def test_collects_5hour_and_weekly_windows_from_real_payload_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "kimi-code.json"
            credentials.write_text(
                json.dumps({"access_token": "test-kimi-token"}),
                encoding="utf-8",
            )
            windows = collect_kimi_windows(
                credentials,
                fetcher=lambda _token: {
                    "usage": {
                        "limit": "100",
                        "used": "63",
                        "remaining": "37",
                        "resetTime": "2026-07-25T18:29:31Z",
                    },
                    "limits": [
                        {
                            "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                            "detail": {
                                "limit": "100",
                                "remaining": "100",
                                "resetTime": "2026-07-25T15:29:31Z",
                            },
                        }
                    ],
                },
                now_epoch=1_784_987_286,
            )

        self.assertEqual([window.label for window in windows], ["5-hour", "weekly"])
        self.assertEqual([window.used_percent for window in windows], [0, 63])
        self.assertEqual([window.source for window in windows], ["kimi_oauth", "kimi_oauth"])


class KimiPayloadTests(unittest.TestCase):
    def test_five_hour_window_comes_from_300_minute_limits_entry(self):
        windows = kimi_windows_from_payload(
            {
                "limits": [
                    {
                        "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                        "detail": {
                            "limit": "100",
                            "remaining": "80",
                            "resetTime": "2026-07-25T15:29:31Z",
                        },
                    }
                ],
            },
            now_epoch=1_784_987_286,
        )
        self.assertEqual([window.label for window in windows], ["5-hour"])
        self.assertEqual([window.used_percent for window in windows], [20])
        self.assertTrue(windows[0].resets_in)

    def test_ignores_limits_entries_with_other_window_durations(self):
        """Only the 300-minute (5-hour) bucket is surfaced; other rate-limit
        windows Kimi may report (e.g. a per-minute burst limit) are ignored."""
        windows = kimi_windows_from_payload(
            {
                "limits": [
                    {
                        "window": {"duration": 1, "timeUnit": "TIME_UNIT_MINUTE"},
                        "detail": {"limit": "10", "remaining": "10", "resetTime": None},
                    }
                ],
            },
            now_epoch=0,
        )
        self.assertEqual(windows, [])

    def test_weekly_window_comes_from_top_level_usage_object(self):
        windows = kimi_windows_from_payload(
            {
                "usage": {
                    "limit": "100",
                    "used": "63",
                    "remaining": "37",
                    "resetTime": "2026-07-25T18:29:31Z",
                },
            },
            now_epoch=1_784_987_286,
        )
        self.assertEqual([window.label for window in windows], ["weekly"])
        self.assertEqual([window.used_percent for window in windows], [63])
        self.assertTrue(windows[0].resets_in)

    def test_returns_no_windows_when_usage_and_limits_are_absent(self):
        self.assertEqual(kimi_windows_from_payload({}, now_epoch=0), [])

    def test_ignores_non_numeric_limit_or_used_fields(self):
        windows = kimi_windows_from_payload(
            {"usage": {"limit": "not-a-number", "used": "63"}},
            now_epoch=0,
        )
        self.assertEqual(windows, [])


class ClaudePayloadTests(unittest.TestCase):
    def test_converts_provider_usage_payload_to_session_and_weekly_windows(self):
        windows = claude_windows_from_payload(
            {
                "five_hour": {
                    "utilization": 42,
                    "resets_at": "2026-07-21T22:18:00Z",
                },
                "seven_day": {
                    "utilization": 61,
                    "resets_at": "2026-07-25T01:59:00Z",
                },
            },
            now_epoch=1_784_700_000,
        )

        self.assertEqual([window.label for window in windows], ["5-hour", "weekly"])
        self.assertEqual([window.used_percent for window in windows], [42, 61])
        self.assertEqual([window.source for window in windows], ["claude_oauth", "claude_oauth"])
        self.assertTrue(windows[0].resets_in)
        self.assertTrue(windows[1].resets_in)

    def test_emits_all_six_advertised_claude_buckets_from_full_payload(self):
        """Anthropic exposes six labelled quota buckets; the dashboard must
        surface each as its own row so users can see, for example, Opus vs
        Sonnet weekly usage separately."""
        payload = {
            "five_hour": {"utilization": 12, "resets_at": "2026-07-23T14:10:00Z"},
            "seven_day": {"utilization": 64, "resets_at": "2026-07-25T04:00:00Z"},
            "seven_day_opus": {"utilization": 80, "resets_at": "2026-07-25T04:00:00Z"},
            "seven_day_sonnet": {"utilization": 30, "resets_at": "2026-07-25T04:00:00Z"},
            "seven_day_oauth_apps": {"utilization": 5, "resets_at": "2026-07-25T04:00:00Z"},
            "extra_usage": {
                "utilization": 24.6,
                "resets_at": "2026-08-01T00:00:00Z",
                "used_dollars": 1.23,
                "limit_dollars": 5.00,
            },
            # Internal codename buckets must be ignored, not surfaced.
            "seven_day_cowork": {"utilization": 40, "resets_at": "2026-07-25T04:00:00Z"},
            "tangelo": {"utilization": 99, "resets_at": "2026-07-25T04:00:00Z"},
        }

        windows = claude_windows_from_payload(payload, now_epoch=1_784_700_000)

        self.assertEqual(
            [window.label for window in windows],
            ["5-hour", "weekly", "weekly-opus", "weekly-sonnet", "weekly-oauth", "extra-usage"],
        )
        self.assertEqual(
            [window.used_percent for window in windows],
            [12, 64, 80, 30, 5, 25],
        )
        extra = windows[-1]
        self.assertEqual(extra.used_dollars, 1.23)
        self.assertEqual(extra.limit_dollars, 5.0)

    def test_extra_usage_prefers_dollars_when_present_and_falls_back_to_percent(self):
        """``extra_usage`` is the only paid bucket — when dollar figures are
        populated the renderer should prefer them. With only ``utilization`` set
        we must still emit the row so the percent-only fallback can render."""
        dollars_only = claude_windows_from_payload(
            {
                "extra_usage": {
                    "resets_at": "2026-08-01T00:00:00Z",
                    "used_dollars": 2.5,
                    "limit_dollars": 10.0,
                },
            },
            now_epoch=0,
        )
        self.assertEqual(len(dollars_only), 1)
        self.assertIsNone(dollars_only[0].used_percent)
        self.assertEqual(dollars_only[0].used_dollars, 2.5)
        self.assertEqual(dollars_only[0].limit_dollars, 10.0)

        percent_only = claude_windows_from_payload(
            {
                "extra_usage": {
                    "utilization": 24.6,
                    "resets_at": "2026-08-01T00:00:00Z",
                    "used_dollars": None,
                    "limit_dollars": None,
                },
            },
            now_epoch=0,
        )
        self.assertEqual(len(percent_only), 1)
        self.assertEqual(percent_only[0].used_percent, 25)
        self.assertIsNone(percent_only[0].used_dollars)
        self.assertIsNone(percent_only[0].limit_dollars)

    def test_extra_usage_decodes_credits_and_monthly_limit_with_decimal_places(self):
        """The real Anthropic ``extra_usage`` shape uses ``used_credits`` +
        ``monthly_limit`` + ``decimal_places`` rather than dollar-named
        fields. A user at 2092 credits of a 2000-credit monthly cap with
        ``decimal_places: 2`` should render as £20.92 used / £20.00 limit
        (and the bar still tracks utilization percent)."""
        windows = claude_windows_from_payload(
            {
                "extra_usage": {
                    "is_enabled": False,
                    "monthly_limit": 2000,
                    "used_credits": 2092.0,
                    "utilization": 100.0,
                    "currency": "GBP",
                    "decimal_places": 2,
                    "spend_limit_reached": True,
                    "user_disabled": False,
                    "daily": None,
                    "weekly": None,
                },
            },
            now_epoch=0,
        )
        self.assertEqual(len(windows), 1)
        row = windows[0]
        self.assertEqual(row.used_dollars, 20.92)
        self.assertEqual(row.limit_dollars, 20.00)
        self.assertEqual(row.used_percent, 100)

    def test_partially_populated_payload_only_includes_configured_buckets(self):
        """When Anthropic omits a bucket the dashboard skips it rather than
        emitting a row with ``None`` figures — that would corrupt the cache."""
        windows = claude_windows_from_payload(
            {
                "five_hour": {"utilization": 12, "resets_at": "2026-07-23T14:10:00Z"},
                # seven_day_opus intentionally absent.
                "seven_day_sonnet": {"utilization": 30, "resets_at": "2026-07-25T04:00:00Z"},
            },
            now_epoch=0,
        )
        self.assertEqual(
            [window.label for window in windows],
            ["5-hour", "weekly-sonnet"],
        )


class MiniMaxProviderTests(unittest.TestCase):
    def test_reads_subscription_key_from_plain_text_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "subscription.key"
            key_path.write_text("sk-cp-test-key\n", encoding="utf-8")
            self.assertEqual(load_minimax_subscription_key(key_path), "sk-cp-test-key")

    def test_rejects_empty_subscription_key_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "subscription.key"
            key_path.write_text("   \n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "empty"):
                load_minimax_subscription_key(key_path)

    def test_rejects_unexpectedly_large_subscription_key_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "subscription.key"
            key_path.write_text("x" * 1_000_001, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "too large"):
                load_minimax_subscription_key(key_path)

    def test_fetch_uses_bearer_header_and_token_plan_path(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"base_resp": {"status_code": 0}, "data": {"model_remains": []}})

        payload = fetch_minimax_usage_payload("sk-cp-test-key", opener=opener)

        self.assertEqual(payload, {"base_resp": {"status_code": 0}, "data": {"model_remains": []}})
        request, _timeout = requests[0]
        self.assertEqual(
            request.full_url,
            "https://api.minimax.io/v1/token_plan/remains",
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-cp-test-key")
        self.assertNotIn("sk-cp-test-key", request.full_url)
        self.assertEqual(request.get_header("Mm-api-source"), "ration-dashboard")

    def test_collects_5hour_window_from_model_remains(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "subscription.key"
            key_path.write_text("sk-cp-test-key", encoding="utf-8")
            windows = collect_minimax_windows(
                key_path,
                fetcher=lambda _key: {
                    "base_resp": {"status_code": 0, "status_msg": "ok"},
                    "data": {
                        "model_remains": [
                            {
                                "model_name": "MiniMax-M2.7",
                                "current_interval_total_count": 300,
                                "current_interval_usage_count": 47,
                                "end_time": 3_600,
                            }
                        ]
                    },
                },
                now_epoch=0,
            )

        self.assertEqual([window.label for window in windows], ["5-hour"])
        self.assertEqual([window.used_percent for window in windows], [16])
        self.assertEqual([window.source for window in windows], ["minimax_oauth"])
        self.assertEqual(windows[0].resets_in, "1h 0m")


class MiniMaxPayloadTests(unittest.TestCase):
    def test_picks_chat_model_and_derives_percent_from_counts(self):
        windows = minimax_windows_from_payload(
            {
                "base_resp": {"status_code": 0},
                "data": {
                    "model_remains": [
                        {
                            "model_name": "MiniMax-M2.7",
                            "current_interval_total_count": 300,
                            "current_interval_usage_count": 75,
                            "end_time": 86_400,
                        },
                        {
                            "model_name": "image-01",
                            "current_interval_total_count": 100,
                            "current_interval_usage_count": 0,
                        },
                    ]
                },
            },
            now_epoch=0,
        )

        self.assertEqual([window.label for window in windows], ["5-hour"])
        self.assertEqual([window.used_percent for window in windows], [25])
        self.assertEqual(windows[0].resets_in, "1d 0h")

    def test_inverts_remaining_percent_when_counts_absent(self):
        windows = minimax_windows_from_payload(
            {
                "data": {
                    "model_remains": [
                        {
                            "model_name": "MiniMax-M3",
                            "usage_percent": 70,
                        }
                    ]
                }
            },
            now_epoch=0,
        )

        self.assertEqual([window.used_percent for window in windows], [30])

    def test_returns_empty_when_no_model_remains(self):
        self.assertEqual(minimax_windows_from_payload({"data": {}}, now_epoch=0), [])

    def test_handles_top_level_payload_without_data_wrapper(self):
        windows = minimax_windows_from_payload(
            {
                "model_remains": [
                    {
                        "model_name": "MiniMax-M2.5",
                        "current_interval_total_count": 100,
                        "current_interval_usage_count": 33,
                        "end_time": 3_600,
                    }
                ]
            },
            now_epoch=0,
        )

        self.assertEqual([window.used_percent for window in windows], [33])
        self.assertEqual(windows[0].resets_in, "1h 0m")


class GeminiProviderTests(unittest.TestCase):
    def test_fetch_uses_post_and_bearer_header_without_token_in_url(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"buckets": []})

        payload = fetch_gemini_usage_payload(
            "private-gemini-token", opener=opener
        )

        self.assertEqual(payload, {"buckets": []})
        self.assertEqual(len(requests), 1)
        request, timeout = requests[0]
        self.assertEqual(
            request.full_url,
            "https://cloudcode-pa.googleapis.com/"
            "v1internal:retrieveUserQuota",
        )
        self.assertNotIn("private-gemini-token", request.full_url)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.get_header("Authorization"),
            "Bearer private-gemini-token",
        )
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.data, b"{}")
        self.assertEqual(timeout, 15)

    def test_refreshes_expired_gemini_access_token_and_persists_rotated_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            credentials = Path(directory) / "oauth_creds.json"
            past = (datetime.now(timezone.utc).timestamp() - 100) * 1000
            credentials.write_text(
                json.dumps(
                    {
                        "access_token": "stale-gemini-token",
                        "refresh_token": "valid-refresh-token",
                        "expiry_date": past,
                    }
                ),
                encoding="utf-8",
            )
            requests = []

            def opener(request, timeout):
                requests.append(request)
                return _Response(
                    {
                        "access_token": "fresh-gemini-token",
                        "expires_in": 3600,
                    }
                )

            token = load_gemini_oauth_token(credentials, opener=opener)

            self.assertEqual(token, "fresh-gemini-token")
            self.assertEqual(len(requests), 1)
            request = requests[0]
            self.assertEqual(request.full_url, "https://oauth2.googleapis.com/token")
            body = dict(
                pair.split("=", 1) for pair in request.data.decode("utf-8").split("&")
            )
            self.assertEqual(body["grant_type"], "refresh_token")
            self.assertEqual(body["refresh_token"], "valid-refresh-token")
            self.assertTrue(body["client_id"])
            persisted = json.loads(credentials.read_text(encoding="utf-8"))
            self.assertEqual(persisted["access_token"], "fresh-gemini-token")
            self.assertGreater(
                persisted["expiry_date"], datetime.now(timezone.utc).timestamp() * 1000
            )

    def test_falls_back_to_antigravity_cli_credentials_path(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_path = Path(directory) / "missing.json"
            antigravity_path = Path(directory) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            antigravity_path.parent.mkdir(parents=True)
            antigravity_path.write_text(
                json.dumps({"token": {"access_token": "antigravity-cli-token"}}),
                encoding="utf-8",
            )
            import unittest.mock
            with unittest.mock.patch.object(Path, "home", return_value=Path(directory)):
                self.assertEqual(load_gemini_oauth_token(missing_path), "antigravity-cli-token")

    def test_falls_back_to_os_keyring_when_file_tokens_are_missing_or_expired(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_path = Path(directory) / "missing.json"
            stale_path = Path(directory) / ".gemini" / "oauth_creds.json"
            stale_path.parent.mkdir(parents=True)
            past = (datetime.now(timezone.utc).timestamp() - 3600) * 1000
            stale_path.write_text(
                json.dumps(
                    {
                        "access_token": "expired-token",
                        "refresh_token": "stale-rt",
                        "expiry_date": past,
                    }
                ),
                encoding="utf-8",
            )
            future = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp() + 3600, tz=timezone.utc
            ).isoformat()
            opener_calls = []

            def opener(request, timeout):
                opener_calls.append(request)
                raise AssertionError("should not hit network when keyring token is fresh")

            import unittest.mock
            with unittest.mock.patch.object(Path, "home", return_value=Path(directory)):
                token = load_gemini_oauth_token(
                    missing_path,
                    opener=opener,
                    keyring_loader=lambda: {
                        "token": {"access_token": "fresh-keyring-token", "expiry": future}
                    },
                )
            self.assertEqual(token, "fresh-keyring-token")
            self.assertEqual(opener_calls, [])

    def test_fetch_resolves_project_via_load_code_assist_on_403(self):
        requests = []

        def opener(request, timeout):
            requests.append(request)
            if request.full_url.endswith("retrieveUserQuota") and request.data == b"{}":
                raise HTTPError(
                    request.full_url,
                    403,
                    "Forbidden",
                    {},
                    BytesIO(b'{"error":{"code":403}}'),
                )
            if request.full_url.endswith("loadCodeAssist"):
                return _Response({"cloudaicompanionProject": "aicode-consumers"})
            if request.full_url.endswith("retrieveUserQuotaSummary"):
                return _Response(
                    {
                        "groups": [
                            {
                                "displayName": "Gemini Models",
                                "buckets": [
                                    {
                                        "bucketId": "gemini-weekly",
                                        "window": "weekly",
                                        "remainingFraction": 0.6,
                                        "resetTime": "2026-12-13T12:00:00Z",
                                    },
                                    {
                                        "bucketId": "gemini-5h",
                                        "window": "5h",
                                        "remainingFraction": 0.9,
                                        "resetTime": "2026-12-10T09:00:00Z",
                                    },
                                ],
                            }
                        ]
                    }
                )
            return _Response({"buckets": [{"modelId": "gemini-3-flash", "remainingFraction": 0.8}]})

        payload = fetch_gemini_usage_payload("keyring-token", opener=opener)

        self.assertEqual(len(requests), 3)
        self.assertTrue(requests[1].full_url.endswith("loadCodeAssist"))
        self.assertTrue(requests[2].full_url.endswith("retrieveUserQuotaSummary"))
        self.assertEqual(json.loads(requests[2].data.decode("utf-8")), {"project": "aicode-consumers"})
        self.assertEqual(requests[2].get_header("User-agent"), "antigravity/hub/2.38.0")
        self.assertEqual(payload["groups"][0]["displayName"], "Gemini Models")

    def test_parses_retrieve_user_quota_summary_groups_into_5h_and_weekly(self):
        now = datetime(2026, 12, 10, 6, 30, tzinfo=timezone.utc).timestamp()
        windows = gemini_windows_from_payload(
            {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {
                                "bucketId": "gemini-weekly",
                                "displayName": "Weekly Limit Remaining",
                                "window": "weekly",
                                "resetTime": "2026-12-13T18:30:00Z",
                                "remainingFraction": 0.58,
                            },
                            {
                                "bucketId": "gemini-5h",
                                "displayName": "Five Hour Limit Remaining",
                                "window": "5h",
                                "resetTime": "2026-12-10T09:00:00Z",
                                "remainingFraction": 0.89,
                            },
                        ],
                    },
                    {
                        "displayName": "Claude and GPT models",
                        "buckets": [
                            {
                                "bucketId": "3p-weekly",
                                "window": "weekly",
                                "remainingFraction": 1.0,
                            },
                        ],
                    },
                ]
            },
            now_epoch=now,
        )
        rows = {w.label: w for w in windows}
        self.assertEqual(rows["5-hour"].used_percent, 11)
        self.assertEqual(rows["5-hour"].resets_in, "2h 30m")
        self.assertAlmostEqual(rows["5-hour"].elapsed_percent, 50.0, places=1)
        self.assertEqual(rows["weekly"].used_percent, 42)
        self.assertEqual(rows["weekly"].resets_in, "3d 12h")
        self.assertAlmostEqual(rows["weekly"].elapsed_percent, 50.0, places=1)
        self.assertEqual(rows["3p-weekly"].used_percent, 0)



class GeminiPayloadTests(unittest.TestCase):
    def test_parses_retrieve_user_quota_model_buckets(self):
        windows = gemini_windows_from_payload(
            {
                "buckets": [
                    {
                        "modelId": "gemini-2.5-pro",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.72,
                        "resetTime": "2026-07-30T00:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-flash",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.9,
                        "resetTime": "2026-07-30T00:00:00Z",
                    },
                ]
            },
            now_epoch=datetime(2026, 7, 29, 16, 0, tzinfo=timezone.utc).timestamp(),
        )

        rows = {window.label: window for window in windows}
        self.assertEqual(rows["pro"].used_percent, 28)
        self.assertEqual(rows["daily"].used_percent, 28)
        self.assertEqual(rows["flash"].used_percent, 10)
        self.assertEqual(rows["pro"].resets_in, "8h 0m")
        self.assertTrue(all(row.source == "gemini_oauth" for row in windows))

    def test_emits_daily_window_for_non_pro_antigravity_model_buckets(self):
        windows = gemini_windows_from_payload(
            {
                "buckets": [
                    {
                        "modelId": "claude-opus-5-5-high",
                        "remainingFraction": 1,
                        "resetTime": "2026-12-10T09:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-flash",
                        "remainingFraction": 1,
                        "resetTime": "2026-12-10T09:00:00Z",
                    },
                    {
                        "modelId": "gemini-4-hydrogen-sonar",
                        "remainingFraction": 0.65,
                        "resetTime": "2026-12-10T09:00:00Z",
                    },
                ]
            },
            now_epoch=datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc).timestamp(),
        )
        rows = {window.label: window for window in windows}
        self.assertIn("daily", rows)
        self.assertEqual(rows["daily"].used_percent, 35)
        self.assertEqual(rows["daily"].resets_in, "5h 0m")
        self.assertEqual(rows["daily"].source, "gemini_oauth")

    def test_parses_dict_buckets(self):
        windows = gemini_windows_from_payload(
            {
                "five_hour": {"utilization": 20, "resets_in": "1h 30m"},
                "weekly": {"used": 40, "total": 100, "resets_in": "5d"},
            },
            now_epoch=0,
        )
        self.assertEqual([w.label for w in windows], ["5-hour", "weekly"])
        self.assertEqual([w.used_percent for w in windows], [20, 40])

    def test_parses_array_buckets(self):
        windows = gemini_windows_from_payload(
            {
                "buckets": [
                    {"window": "5h", "used_percent": 15, "resets_in": "3h"},
                    {"window": "7d", "used_percent": 60, "resets_in": "2d"},
                ]
            },
            now_epoch=0,
        )
        self.assertEqual([w.label for w in windows], ["5-hour", "weekly"])
        self.assertEqual([w.used_percent for w in windows], [15, 60])


class ProviderTimingTests(unittest.TestCase):
    def test_claude_uses_known_periods_but_not_an_assumed_billing_month(self):
        windows = claude_windows_from_payload(
            {
                "five_hour": {
                    "utilization": 20, "resets_at": "1970-01-01T02:30:00Z",
                },
                **{
                    key: {"utilization": 20, "resets_at": "1970-01-04T12:00:00Z"}
                    for key in (
                        "seven_day", "seven_day_opus", "seven_day_sonnet",
                        "seven_day_oauth_apps",
                    )
                },
                "extra_usage": {
                    "utilization": 20, "resets_at": "1970-02-01T00:00:00Z",
                },
            },
            now_epoch=0,
        )
        self.assertEqual([row.elapsed_percent for row in windows[:-1]], [50.0] * 5)
        self.assertIsNone(windows[-1].elapsed_percent)

    def test_elapsed_progress_clamps_at_both_period_boundaries(self):
        for now, expected in ((-1, 0), (0, 0), (9_000, 50), (18_000, 100), (18_001, 100)):
            with self.subTest(now=now):
                row = claude_windows_from_payload(
                    {"five_hour": {"utilization": 20, "resets_at": "1970-01-01T05:00:00Z"}},
                    now_epoch=now,
                )[0]
                self.assertEqual(row.elapsed_percent, expected)

    def test_codex_prefers_positive_duration_and_otherwise_uses_weekly_convention(self):
        for duration in (18_000, None, 0, -1, "18000", float("nan"), float("inf"), True, {}):
            with self.subTest(duration=duration):
                row = codex_windows_from_payload(
                    {"rate_limit": {"primary_window": {
                        "used_percent": 20,
                        "reset_at": 1_009_000,
                        "limit_window_seconds": duration,
                    }}},
                    now_epoch=1_000_000,
                )[0]
                expected_duration = 18_000 if duration == 18_000 else 604_800
                self.assertAlmostEqual(
                    row.elapsed_percent, (1 - 9_000 / expected_duration) * 100
                )

    def test_missing_or_malformed_reset_timestamps_remain_unknown(self):
        for reset in (None, "", "not-a-date", {}, True, float("nan"), float("inf"), 10 ** 400):
            with self.subTest(reset=reset):
                claude = claude_windows_from_payload(
                    {"five_hour": {"utilization": 20, "resets_at": reset}}, now_epoch=0
                )[0]
                codex = codex_windows_from_payload(
                    {"rate_limit": {"primary_window": {"used_percent": 20, "reset_at": reset}}},
                    now_epoch=0,
                )[0]
                self.assertIsNone(claude.elapsed_percent)
                self.assertIsNone(codex.elapsed_percent)
                self.assertIsNone(claude.resets_in)
                self.assertIsNone(codex.resets_in)

    def test_kimi_uses_five_hour_and_weekly_periods(self):
        windows = kimi_windows_from_payload(
            {
                "limits": [{
                    "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                    "detail": {
                        "limit": "100", "remaining": "80",
                        "resetTime": "1970-01-01T02:30:00Z",
                    },
                }],
                "usage": {
                    "limit": "100", "used": "20", "resetTime": "1970-01-04T12:00:00Z",
                },
            },
            now_epoch=0,
        )
        self.assertEqual([row.elapsed_percent for row in windows], [50.0, 50.0])
        missing = kimi_windows_from_payload(
            {"usage": {"limit": "100", "used": "20"}}, now_epoch=0
        )[0]
        self.assertIsNone(missing.elapsed_percent)

    def test_minimax_prefers_actual_duration_in_seconds_milliseconds_or_iso(self):
        start = 1_800_000_000
        end = start + 28_800
        for first, last in (
            (start, end),
            (start * 1_000, end * 1_000),
            (
                datetime.fromtimestamp(start, timezone.utc).isoformat(),
                datetime.fromtimestamp(end, timezone.utc).isoformat(),
            ),
        ):
            with self.subTest(start=first):
                row = minimax_windows_from_payload(
                    {"model_remains": [{
                        "model_name": "MiniMax-M3", "usage_percent": 80,
                        "start_time": first, "end_time": last,
                    }]},
                    now_epoch=start + 7_200,
                )[0]
                self.assertEqual(row.elapsed_percent, 25)
                self.assertEqual(row.resets_in, "6h 0m")

    def test_minimax_uses_five_hour_fallback_only_with_a_valid_reset(self):
        for start in (None, "invalid", float("nan"), float("inf"), 1_009_000, 1_010_000):
            with self.subTest(start=start):
                row = minimax_windows_from_payload(
                    {"model_remains": [{
                        "model_name": "MiniMax-M3", "usage_percent": 80,
                        "start_time": start, "end_time": 1_009_000,
                    }]},
                    now_epoch=1_000_000,
                )[0]
                self.assertEqual(row.elapsed_percent, 50)
        for end in (None, "invalid", float("nan"), float("inf"), {}):
            with self.subTest(end=end):
                row = minimax_windows_from_payload(
                    {"model_remains": [{
                        "model_name": "MiniMax-M3", "usage_percent": 80, "end_time": end,
                    }]},
                    now_epoch=1_000_000,
                )[0]
                self.assertIsNone(row.elapsed_percent)
                self.assertIsNone(row.resets_in)

    def test_gemini_known_periods_need_timestamps_not_human_countdowns(self):
        windows = gemini_windows_from_payload(
            {
                "five_hour": {"used_percent": 20, "reset_at": 1_009_000},
                "weekly": {"used_percent": 20, "reset_at": 1_302_400},
                "daily": {"used_percent": 20, "reset_at": 1_043_200},
                "pro": {"used_percent": 20, "reset_at": 1_043_200},
                "flash": {"used_percent": 20, "reset_at": 1_043_200},
            },
            now_epoch=1_000_000,
        )
        self.assertEqual(
            [row.elapsed_percent for row in windows], [50, 50, 50, None, None]
        )
        for label in ("daily", "24-hour", "5-hour", "weekly"):
            with self.subTest(label=label):
                rows = gemini_windows_from_payload(
                    {"buckets": [{"label": label, "used_percent": 20, "resets_in": "2h"}]},
                    now_epoch=0,
                )
                self.assertTrue(rows)
                self.assertTrue(all(row.elapsed_percent is None for row in rows))
                self.assertTrue(all(row.resets_in == "2h" for row in rows))

    def test_gemini_model_aliases_do_not_invent_a_daily_period(self):
        for model in ("gemini-2.5-pro", "gemini-2.5-flash"):
            with self.subTest(model=model):
                rows = gemini_windows_from_payload(
                    {"buckets": [{
                        "modelId": model, "used_percent": 20, "reset_at": 1_043_200,
                    }]},
                    now_epoch=1_000_000,
                )
                self.assertTrue(all(row.elapsed_percent is None for row in rows))
        for label in ("daily", "24-hour"):
            with self.subTest(label=label):
                rows = gemini_windows_from_payload(
                    {"buckets": [{
                        "label": label, "used_percent": 20, "reset_at": 1_043_200,
                    }]},
                    now_epoch=1_000_000,
                )
                self.assertTrue(all(row.elapsed_percent == 50 for row in rows))
        rows = gemini_windows_from_payload(
            {"buckets": [{
                "modelId": "gemini-2.5-pro", "window": "daily",
                "used_percent": 20, "reset_at": 1_043_200,
            }]},
            now_epoch=1_000_000,
        )
        self.assertTrue(all(row.elapsed_percent == 50 for row in rows))


class GrokProviderTests(unittest.TestCase):
    def test_reads_nested_oidc_token_without_rewriting_when_fresh(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_path = Path(directory) / "auth.json"
            future = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp() + 3600, tz=timezone.utc
            ).isoformat().replace("+00:00", "Z")
            auth_path.write_text(
                json.dumps(
                    {
                        "https://auth.x.ai::client-123": {
                            "key": "fresh-grok-jwt",
                            "refresh_token": "rt-1",
                            "expires_at": future,
                            "oidc_issuer": "https://auth.x.ai",
                            "oidc_client_id": "client-123",
                        }
                    }
                ),
                encoding="utf-8",
            )
            token = load_grok_oauth_token(auth_path)
            self.assertEqual(token, "fresh-grok-jwt")

    def test_refreshes_expired_grok_oidc_token_and_persists_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            auth_path = Path(directory) / "auth.json"
            past = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp() - 300, tz=timezone.utc
            ).isoformat().replace("+00:00", "Z")
            auth_path.write_text(
                json.dumps(
                    {
                        "https://auth.x.ai::client-123": {
                            "key": "expired-grok-jwt",
                            "refresh_token": "old-rt",
                            "expires_at": past,
                            "oidc_issuer": "https://auth.x.ai",
                            "oidc_client_id": "client-123",
                        }
                    }
                ),
                encoding="utf-8",
            )
            requests = []

            def opener(request, timeout):
                requests.append(request)
                return _Response(
                    {
                        "access_token": "new-grok-jwt",
                        "refresh_token": "new-rt",
                        "expires_in": 3600,
                    }
                )

            token = load_grok_oauth_token(auth_path, opener=opener)
            self.assertEqual(token, "new-grok-jwt")
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0].full_url, "https://auth.x.ai/oauth2/token")
            persisted = json.loads(auth_path.read_text(encoding="utf-8"))
            entry = persisted["https://auth.x.ai::client-123"]
            self.assertEqual(entry["key"], "new-grok-jwt")
            self.assertEqual(entry["refresh_token"], "new-rt")

    def test_fetch_uses_bearer_header_and_credits_endpoint(self):
        requests = []

        def opener(request, timeout):
            requests.append((request, timeout))
            return _Response({"config": {"creditUsagePercent": 6.0}})

        payload = fetch_grok_usage_payload("secret-grok-token", opener=opener)
        self.assertEqual(payload["config"]["creditUsagePercent"], 6.0)
        request, timeout = requests[0]
        self.assertEqual(
            request.full_url, "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-grok-token")
        self.assertNotIn("secret-grok-token", request.full_url)
        self.assertEqual(timeout, 15)

    def test_parses_weekly_credits_and_per_product_breakouts(self):
        now = datetime(2026, 12, 10, 9, 10, 23, tzinfo=timezone.utc).timestamp()
        windows = grok_windows_from_payload(
            {
                "config": {
                    "currentPeriod": {
                        "type": "USAGE_PERIOD_TYPE_WEEKLY",
                        "start": "2026-12-06T21:10:23+00:00",
                        "end": "2026-12-13T21:10:23+00:00",
                    },
                    "creditUsagePercent": 6.4,
                    "productUsage": [
                        {"product": "GrokBuild", "usagePercent": 1.0},
                        {"product": "GrokChat", "usagePercent": 2.0},
                    ],
                }
            },
            now_epoch=now,
        )
        rows = {w.label: w for w in windows}
        self.assertEqual(rows["weekly"].provider, "Grok")
        self.assertEqual(rows["weekly"].used_percent, 6)
        self.assertEqual(rows["weekly"].resets_in, "3d 12h")
        self.assertAlmostEqual(rows["weekly"].elapsed_percent, 50.0, places=1)
        self.assertEqual(rows["weekly"].source, "grok_oauth")
        self.assertEqual(rows["grok-build"].used_percent, 1)
        self.assertEqual(rows["grok-chat"].used_percent, 2)


class GrokBotProviderTests(unittest.TestCase):
    @staticmethod
    def _blob_name(key: str) -> str:
        return base64.b32encode(key.encode("utf-8")).decode("ascii").rstrip("=").lower() + ".blob"

    def test_loads_active_account_weekly_usage_blob_and_normalizes_window(self):
        with tempfile.TemporaryDirectory() as directory:
            persist = Path(directory) / "sand-client-persistence"
            persist.mkdir()
            (persist / self._blob_name("sand.client.slice.client-meta.account-slot")).write_text(
                json.dumps({"schemaVersion": 1, "value": "github|user_active"}),
                encoding="utf-8",
            )
            reset_ms = int(datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
            (
                persist
                / self._blob_name(
                    "sand.client.slice.account.github%7Cuser_active.weekly-usage.cache"
                )
            ).write_text(
                json.dumps(
                    {
                        "schemaVersion": 3,
                        "value": {
                            "kind": "present",
                            "reading": {
                                "usage": {
                                    "percentUsed": 32.4,
                                    "nextResetMs": reset_ms,
                                }
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            (
                persist
                / self._blob_name(
                    "sand.client.slice.account.github%7Cuser_other.weekly-usage.cache"
                )
            ).write_text(
                json.dumps(
                    {
                        "schemaVersion": 3,
                        "value": {
                            "kind": "present",
                            "reading": {"usage": {"percentUsed": 99.0, "nextResetMs": reset_ms}},
                        },
                    }
                ),
                encoding="utf-8",
            )

            now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc).timestamp()
            windows = collect_grokbot_windows(persist, now_epoch=now)

        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].provider, "GrokBot")
        self.assertEqual(windows[0].label, "weekly")
        self.assertEqual(windows[0].used_percent, 32)
        self.assertEqual(windows[0].resets_in, "3d 12h")
        self.assertAlmostEqual(windows[0].elapsed_percent, 50.0, places=1)
        self.assertEqual(windows[0].source, "grokbot_cache")

    def test_ignores_cache_from_expired_weekly_period(self):
        past_ms = int(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        now = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc).timestamp()
        windows = grokbot_windows_from_payload(
            {
                "value": {
                    "kind": "present",
                    "reading": {"usage": {"percentUsed": 88.0, "nextResetMs": past_ms}},
                }
            },
            now_epoch=now,
        )
        self.assertEqual(windows, [])


if __name__ == "__main__":
    unittest.main()
