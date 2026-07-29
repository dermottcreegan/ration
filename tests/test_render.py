import unittest

from ration_dashboard.render import QuotaWindow, render_frame


class RenderFrameTests(unittest.TestCase):
    def test_renders_natural_layout_with_header_data_and_footer(self):
        """Header, blank, data, blank, footer. No padding, no truncation."""
        frame = render_frame(
            windows=[
                QuotaWindow(
                    provider="Claude",
                    label="weekly",
                    used_percent=58,
                    resets_in="Fri 01:59",
                    source="cli_oauth",
                )
            ],
            refreshed_at="20:42:16",
            colour=False,
        )

        lines = frame.split("\n")
        self.assertEqual(lines[0], "Provider  Session      Usage                             Reset")
        self.assertEqual(lines[1], "")
        self.assertIn("Claude", lines[2])
        self.assertIn("Weekly", lines[2])
        self.assertIn("[######....]", lines[2])
        self.assertIn("58% used", lines[2])
        self.assertIn("42% left", lines[2])
        self.assertIn("Fri 01:59", lines[2])
        # Footer separator + footer on the last two lines.
        self.assertEqual(lines[-2], "")
        self.assertEqual(lines[-1], "Last Refresh: 20:42:16")

    def test_renders_full_layout_for_multi_row_provider(self):
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", 0, None, "fixture"),
                QuotaWindow("Claude", "weekly", 60, "2d 15h", "fixture"),
            ],
            refreshed_at="13:18:10 BST",
            colour=False,
        )

        self.assertEqual(frame.split("\n"), [
            "Provider  Session      Usage                             Reset",
            "",
            "Claude    5-hour       [..........] 0% used  100% left   n/a",
            "          Weekly       [######....] 60% used  40% left   2d 15h",
            "",
            "Last Refresh: 13:18:10 BST",
        ])

    def test_renders_dollar_format_when_both_used_and_limit_dollars_are_set(self):
        frame = render_frame(
            windows=[
                QuotaWindow(
                    "Claude",
                    "extra-usage",
                    used_percent=24,
                    resets_in="1d 0h",
                    source="claude_oauth",
                    used_dollars=1.23,
                    limit_dollars=5.00,
                ),
            ],
            refreshed_at="13:18:10 BST",
            colour=False,
        )

        self.assertEqual(frame.split("\n"), [
            "Provider  Session      Usage                             Reset",
            "",
            "Claude    Extra Usage  [##........] $1.23 of $5.00       1d 0h",
            "",
            "Last Refresh: 13:18:10 BST",
        ])

    def test_renders_new_per_model_weekly_session_labels_in_fixed_column(self):
        """Each per-model weekly label lands on its own row, capitalised, and
        shares the wider Sonnet-length column without truncating into the bar."""
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", 0, "3h 53m", "fixture"),
                QuotaWindow("Claude", "weekly", 60, "2d 15h", "fixture"),
                QuotaWindow("Claude", "weekly-opus", 80, "4d 12h", "fixture"),
                QuotaWindow("Claude", "weekly-sonnet", 18, "4d 12h", "fixture"),
                QuotaWindow("Claude", "weekly-oauth", 5, "4d 12h", "fixture"),
                QuotaWindow(
                    "Claude",
                    "extra-usage",
                    used_percent=None,
                    resets_in="8d 0h",
                    source="fixture",
                    used_dollars=0.0,
                    limit_dollars=5.00,
                ),
            ],
            refreshed_at="13:18:10 BST",
            colour=False,
        )

        # Skip the header, header separator, footer separator, and footer;
        # data rows are everything between them.
        lines = frame.split("\n")
        data_lines = [line for line in lines[2:-2] if line.strip()]
        # Session cell occupies columns 11–23 (inclusive): provider col is 10,
        # session col is padded to width 13, so the slice is [10:23].
        session_cells = [line[10:23] for line in data_lines]
        self.assertEqual(
            session_cells,
            [
                "5-hour       ",
                "Weekly       ",
                "Opus Wkly    ",
                "Sonnet Wkly  ",
                "OAuth Wkly   ",
                "Extra Usage  ",
            ],
        )

    def test_renders_codex_weekly_row_directly_without_a_blank_five_hour_slot(self):
        frame = render_frame(
            windows=[QuotaWindow("Codex", "weekly", 60, "2d 15h", "codex_oauth")],
            refreshed_at="13:18:10 BST",
            colour=False,
        )

        self.assertEqual(frame.split("\n"), [
            "Provider  Session      Usage                             Reset",
            "",
            "Codex     Weekly       [######....] 60% used  40% left   2d 15h",
            "",
            "Last Refresh: 13:18:10 BST",
        ])

    def test_renders_unknown_values_on_the_compact_row(self):
        frame = render_frame(
            windows=[QuotaWindow("Kimi", "5-hour", None, None, "manual")],
            refreshed_at="20:42:16",
            colour=False,
        )

        self.assertEqual(
            frame.split("\n")[2],
            "Kimi      5-hour       [??????????] unknown used  unknown left   n/a",
        )

    def test_reset_column_aligns_across_single_and_multi_digit_percent_rows(self):
        """Percent-format usage cells of different digit widths (e.g.
        ``3% used  97% left`` = 17 chars, ``100% used  0% left`` = 18 chars)
        all pad to the same column width so the reset value to the right
        lands in the same column regardless of the digit count."""
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", 100, "4h 29m", "fixture"),
                QuotaWindow("Codex", "weekly", 72, "3d 14h", "codex_oauth"),
                QuotaWindow("MiniMax", "5-hour", 3, "2h 18m", "minimax_oauth"),
            ],
            refreshed_at="14:56:00 BST",
            colour=False,
        )

        lines = frame.split("\n")
        data_lines = [line for line in lines[2:-2] if line.strip()]
        import re
        starts = [
            re.search(r"\S+$", line).start()
            for line in data_lines
        ]
        self.assertEqual(
            starts,
            [starts[0]] * len(starts),
            f"reset columns drifted: {[line.rstrip() for line in data_lines]!r}",
        )

    def test_colours_bar_by_usage_threshold(self):
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "weekly", 82, "Fri 01:59", "cli_oauth")
            ],
            refreshed_at="20:42:16",
            colour=True,
        )

        self.assertIn("\x1b[31m[########..]\x1b[0m", frame)


