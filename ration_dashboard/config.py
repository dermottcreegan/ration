"""Credential-free dashboard provider configuration."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any

from .render import QuotaWindow


@dataclass(frozen=True)
class ProviderConfig:
    """Display and adapter metadata; deliberately contains no OAuth token values."""

    id: str
    display_name: str
    adapter: str
    usage_endpoint: str | None
    credential_path: Path | None
    group_id: str | None
    windows: tuple[str, ...]
    manual_usage: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class DashboardConfig:
    refresh_minutes: int
    providers: tuple[ProviderConfig, ...]


def _credential_path(value: object) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("credential_path must be a non-empty path string")
    return Path(value).expanduser()


def load_dashboard_config(path: Path) -> DashboardConfig:
    """Load public metadata and local credential *references*, never secret values."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("dashboard config must be a JSON object")
    refresh_minutes = payload.get("refresh_minutes", 5)
    if not isinstance(refresh_minutes, int) or refresh_minutes < 1:
        raise ValueError("refresh_minutes must be a positive integer")
    raw_providers = payload.get("providers")
    if not isinstance(raw_providers, list) or not raw_providers:
        raise ValueError("providers must be a non-empty list")

    providers: list[ProviderConfig] = []
    for raw in raw_providers:
        if not isinstance(raw, dict):
            raise ValueError("each provider must be a JSON object")
        if any("oauth" in key.lower() and "path" not in key.lower() for key in raw):
            raise ValueError("inline OAuth secret fields are not allowed; use credential_path")
        provider_id = raw.get("id")
        display_name = raw.get("display_name")
        adapter = raw.get("adapter", "manual")
        windows = raw.get("windows", [])
        if not all(isinstance(value, str) and value for value in (provider_id, display_name, adapter)):
            raise ValueError("provider id, display_name, and adapter must be non-empty strings")
        if not isinstance(windows, list) or not all(isinstance(window, str) and window for window in windows):
            raise ValueError("provider windows must be a list of non-empty strings")
        endpoint = raw.get("usage_endpoint")
        if endpoint is not None and (not isinstance(endpoint, str) or not endpoint.startswith("https://")):
            raise ValueError("usage_endpoint must be an HTTPS URL when supplied")
        group_id = raw.get("group_id")
        if group_id is not None and not isinstance(group_id, str):
            raise ValueError("group_id must be a string when supplied")
        manual_usage = raw.get("manual_usage", {})
        if not isinstance(manual_usage, dict):
            raise ValueError("manual_usage must be an object keyed by window label")
        for label, value in manual_usage.items():
            if label not in windows or not isinstance(value, dict):
                raise ValueError("manual_usage must contain objects for configured windows only")
            used_percent = value.get("used_percent")
            if used_percent is not None and (not isinstance(used_percent, int) or not 0 <= used_percent <= 100):
                raise ValueError("manual used_percent must be an integer from 0 to 100")
            elapsed_percent = value.get("elapsed_percent")
            if elapsed_percent is not None and (
                isinstance(elapsed_percent, bool)
                or not isinstance(elapsed_percent, (int, float))
                or not 0 <= elapsed_percent <= 100
                or not math.isfinite(elapsed_percent)
            ):
                raise ValueError("manual elapsed_percent must be a finite number from 0 to 100 or null")
            reset = value.get("resets_in")
            if reset is not None and not isinstance(reset, str):
                raise ValueError("manual resets_in must be a string or null")
        providers.append(
            ProviderConfig(
                id=provider_id,
                display_name=display_name,
                adapter=adapter,
                usage_endpoint=endpoint,
                credential_path=_credential_path(raw.get("credential_path")),
                group_id=group_id,
                windows=tuple(windows),
                manual_usage=manual_usage,
            )
        )
    return DashboardConfig(refresh_minutes=refresh_minutes, providers=tuple(providers))


def configured_manual_windows(provider: ProviderConfig) -> list[QuotaWindow]:
    """Build manual rows for one provider, preserving its configured window order."""
    return [
        QuotaWindow(
            provider=provider.display_name,
            label=label,
            used_percent=provider.manual_usage.get(label, {}).get("used_percent"),
            resets_in=provider.manual_usage.get(label, {}).get("resets_in"),
            source="manual",
            elapsed_percent=provider.manual_usage.get(label, {}).get("elapsed_percent"),
        )
        for label in provider.windows
    ]


def configured_windows(config: DashboardConfig) -> list[QuotaWindow]:
    """Build credential-free manual rows; adapter-backed rows are collected separately."""
    windows: list[QuotaWindow] = []
    for provider in config.providers:
        if provider.adapter == "manual":
            windows.extend(configured_manual_windows(provider))
    return windows
