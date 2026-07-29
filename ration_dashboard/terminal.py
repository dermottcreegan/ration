"""Minimal terminal control sequences for a fixed Wmux dashboard pane."""

from __future__ import annotations

_HOME_AND_CLEAR = "\x1b[H\x1b[2J"


def refresh_sequence(frame: str) -> str:
    """Return an ANSI sequence that redraws ``frame`` without scrolling."""
    return _HOME_AND_CLEAR + frame
