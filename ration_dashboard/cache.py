"""Credential-free last-known-good cache for terminal quota rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from .render import QuotaWindow


# Fields that belong to the persisted logical record. Anything outside this
# whitelist on a ``QuotaWindow`` (e.g. ``cached_at``) is treated as runtime
# state and never written to disk.
_PERSISTED_FIELDS = (
    "provider",
    "label",
    "used_percent",
    "resets_in",
    "source",
    "used_dollars",
    "limit_dollars",
    "elapsed_percent",
)


def _window_to_payload(window: QuotaWindow) -> dict[str, object]:
    """Serialise one window preserving every field the renderer relies on."""
    return {field: getattr(window, field) for field in _PERSISTED_FIELDS}


def save_cache(path: Path, refreshed_at: str, windows: list[QuotaWindow]) -> None:
    """Persist only rendered quota metadata; credentials are never accepted here."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "refreshed_at": refreshed_at,
        "windows": [_window_to_payload(window) for window in windows],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_cache(path: Path) -> tuple[str, list[QuotaWindow]]:
    """Load a previously rendered snapshot without interpreting arbitrary fields.

    Older cache files may omit optional dollar or elapsed-time metadata; those
    windows load with ``None`` for the missing values.
    Runtime fields like ``cached_at`` are never persisted or loaded; they are stamped
    on the fly by the per-key merge in ``refresh_or_cache``.
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    refreshed_at = payload["refreshed_at"]
    windows: list[QuotaWindow] = []
    for entry in payload["windows"]:
        kwargs = {field: entry.get(field) for field in _PERSISTED_FIELDS}
        windows.append(QuotaWindow(**kwargs))
    return refreshed_at, windows


def _try_load_cache(path: Path) -> tuple[str, list[QuotaWindow]] | None:
    """Return the cached snapshot, or ``None`` if it is missing or unreadable.

    Used by ``refresh_or_cache`` when it wants to overlay new refresh
    results onto the previous good snapshot \u2014 a missing or unreadable file
    should not propagate as an exception; the merge simply becomes a no-op.
    """
    try:
        return load_cache(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _renders_as_unknown(window: QuotaWindow) -> bool:
    """Return True when this window would show ``unknown`` to the user.

    Adapter-backed rows with ``source == "unavailable"`` qualify, as do
    manual entries the operator has not populated (``used_percent is None``).
    """
    if window.source == "unavailable":
        return True
    if window.source == "manual" and window.used_percent is None:
        return True
    return False


def _all_unknown(windows: list[QuotaWindow]) -> bool:
    """Return True when every rendered cell would say ``unknown``.

    A fully-unknown refresh triggers the full-cache fallback \u2014 the
    last-known-good snapshot is more useful than blanks \u2014 and is not used
    as the merged display either, because there is nothing fresh to overlay.
    """
    return bool(windows) and all(_renders_as_unknown(window) for window in windows)


# Backwards-compatible alias; older imports / tests still resolve.
_all_unavailable = _all_unknown


def _merge_windows(
    new_windows: list[QuotaWindow],
    cached_at: str,
    cached_windows: list[QuotaWindow],
) -> list[QuotaWindow]:
    """Overlay new refresh on the cached snapshot, per ``(provider, label)`` key.

    For every new row the merge prefers the new value. When the new row is
    degraded (``source == "unavailable"``) but the cache still holds a real
    value for the same key, the cached value is preserved and stamped with
    ``cached_at`` so the renderer can label it ``(cached HH:MM)`` rather
    than erasing useful history on every transient failure.

    A ``(provider, label)`` present in the cache but absent from the new
    refresh (e.g. the operator removed a window from their config) is
    dropped \u2014 the cache converges on the configured set.
    """
    cached_by_key = {(w.provider, w.label): w for w in cached_windows}
    merged: list[QuotaWindow] = []
    for window in new_windows:
        key = (window.provider, window.label)
        if window.source == "unavailable":
            cached = cached_by_key.get(key)
            if cached is not None and cached.source != "unavailable":
                merged.append(
                    QuotaWindow(
                        provider=cached.provider,
                        label=cached.label,
                        used_percent=cached.used_percent,
                        resets_in=cached.resets_in,
                        source=cached.source,
                        used_dollars=cached.used_dollars,
                        limit_dollars=cached.limit_dollars,
                        cached_at=cached_at,
                        elapsed_percent=cached.elapsed_percent,
                    )
                )
                continue
        merged.append(window)
    return merged


def refresh_or_cache(
    path: Path,
    refresher: Callable[[], list[QuotaWindow]],
    refreshed_at: str,
) -> tuple[str, list[QuotaWindow], bool]:
    """Refresh rows, preserving cached-good values when a single provider fails.

    The refresh path overlays new refresh results onto the cached snapshot on a
    per-(provider, label) basis. The combination means:

    1. **Total failure** (refresher raised, or every rendered cell is
       ``unknown``): return the entire cached snapshot with a ``(stale)``
       timestamp \u2014 the operator sees last-known-good rows for every provider.

    2. **Partial failure** (e.g. Claude is rate-limited but Codex, MiniMax,
       and the manual providers are healthy): the merged view shows fresh
       rows for the healthy providers alongside the *previously cached real*
       values for Claude, each stamped with ``cached_at`` so the renderer can
       append ``(cached HH:MM)`` to the stale rows. The merge result is
       then persisted \u2014 Claude never goes blank between consecutive
       rate-limit windows.

    3. **No prior cache, partial failure**: there is nothing to fall back to
       so the degraded rows render as ``source unavailable``.
    """
    try:
        new_windows = refresher()
    except (OSError, ValueError, json.JSONDecodeError):
        cached_snapshot = _try_load_cache(path)
        if cached_snapshot is None:
            return (
                f"{refreshed_at} (unavailable)",
                [
                    QuotaWindow(
                        provider="Dashboard",
                        label="status",
                        used_percent=None,
                        resets_in="source unavailable",
                        source="unavailable",
                    )
                ],
                True,
            )
        cached_at, cached_windows = cached_snapshot
        return f"{cached_at} (stale)", cached_windows, True

    cached_snapshot = _try_load_cache(path)
    if cached_snapshot is None:
        if _all_unknown(new_windows):
            return f"{refreshed_at} (unavailable)", new_windows, True
        save_cache(path, refreshed_at=refreshed_at, windows=new_windows)
        return refreshed_at, new_windows, False

    cached_at, cached_windows = cached_snapshot
    merged = _merge_windows(new_windows, cached_at, cached_windows)

    if _all_unknown(merged):
        return f"{cached_at} (stale)", cached_windows, True

    save_cache(path, refreshed_at=refreshed_at, windows=merged)
    any_stale = any(window.cached_at is not None for window in merged)
    if any_stale:
        return f"{refreshed_at} (partial)", merged, True
    return refreshed_at, merged, False
