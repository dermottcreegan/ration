"""Tests for the local visual web dashboard (ration ui)."""

from __future__ import annotations

import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import tempfile
import unittest

from ration_dashboard.__main__ import _ui_parser, run_ui
from ration_dashboard.api import ModelUsage, UsageSnapshot, WindowUsage
from ration_dashboard.render import QuotaWindow
from ration_dashboard.web import (
    SnapshotStore,
    WindowController,
    create_ui_server,
    load_ui_html,
    snapshot_from_windows,
)


def _sample_snapshot(refreshed_at: str = "16:21:25 GMT", used: int = 41) -> UsageSnapshot:
    return UsageSnapshot(
        refreshed_at=refreshed_at,
        stale=False,
        models=(
            ModelUsage(
                id="claude",
                display_name="Claude",
                adapter="claude_oauth",
                windows=(
                    WindowUsage(
                        label="weekly",
                        used_percent=used,
                        remaining_percent=100 - used,
                        resets_in="3d 11h",
                        source="claude_oauth",
                        elapsed_percent=50.0,
                    ),
                ),
            ),
            ModelUsage(
                id="gemini",
                display_name="Gemini",
                adapter="gemini_oauth",
                windows=(
                    WindowUsage(
                        label="daily",
                        used_percent=None,
                        remaining_percent=None,
                        resets_in="source unavailable",
                        source="unavailable",
                        elapsed_percent=None,
                    ),
                ),
            ),
        ),
    )


