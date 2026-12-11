import tempfile
import unittest
import json
from pathlib import Path

from ration_dashboard.cache import load_cache, refresh_or_cache, save_cache
from ration_dashboard.render import QuotaWindow


class CacheTests(unittest.TestCase):
    def test_round_trip_preserves_quota_rows_and_timestamp_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            original = [QuotaWindow("Claude", "weekly", 58, "1d 2h", "claude_oauth", elapsed_percent=72.5)]

            save_cache(path, refreshed_at="20:42:16 BST", windows=original)
            refreshed_at, restored = load_cache(path)

            self.assertEqual(refreshed_at, "20:42:16 BST")
            self.assertEqual(restored, original)
            contents = path.read_text(encoding="utf-8")
            self.assertNotIn("accessToken", contents)
            self.assertNotIn("refreshToken", contents)

    def test_round_trip_preserves_dollar_fields_for_paid_usage_buckets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            original = [
                QuotaWindow("Claude", "extra-usage", 25, "8d 0h", "claude_oauth", used_dollars=1.23, limit_dollars=5.00),
            ]

            save_cache(path, refreshed_at="20:42:16 BST", windows=original)
            refreshed_at, restored = load_cache(path)

            self.assertEqual(restored, original)
            self.assertEqual(restored[0].used_dollars, 1.23)
            self.assertEqual(restored[0].limit_dollars, 5.0)

    def test_loads_legacy_cache_files_that_pre_date_the_dollar_fields(self):
        """Older cache files do not contain ``used_dollars`` / ``limit_dollars``;
        the loader must accept the smaller record and default the new fields to
        ``None`` rather than crashing during a downgrade or rolling upgrade."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-cache.json"
            path.write_text(
                json.dumps({
                    "refreshed_at": "20:42:16 BST",
                    "windows": [
                        {
                            "provider": "Claude",
                            "label": "weekly",
                            "used_percent": 58,
                            "resets_in": "1d 2h",
                            "source": "claude_oauth",
                        }
                    ],
                }),
                encoding="utf-8",
            )

            refreshed_at, restored = load_cache(path)

        self.assertEqual(refreshed_at, "20:42:16 BST")
        self.assertEqual(restored[0].provider, "Claude")
        self.assertIsNone(restored[0].used_dollars)
        self.assertIsNone(restored[0].limit_dollars)
        self.assertIsNone(restored[0].elapsed_percent)


    def test_returns_unknown_status_when_refresh_fails_without_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing-cache.json"
            refreshed_at, rows, stale = refresh_or_cache(
                path,
                refresher=lambda: (_ for _ in ()).throw(OSError("network unavailable")),
                refreshed_at="20:45:00 BST",
            )

        self.assertTrue(stale)
        self.assertEqual(refreshed_at, "20:45:00 BST (unavailable)")
        self.assertEqual(rows[0].provider, "Dashboard")
        self.assertIsNone(rows[0].used_percent)
        self.assertEqual(rows[0].resets_in, "source unavailable")

    def test_returns_explicitly_stale_cache_when_refresh_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            saved = [QuotaWindow("Claude", "weekly", 58, "1d 2h", "claude_oauth")]
            save_cache(path, refreshed_at="20:42:16 BST", windows=saved)

            refreshed_at, restored, stale = refresh_or_cache(
                path,
                refresher=lambda: (_ for _ in ()).throw(OSError("network unavailable")),
                refreshed_at="20:45:00 BST",
            )

        self.assertTrue(stale)
        self.assertEqual(refreshed_at, "20:42:16 BST (stale)")
        self.assertEqual(restored, saved)

    def test_per_key_merge_preserves_cached_real_value_when_new_refresh_returns_unavailable(self):
        """A single provider failing (e.g. Claude rate-limited while Codex works)
        must NOT erase the cached real value for the failing provider's keys.
        The merged display keeps the cached real row, stamped with the cached
        timestamp so the renderer can label it ``(cached HH:MM)``."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            good = [
                QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth"),
                QuotaWindow("Claude", "weekly", 64, "1d 17h", "claude_oauth"),
                QuotaWindow("Codex", "weekly", 46, "5d 6h", "codex_oauth"),
            ]
            save_cache(path, refreshed_at="20:42:16 BST", windows=good)

            # Claude is rate-limited; Codex returned fresh data.
            refreshed = [
                QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
                QuotaWindow("Claude", "weekly", None, "source unavailable", "unavailable"),
                QuotaWindow("Codex", "weekly", 50, "5d 5h", "codex_oauth"),
            ]
            refreshed_at, returned, stale = refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            self.assertTrue(stale)
            self.assertEqual(refreshed_at, "20:45:00 BST (partial)")

            by_key = {(w.provider, w.label): w for w in returned}
            # Claude rows are preserved from cache with cached_at set.
            claude_5h = by_key[("Claude", "5-hour")]
            self.assertEqual(claude_5h.used_percent, 12)
            self.assertEqual(claude_5h.source, "claude_oauth")
            self.assertEqual(claude_5h.cached_at, "20:42:16 BST")
            claude_wk = by_key[("Claude", "weekly")]
            self.assertEqual(claude_wk.used_percent, 64)
            self.assertEqual(claude_wk.cached_at, "20:42:16 BST")
            # Codex was refreshed fresh this cycle, no cached_at.
            codex = by_key[("Codex", "weekly")]
            self.assertEqual(codex.used_percent, 50)
            self.assertIsNone(codex.cached_at)

            # Cache on disk reflects the merged view minus runtime-only
            # ``cached_at`` markers (those are computed per merge, not
            # persisted). The logical content matches the rendered output.
            _, persisted = load_cache(path)
            self.assertEqual(len(persisted), len(returned))
            for actual, expected in zip(persisted, returned):
                self.assertEqual(actual.provider, expected.provider)
                self.assertEqual(actual.label, expected.label)
                self.assertEqual(actual.used_percent, expected.used_percent)
                self.assertEqual(actual.resets_in, expected.resets_in)
                self.assertEqual(actual.source, expected.source)
                self.assertEqual(actual.used_dollars, expected.used_dollars)
                self.assertEqual(actual.limit_dollars, expected.limit_dollars)
                self.assertIsNone(actual.cached_at)

    def test_full_cache_fallback_when_refresh_is_all_unknown_with_no_cached_recovery(self):
        """When the cache itself holds only degraded rows (e.g. the dashboard
        has never successfully refreshed any provider), the merge produces
        a fully-unknown view and ``refresh_or_cache`` falls back to whatever
        IS in the cache rather than writing a degraded snapshot back."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            # Cache only holds an unavailable row (e.g. first run after a
            # failure that was itself saved before merge existed).
            save_cache(
                path,
                refreshed_at="20:42:16 BST",
                windows=[
                    QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
                ],
            )

            refreshed = [
                QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
            ]
            refreshed_at, returned, stale = refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            self.assertTrue(stale)
            self.assertEqual(refreshed_at, "20:42:16 BST (stale)")
            self.assertEqual(returned[0].source, "unavailable")

    def test_full_cache_fallback_when_refresh_raises_with_no_real_data(self):
        """When the refresher raises AND the cached snapshot has no real
        data either, return the cached snapshot with a (stale) timestamp
        rather than fabricating a dashboard status row."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            cached = [
                QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth"),
            ]
            save_cache(path, refreshed_at="20:42:16 BST", windows=cached)

            refreshed_at, returned, stale = refresh_or_cache(
                path,
                refresher=lambda: (_ for _ in ()).throw(OSError("network unavailable")),
                refreshed_at="20:45:00 BST",
            )

            self.assertTrue(stale)
            self.assertEqual(refreshed_at, "20:42:16 BST (stale)")
            self.assertEqual(returned, cached)

    def test_fresh_refresh_with_no_stale_rows_returns_clean_refreshed_at(self):
        """When every row in the merged view is fresh (no cached_at), the
        footer carries just the new timestamp with no partial marker."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            save_cache(
                path,
                refreshed_at="20:42:16 BST",
                windows=[
                    QuotaWindow("Claude", "5-hour", 30, "3h 0m", "claude_oauth"),
                ],
            )

            refreshed = [
                QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth"),
            ]
            refreshed_at, returned, stale = refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            self.assertFalse(stale)
            self.assertEqual(refreshed_at, "20:45:00 BST")
            self.assertEqual(returned, refreshed)

    def test_per_key_merge_preserves_dollar_fields_for_paid_buckets(self):
        """The merge must carry ``used_dollars`` / ``limit_dollars`` through,
        so a paid-overage row cached from a previous cycle keeps its real
        spend figures even when the current refresh fails."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            good = [
                QuotaWindow(
                    "Claude",
                    "extra-usage",
                    used_percent=100,
                    resets_in=None,
                    source="claude_oauth",
                    used_dollars=20.92,
                    limit_dollars=20.0,
                ),
            ]
            save_cache(path, refreshed_at="20:42:16 BST", windows=good)

            refreshed = [
                QuotaWindow(
                    "Claude",
                    "extra-usage",
                    used_percent=None,
                    resets_in="source unavailable",
                    source="unavailable",
                    used_dollars=None,
                    limit_dollars=None,
                ),
            ]
            refreshed_at, returned, stale = refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            row = returned[0]
            self.assertEqual(row.used_dollars, 20.92)
            self.assertEqual(row.limit_dollars, 20.0)
            self.assertEqual(row.cached_at, "20:42:16 BST")

    def test_cached_at_is_not_persisted_to_disk(self):
        """``cached_at`` is runtime state only; the on-disk cache file is the
        logical state of what we last observed, so a stale row written through
        the merge must look identical to a fresh row on a subsequent load."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            good = [QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth")]
            save_cache(path, refreshed_at="20:42:16 BST", windows=good)

            refreshed = [
                QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
            ]
            refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            persisted_text = path.read_text(encoding="utf-8")
            self.assertNotIn("cached_at", persisted_text)
            self.assertNotIn("20:42:16 BST", persisted_text)

    def test_merge_drops_cached_keys_not_in_current_refresh(self):
        """Removing a window from the operator's config means it should not
        reappear via cache on subsequent refreshes — the cache converges on
        the configured set."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            save_cache(
                path,
                refreshed_at="20:42:16 BST",
                windows=[
                    QuotaWindow("Claude", "5-hour", 12, "3h 53m", "claude_oauth"),
                    QuotaWindow("Claude", "weekly", 64, "1d 17h", "claude_oauth"),
                    QuotaWindow("Claude", "weekly-opus", 80, "4d 12h", "claude_oauth"),
                ],
            )

            # Operator removed weekly-opus from their config.
            refreshed = [
                QuotaWindow("Claude", "5-hour", 11, "3h 50m", "claude_oauth"),
                QuotaWindow("Claude", "weekly", 63, "1d 16h", "claude_oauth"),
            ]
            _, returned, _ = refresh_or_cache(
                path,
                refresher=lambda: refreshed,
                refreshed_at="20:45:00 BST",
            )

            labels = [w.label for w in returned]
            self.assertEqual(labels, ["5-hour", "weekly"])


if __name__ == "__main__":
    unittest.main()
