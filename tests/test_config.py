import json
import tempfile
import unittest
from pathlib import Path

from ration_dashboard.__main__ import collect_configured_windows
from ration_dashboard.render import QuotaWindow
from ration_dashboard.config import DashboardConfig, ProviderConfig, configured_windows, load_dashboard_config


class DashboardConfigTests(unittest.TestCase):
    def test_loads_provider_display_metadata_and_refresh_frequency(self):
        payload = {
            "refresh_minutes": 7,
            "providers": [
                {
                    "id": "claude",
                    "display_name": "Anthropic Claude",
                    "adapter": "claude_oauth",
                    "usage_endpoint": "https://api.anthropic.com/api/oauth/usage",
                    "credential_path": "~/.claude/.credentials.json",
                    "windows": ["5-hour", "weekly"],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            config = load_dashboard_config(path)

        self.assertEqual(config.refresh_minutes, 7)
        self.assertEqual(config.providers[0].display_name, "Anthropic Claude")
        self.assertEqual(config.providers[0].adapter, "claude_oauth")
        self.assertEqual(config.providers[0].windows, ("5-hour", "weekly"))
        self.assertEqual(config.providers[0].credential_path, Path.home() / ".claude" / ".credentials.json")

    def test_builds_manual_daily_and_weekly_rows_from_provider_entry(self):
        payload = {
            "providers": [
                {
                    "id": "kimi",
                    "display_name": "Kimi K3",
                    "adapter": "manual",
                    "windows": ["5-hour", "weekly"],
                    "manual_usage": {
                        "5-hour": {"used_percent": 0, "resets_in": "4h 59m"},
                        "weekly": {"used_percent": 60, "resets_in": "2d 15h"},
                    },
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            windows = configured_windows(load_dashboard_config(path))

        self.assertEqual(
            [(window.provider, window.label, window.used_percent, window.resets_in) for window in windows],
            [("Kimi K3", "5-hour", 0, "4h 59m"), ("Kimi K3", "weekly", 60, "2d 15h")],
        )

    def test_rejects_invalid_manual_elapsed_percent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            for elapsed in (-0.1, 100.1, True, False, "50", float("nan"), float("inf"), -float("inf")):
                with self.subTest(elapsed=elapsed):
                    payload = {
                        "providers": [
                            {
                                "id": "manual",
                                "display_name": "Manual",
                                "adapter": "manual",
                                "windows": ["weekly"],
                                "manual_usage": {"weekly": {"elapsed_percent": elapsed}},
                            }
                        ]
                    }
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_dashboard_config(path)

    def test_collects_configured_oauth_adapter_with_configured_display_name(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="claude",
                    display_name="Anthropic Claude",
                    adapter="claude_oauth",
                    usage_endpoint="https://api.anthropic.com/api/oauth/usage",
                    credential_path=Path("/tmp/claude-credentials.json"),
                    group_id=None,
                    windows=("5-hour", "weekly"),
                    manual_usage={},
                ),
            ),
        )
        windows = collect_configured_windows(
            config,
            claude_collector=lambda _path: [
                QuotaWindow("Claude", "weekly", 60, "2d 15h", "claude_oauth")
            ],
        )

        self.assertEqual(
            [(row.provider, row.label, row.used_percent, row.resets_in) for row in windows],
            [
                ("Anthropic Claude", "5-hour", None, "source unavailable"),
                ("Anthropic Claude", "weekly", 60, "2d 15h"),
            ],
        )

    def test_codex_weekly_only_renders_only_the_configured_weekly_row(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="codex",
                    display_name="Codex",
                    adapter="codex_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/codex-credentials.json"),
                    group_id=None,
                    windows=("weekly",),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            codex_collector=lambda _path: [
                QuotaWindow("Codex", "weekly", 60, "2d 15h", "codex_oauth")
            ],
        )

        self.assertEqual(
            [(row.label, row.used_percent, row.resets_in, row.source) for row in windows],
            [("weekly", 60, "2d 15h", "codex_oauth")],
        )

    def test_codex_with_unavailable_adapter_marks_weekly_row_as_unavailable(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="codex",
                    display_name="Codex",
                    adapter="codex_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/codex-credentials.json"),
                    group_id=None,
                    windows=("weekly",),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            codex_collector=lambda _path: [],
        )

        self.assertEqual(
            [(row.label, row.used_percent, row.resets_in, row.source) for row in windows],
            [("weekly", None, "source unavailable", "unavailable")],
        )

    def test_kimi_adapter_renders_configured_5hour_and_weekly_rows(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="kimi",
                    display_name="Kimi",
                    adapter="kimi_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/kimi-code.json"),
                    group_id=None,
                    windows=("5-hour", "weekly"),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            kimi_collector=lambda _path: [
                QuotaWindow("Kimi", "5-hour", 0, "1h 30m", "kimi_oauth"),
                QuotaWindow("Kimi", "weekly", 63, "4h 30m", "kimi_oauth"),
            ],
        )

        self.assertEqual(
            [(row.label, row.used_percent, row.resets_in, row.source) for row in windows],
            [
                ("5-hour", 0, "1h 30m", "kimi_oauth"),
                ("weekly", 63, "4h 30m", "kimi_oauth"),
            ],
        )

    def test_kimi_with_unavailable_adapter_marks_rows_as_unavailable(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="kimi",
                    display_name="Kimi",
                    adapter="kimi_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/kimi-code.json"),
                    group_id=None,
                    windows=("5-hour", "weekly"),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            kimi_collector=lambda _path: [],
        )

        self.assertEqual(
            [(row.label, row.used_percent, row.resets_in, row.source) for row in windows],
            [
                ("5-hour", None, "source unavailable", "unavailable"),
                ("weekly", None, "source unavailable", "unavailable"),
            ],
        )

    def test_gemini_adapter_renders_configured_daily_row(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="gemini",
                    display_name="Gemini",
                    adapter="gemini_oauth",
                    usage_endpoint=(
                        "https://cloudcode-pa.googleapis.com/"
                        "v1internal:retrieveUserQuota"
                    ),
                    credential_path=Path("/tmp/gemini-credentials.json"),
                    group_id=None,
                    windows=("daily",),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            gemini_collector=lambda _path: [
                QuotaWindow("Gemini", "daily", 28, "8h 15m", "gemini_oauth")
            ],
        )

        self.assertEqual(
            [(row.provider, row.label, row.used_percent, row.source) for row in windows],
            [("Gemini", "daily", 28, "gemini_oauth")],
        )

    def test_grok_and_grokbot_adapters_render_configured_weekly_rows(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="grok",
                    display_name="Grok",
                    adapter="grok_oauth",
                    usage_endpoint="https://cli-chat-proxy.grok.com/v1/billing?format=credits",
                    credential_path=Path("/tmp/grok-auth.json"),
                    group_id=None,
                    windows=("weekly",),
                    manual_usage={},
                ),
                ProviderConfig(
                    id="grokbot",
                    display_name="GrokBot",
                    adapter="grokbot_cache",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/grokbot-cache"),
                    group_id=None,
                    windows=("weekly",),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            grok_collector=lambda _path: [
                QuotaWindow("Grok", "weekly", 6, "3d 15h", "grok_oauth", elapsed_percent=48.1)
            ],
            grokbot_collector=lambda _path: [
                QuotaWindow("GrokBot", "weekly", 32, "4d 22h", "grokbot_cache", elapsed_percent=29.4)
            ],
        )

        self.assertEqual(
            [(row.provider, row.label, row.used_percent, row.source) for row in windows],
            [
                ("Grok", "weekly", 6, "grok_oauth"),
                ("GrokBot", "weekly", 32, "grokbot_cache"),
            ],
        )

    def test_configured_adapter_isolates_failure_per_provider(self):
        """A 429 from one provider's adapter must NOT take other configured
        providers down with it. Each provider is tried independently; a
        failure on one fills its windows with explicit ``unavailable`` rows
        while the rest refresh normally."""
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="claude",
                    display_name="Claude",
                    adapter="claude_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/claude-credentials.json"),
                    group_id=None,
                    windows=("5-hour", "weekly"),
                    manual_usage={},
                ),
                ProviderConfig(
                    id="codex",
                    display_name="Codex",
                    adapter="codex_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/codex-credentials.json"),
                    group_id=None,
                    windows=("weekly",),
                    manual_usage={},
                ),
            ),
        )

        def raising_collector(_path):
            raise OSError("429 Too Many Requests")

        windows = collect_configured_windows(
            config,
            claude_collector=raising_collector,
            codex_collector=lambda _path: [
                QuotaWindow("Codex", "weekly", 60, "2d 15h", "codex_oauth")
            ],
        )

        # Claude failed → both windows marked unavailable, but Codex still
        # returned its weekly figure.
        self.assertEqual(
            [
                (row.provider, row.label, row.used_percent, row.source)
                for row in windows
            ],
            [
                ("Claude", "5-hour", None, "unavailable"),
                ("Claude", "weekly", None, "unavailable"),
                ("Codex", "weekly", 60, "codex_oauth"),
            ],
        )

    def test_partial_adapter_data_marks_only_missing_labels_as_unavailable(self):
        """When the adapter returns only some of the configured labels, the
        returned labels carry real data and the rest are marked unavailable
        — but the helper must NOT catch exceptions silently."""
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="claude",
                    display_name="Claude",
                    adapter="claude_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/claude-credentials.json"),
                    group_id=None,
                    windows=("5-hour", "weekly"),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            claude_collector=lambda _path: [
                QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth"),
            ],
        )

        self.assertEqual(
            [
                (row.provider, row.label, row.used_percent, row.source)
                for row in windows
            ],
            [
                ("Claude", "5-hour", 12, "claude_oauth"),
                ("Claude", "weekly", None, "unavailable"),
            ],
        )

    def test_configured_adapter_rows_forwards_dollar_fields(self):
        """Dollar figures from the adapter must reach the configured row —
        otherwise the paid-overage bucket silently degrades to a percent-
        only display even when the API supplied the actual spend.

        Regression guard: an earlier version of ``_configured_adapter_rows``
        constructed new ``QuotaWindow`` objects from a 3-field subset and
        dropped ``used_dollars`` / ``limit_dollars``.
        """
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig(
                    id="claude",
                    display_name="Claude",
                    adapter="claude_oauth",
                    usage_endpoint=None,
                    credential_path=Path("/tmp/claude-credentials.json"),
                    group_id=None,
                    windows=("extra-usage",),
                    manual_usage={},
                ),
            ),
        )

        windows = collect_configured_windows(
            config,
            claude_collector=lambda _path: [
                QuotaWindow(
                    "Claude",
                    "extra-usage",
                    used_percent=100,
                    resets_in=None,
                    source="claude_oauth",
                    used_dollars=20.92,
                    limit_dollars=20.0,
                ),
            ],
        )

        self.assertEqual(len(windows), 1)
        row = windows[0]
        self.assertEqual(row.used_dollars, 20.92)
        self.assertEqual(row.limit_dollars, 20.0)
        self.assertEqual(row.used_percent, 100)
        self.assertEqual(row.source, "claude_oauth")

    def test_keeps_configured_provider_order_across_manual_and_oauth_entries(self):
        config = DashboardConfig(
            refresh_minutes=5,
            providers=(
                ProviderConfig("claude", "Claude", "claude_oauth", None, Path("/missing"), None, ("weekly",), {}),
                ProviderConfig("kimi", "Kimi", "manual", None, None, None, ("weekly",), {"weekly": {"used_percent": 60, "resets_in": "2d 15h"}}),
            ),
        )

        windows = collect_configured_windows(
            config,
            claude_collector=lambda _path: [],
        )

        self.assertEqual([row.provider for row in windows], ["Claude", "Kimi"])

    def test_rejects_inline_oauth_secret_fields(self):
        payload = {
            "providers": [
                {
                    "id": "claude",
                    "display_name": "Claude",
                    "adapter": "claude_oauth",
                    "oauth_key": "must-not-be-stored-here",
                    "windows": ["5-hour", "weekly"],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inline OAuth"):
                load_dashboard_config(path)


if __name__ == "__main__":
    unittest.main()
