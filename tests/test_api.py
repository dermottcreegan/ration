import io
import json
import tempfile
import unittest
from pathlib import Path

from ration_dashboard.api import (
    ModelUsage,
    UnknownModelError,
    UsageSnapshot,
    WindowUsage,
    build_snapshot,
    list_model_names,
    query_model,
    query_models,
)
from ration_dashboard.config import load_dashboard_config
from ration_dashboard.__main__ import run_query
from ration_dashboard.render import QuotaWindow


PROVIDERS_CONFIG = {
    "refresh_minutes": 5,
    "providers": [
        {
            "id": "claude",
            "display_name": "Claude",
            "adapter": "claude_oauth",
            "usage_endpoint": "https://api.anthropic.com/api/oauth/usage",
            "credential_path": "~/.claude/.credentials.json",
            "windows": ["5-hour", "weekly", "extra-usage"],
        },
        {
            "id": "codex",
            "display_name": "Codex",
            "adapter": "codex_oauth",
            "usage_endpoint": "https://chatgpt.com/backend-api/wham/usage",
            "credential_path": "~/.codex/auth.json",
            "windows": ["weekly"],
        },
    ],
}


def _write_config(directory: str) -> Path:
    path = Path(directory) / "providers.json"
    path.write_text(json.dumps(PROVIDERS_CONFIG), encoding="utf-8")
    return path


def _sample_windows() -> list[QuotaWindow]:
    return [
        QuotaWindow("Claude", "5-hour", 42, "2h 10m", "claude_oauth"),
        QuotaWindow("Claude", "weekly", 71, "3d 4h", "claude_oauth"),
        QuotaWindow(
            "Claude",
            "extra-usage",
            None,
            None,
            "claude_oauth",
            used_dollars=12.5,
            limit_dollars=50.0,
        ),
        QuotaWindow("Codex", "weekly", 18, "5d 1h", "codex_oauth"),
    ]


class ListModelNamesTests(unittest.TestCase):
    def test_lists_configured_ids_in_configuration_order(self):
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))

        self.assertEqual(list_model_names(config), ["claude", "codex"])


class BuildSnapshotTests(unittest.TestCase):
    def _snapshot(self, windows=None) -> UsageSnapshot:
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
        return build_snapshot(
            config,
            refreshed_at="12:00:00 BST",
            stale=False,
            windows=_sample_windows() if windows is None else windows,
        )

    def test_groups_every_window_onto_its_configured_model(self):
        snapshot = self._snapshot()

        self.assertEqual([model.id for model in snapshot.models], ["claude", "codex"])
        claude = snapshot.model("claude")
        self.assertEqual(
            [window.label for window in claude.windows],
            ["5-hour", "weekly", "extra-usage"],
        )

    def test_reports_five_hour_weekly_and_extra_usage_for_one_model(self):
        claude = self._snapshot().model("claude")

        self.assertEqual(claude.five_hour.used_percent, 42)
        self.assertEqual(claude.five_hour.remaining_percent, 58)
        self.assertEqual(claude.weekly.used_percent, 71)
        self.assertEqual(claude.weekly.remaining_percent, 29)
        self.assertEqual(claude.extra_usage.used_dollars, 12.5)
        self.assertEqual(claude.extra_usage.limit_dollars, 50.0)

    def test_lookup_accepts_display_name_and_is_case_insensitive(self):
        snapshot = self._snapshot()

        self.assertEqual(snapshot.model("Claude").id, "claude")
        self.assertEqual(snapshot.model("CLAUDE").id, "claude")
        self.assertEqual(snapshot.model("  codex  ").id, "codex")

    def test_unknown_model_lookup_returns_none(self):
        self.assertIsNone(self._snapshot().model("gemini"))

    def test_model_with_no_collected_rows_still_appears_with_empty_windows(self):
        windows = [QuotaWindow("Codex", "weekly", 18, "5d 1h", "codex_oauth")]
        snapshot = self._snapshot(windows=windows)

        self.assertEqual([model.id for model in snapshot.models], ["claude", "codex"])
        self.assertEqual(snapshot.model("claude").windows, ())

    def test_unavailable_window_is_not_reported_as_available(self):
        windows = [
            QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable")
        ]
        window = self._snapshot(windows=windows).model("claude").five_hour

        self.assertFalse(window.available)
        self.assertIsNone(window.used_percent)
        self.assertIsNone(window.remaining_percent)

    def test_cached_reading_is_available_and_flags_its_age(self):
        windows = [
            QuotaWindow(
                "Claude", "5-hour", 42, "2h 10m", "claude_oauth", cached_at="11:30:00"
            )
        ]
        window = self._snapshot(windows=windows).model("claude").five_hour

        self.assertTrue(window.available)
        self.assertEqual(window.cached_at, "11:30:00")

    def test_snapshot_serialises_to_json_safe_primitives(self):
        payload = self._snapshot().to_dict()

        json.dumps(payload)  # must not raise
        self.assertEqual(payload["refreshed_at"], "12:00:00 BST")
        self.assertFalse(payload["stale"])
        self.assertEqual(payload["models"][0]["id"], "claude")


