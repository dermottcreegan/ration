import re
import unittest

from ration_dashboard.render import QuotaWindow, render_frame


class RenderFrameTests(unittest.TestCase):
    def render(self, used=60, elapsed=40, **kwargs):
        window = QuotaWindow(
            "Claude", "weekly", used, "4d 4h", "fixture",
            elapsed_percent=elapsed, **kwargs,
        )
        return render_frame([window], "12:30", colour=False)

    def test_usage_and_elapsed_share_scale_and_report_consumption_pace(self):
        for used, elapsed, expected in (
            (60, 40, "20pp ahead"), (20, 60, "40pp behind"), (40, 40, "on pace"),
        ):
            with self.subTest(used=used, elapsed=elapsed):
                frame = self.render(used, elapsed)
                rows = [row for row in frame.splitlines() if "[" in row]
                bars = [re.search(r"\[(.*?)\]", row).group(1) for row in rows]
                self.assertEqual(bars, ["█" * (used // 10) + " " * (10 - used // 10),
                                        "█" * (elapsed // 10) + " " * (10 - elapsed // 10)])
                self.assertEqual(rows[0].index("["), rows[1].index("["))
                self.assertIn("4d 4h left", rows[1])
                self.assertIn(expected, rows[1])

    def test_small_usage_is_visible_and_endpoints_are_exact(self):
        for percent, expected in ((0, "[          ]"), (1, "[▏         ]"),
                                  (100, "[██████████]")):
            with self.subTest(percent=percent):
                self.assertIn(expected, self.render(percent, percent))

    def test_unknown_time_is_not_zero_or_a_pace_prediction(self):
        for elapsed in (None, float("nan"), float("inf")):
            with self.subTest(elapsed=elapsed):
                frame = self.render(elapsed=elapsed)
                self.assertIn("[??????????] time unknown", frame)
                self.assertIn("4d 4h left", frame)
                self.assertNotIn("pp ahead", frame)
                self.assertNotIn("pp behind", frame)
                self.assertNotIn("on pace", frame)

    def test_unknown_usage_does_not_hide_known_time_or_invent_pace(self):
        frame = self.render(used=None, elapsed=50)
        self.assertIn("[??????????] unknown used", frame)
        self.assertIn("[█████     ] 50% elapsed", frame)
        self.assertNotIn("pp ", frame)

    def test_dollar_bucket_bar_and_pace_use_dollar_ratio(self):
        frame = self.render(used=0, elapsed=50, used_dollars=8, limit_dollars=10)
        self.assertIn("[████████  ] $8.00 of $10.00", frame)
        self.assertIn("30pp ahead", frame)

    def test_overage_saturates_bar_but_retains_actual_spend(self):
        frame = self.render(used=None, elapsed=None, used_dollars=20.92, limit_dollars=20)
        self.assertIn("[██████████] $20.92 of $20.00", frame)

    def test_cached_reading_marks_both_bar_snapshot_as_stale(self):
        frame = self.render(cached_at="12:43:21 GMT")
        self.assertIn("(cached 12:43)", frame)
        self.assertIn("20pp ahead", frame)
        self.assertNotIn("no cached reading yet", frame)

    def test_colour_is_optional_and_time_is_not_a_usage_warning(self):
        window = QuotaWindow("Claude", "weekly", 90, "1h", "fixture", elapsed_percent=90)
        coloured = render_frame([window], "12:30", colour=True)
        self.assertIn("\x1b[31m[█████████ ]\x1b[0m", coloured)
        self.assertIn("\x1b[36m[█████████ ]\x1b[0m", coloured)
        self.assertNotIn("\x1b", render_frame([window], "12:30", colour=False))

    def test_long_session_labels_preserve_bar_alignment(self):
        frame = render_frame([
            QuotaWindow("Custom", "a-long-custom-window", 10, None, "manual"),
            QuotaWindow("Custom", "weekly", 20, None, "manual"),
        ], "12:30")
        positions = [line.index("[") for line in frame.splitlines() if "[" in line]
        self.assertEqual(len(set(positions)), 1)

    def test_classic_restores_single_row_hash_bars_and_reset_values(self):
        windows = [
            QuotaWindow("Claude", "weekly", 60, "4d 4h", "fixture", elapsed_percent=40),
            QuotaWindow("Claude", "extra-usage", None, None, "fixture",
                        used_dollars=8, limit_dollars=10, cached_at="12:00"),
            QuotaWindow("Kimi", "5-hour", None, None, "manual"),
        ]
        frame = render_frame(windows, "12:30", display="classic")
        rows = [line for line in frame.splitlines() if "[" in line]
        self.assertEqual(len(rows), 3)
        self.assertIn("[######....] 60% used  40% left   4d 4h", rows[0])
        self.assertIn("[########..] $8.00 of $10.00", rows[1])
        self.assertIn("(cached 12:00)", rows[1])
        self.assertIn("[??????????] unknown used", rows[2])
        self.assertNotIn("Elapsed", frame)
        self.assertNotIn("█", frame)

    def test_line_meters_share_scale_and_keep_unknown_distinct_from_empty(self):
        for percent, expected in (
            (0, "▁▁▁▁▁▁▁▁▁▁"), (60, "▂▂▂▂▂▂▁▁▁▁"),
            (100, "▂▂▂▂▂▂▂▂▂▂"), (None, "??????????"),
        ):
            with self.subTest(percent=percent):
                window = QuotaWindow(
                    "Claude", "weekly", percent, "4d", "fixture",
                    elapsed_percent=percent,
                )
                frame = render_frame([window], "12:30", display="lines")
                self.assertIn(f"Used    {expected}", frame)
                self.assertIn(f"Elapsed {expected}", frame)
                self.assertNotIn("█", frame)
                self.assertNotIn("#", frame)
                if percent is None:
                    self.assertIn("time unknown", frame)
                    self.assertNotIn("on pace", frame)

    def test_line_meter_colour_distinguishes_fill_from_track(self):
        window = QuotaWindow("Claude", "weekly", 60, "4d", "fixture", elapsed_percent=40)
        frame = render_frame([window], "12:30", colour=True, display="lines")
        self.assertIn("\x1b[38;2;255;183;77m▂▂▂▂▂▂\x1b[0m\x1b[90m▁▁▁▁\x1b[0m", frame)
        self.assertIn("\x1b[36m▂▂▂▂\x1b[0m\x1b[90m▁▁▁▁▁▁\x1b[0m", frame)
        self.assertIn("20pp ahead", frame)

    def test_line_usage_colours_change_at_low_mid_high_boundaries(self):
        for percent, rgb in (
            (10, "0;230;118"), (49, "0;230;118"),
            (50, "255;183;77"), (79, "255;183;77"),
            (80, "255;92;108"), (100, "255;92;108"),
        ):
            with self.subTest(percent=percent):
                window = QuotaWindow("Demo", "weekly", percent, None, "fixture")
                frame = render_frame([window], "12:30", colour=True, display="lines")
                self.assertIn(f"\x1b[38;2;{rgb}m▂", frame)
                plain = render_frame([window], "12:30", colour=False, display="lines")
                self.assertNotIn("\x1b", plain)

    def test_invalid_display_is_rejected_instead_of_silently_switching_modes(self):
        with self.assertRaises(ValueError):
            render_frame([], "12:30", display="unsupported")

    def test_first_run_hint_distinguishes_unavailable_from_cached(self):
        unavailable = QuotaWindow("Claude", "weekly", None, None, "unavailable")
        frame = render_frame([unavailable], "12:30")
        self.assertIn("no cached reading yet", frame)
        cached = QuotaWindow("Codex", "weekly", 20, "1d", "fixture", cached_at="12:00")
        self.assertNotIn("no cached reading yet", render_frame([unavailable, cached], "12:30"))


if __name__ == "__main__":
    unittest.main()
