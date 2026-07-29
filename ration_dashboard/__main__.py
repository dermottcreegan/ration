"""Command-line entry point for the ration dashboard."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Callable

from .cache import refresh_or_cache
from .config import (
    DashboardConfig,
    ProviderConfig,
    configured_manual_windows,
    load_dashboard_config,
)
from .providers import (
    collect_claude_windows,
    collect_codex_windows,
    collect_gemini_windows,
    collect_kimi_windows,
    collect_minimax_windows,
)
from .render import QuotaWindow, render_frame
from .terminal import refresh_sequence


# Windows reports the registry timezone name (e.g. "GMT Daylight Time") rather
# than the conventional abbreviation (``BST``). Map the UK registry names back
# to the abbreviations the README and tests already use. Names from other
# regions fall through to ``strftime``'s native output.
_WINDOWS_TZ_NAME_OVERRIDES = {
    "GMT Standard Time": "GMT",
    "GMT Daylight Time": "BST",
}

# Escalating in-tick retry waits used when a refresh renders a degraded frame
# (any 'source unavailable' row, or a fully stale/cached fallback). The first
# attempt is immediate; a degraded result waits 1s and retries, and a second
# degraded result waits 5s and retries, for three attempts per tick. A healthy
# frame breaks out early. This keeps a first-run blip on screen for seconds
# rather than a whole refresh interval, without hammering the upstream APIs.
_DEGRADED_RETRY_SCHEDULE = (1.0, 5.0)


def _format_refresh_time() -> str:
    """Return ``HH:MM:SS <tz>`` with a conventional abbreviation on Windows UK."""
    current = datetime.now().astimezone()
    base = current.strftime("%H:%M:%S")
    tz_name = _WINDOWS_TZ_NAME_OVERRIDES.get(current.strftime("%Z"), current.strftime("%Z"))
    return f"{base} {tz_name}"


def _load_fixture(path: Path) -> tuple[str, list[QuotaWindow]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    windows = [QuotaWindow(**window) for window in data["windows"]]
    return data.get("refreshed_at", "fixture"), windows


def default_cache_path() -> Path:
    """Select a per-user state path without placing cache data in the project."""
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return root / "ration" / "cache.json"


def _collect_adapter(
    provider: str,
    credentials_path: Path,
    collector: Callable[[Path], list[QuotaWindow]],
) -> list[QuotaWindow]:
    """Keep an unavailable provider from hiding independent current quota rows."""
    try:
        return collector(credentials_path)
    except (OSError, ValueError, TypeError):
        return [
            QuotaWindow(
                provider=provider,
                label="status",
                used_percent=None,
                resets_in="source unavailable",
                source="unavailable",
            )
        ]


def collect_windows(
    fixture_paths: list[Path],
    claude_credentials: Path | None = None,
    claude_collector: Callable[[Path], list[QuotaWindow]] = collect_claude_windows,
    codex_credentials: Path | None = None,
    codex_collector: Callable[[Path], list[QuotaWindow]] = collect_codex_windows,
    kimi_credentials: Path | None = None,
    kimi_collector: Callable[[Path], list[QuotaWindow]] = collect_kimi_windows,
    minimax_key: Path | None = None,
    minimax_collector: Callable[[Path], list[QuotaWindow]] = collect_minimax_windows,
    gemini_credentials: Path | None = None,
    gemini_collector: Callable[[Path], list[QuotaWindow]] = collect_gemini_windows,
) -> list[QuotaWindow]:
    """Combine non-secret fixture feeds and explicit OAuth provider adapters."""
    windows: list[QuotaWindow] = []
    for path in fixture_paths:
        _, fixture_windows = _load_fixture(path)
        windows.extend(fixture_windows)
    if claude_credentials is not None:
        windows.extend(_collect_adapter("Claude", claude_credentials, claude_collector))
    if codex_credentials is not None:
        windows.extend(_collect_adapter("Codex", codex_credentials, codex_collector))
    if kimi_credentials is not None:
        windows.extend(_collect_adapter("Kimi", kimi_credentials, kimi_collector))
    if minimax_key is not None:
        try:
            windows.extend(minimax_collector(minimax_key))
        except (OSError, ValueError, TypeError):
            windows.append(
                QuotaWindow(
                    provider="MiniMax",
                    label="5-hour",
                    used_percent=None,
                    resets_in="source unavailable",
                    source="unavailable",
                )
            )
    if gemini_credentials is not None:
        windows.extend(_collect_adapter("Gemini", gemini_credentials, gemini_collector))
    return windows


def _configured_adapter_rows(
    provider: ProviderConfig,
    collector: Callable[[Path], list[QuotaWindow]],
) -> list[QuotaWindow]:
    """Map a provider adapter to configured display metadata and expected windows.

    Forwards every field the adapter produced for the matching label — including
    ``used_dollars`` / ``limit_dollars`` for paid-overage buckets — so the dollar
    branch in the renderer can take over.

    A collector that returns ``[]`` is still treated as "no data" and filled
    with ``unavailable`` rows for the configured windows. Exceptions are
    *not* caught here — ``_collect_provider_windows`` isolates per-provider
    failures so a single bad upstream does not abort the whole refresh.
    """
    if provider.credential_path is None:
        actual_rows: list[QuotaWindow] = []
    else:
        actual_rows = collector(provider.credential_path)
    by_label = {row.label: row for row in actual_rows}
    rows: list[QuotaWindow] = []
    for label in provider.windows:
        if label in by_label:
            source_row = by_label[label]
            rows.append(
                QuotaWindow(
                    provider=provider.display_name,
                    label=label,
                    used_percent=source_row.used_percent,
                    resets_in=source_row.resets_in,
                    source=source_row.source,
                    used_dollars=source_row.used_dollars,
                    limit_dollars=source_row.limit_dollars,
                )
            )
        else:
            rows.append(
                QuotaWindow(
                    provider=provider.display_name,
                    label=label,
                    used_percent=None,
                    resets_in="source unavailable",
                    source="unavailable",
                )
            )
    return rows


def _collect_provider_windows(
    provider: ProviderConfig,
    claude_collector: Callable[[Path], list[QuotaWindow]],
    codex_collector: Callable[[Path], list[QuotaWindow]],
    minimax_collector: Callable[[Path], list[QuotaWindow]],
    kimi_collector: Callable[[Path], list[QuotaWindow]],
    gemini_collector: Callable[[Path], list[QuotaWindow]] = collect_gemini_windows,
) -> list[QuotaWindow]:
    """Try one provider; on failure return its configured windows as unavailable
    so one rate-limited or unreachable upstream cannot block the rest of the
    configured sources from refreshing.
    """
    try:
        if provider.adapter == "manual":
            return configured_manual_windows(provider)
        if provider.adapter == "claude_oauth":
            return _configured_adapter_rows(provider, claude_collector)
        if provider.adapter == "codex_oauth":
            return _configured_adapter_rows(provider, codex_collector)
        if provider.adapter == "minimax_oauth":
            return _minimax_configured_rows(provider, minimax_collector)
        if provider.adapter == "kimi_oauth":
            return _configured_adapter_rows(provider, kimi_collector)
        if provider.adapter == "gemini_oauth":
            return _configured_adapter_rows(provider, gemini_collector)
        return [
            QuotaWindow(
                provider=provider.display_name,
                label=label,
                used_percent=None,
                resets_in="source unavailable",
                source="unavailable",
            )
            for label in provider.windows
        ]
    except (OSError, ValueError, TypeError):
        return [
            QuotaWindow(
                provider=provider.display_name,
                label=label,
                used_percent=None,
                resets_in="source unavailable",
                source="unavailable",
            )
            for label in provider.windows
        ]


def collect_configured_windows(
    config: DashboardConfig,
    claude_collector: Callable[[Path], list[QuotaWindow]] = collect_claude_windows,
    codex_collector: Callable[[Path], list[QuotaWindow]] = collect_codex_windows,
    minimax_collector: Callable[[Path], list[QuotaWindow]] = collect_minimax_windows,
    kimi_collector: Callable[[Path], list[QuotaWindow]] = collect_kimi_windows,
    gemini_collector: Callable[[Path], list[QuotaWindow]] = collect_gemini_windows,
) -> list[QuotaWindow]:
    """Collect configured sources with per-provider isolation.

    A transient failure on any single provider (e.g., a 429 on Claude) is
    captured as ``unavailable`` rows for *that* provider only — Codex, MiniMax,
    Kimi, and Gemini continue refreshing normally. When every provider fails,
    the cache layer (``refresh_or_cache``) detects the all-unknown result and
    falls back to the last-known-good snapshot instead of overwriting it.
    """
    windows: list[QuotaWindow] = []
    for provider in config.providers:
        windows.extend(
            _collect_provider_windows(
                provider,
                claude_collector,
                codex_collector,
                minimax_collector,
                kimi_collector,
                gemini_collector,
            )
        )
    return windows


def _minimax_configured_rows(
    provider: ProviderConfig,
    collector: Callable[[Path], list[QuotaWindow]],
) -> list[QuotaWindow]:
    """Map MiniMax provider windows exactly like ``_configured_adapter_rows``;
    kept as a separate helper for clarity and for the MiniMax-specific tests."""
    if provider.credential_path is None:
        actual_rows: list[QuotaWindow] = []
    else:
        actual_rows = collector(provider.credential_path)
    by_label = {row.label: row for row in actual_rows}
    rows: list[QuotaWindow] = []
    for label in provider.windows:
        if label in by_label:
            source_row = by_label[label]
            rows.append(
                QuotaWindow(
                    provider=provider.display_name,
                    label=label,
                    used_percent=source_row.used_percent,
                    resets_in=source_row.resets_in,
                    source=source_row.source,
                    used_dollars=source_row.used_dollars,
                    limit_dollars=source_row.limit_dollars,
                )
            )
        else:
            rows.append(
                QuotaWindow(
                    provider=provider.display_name,
                    label=label,
                    used_percent=None,
                    resets_in="source unavailable",
                    source="unavailable",
                )
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render a fixed-height local subscription quota frame."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        action="append",
        default=[],
        help="Quota JSON file; may be repeated to combine providers.",
    )
    parser.add_argument(
        "--providers-config",
        type=Path,
        help="Provider entries, display metadata, credential references, and refresh frequency JSON.",
    )
    parser.add_argument(
        "--claude",
        action="store_true",
        help="Opt in to the experimental local Claude Code OAuth adapter.",
    )
    parser.add_argument(
        "--claude-credentials",
        type=Path,
        default=Path.home() / ".claude" / ".credentials.json",
        help="Local Claude Code OAuth credentials path (read only).",
    )
    parser.add_argument(
        "--codex",
        action="store_true",
        help="Opt in to the experimental local Codex CLI OAuth adapter.",
    )
    parser.add_argument(
        "--codex-credentials",
        type=Path,
        default=Path.home() / ".codex" / "auth.json",
        help="Local Codex CLI OAuth credentials path (read only).",
    )
    parser.add_argument(
        "--kimi",
        action="store_true",
        help="Opt in to the experimental local Kimi CLI OAuth adapter.",
    )
    parser.add_argument(
        "--kimi-credentials",
        type=Path,
        default=Path.home() / ".kimi" / "credentials" / "kimi-code.json",
        help="Local Kimi CLI OAuth credentials path (refreshed in place when expired).",
    )
    parser.add_argument(
        "--minimax",
        action="store_true",
        help="Opt in to the MiniMax Coding Plan Subscription Key adapter.",
    )
    parser.add_argument(
        "--minimax-key",
        type=Path,
        default=Path.home() / ".minimax" / "subscription.key",
        help="Local MiniMax Subscription Key file path (read only).",
    )
    parser.add_argument(
        "--gemini",
        action="store_true",
        help="Opt in to the experimental local Gemini OAuth adapter.",
    )
    parser.add_argument(
        "--gemini-credentials",
        type=Path,
        default=Path.home() / ".gemini" / "credentials.json",
        help="Local Gemini OAuth credentials path (refreshed in place when expired).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=default_cache_path(),
        help="Credential-free last-known-good snapshot path.",
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--refresh-seconds", type=float)
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--no-colour", action="store_true")
    args = parser.parse_args()

    if not args.fixture and not args.claude and not args.codex and not args.kimi and not args.minimax and not args.gemini and args.providers_config is None:
        parser.error(
            "choose --providers-config, a --fixture, or an opt-in provider adapter"
        )
    if args.providers_config is not None and (args.fixture or args.claude or args.codex or args.kimi or args.minimax or args.gemini):
        parser.error("--providers-config cannot be combined with --fixture, --claude, --codex, --kimi, --minimax, or --gemini")
    if args.refresh_seconds is not None and args.refresh_seconds < 0:
        parser.error("--refresh-seconds cannot be negative")
    if args.iterations is not None and args.iterations < 1:
        parser.error("--iterations must be at least 1")
    if args.once and args.watch:
        parser.error("choose either --once or --watch")

    dashboard_config = (
        load_dashboard_config(args.providers_config)
        if args.providers_config is not None
        else None
    )
    refresh_seconds = (
        args.refresh_seconds
        if args.refresh_seconds is not None
        else (dashboard_config.refresh_minutes * 60 if dashboard_config is not None else 180)
    )

    if dashboard_config is not None:
        refresher: Callable[[], list[QuotaWindow]] = lambda: collect_configured_windows(
            dashboard_config
        )
    else:
        refresher = lambda: collect_windows(
            fixture_paths=args.fixture,
            claude_credentials=args.claude_credentials if args.claude else None,
            codex_credentials=args.codex_credentials if args.codex else None,
            kimi_credentials=args.kimi_credentials if args.kimi else None,
            minimax_key=args.minimax_key if args.minimax else None,
            gemini_credentials=args.gemini_credentials if args.gemini else None,
        )

    watch = args.watch
    iterations = args.iterations if watch else 1
    completed = 0
    try:
        while iterations is None or completed < iterations:
            # One tick may draw several times: if the frame comes back degraded
            # (any 'source unavailable' row, or a fully stale/cached fallback)
            # re-attempt on the short escalating schedule below rather than
            # waiting the full refresh interval. The very first attempt is
            # immediate; each degraded result waits 1s then 5s before retrying,
            # for three attempts total. A healthy frame stops the escalation and
            # the loop sleeps the normal interval before the next tick.
            for extra_wait in (0.0, *_DEGRADED_RETRY_SCHEDULE):
                if extra_wait:
                    time.sleep(extra_wait)
                refreshed_at, windows, stale = refresh_or_cache(
                    args.cache,
                    refresher=refresher,
                    refreshed_at=_format_refresh_time(),
                )
                frame = render_frame(
                    windows=windows,
                    refreshed_at=refreshed_at,
                    colour=not args.no_colour,
                )
                if watch:
                    sys.stdout.write(refresh_sequence(frame))
                else:
                    sys.stdout.write(frame + "\n")
                sys.stdout.flush()
                if not stale:
                    break
            completed += 1
            if watch and (iterations is None or completed < iterations):
                time.sleep(refresh_seconds)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
