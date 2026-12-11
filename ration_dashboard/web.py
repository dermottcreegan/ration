"""Local browser/app-window visual dashboard server for Ration.

Serves a self-contained HTML/CSS/JS interface backed by ``ration_dashboard.api``
over loopback HTTP. Zero third-party dependencies, zero external CDN requests,
and zero credential exposure: ``/api/usage`` emits only the normalized
``UsageSnapshot`` JSON already produced by ``ration query``.
"""

from __future__ import annotations

from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable
import webbrowser

from .api import ModelUsage, UsageSnapshot, _window_usage
from .render import QuotaWindow

DEFAULT_UI_HOST = "127.0.0.1"
DEFAULT_UI_PORT = 8765
UI_WINDOW_TITLE = "Ration — Quota Dashboard"

_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010


@lru_cache(maxsize=1)
def load_ui_html() -> bytes:
    """Read the bundled single-page UI HTML from disk."""
    html_path = Path(__file__).with_name("ui_page.html")
    return html_path.read_bytes()


def snapshot_from_windows(
    windows: list[QuotaWindow],
    refreshed_at: str,
    stale: bool,
) -> UsageSnapshot:
    """Group flat ``QuotaWindow`` rows into a ``UsageSnapshot`` for fixture mode."""
    grouped: list[tuple[str, list[QuotaWindow]]] = []
    index_by_provider: dict[str, int] = {}
    for window in windows:
        idx = index_by_provider.get(window.provider)
        if idx is None:
            index_by_provider[window.provider] = len(grouped)
            grouped.append((window.provider, [window]))
        else:
            grouped[idx][1].append(window)

    models = tuple(
        ModelUsage(
            id=provider.lower().replace(" ", "-"),
            display_name=provider,
            adapter=rows[0].source if rows else "fixture",
            windows=tuple(_window_usage(row) for row in rows),
        )
        for provider, rows in grouped
    )
    return UsageSnapshot(refreshed_at=refreshed_at, stale=stale, models=models)