class QueryModelsTests(unittest.TestCase):
    def test_query_models_collects_through_the_cache_layer(self):
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
            cache = Path(directory) / "cache.json"
            snapshot = query_models(
                config,
                cache,
                refresher=_sample_windows,
                refreshed_at="12:00:00 BST",
            )

            self.assertFalse(snapshot.stale)
            self.assertEqual(snapshot.model("claude").five_hour.used_percent, 42)
            self.assertTrue(cache.exists())

    def test_failed_refresh_falls_back_to_the_cached_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
            cache = Path(directory) / "cache.json"
            query_models(
                config, cache, refresher=_sample_windows, refreshed_at="12:00:00 BST"
            )

            def failing() -> list[QuotaWindow]:
                raise OSError("upstream down")

            snapshot = query_models(
                config, cache, refresher=failing, refreshed_at="12:05:00 BST"
            )

            self.assertTrue(snapshot.stale)
            self.assertEqual(snapshot.model("claude").five_hour.used_percent, 42)

    def test_one_failed_provider_does_not_mark_the_whole_snapshot_stale(self):
        """A partial failure leaves ``stale`` False, so per-window ``available``
        is the only safe guard for judging a single model's reading."""
        windows = [
            QuotaWindow("Claude", "5-hour", None, "source unavailable", "unavailable"),
            QuotaWindow("Codex", "weekly", 18, "5d 1h", "codex_oauth"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
            snapshot = query_models(
                config,
                Path(directory) / "cache.json",
                refresher=lambda: windows,
                refreshed_at="12:00:00 BST",
            )

        self.assertFalse(snapshot.stale)
        self.assertFalse(snapshot.model("claude").five_hour.available)
        self.assertTrue(snapshot.model("codex").weekly.available)

    def test_query_model_returns_one_model_and_its_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
            model, snapshot = query_model(
                "codex",
                config,
                Path(directory) / "cache.json",
                refresher=_sample_windows,
                refreshed_at="12:00:00 BST",
            )

        self.assertEqual(model.id, "codex")
        self.assertEqual(model.weekly.used_percent, 18)
        self.assertEqual(snapshot.refreshed_at, "12:00:00 BST")

    def test_query_model_rejects_an_unconfigured_name(self):
        with tempfile.TemporaryDirectory() as directory:
            config = load_dashboard_config(_write_config(directory))
            with self.assertRaises(UnknownModelError) as caught:
                query_model(
                    "gemini",
                    config,
                    Path(directory) / "cache.json",
                    refresher=_sample_windows,
                    refreshed_at="12:00:00 BST",
                )

        self.assertEqual(caught.exception.known, ["claude", "codex"])
        self.assertIn("gemini", str(caught.exception))


class QueryCommandTests(unittest.TestCase):
    """Cover ``ration query`` end to end, with collection stubbed at the seam."""

    def _run(self, argv: list[str], directory: str) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        config_path = _write_config(directory)
        full_argv = [*argv, "--providers-config", str(config_path)]
        if "--cache" not in argv:
            full_argv += ["--cache", str(Path(directory) / "cache.json")]

        import ration_dashboard.__main__ as cli

        original = cli.collect_configured_windows
        cli.collect_configured_windows = lambda _config: _sample_windows()
        try:
            code = run_query(full_argv, stdout=out, stderr=err)
        finally:
            cli.collect_configured_windows = original
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else {}), err.getvalue()

    def test_list_returns_configured_names_without_collecting(self):
        with tempfile.TemporaryDirectory() as directory:
            code, payload, _ = self._run(["--list"], directory)

        self.assertEqual(code, 0)
        self.assertEqual(payload, {"models": ["claude", "codex"]})

    def test_query_without_a_name_returns_every_model(self):
        with tempfile.TemporaryDirectory() as directory:
            code, payload, _ = self._run([], directory)

        self.assertEqual(code, 0)
        self.assertEqual([model["id"] for model in payload["models"]], ["claude", "codex"])
        claude = payload["models"][0]
        labels = [window["label"] for window in claude["windows"]]
        self.assertEqual(labels, ["5-hour", "weekly", "extra-usage"])

    def test_query_reports_five_hour_weekly_and_extra_usage_values(self):
        with tempfile.TemporaryDirectory() as directory:
            _, payload, _ = self._run([], directory)

        windows = {w["label"]: w for w in payload["models"][0]["windows"]}
        self.assertEqual(windows["5-hour"]["used_percent"], 42)
        self.assertEqual(windows["weekly"]["used_percent"], 71)
        self.assertEqual(windows["extra-usage"]["used_dollars"], 12.5)
        self.assertEqual(windows["extra-usage"]["limit_dollars"], 50.0)

    def test_query_by_name_returns_just_that_model(self):
        with tempfile.TemporaryDirectory() as directory:
            code, payload, _ = self._run(["codex"], directory)

        self.assertEqual(code, 0)
        self.assertEqual(payload["model"]["id"], "codex")
        self.assertNotIn("models", payload)
        self.assertIn("refreshed_at", payload)

    def test_query_by_display_name_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            code, payload, _ = self._run(["Claude"], directory)

        self.assertEqual(code, 0)
        self.assertEqual(payload["model"]["id"], "claude")

    def test_unknown_model_exits_two_and_names_the_valid_options(self):
        with tempfile.TemporaryDirectory() as directory:
            code, _, err = self._run(["gemini"], directory)

        self.assertEqual(code, 2)
        self.assertIn("gemini", err)
        self.assertIn("claude", err)

    def test_zero_indent_emits_a_single_compact_line(self):
        with tempfile.TemporaryDirectory() as directory:
            out, err = io.StringIO(), io.StringIO()
            config_path = _write_config(directory)
            import ration_dashboard.__main__ as cli

            original = cli.collect_configured_windows
            cli.collect_configured_windows = lambda _config: _sample_windows()
            try:
                code = run_query(
                    [
                        "--providers-config",
                        str(config_path),
                        "--cache",
                        str(Path(directory) / "cache.json"),
                        "--indent",
                        "0",
                    ],
                    stdout=out,
                    stderr=err,
                )
            finally:
                cli.collect_configured_windows = original

        self.assertEqual(code, 0)
        self.assertEqual(len(out.getvalue().strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
