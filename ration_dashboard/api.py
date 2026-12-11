"""Programmatic query API over configured provider quota windows.

The dashboard renders a frame for a human to read. This module exposes the
same underlying data as plain Python structures so a script, an agent, or
another tool can *ask questions* about remaining capacity instead of parsing
the rendered frame.

Three questions are answered here:

``list_model_names``
    Which models are configured at all.

``query_models``
    Every configured model with each of its quota windows (``5-hour``,
    ``weekly``, ``extra-usage``, ...).

``query_model``
    One model by name.

A note on the word *model*: the underlying configuration calls these entries
"providers" (Claude, Codex, Kimi, ...). Each configured entry is one
addressable quota source, which is what a caller asking "which models can I
use right now" means. ``ModelUsage.id`` / ``.display_name`` mirror the
provider config, and lookup by name accepts either, case-insensitively.

Collection reuses ``collect_configured_windows`` and the last-known-good
cache, so a query sees exactly what the dashboard would render — including
per-provider failure isolation and cached fallback values — rather than
issuing its own uncoordinated upstream calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .cache import refresh_or_cache
from .config import DashboardConfig, load_dashboard_config
from .render import QuotaWindow


# Canonical window labels the API promises to surface for a model when the
# provider is configured for them. Anything else a provider defines (e.g.
# ``weekly-opus``, ``daily``) is still returned verbatim in ``windows``; this
# tuple only drives the convenience accessors below.
FIVE_HOUR = "5-hour"
WEEKLY = "weekly"
EXTRA_USAGE = "extra-usage"


@dataclass(frozen=True)
class WindowUsage:
    """One quota window for one model, in machine-readable form.

    ``used_percent`` is ``None`` when the value is genuinely unknown — the
    upstream was unavailable and no cached reading exists, or a manual entry
    was never populated. Callers deciding whether to route work to a model
    must treat ``None`` as "unknown", not as "0% used".

    ``used_dollars`` / ``limit_dollars`` are populated only for paid-overage
    buckets (Claude's ``extra-usage``), which are measured in currency rather
    than percent. ``cached_at`` is set when this reading came from the
    last-known-good snapshot rather than the just-completed refresh.
    """

    label: str
    used_percent: int | None
    remaining_percent: int | None
    resets_in: str | None
    source: str
    used_dollars: float | None = None
    limit_dollars: float | None = None
    cached_at: str | None = None
    elapsed_percent: float | None = None

    @property
    def available(self) -> bool:
        """True when this window carries a real reading (fresh or cached)."""
        return self.source != "unavailable" and (
            self.used_percent is not None or self.used_dollars is not None
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "used_percent": self.used_percent,
            "remaining_percent": self.remaining_percent,
            "resets_in": self.resets_in,
            "source": self.source,
            "used_dollars": self.used_dollars,
            "limit_dollars": self.limit_dollars,
            "cached_at": self.cached_at,
            "elapsed_percent": self.elapsed_percent,
            "available": self.available,
        }


@dataclass(frozen=True)
class ModelUsage:
    """Every configured quota window for a single model."""

    id: str
    display_name: str
    adapter: str
    windows: tuple[WindowUsage, ...] = field(default_factory=tuple)

    def window(self, label: str) -> WindowUsage | None:
        """Return one window by label, case-insensitively, or ``None``."""
        wanted = label.strip().lower()
        for window in self.windows:
            if window.label.lower() == wanted:
                return window
        return None

    @property
    def five_hour(self) -> WindowUsage | None:
        return self.window(FIVE_HOUR)

    @property
    def weekly(self) -> WindowUsage | None:
        return self.window(WEEKLY)

    @property
    def extra_usage(self) -> WindowUsage | None:
        return self.window(EXTRA_USAGE)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "adapter": self.adapter,
            "windows": [window.to_dict() for window in self.windows],
        }


@dataclass(frozen=True)
class UsageSnapshot:
    """The result of one query: every model, plus refresh provenance."""

    refreshed_at: str
    stale: bool
    models: tuple[ModelUsage, ...] = field(default_factory=tuple)

    def model(self, name: str) -> ModelUsage | None:
        """Look up one model by id or display name, case-insensitively."""
        wanted = name.strip().lower()
        for model in self.models:
            if model.id.lower() == wanted or model.display_name.lower() == wanted:
                return model
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "refreshed_at": self.refreshed_at,
            "stale": self.stale,
            "models": [model.to_dict() for model in self.models],
        }


class UnknownModelError(LookupError):
    """Raised when a queried model name is not present in the configuration.

    Carries the configured names so a caller (or the CLI) can show the valid
    options rather than making the user guess.
    """

    def __init__(self, name: str, known: list[str]) -> None:
        self.name = name
        self.known = known
        super().__init__(
            f"unknown model {name!r}; configured models: {', '.join(known) or 'none'}"
        )


def _remaining_percent(used_percent: int | None) -> int | None:
    return None if used_percent is None else max(0, min(100, 100 - used_percent))


def _window_usage(window: QuotaWindow) -> WindowUsage:
    return WindowUsage(
        label=window.label,
        used_percent=window.used_percent,
        remaining_percent=_remaining_percent(window.used_percent),
        resets_in=window.resets_in,
        source=window.source,
        used_dollars=window.used_dollars,
        limit_dollars=window.limit_dollars,
        cached_at=window.cached_at,
        elapsed_percent=window.elapsed_percent,
    )


def list_model_names(config: DashboardConfig) -> list[str]:
    """Return configured model ids in configuration order.

    This performs no network access and needs no credentials — it answers
    "what could I ask about" from configuration alone.
    """
    return [provider.id for provider in config.providers]


def build_snapshot(
    config: DashboardConfig,
    refreshed_at: str,
    stale: bool,
    windows: list[QuotaWindow],
) -> UsageSnapshot:
    """Group already-collected rows back onto their configured models.

    Rows are matched to providers by ``display_name``, which is the value the
    collection layer stamps onto every row it produces. A provider that
    produced no rows at all still appears, with an empty ``windows`` tuple,
    so the model list stays stable regardless of upstream health.
    """
    by_provider: dict[str, list[QuotaWindow]] = {}
    for window in windows:
        by_provider.setdefault(window.provider, []).append(window)

    models = tuple(
        ModelUsage(
            id=provider.id,
            display_name=provider.display_name,
            adapter=provider.adapter,
            windows=tuple(
                _window_usage(window)
                for window in by_provider.get(provider.display_name, [])
            ),
        )
        for provider in config.providers
    )
    return UsageSnapshot(refreshed_at=refreshed_at, stale=stale, models=models)


def query_models(
    config: DashboardConfig,
    cache_path: Path,
    refresher: Callable[[], list[QuotaWindow]],
    refreshed_at: str,
) -> UsageSnapshot:
    """Collect current usage for every configured model.

    Goes through ``refresh_or_cache`` so a query benefits from the same
    last-known-good fallback as the dashboard: a provider that is briefly
    rate-limited reports its cached reading (flagged via ``cached_at``)
    instead of dropping to ``unknown``.
    """
    resolved_at, windows, stale = refresh_or_cache(
        cache_path,
        refresher=refresher,
        refreshed_at=refreshed_at,
    )
    return build_snapshot(config, resolved_at, stale, windows)


def query_model(
    name: str,
    config: DashboardConfig,
    cache_path: Path,
    refresher: Callable[[], list[QuotaWindow]],
    refreshed_at: str,
) -> tuple[ModelUsage, UsageSnapshot]:
    """Collect usage and return a single model by id or display name.

    Raises ``UnknownModelError`` when the name is not configured. The full
    snapshot is returned alongside the model so a caller still has the
    refresh provenance (``refreshed_at`` / ``stale``) for the reading.
    """
    snapshot = query_models(config, cache_path, refresher, refreshed_at)
    model = snapshot.model(name)
    if model is None:
        raise UnknownModelError(name, list_model_names(config))
    return model, snapshot


def load_config(path: Path) -> DashboardConfig:
    """Convenience re-export so API callers need only import this module."""
    return load_dashboard_config(path)