class SnapshotStore:
    """Thread-safe snapshot cache with TTL and single-flight refresh."""

    def __init__(
        self,
        fetcher: Callable[[], UsageSnapshot],
        refresh_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._refresh_seconds = max(5.0, float(refresh_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._snapshot: UsageSnapshot | None = None
        self._fetched_at: float | None = None

    @property
    def refresh_seconds(self) -> float:
        return self._refresh_seconds

    def get_payload(self, force: bool = False) -> dict[str, Any]:
        """Return the latest snapshot dict, refreshing when stale or forced."""
        with self._lock:
            now = self._clock()
            needs_refresh = (
                force
                or self._snapshot is None
                or self._fetched_at is None
                or (now - self._fetched_at) >= self._refresh_seconds
            )
            if needs_refresh:
                self._snapshot = self._fetcher()
                self._fetched_at = self._clock()
            assert self._snapshot is not None
            payload = self._snapshot.to_dict()
            payload["refresh_seconds"] = self._refresh_seconds
            return payload


def supports_always_on_top() -> bool:
    """Return True when native OS window pinning is supported on this platform."""
    return sys.platform == "win32"


def _find_win32_ration_hwnd(title_prefix: str = UI_WINDOW_TITLE) -> int | None:
    """Locate the visible Windows HWND for the Ration dashboard app window."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND

    foreground = int(user32.GetForegroundWindow() or 0)
    matches: list[tuple[int, int]] = []  # (priority, hwnd)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if not title.startswith(title_prefix):
            return True
        class_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, class_buf, 64)
        class_name = class_buf.value
        # Prefer the active foreground window, then exact app-mode title matches
        # on Chromium windows, before regular browser tabs.
        priority = 3
        if int(hwnd) == foreground:
            priority = 0
        elif title == title_prefix and class_name == "Chrome_WidgetWin_1":
            priority = 1
        elif class_name == "Chrome_WidgetWin_1":
            priority = 2
        matches.append((priority, int(hwnd)))
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def set_win32_window_topmost(
    enabled: bool,
    title_prefix: str = UI_WINDOW_TITLE,
) -> bool:
    """Pin or unpin the Ration dashboard window on Windows using SetWindowPos."""
    if sys.platform != "win32":
        return False
    hwnd = _find_win32_ration_hwnd(title_prefix=title_prefix)
    if hwnd is None:
        return False
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    insert_after = ctypes.c_void_p(_HWND_TOPMOST if enabled else _HWND_NOTOPMOST)
    flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
    return bool(user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags))


class WindowController:
    """Tracks and applies the optional always-on-top state for the UI window."""

    def __init__(
        self,
        supported: bool | None = None,
        applier: Callable[[bool], bool] | None = None,
        initial_always_on_top: bool = False,
    ) -> None:
        self._supported = supports_always_on_top() if supported is None else supported
        self._applier = set_win32_window_topmost if applier is None else applier
        self._lock = threading.Lock()
        self._always_on_top = bool(initial_always_on_top and self._supported)

    def state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "supported": self._supported,
                "always_on_top": self._always_on_top,
            }

    def set_always_on_top(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if not self._supported:
                self._always_on_top = False
                return {
                    "supported": False,
                    "always_on_top": False,
                    "applied": False,
                }
            applied = bool(self._applier(bool(enabled)))
            if applied:
                self._always_on_top = bool(enabled)
            return {
                "supported": True,
                "always_on_top": self._always_on_top,
                "applied": applied,
            }

    def wait_and_apply(
        self,
        enabled: bool,
        timeout: float = 12.0,
        interval: float = 0.25,
    ) -> bool:
        """Poll briefly until the newly opened app window appears, then pin it."""
        if not self._supported:
            return False
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            result = self.set_always_on_top(enabled)
            if result["applied"]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)


def _make_handler(
    store: SnapshotStore,
    html_bytes: bytes,
    window_controller: WindowController,
) -> type[BaseHTTPRequestHandler]:
    class RationUIHandler(BaseHTTPRequestHandler):
        def _send_bytes(
            self,
            status: HTTPStatus,
            body: bytes,
            content_type: str,
        ) -> None:
            self.send_response(int(status))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send_bytes(HTTPStatus.OK, html_bytes, "text/html; charset=utf-8")
                return
            if path == "/api/usage":
                try:
                    payload = store.get_payload(force=False)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": f"{type(exc).__name__}: {exc}"},
                    )
                    return
                self._send_json(HTTPStatus.OK, payload)
                return
            if path == "/api/window":
                self._send_json(HTTPStatus.OK, window_controller.state())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/refresh":
                try:
                    payload = store.get_payload(force=True)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": f"{type(exc).__name__}: {exc}"},
                    )
                    return
                self._send_json(HTTPStatus.OK, payload)
                return
            if path == "/api/always-on-top":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 4096)) if length > 0 else b""
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json"})
                        return
                    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "body must be JSON with boolean 'enabled'"},
                        )
                        return
                    enabled = body["enabled"]
                else:
                    enabled = not window_controller.state()["always_on_top"]
                self._send_json(HTTPStatus.OK, window_controller.set_always_on_top(enabled))
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep local terminal quiet while serving dashboard polls.
            return

    return RationUIHandler


class _RationHTTPServer(ThreadingHTTPServer):
    """HTTP server that never silently dual-binds an active port on Windows.

    Python's ``HTTPServer`` sets ``allow_reuse_address = True`` (``SO_REUSEADDR``).
    On Windows that permits a second process to bind an already-listening port
    while the OS keeps routing requests to the older server. Disabling reuse on
    Windows ensures ``serve_ui`` detects an occupied port and falls back to a
    free ephemeral port cleanly.
    """

    allow_reuse_address = sys.platform != "win32"


def create_ui_server(
    store: SnapshotStore,
    host: str = DEFAULT_UI_HOST,
    port: int = DEFAULT_UI_PORT,
    html_bytes: bytes | None = None,
    window_controller: WindowController | None = None,
) -> ThreadingHTTPServer:
    """Create a loopback HTTP server bound to ``(host, port)``."""
    page = html_bytes if html_bytes is not None else load_ui_html()
    controller = window_controller if window_controller is not None else WindowController()
    handler_cls = _make_handler(store, page, controller)
    return _RationHTTPServer((host, port), handler_cls)


def _find_chromium_browser() -> str | None:
    """Locate Microsoft Edge or Chrome for frameless ``--app`` window launch."""
    candidates: list[str] = []
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                str(Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ]
        )
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def open_ui_window(url: str, app_mode: bool = True) -> bool:
    """Open the dashboard in a frameless Edge/Chrome app window or default browser."""
    if app_mode:
        browser = _find_chromium_browser()
        if browser:
            kwargs: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = (
                    getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            subprocess.Popen(
                [browser, f"--app={url}", "--window-size=1020,760"],
                **kwargs,
            )
            return True
    return bool(webbrowser.open(url))


def serve_ui(
    store: SnapshotStore,
    host: str = DEFAULT_UI_HOST,
    port: int | None = None,
    open_window: bool = True,
    app_mode: bool = True,
    always_on_top: bool = False,
    stdout: Any = None,
) -> int:
    """Run the local UI server until interrupted with Ctrl+C."""
    out = stdout if stdout is not None else sys.stdout
    controller = WindowController(initial_always_on_top=always_on_top)
    requested_port = DEFAULT_UI_PORT if port is None else port
    try:
        server = create_ui_server(
            store, host=host, port=requested_port, window_controller=controller
        )
    except OSError:
        if port is not None:
            raise
        # Default port already occupied: transparently bind any free loopback port.
        server = create_ui_server(
            store, host=host, port=0, window_controller=controller
        )

    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"
    out.write(f"Ration UI running at {url} (Ctrl+C to stop)\n")
    out.flush()

    if open_window:
        def _launch_and_pin() -> None:
            open_ui_window(url, app_mode)
            if always_on_top:
                controller.wait_and_apply(True)

        threading.Timer(0.2, _launch_and_pin).start()
    elif always_on_top:
        threading.Timer(0.5, controller.wait_and_apply, args=(True,)).start()

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0
