import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from ration_dashboard.__main__ import collect_windows
from ration_dashboard.render import QuotaWindow


class CliSourceTests(unittest.TestCase):
    def test_combines_fixture_rows_with_opt_in_claude_and_codex_adapters(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture_path = Path(directory) / "quota.json"
            fixture_path.write_text(
                json.dumps(
                    {
                        "refreshed_at": "fixture time",
                        "windows": [
                            {
                                "provider": "Kimi",
                                "label": "weekly",
                                "used_percent": 38,
                                "resets_in": "3d 23h",
                                "source": "fixture",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            claude = [QuotaWindow("Claude", "weekly", 58, "1d 2h", "claude_oauth")]
            codex = [QuotaWindow("Codex", "weekly", 18, "2d 6h", "codex_oauth")]
            windows = collect_windows(
                fixture_paths=[fixture_path],
                claude_credentials=Path("/unused/claude.json"),
                claude_collector=lambda path: claude,
                codex_credentials=Path("/unused/codex.json"),
                codex_collector=lambda path: codex,
            )

        self.assertEqual([window.provider for window in windows], ["Kimi", "Claude", "Codex"])

    def test_one_provider_failure_does_not_hide_other_provider_rows(self):
        windows = collect_windows(
            fixture_paths=[],
            claude_credentials=Path("/missing/claude.json"),
            claude_collector=lambda _path: (_ for _ in ()).throw(OSError("not found")),
            codex_credentials=Path("/unused/codex.json"),
            codex_collector=lambda _path: [
                QuotaWindow("Codex", "weekly", 35, "2d 1h", "codex_oauth")
            ],
        )

        self.assertEqual([window.provider for window in windows], ["Claude", "Codex"])
        self.assertIsNone(windows[0].used_percent)
        self.assertEqual(windows[0].source, "unavailable")

    def test_combines_fixture_rows_with_opt_in_kimi_adapter(self):
        kimi = [
            QuotaWindow("Kimi", "5-hour", 0, "1h 30m", "kimi_oauth"),
            QuotaWindow("Kimi", "weekly", 63, "4h 30m", "kimi_oauth"),
        ]
        windows = collect_windows(
            fixture_paths=[],
            kimi_credentials=Path("/unused/kimi-code.json"),
            kimi_collector=lambda path: kimi,
        )

        self.assertEqual([window.provider for window in windows], ["Kimi", "Kimi"])
        self.assertEqual([window.label for window in windows], ["5-hour", "weekly"])

    def test_combines_rows_with_opt_in_gemini_adapter(self):
        gemini = [
            QuotaWindow("Gemini", "daily", 28, "8h 15m", "gemini_oauth"),
        ]
        windows = collect_windows(
            fixture_paths=[],
            gemini_credentials=Path("/unused/gemini.json"),
            gemini_collector=lambda path: gemini,
        )

        self.assertEqual(
            [(window.provider, window.label, window.source) for window in windows],
            [("Gemini", "daily", "gemini_oauth")],
        )

    def test_combines_rows_with_opt_in_grok_and_grokbot_adapters(self):
        grok = [QuotaWindow("Grok", "weekly", 6, "3d 15h", "grok_oauth")]
        grokbot = [QuotaWindow("GrokBot", "weekly", 32, "4d 22h", "grokbot_cache")]
        windows = collect_windows(
            fixture_paths=[],
            grok_credentials=Path("/unused/grok.json"),
            grok_collector=lambda path: grok,
            grokbot_cache=Path("/unused/grokbot"),
            grokbot_collector=lambda path: grokbot,
        )

        self.assertEqual(
            [(window.provider, window.label, window.used_percent, window.source) for window in windows],
            [
                ("Grok", "weekly", 6, "grok_oauth"),
                ("GrokBot", "weekly", 32, "grokbot_cache"),
            ],
        )

    def test_kimi_adapter_failure_renders_unavailable_without_hiding_others(self):
        windows = collect_windows(
            fixture_paths=[],
            codex_credentials=Path("/unused/codex.json"),
            codex_collector=lambda _path: [
                QuotaWindow("Codex", "weekly", 35, "2d 1h", "codex_oauth")
            ],
            kimi_credentials=Path("/missing/kimi-code.json"),
            kimi_collector=lambda _path: (_ for _ in ()).throw(OSError("not found")),
        )

        self.assertEqual([window.provider for window in windows], ["Codex", "Kimi"])
        self.assertIsNone(windows[-1].used_percent)
        self.assertEqual(windows[-1].source, "unavailable")


class CliTests(unittest.TestCase):
    def test_once_renders_fixture_without_terminal_escape_codes(self):
        fixture = {
            "refreshed_at": "20:42:16",
            "windows": [
                {
                    "provider": "Claude",
                    "label": "weekly",
                    "used_percent": 58,
                    "resets_in": "Fri 01:59",
                    "source": "fixture",
                },
                {
                    "provider": "Codex",
                    "label": "session",
                    "used_percent": 18,
                    "resets_in": "1h 06m",
                    "source": "fixture",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            fixture_path = Path(directory) / "quota.json"
            fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ration_dashboard",
                    "--once",
                    "--fixture",
                    str(fixture_path),
                    "--cache",
                    str(Path(directory) / "cache.json"),
                    "--no-colour",
                ],
                cwd=Path(__file__).parents[1],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\x1b[", result.stdout)
        self.assertIn("Claude", result.stdout)
        self.assertIn("Codex", result.stdout)
    def test_cache_keeps_last_known_good_frame_when_source_disappears(self):
        with tempfile.TemporaryDirectory() as directory:
            directory_path = Path(directory)
            fixture_path = directory_path / "quota.json"
            cache_path = directory_path / "cache.json"
            fixture_path.write_text(
                json.dumps(
                    {
                        "windows": [
                            {
                                "provider": "Kimi",
                                "label": "weekly",
                                "used_percent": 38,
                                "resets_in": "3d 23h",
                                "source": "fixture",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            first = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ration_dashboard",
                    "--fixture",
                    str(fixture_path),
                    "--cache",
                    str(cache_path),
                    "--once",
                    "--no-colour",
                ],
                cwd=Path(__file__).parents[1],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue(cache_path.exists())
            fallback = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ration_dashboard",
                    "--fixture",
                    str(directory_path / "missing.json"),
                    "--cache",
                    str(cache_path),
                    "--once",
                    "--no-colour",
                ],
                cwd=Path(__file__).parents[1],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertIn("Kimi", fallback.stdout)
        self.assertIn("(stale)", fallback.stdout)

    def test_watch_redraws_in_place_without_scrolling(self):
        fixture = {
            "refreshed_at": "20:42:16",
            "windows": [
                {
                    "provider": "Claude",
                    "label": "weekly",
                    "used_percent": 58,
                    "resets_in": "Fri 01:59",
                    "source": "fixture",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            fixture_path = Path(directory) / "quota.json"
            fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ration_dashboard",
                    "--fixture",
                    str(fixture_path),
                    "--cache",
                    str(Path(directory) / "cache.json"),
                    "--watch",
                    "--iterations",
                    "2",
                    "--refresh-seconds",
                    "0",
                    "--no-colour",
                ],
                cwd=Path(__file__).parents[1],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("\x1b[H\x1b[2J"), 2)
        self.assertNotIn("\n\n\n\n", result.stdout)

    def test_degraded_frame_retries_on_escalating_schedule(self):
        """A degraded frame (an unpopulated manual window renders 'unknown', so
        every row is degraded and no cache exists yet) must re-attempt within the
        tick on the escalating 1s/5s schedule — three draws total — rather than
        sitting on screen for the whole refresh interval.

        A single --watch iteration isolates the in-tick escalation from the
        inter-tick interval sleep. Three clear-screen sequences prove all three
        attempts drew; the wall-clock window proves the 1s and 5s waits happened
        while a huge --refresh-seconds was never slept.
        """
        config = {
            "refresh_minutes": 999,
            "providers": [
                {
                    "id": "manual-unset",
                    "display_name": "Manual",
                    "adapter": "manual",
                    "windows": ["5-hour"],
                    "manual_usage": {},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "providers.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            cache_path = Path(directory) / "cache.json"
            start = time.monotonic()
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ration_dashboard",
                    "--providers-config",
                    str(config_path),
                    "--cache",
                    str(cache_path),
                    "--watch",
                    "--iterations",
                    "1",
                    "--refresh-seconds",
                    "600",
                    "--no-colour",
                ],
                cwd=Path(__file__).parents[1],
                check=False,
                capture_output=True,
                text=True,
            )
            elapsed = time.monotonic() - start

        self.assertEqual(result.returncode, 0, result.stderr)
        # Three attempts within the single tick, each redrawing in place.
        self.assertEqual(result.stdout.count("\x1b[H\x1b[2J"), 3)
        self.assertIn("unknown", result.stdout)
        # The 1s + 5s escalation must have elapsed, but the 600s interval must
        # never have been slept (the single iteration ends before any of it).
        self.assertGreaterEqual(elapsed, 5.5)
        self.assertLess(elapsed, 60.0)


if __name__ == "__main__":
    unittest.main()
