"""Render fixed-height subscription quota frames for terminal panes."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class QuotaWindow:
    provider: str
    label: str
    used_percent: int | None
    resets_in: str | None
    source: str
    # Optional dollar figures for paid-overage buckets (e.g. Claude `extra_usage`).
    # When both are populated, the renderer prefers dollar display over percent.
    used_dollars: float | None = None
    limit_dollars: float | None = None
    # ``cached_at`` is *runtime state*, not part of the persisted logical
    # cache record. The cache layer stamps a row with ``cached_at`` when the
    # value comes from a previous good snapshot rather than the just-completed
    # refresh (e.g. Claude was rate-limited this cycle). The renderer uses it
    # to append ``(cached HH:MM)`` so the operator can see how old the data is.
    cached_at: str | None = None
    # Elapsed share of the quota period at the same instant as the usage reading.
    # None when the provider supplies no reliable reset or window duration.
    elapsed_percent: float | None = None


# Session-column display overrides. The lookup key is the canonical (lowercase,
# hyphen-separated) label that appears in ``provider.windows`` and in adapter
# output; the value is the human-friendly text rendered in the fixed-width
# session column.
_SESSION_LABEL_OVERRIDES: dict[str, str] = {
    "weekly": "Weekly",
    "weekly-opus": "Opus Wkly",
    "weekly-sonnet": "Sonnet Wkly",
    "weekly-oauth": "OAuth Wkly",
    "extra-usage": "Extra Usage",
}


def _session_label(label: str) -> str:
    return _SESSION_LABEL_OVERRIDES.get(label.lower(), label)


def _bar(percent: float | None, segments: int = 10, display: str = "paired") -> str:
    """Render solid fractional cells, classic hashes, or horizontal lines."""
    if percent is None or not math.isfinite(percent):
        return "?" * segments if display == "lines" else "[" + ("?" * segments) + "]"
    if display in ("classic", "lines"):
        filled = round(max(0, min(100, percent)) * segments / 100)
        if display == "lines":
            return "▂" * filled + "▁" * (segments - filled)
        return "[" + "#" * filled + "." * (segments - filled) + "]"
    eighths = round(max(0, min(100, percent)) * segments * 8 / 100)
    filled, fraction = divmod(eighths, 8)
    partial = " ▏▎▍▌▋▊▉"[fraction] if fraction else ""
    return "[" + "█" * filled + partial + " " * (segments - filled - bool(fraction)) + "]"


def _colour_bar(
    bar: str, used_percent: float | None, colour: bool, time: bool = False,
) -> str:
    if not colour:
        return bar
    if used_percent is None:
        code = 90
    elif time:
        code = 36
    elif used_percent < 50:
        code = 32
    elif used_percent < 80:
        code = 33
    else:
        code = 31
    # Explicit RGB keeps line-meter colours independent of dim ANSI palettes.
    palette = {32: "38;2;0;230;118", 33: "38;2;255;183;77", 31: "38;2;255;92;108"}
    colour_code = palette[code] if "▂" in bar and not time else str(code)
    if "▁" in bar:
        filled, _, rest = bar.partition("▁")
        return f"\x1b[{colour_code}m{filled}\x1b[0m\x1b[90m▁{rest}\x1b[0m"
    return f"\x1b[{colour_code}m{bar}\x1b[0m"


def _format_usage(window: QuotaWindow) -> tuple[str, int | None]:
    """Return usage text and the percentage shown by the solid bar."""
    used_dollars = window.used_dollars
    limit_dollars = window.limit_dollars
    if (
        isinstance(used_dollars, (int, float))
        and isinstance(limit_dollars, (int, float))
        and limit_dollars > 0
    ):
        bar_percent = round(float(used_dollars) * 100 / float(limit_dollars))
        text = f"${used_dollars:.2f} of ${limit_dollars:.2f}"
        return text, bar_percent
    if window.used_percent is not None:
        text = f"{window.used_percent}% used  {100 - window.used_percent}% left"
        return text, window.used_percent
    return "unknown used  unknown left", None


def _format_reset(window: QuotaWindow) -> str:
    """Build the ``reset`` cell text, appending ``(cached HH:MM)`` for stale rows.

    When the window has no reset information (``resets_in`` is ``None``,
    empty, or carries the legacy ``"reset unknown"`` sentinel) we surface
    a short ``"n/a"`` placeholder rather than letting the cell stretch
    past the right margin that the time-format rows (e.g. ``4h 22m``)
    define.

    ``cached_at`` arrives as a full timestamp like ``"12:43:21 GMT Daylight
    Time"``; we keep just the ``HH:MM`` portion so the column stays compact.
    """
    base = window.resets_in
    if base is None or base == "" or base == "reset unknown":
        base = "n/a"
    if window.cached_at is None:
        return base
    head = window.cached_at.split(":", 2)
    hhmm = ":".join(head[:2]) if len(head) >= 2 else window.cached_at
    return f"{base}  (cached {hhmm})"


def render_frame(
    windows: list[QuotaWindow],
    refreshed_at: str,
    colour: bool = False,
    display: str = "paired",
) -> str:
    """Render classic single rows or paired usage/time bars per quota.

    Usage and elapsed time are readings from the same snapshot. A longer
    usage bar means consumption is ahead of a uniform quota-period schedule.
    Unknown timing never implies zero elapsed time.
    """
    if display not in ("classic", "paired", "lines"):
        raise ValueError("display must be 'classic', 'paired', or 'lines'")
    classic = display == "classic"
    session_width = max(
        13, max((len(_session_label(w.label)) + 2 for w in windows), default=13)
    )
    header = f"{'Provider':<10}{'Session':<{session_width}}{'Metric':<8}Progress / remaining"
    if classic:
        header = f"{'Provider':<10}{'Session':<{session_width}}Usage{' ' * 29}Reset"
    last_refresh = f"Last Refresh: {refreshed_at}"

    # Group consecutive windows by provider, preserving input order.
    grouped: list[list[QuotaWindow]] = []
    current_block: list[QuotaWindow] = []
    current_provider: str | None = None
    for window in windows:
        if window.provider != current_provider:
            if current_block:
                grouped.append(current_block)
            current_block = [window]
            current_provider = window.provider
        else:
            current_block.append(window)
    if current_block:
        grouped.append(current_block)

    # Keep grouping, status, and refresh metadata identical in both modes.
    lines = [header, ""]
    for block_index, block in enumerate(grouped):
        if block_index > 0:
            lines.append("")
        for index, window in enumerate(block):
            provider_label = window.provider if index == 0 else ""
            usage, bar_percent = _format_usage(window)
            reset = _format_reset(window)
            bar = _colour_bar(_bar(bar_percent, display=display), bar_percent, colour)
            prefix = f"{provider_label:<10}{_session_label(window.label):<{session_width}}"
            if classic:
                lines.append(f"{prefix}{bar} {usage:<18}   {reset}")
                continue
            lines.append(f"{prefix}{'Used':<8}{bar} {usage}")
            elapsed = window.elapsed_percent
            if elapsed is not None and not math.isfinite(elapsed):
                elapsed = None
            if elapsed is not None:
                elapsed = max(0, min(100, elapsed))
            time_bar = _colour_bar(
                _bar(elapsed, display=display), elapsed, colour, time=True,
            )
            time_text = "time unknown" if elapsed is None else f"{elapsed:.0f}% elapsed"
            remaining, marker, cached = reset.partition("  (cached ")
            if remaining != "n/a":
                suffix = " left" if remaining != "source unavailable" else ""
                time_text += f"; {remaining}{suffix}"
            if elapsed is not None and bar_percent is not None:
                delta = round(bar_percent - elapsed)
                pace = "on pace" if delta == 0 else f"{abs(delta)}pp {'ahead' if delta > 0 else 'behind'}"
                time_text += f"; {pace}"
            if marker:
                time_text += marker + cached
            lines.append(
                f"{'':<{10 + session_width}}{'Elapsed':<8}{time_bar} {time_text}"
            )
    lines += ["", last_refresh]

    # An unavailable row with no cached reading anywhere in the frame means the
    # cache has nothing to offer yet — almost always a first run that coincided
    # with a rate limit or network blip. Say so once, so the state is not
    # mistaken for a broken install or bad credentials. A frame that does carry
    # a cached row needs no hint: those rows explain themselves with
    # ``(cached HH:MM)``.
    has_unavailable = any(window.source == "unavailable" for window in windows)
    has_cached_reading = any(window.cached_at is not None for window in windows)
    if has_unavailable and not has_cached_reading:
        lines.append(
            "  (no cached reading yet - providers shown as unknown usually "
            "recover on the next refresh)"
        )

    return "\n".join(lines)