class RenderFrameLayoutTests(unittest.TestCase):
    """Cover the explicit blank-line separators that group providers."""

    def test_blank_line_between_every_pair_of_provider_blocks(self):
        """Top-to-bottom the layout is: header, blank, provider rows
        grouped per provider with a single blank BETWEEN blocks (no
        blank after the last block, no blank before the first), then a
        single blank before ``Last Refresh``."""
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", 0, "1h", "fixture"),
                QuotaWindow("Claude", "weekly", 60, "2d 15h", "fixture"),
                QuotaWindow("Codex", "weekly", 31, "5d 17h", "codex_oauth"),
                QuotaWindow("MiniMax", "5-hour", 15, "9m", "minimax_oauth"),
            ],
            refreshed_at="14:56:00 BST",
            colour=False,
        )

        self.assertEqual(frame.split("\n"), [
            "Provider  Session      Usage                             Reset",
            "",
            "Claude    5-hour       [..........] 0% used  100% left   1h",
            "          Weekly       [######....] 60% used  40% left   2d 15h",
            "",
            "Codex     Weekly       [###.......] 31% used  69% left   5d 17h",
            "",
            "MiniMax   5-hour       [##........] 15% used  85% left   9m",
            "",
            "Last Refresh: 14:56:00 BST",
        ])

    def test_provider_name_only_appears_on_first_row_of_each_block(self):
        """Subsequent rows in the same provider block leave the provider
        column blank — the same way the legacy renderer did."""
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", 0, "1h", "fixture"),
                QuotaWindow("Claude", "weekly", 60, "2d 15h", "fixture"),
                QuotaWindow("Claude", "extra-usage", 100, "reset unknown", "fixture",
                            used_dollars=20.92, limit_dollars=20.0),
            ],
            refreshed_at="14:56:00 BST",
            colour=False,
        )

        rows = [line for line in frame.split("\n") if line.startswith(("Claude", "          "))]
        self.assertEqual(rows, [
            "Claude    5-hour       [..........] 0% used  100% left   1h",
            "          Weekly       [######....] 60% used  40% left   2d 15h",
            "          Extra Usage  [##########] $20.92 of $20.00     n/a",
        ])


class FirstRunHintTests(unittest.TestCase):
    """A first run has no cache to fall back on, so a provider that is briefly
    unreachable renders as ``unknown`` with nothing explaining why. Offer the
    likely reason once, and only when there is genuinely no cached reading."""

    def test_hint_shown_when_unavailable_row_has_no_cached_reading(self):
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
                QuotaWindow("Codex", "weekly", 9, "6d 12h", "cli_oauth"),
            ],
            refreshed_at="19:20:20 BST",
            colour=False,
        )

        self.assertIn("no cached reading yet", frame)
        # The hint follows the footer rather than displacing it.
        self.assertIn("Last Refresh: 19:20:20 BST", frame)

    def test_no_hint_when_unavailable_row_falls_back_to_cache(self):
        """A cached value already explains itself with ``(cached HH:MM)``."""
        frame = render_frame(
            windows=[
                QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
                QuotaWindow(
                    "Claude", "weekly", 58, "Fri 01:59", "cli_oauth", cached_at="19:43"
                ),
            ],
            refreshed_at="19:20:20 BST",
            colour=False,
        )

        self.assertNotIn("no cached reading yet", frame)

    def test_no_hint_when_every_provider_is_healthy(self):
        frame = render_frame(
            windows=[QuotaWindow("Codex", "weekly", 9, "6d 12h", "cli_oauth")],
            refreshed_at="19:20:20 BST",
            colour=False,
        )

        self.assertNotIn("no cached reading yet", frame)


if __name__ == "__main__":
    unittest.main()