class WebTests(unittest.TestCase):
    def test_snapshot_from_windows_groups_preserving_provider_order(self) -> None:
        windows = [
            QuotaWindow("Claude", "5-hour", 10, "4h", "fixture", elapsed_percent=20.0),
            QuotaWindow("Claude", "weekly", 41, "3d", "fixture", elapsed_percent=50.0),
            QuotaWindow("Codex", "weekly", 26, "1d", "fixture", elapsed_percent=76.0),
        ]
        snap = snapshot_from_windows(windows, refreshed_at="12:00:00 GMT", stale=False)
        assert [m.display_name for m in snap.models] == ["Claude", "Codex"]
        assert [w.label for w in snap.models[0].windows] == ["5-hour", "weekly"]
        assert snap.models[0].windows[1].remaining_percent == 59
        assert snap.models[1].windows[0].elapsed_percent == 76.0


    def test_snapshot_store_caches_until_ttl_and_forces_refresh(self) -> None:
        calls = 0
        now = [100.0]

        def fetcher() -> UsageSnapshot:
            nonlocal calls
            calls += 1
            return _sample_snapshot(used=10 * calls)

        store = SnapshotStore(fetcher=fetcher, refresh_seconds=60.0, clock=lambda: now[0])

        first = store.get_payload(force=False)
        assert calls == 1
        assert first["models"][0]["windows"][0]["used_percent"] == 10
        assert first["refresh_seconds"] == 60.0

        # Within TTL: returns cached snapshot without re-fetching.
        now[0] = 130.0
        second = store.get_payload(force=False)
        assert calls == 1
        assert second["models"][0]["windows"][0]["used_percent"] == 10

        # Explicit force refresh bypasses TTL.
        forced = store.get_payload(force=True)
        assert calls == 2
        assert forced["models"][0]["windows"][0]["used_percent"] == 20

        # Advancing past TTL triggers a fresh fetch.
        now[0] = 200.0
        expired = store.get_payload(force=False)
        assert calls == 3
        assert expired["models"][0]["windows"][0]["used_percent"] == 30


    def test_ui_server_serves_html_usage_refresh_and_404(self) -> None:
        calls = 0

        def fetcher() -> UsageSnapshot:
            nonlocal calls
            calls += 1
            return _sample_snapshot(used=40 + calls)

        store = SnapshotStore(fetcher=fetcher, refresh_seconds=300.0)
        server = create_ui_server(store, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[:2]
            base = f"http://{host}:{port}"

            with urlopen(f"{base}/", timeout=5) as resp:
                assert resp.status == 200
                assert "text/html" in resp.headers["Content-Type"]
                assert resp.headers["Cache-Control"] == "no-store"
                body = resp.read().decode("utf-8")
                assert "Ration" in body
                assert "Provider Dual-Tone" in body

            with urlopen(f"{base}/api/usage", timeout=5) as resp:
                assert resp.status == 200
                data = json.loads(resp.read().decode("utf-8"))
                assert data["models"][0]["windows"][0]["used_percent"] == 41
                assert data["models"][1]["windows"][0]["available"] is False
                assert data["refresh_seconds"] == 300.0

            req = Request(f"{base}/api/refresh", data=b"", method="POST")
            with urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                refreshed = json.loads(resp.read().decode("utf-8"))
                assert refreshed["models"][0]["windows"][0]["used_percent"] == 42

            with self.assertRaises(HTTPError) as exc_info:
                urlopen(f"{base}/does-not-exist", timeout=5)
            assert exc_info.exception.code == 404
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_bundled_ui_html_is_self_contained_with_no_external_cdns(self) -> None:
        html = load_ui_html().decode("utf-8")
        assert "http://" not in html
        assert "https://" not in html
        assert "Combined + Needle" in html
        assert "Stacked Dual Bars" in html
        assert "Compact HUD" in html


    def test_ui_cli_validates_arguments(self) -> None:
        parser = _ui_parser()
        args = parser.parse_args(
            [
                "--fixture",
                "example-quota.json",
                "--port",
                "9000",
                "--no-open",
                "--always-on-top",
            ]
        )
        assert args.fixture == [Path("example-quota.json")]
        assert args.port == 9000
        assert args.no_open is True
        assert args.always_on_top is True

        with self.assertRaises(SystemExit) as exc_info:
            run_ui([])
        assert exc_info.exception.code == 2

        with self.assertRaises(SystemExit) as exc_info:
            run_ui(
                [
                    "--fixture",
                    "example-quota.json",
                    "--providers-config",
                    str(Path(tempfile.gettempdir()) / "ration-missing-providers.json"),
                ]
            )
        assert exc_info.exception.code == 2


    def test_ui_server_always_on_top_endpoints(self) -> None:
        applied_calls: list[bool] = []
        controller = WindowController(
            supported=True,
            applier=lambda enabled: (applied_calls.append(enabled), True)[1],
            initial_always_on_top=False,
        )
        store = SnapshotStore(fetcher=lambda: _sample_snapshot(), refresh_seconds=300.0)
        server = create_ui_server(
            store, host="127.0.0.1", port=0, window_controller=controller
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[:2]
            base = f"http://{host}:{port}"

            with urlopen(f"{base}/api/window", timeout=5) as resp:
                assert resp.status == 200
                assert json.loads(resp.read().decode("utf-8")) == {
                    "supported": True,
                    "always_on_top": False,
                }

            req = Request(
                f"{base}/api/always-on-top",
                data=json.dumps({"enabled": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=5) as resp:
                assert resp.status == 200
                assert json.loads(resp.read().decode("utf-8")) == {
                    "supported": True,
                    "always_on_top": True,
                    "applied": True,
                }
            assert applied_calls == [True]

            # Empty POST toggles back to False.
            toggle_req = Request(f"{base}/api/always-on-top", data=b"", method="POST")
            with urlopen(toggle_req, timeout=5) as resp:
                assert resp.status == 200
                assert json.loads(resp.read().decode("utf-8")) == {
                    "supported": True,
                    "always_on_top": False,
                    "applied": True,
                }
            assert applied_calls == [True, False]

            # Invalid payload returns 400.
            bad_req = Request(
                f"{base}/api/always-on-top",
                data=json.dumps({"enabled": "yes"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as exc_info:
                urlopen(bad_req, timeout=5)
            assert exc_info.exception.code == 400
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_ui_server_rejects_binding_an_already_occupied_port(self) -> None:
        store = SnapshotStore(fetcher=lambda: _sample_snapshot(), refresh_seconds=300.0)
        first = create_ui_server(store, host="127.0.0.1", port=0)
        try:
            port = first.server_address[1]
            with self.assertRaises(OSError):
                second = create_ui_server(store, host="127.0.0.1", port=port)
                second.server_close()
        finally:
            first.server_close()
