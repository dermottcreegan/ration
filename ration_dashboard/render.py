"""Render fixed-height subscription quota frames for terminal panes."""

from __future__ import annotations

from dataclasses import dataclass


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


def _bar(used_percent: int | None, segments: int = 10) -> str:
    if used_percent is None:
        return "[" + ("?" * segments) + "]"
    used = max(0, min(100, used_percent))
    filled = round(used * segments / 100)
    return "[" + ("#" * filled) + ("." * (segments - filled)) + "]"


def _colour_bar(bar: str, used_percent: int | None, colour: bool) -> str:
    if not colour:
        return bar
    if used_percent is None:
        code = 90
    elif used_percent < 50:
        code = 32
    elif used_percent < 80:
        code = 33
    else:
        code = 31
    return f"\x1b[{code}m{bar}\x1b[0m"


def _format_usage(window: QuotaWindow) -> tuple[str, int | None]:
    """Build the ``usage`` cell text and return the percent the bar should show.

    Percent-format rows render as ``X% used  Y% left`` (18 chars).
    Paid-overage buckets (``extra_usage`` on Claude) ship dollar figures; we
    render ``$used of $limit`` and pad the text to the same 18-char width
    so the reset value underneath starts at the same column as percent-format
    rows — dollar rows no longer drift past the right margin. The bar still
    tracks the rounded ``used / limit`` percent so colour thresholds stay
    meaningful.
    """
    used_dollars = window.used_dollars
    limit_dollars = window.limit_dollars
    if (
        isinstance(used_dollars, (int, float))
        and isinstance(limit_dollars, (int, float))
        and limit_dollars > 0
    ):
        remaining = max(0.0, float(limit_dollars) - float(used_dollars))
        bar_percent = round(float(used_dollars) * 100 / float(limit_dollars))
        text = f"${used_dollars:.2f} of ${limit_dollars:.2f}"
        return text.ljust(18), bar_percent
    if window.used_percent is not None:
        text = f"{window.used_percent}% used  {100 - window.used_percent}% left"
        # Pad to the same 18-char width as the dollar cell so the reset
        # value to the right lands in the same column regardless of digit
        # count (e.g. "3% used  97% left" is 17 chars, "100% used  0% left"
        # is 18). Without the pad, single-digit rows would drift one
        # column left of the rest.
        return text.ljust(18), window.used_percent
    return "unknown used  unknown left".ljust(18), None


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
) -> str:
    """Render the dashboard frame.

    The output is the natural reading order: header, blank, one line
    per provider row with a single blank between providers, blank,
    ``Last Refresh``. The total line count is whatever the data needs.
    If the pane is too small for that, the terminal clips the overflow.

    The session column is sized to fit the longest override
    ("Sonnet Wkly" / "Extra Usage" = 11 chars) plus a 2-char trailing
    gutter so the longest label never butts against the bar (total
    width 13). The header mirrors the data-row format exactly.

    The ``Usage`` header sits directly above ``[`` of the bar; the
    ``Reset`` header sits directly above the start of the reset value
    (``4h 22m`` etc.) so each header label is flush with the column
    it labels.
    """
    # Two extra chars of trailing gutter on the session column so labels
    # at the column's edge (e.g. "Extra Usage") never touch the bar.
    session_width = max(
        9,
        max((len(text) for text in _SESSION_LABEL_OVERRIDES.values()), default=9)
        + 2,
    )
    # ``Usage`` aligns with the bar (column 24). ``Reset`` is positioned
    # so its first letter lines up with the start of the reset value
    # underneath, which sits 1 space after the 12-char bar + 1 space +
    # 18-char percent-format usage + 3-space separator = column 58.
    # 24 (Usage start) + 5 (Usage) + 29 spaces = column 58 for ``Reset``.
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

    # Render: header, blank, data (one blank between blocks), blank, footer.
    lines = [header, ""]
    for block_index, block in enumerate(grouped):
        if block_index > 0:
            lines.append("")
        for index, window in enumerate(block):
            provider_label = window.provider if index == 0 else ""
            usage, bar_percent = _format_usage(window)
            reset = _format_reset(window)
            bar = _colour_bar(_bar(bar_percent), bar_percent, colour)
            lines.append(
                f"{provider_label:<10}{_session_label(window.label):<{session_width}}{bar} {usage}   {reset}"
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
