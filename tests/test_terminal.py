import unittest

from ration_dashboard.terminal import refresh_sequence


class TerminalRefreshTests(unittest.TestCase):
    def test_refresh_sequence_homes_and_clears_before_rewriting_frame(self):
        sequence = refresh_sequence("line one\nline two")

        self.assertEqual(sequence, "\x1b[H\x1b[2Jline one\nline two")
        self.assertNotIn("\x1b[", sequence[len("\x1b[H\x1b[2J") :])


if __name__ == "__main__":
    unittest.main()
