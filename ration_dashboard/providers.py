"""Provider payload normalization. Network access stays opt-in at the CLI layer."""

from __future__ import annotations

import base64
import ctypes
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .render import QuotaWindow


_CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
_CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_MINIMAX_USAGE_URL = "https://api.minimax.io/v1/token_plan/remains"
_MINIMAX_API_SOURCE = "ration-dashboard"
_KIMI_USAGE_URL = "https://api.kimi.com/coding/v1/usages"
_KIMI_OAUTH_TOKEN_URL = "https://auth.kimi.com/api/oauth/token"
_KIMI_OAUTH_CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
# Refresh this many seconds before expiry so a token fetched here is still
# valid by the time the usage request reaches the server.
_KIMI_EXPIRY_MARGIN_SECONDS = 60
# Transient-failure retry budget shared by every usage fetch. The first attempt
# plus this many retries means a short network blip or a rate-limited response
# is absorbed within a single refresh cycle rather than surfacing as a
# ``source unavailable`` row that lingers until the next cycle (minutes later).
# The backoff grows geometrically from this base delay (0.5s, 1.0s, 2.0s).
_USAGE_FETCH_RETRIES = 3
_USAGE_FETCH_BACKOFF_SECONDS = 0.5
_GEMINI_USAGE_URL = "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota"
_GEMINI_LOAD_CODE_ASSIST_URL = "https://cloudcode-pa.googleapis.com/v1internal:loadCodeAssist"
_GEMINI_QUOTA_SUMMARY_URLS: tuple[str, ...] = (
    "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary",
    "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary",
)
_GEMINI_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GEMINI_KEYRING_TARGET = "gemini:antigravity"
_GEMINI_ANTIGRAVITY_USER_AGENT = "antigravity/hub/2.38.0"
# Public installed-app client IDs shipped by Google's Gemini/Antigravity CLIs.
# The paired client secrets for these installed-app clients are not true
# secrets, but committing the literal secret strings trips public secret
# scanners, so they are read from the environment instead of hardcoded. Set
# GEMINI_OAUTH_CLIENT_SECRET (and optionally GEMINI_OAUTH_CLIENT_ID) if the
# refresh endpoint requires the secret for your account; most refreshes work
# with the client ID alone.
_GEMINI_OAUTH_CLIENTS: tuple[tuple[str, str], ...] = (
    (
        os.environ.get(
            "GEMINI_OAUTH_CLIENT_ID",
            "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com",
        ),
        os.environ.get("GEMINI_OAUTH_CLIENT_SECRET", ""),
    ),
    (
        "884354919052-36trc1jjb3tguiac32ov6cod268c5blh.apps.googleusercontent.com",
        "",
    ),
)
_GEMINI_EXPIRY_MARGIN_SECONDS = 60
_GROK_USAGE_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
_GROK_OAUTH_TOKEN_URL = "https://auth.x.ai/oauth2/token"
_GROK_EXPIRY_MARGIN_SECONDS = 60
_GROKBOT_ACCOUNT_SLOT_KEY = "sand.client.slice.client-meta.account-slot"
_GROKBOT_WEEKLY_CACHE_SUFFIX = ".weekly-usage.cache"
_MAX_CREDENTIAL_BYTES = 1_000_000


def _read_credentials_json(credentials_path: Path) -> dict[str, Any]:
    """Read a bounded local credential document without following symlinks."""
    if credentials_path.is_symlink():
        raise ValueError("credential path must not be a symlink")
    if credentials_path.stat().st_size > _MAX_CREDENTIAL_BYTES:
        raise ValueError("credential file is unexpectedly too large")
    payload = json.loads(credentials_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("credential file was not a JSON object")
    return payload


def load_claude_oauth_token(credentials_path: Path) -> str:
    """Read only the short-lived access token from a Claude Code credentials file."""
    payload = _read_credentials_json(credentials_path)
    token = payload.get("claudeAiOauth", {}).get("accessToken")
    if not isinstance(token, str) or not token:
        raise ValueError("Claude credentials did not contain an OAuth access token")
    return token


def load_codex_oauth_state(credentials_path: Path) -> tuple[str, str | None]:
    """Read only Codex's OAuth access token and optional account identifier."""
    payload = _read_credentials_json(credentials_path)
    tokens = payload.get("tokens", {})
    token = tokens.get("access_token") if isinstance(tokens, dict) else None
    account_id = tokens.get("account_id") if isinstance(tokens, dict) else None
    if not isinstance(token, str) or not token:
        raise ValueError("Codex credentials did not contain an OAuth access token")
    return token, account_id if isinstance(account_id, str) and account_id else None


def refresh_kimi_access_token(
    refresh_token: str,
    opener: Callable[..., Any] = urlopen,
) -> dict[str, Any]:
    """Exchange a Kimi OAuth refresh token for a fresh access token."""
    body = urlencode(
        {
            "client_id": _KIMI_OAUTH_CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
    ).encode("utf-8")
    request = Request(
        _KIMI_OAUTH_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with opener(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise ValueError("Kimi token refresh response did not contain an access token")
    return payload


def _write_credentials_json(credentials_path: Path, payload: dict[str, Any]) -> None:
    """Atomically replace a credentials document (tmp file, then rename).

    The temp file is created with owner-only ``0600`` permissions so the
    rotated OAuth token is never briefly world-readable on multi-user hosts;
    the original file's mode is preserved when it already exists.
    """
    tmp_path = credentials_path.with_suffix(credentials_path.suffix + ".tmp")
    data = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    try:
        mode = os.stat(credentials_path).st_mode & 0o777
    except OSError:
        mode = 0o600
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    try:
        os.chmod(tmp_path, mode)
    except OSError:
        pass
    os.replace(tmp_path, credentials_path)


def _kimi_token_from_payload(
    candidate: Path,
    payload: dict[str, Any],
    opener: Callable[..., Any],
) -> str:
    """Return a usable access token, refreshing it first when it has expired.

    The Kimi CLI issues access tokens that live only 15 minutes
    (``expires_in: 900``), so a token read from disk is usually stale.
    When ``expires_at`` shows the token expired (or is about to) and a
    ``refresh_token`` is available, exchange it for a fresh token and
    persist the rotated credentials back to the same file so both this
    tool and the Kimi CLI keep working.
    """
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("Kimi credentials did not contain an OAuth access token")
    expires_at = payload.get("expires_at")
    if not isinstance(expires_at, (int, float)):
        # No expiry metadata: assume the stored token is usable as-is.
        return token
    if expires_at > datetime.now(timezone.utc).timestamp() + _KIMI_EXPIRY_MARGIN_SECONDS:
        return token
    refresh_token = payload.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise ValueError(
            "Kimi access token has expired and no refresh token is available"
        )
    refreshed = refresh_kimi_access_token(refresh_token, opener=opener)
    payload["access_token"] = refreshed["access_token"]
    if isinstance(refreshed.get("refresh_token"), str) and refreshed["refresh_token"]:
        payload["refresh_token"] = refreshed["refresh_token"]
    expires_in = refreshed.get("expires_in")
    if isinstance(expires_in, (int, float)):
        payload["expires_in"] = expires_in
        payload["expires_at"] = datetime.now(timezone.utc).timestamp() + expires_in
    else:
        payload.pop("expires_at", None)
    _write_credentials_json(candidate, payload)
    return payload["access_token"]


def load_kimi_oauth_token(
    credentials_path: Path,
    opener: Callable[..., Any] = urlopen,
) -> str:
    """Read a usable OAuth access token from a Kimi CLI credentials file.

    The Kimi CLI migrated its config directory from ``~/.kimi-code`` to
    ``~/.kimi``. When the caller passes the legacy path, we transparently
    fall back to the new location so existing configs keep working.
    """
    candidates = [credentials_path]
    legacy = Path.home() / ".kimi-code" / "credentials" / "kimi-code.json"
    migrated = Path.home() / ".kimi" / "credentials" / "kimi-code.json"
    if credentials_path == legacy:
        candidates.append(migrated)
    elif credentials_path == migrated:
        candidates.append(legacy)

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            payload = _read_credentials_json(candidate)
            return _kimi_token_from_payload(candidate, payload, opener)
        except (OSError, ValueError) as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    raise ValueError("Kimi credentials did not contain an OAuth access token")


def refresh_gemini_access_token(
    refresh_token: str,
    client_id: str | None = None,
    client_secret: str | None = None,
    opener: Callable[..., Any] = urlopen,
) -> dict[str, Any]:
    """Exchange a Google OAuth refresh token for a fresh access token."""
    clients: list[tuple[str, str]] = []
    if client_id:
        clients.append((client_id, client_secret or ""))
    for cid, sec in _GEMINI_OAUTH_CLIENTS:
        if (cid, sec) not in clients:
            clients.append((cid, sec))

    last_error: Exception | None = None
    for cid, sec in clients:
        params = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cid,
        }
        if sec:
            params["client_secret"] = sec
        body = urlencode(params).encode("utf-8")
        request = Request(
            _GEMINI_OAUTH_TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with opener(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("access_token"), str):
                return payload
        except (OSError, ValueError) as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    raise ValueError("Gemini token refresh response did not contain an access token")


def _gemini_token_from_payload(
    candidate: Path | None,
    payload: dict[str, Any],
    opener: Callable[..., Any],
    *,
    allow_refresh: bool = True,
) -> str:
    """Return a usable Gemini access token, refreshing it first when expired."""
    target_payload = payload.get("token") if isinstance(payload.get("token"), dict) else payload
    if not isinstance(target_payload, dict):
        raise ValueError("Gemini credentials did not contain an OAuth access token")

    token = (
        target_payload.get("access_token")
        or target_payload.get("accessToken")
        or target_payload.get("token")
    )
    if not isinstance(token, str):
        token = None

    refresh_token = (
        target_payload.get("refresh_token")
        or target_payload.get("refreshToken")
    )
    if not isinstance(refresh_token, str):
        refresh_token = None

    expiry_val = (
        target_payload.get("expiry_date")
        or target_payload.get("expiry")
        or target_payload.get("expires_at")
    )
    now_ts = datetime.now(timezone.utc).timestamp()

    is_expired = False
    if isinstance(expiry_val, (int, float)):
        expiry_sec = expiry_val / 1000 if expiry_val > 1e11 else float(expiry_val)
        if expiry_sec <= now_ts + _GEMINI_EXPIRY_MARGIN_SECONDS:
            is_expired = True
    elif isinstance(expiry_val, str) and expiry_val.strip():
        try:
            expiry_sec = _to_epoch(expiry_val.strip())
            if expiry_sec <= now_ts + _GEMINI_EXPIRY_MARGIN_SECONDS:
                is_expired = True
        except ValueError:
            pass
    elif token is None:
        is_expired = True

    if token is not None and not is_expired:
        return token

    if not allow_refresh:
        raise ValueError("Gemini access token has expired")

    if refresh_token is None:
        if token is not None:
            return token
        raise ValueError("Gemini access token has expired and no refresh token is available")

    client_id = target_payload.get("client_id")
    client_secret = target_payload.get("client_secret")
    refreshed = refresh_gemini_access_token(
        refresh_token=refresh_token,
        client_id=client_id if isinstance(client_id, str) else None,
        client_secret=client_secret if isinstance(client_secret, str) else None,
        opener=opener,
    )
    new_token = refreshed["access_token"]
    expires_in = refreshed.get("expires_in")

    target_payload["access_token"] = new_token
    if isinstance(expires_in, (int, float)):
        target_payload["expires_in"] = expires_in
        if "expiry" in target_payload and isinstance(target_payload["expiry"], str):
            exp_dt = datetime.fromtimestamp(now_ts + expires_in, tz=timezone.utc)
            target_payload["expiry"] = exp_dt.isoformat()
        else:
            target_payload["expiry_date"] = int((now_ts + expires_in) * 1000)
    if isinstance(refreshed.get("refresh_token"), str) and refreshed["refresh_token"]:
        target_payload["refresh_token"] = refreshed["refresh_token"]

    if candidate is not None:
        _write_credentials_json(candidate, payload)
    return new_token


def _load_gemini_keyring_payload(target: str = _GEMINI_KEYRING_TARGET) -> dict[str, Any] | None:
    """Read an Antigravity/Gemini OAuth JSON payload from the OS keyring (read-only).

    Newer Antigravity CLI releases store their active OAuth session in the OS
    credential store (on Windows, a Generic Credential named ``gemini:antigravity``)
    instead of updating ``~/.gemini/antigravity-cli/antigravity-oauth-token``.
    """
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    cred_type_generic = 1

    class _CredentialW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    try:
        advapi32 = ctypes.windll.advapi32
        advapi32.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CredentialW)),
        ]
        advapi32.CredReadW.restype = wintypes.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]
    except (AttributeError, OSError):
        return None

    pcred = ctypes.POINTER(_CredentialW)()
    if not advapi32.CredReadW(target, cred_type_generic, 0, ctypes.byref(pcred)):
        return None
    try:
        size = int(pcred.contents.CredentialBlobSize)
        if size <= 0 or size > _MAX_CREDENTIAL_BYTES:
            return None
        raw = bytes(pcred.contents.CredentialBlob[:size])
    finally:
        advapi32.CredFree(pcred)

    for encoding in ("utf-8", "utf-16-le"):
        try:
            parsed = json.loads(raw.decode(encoding))
            if isinstance(parsed, dict):
                return parsed
        except (UnicodeDecodeError, ValueError):
            continue
    return None


def load_gemini_oauth_token(
    credentials_path: Path,
    opener: Callable[..., Any] = urlopen,
    keyring_loader: Callable[[], dict[str, Any] | None] | None = None,
) -> str:
    """Read an OAuth access token from a Gemini, Antigravity, keyring, or gcloud store."""
    last_error: Exception | None = None
    try:
        payload = _read_credentials_json(credentials_path)
        return _gemini_token_from_payload(credentials_path, payload, opener)
    except (OSError, ValueError) as exc:
        last_error = exc

    fallbacks: list[Path] = []
    antigravity_cli = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    oauth_creds = Path.home() / ".gemini" / "oauth_creds.json"
    legacy = Path.home() / ".gemini" / "credentials.json"
    gcloud = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    win_gcloud = Path.home() / "AppData" / "Roaming" / "gcloud" / "application_default_credentials.json"
    for candidate_path in (antigravity_cli, oauth_creds, legacy, gcloud, win_gcloud):
        if candidate_path != credentials_path and candidate_path not in fallbacks:
            fallbacks.append(candidate_path)

    # First pass (no network): prefer any unexpired local file or OS keyring session.
    expired_candidates: list[tuple[Path | None, dict[str, Any]]] = []
    for candidate in fallbacks:
        try:
            payload = _read_credentials_json(candidate)
        except (OSError, ValueError) as exc:
            last_error = exc
            continue
        try:
            return _gemini_token_from_payload(candidate, payload, opener, allow_refresh=False)
        except ValueError as exc:
            last_error = exc
            expired_candidates.append((candidate, payload))

    loader = _load_gemini_keyring_payload if keyring_loader is None else keyring_loader
    try:
        keyring_payload = loader()
    except (OSError, ValueError) as exc:
        keyring_payload = None
        last_error = exc
    if isinstance(keyring_payload, dict):
        try:
            return _gemini_token_from_payload(None, keyring_payload, opener, allow_refresh=False)
        except ValueError as exc:
            last_error = exc
            expired_candidates.append((None, keyring_payload))

    # Second pass: refresh expired fallback sessions if needed.
    for candidate, payload in expired_candidates:
        try:
            return _gemini_token_from_payload(candidate, payload, opener, allow_refresh=True)
        except (OSError, ValueError) as exc:
            last_error = exc
            continue

    if last_error is not None:
        raise last_error
    raise ValueError("Gemini credentials did not contain an OAuth access token")


def load_minimax_subscription_key(key_path: Path) -> str:
    """Read a MiniMax Subscription Key from a plain-text credentials file.

    The file holds a single ``sk-cp-...`` key on one line. The key is held in
    memory only and never written to the dashboard cache, output, or URL.
    """
    if key_path.is_symlink():
        raise ValueError("subscription key path must not be a symlink")
    if key_path.stat().st_size > _MAX_CREDENTIAL_BYTES:
        raise ValueError("subscription key file is unexpectedly too large")
    text = key_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("MiniMax subscription key file was empty")
    return text


def _fetch_usage_payload(
    request: Request,
    provider_label: str,
    opener: Callable[..., Any],
    sleeper: Callable[[float], None],
) -> dict[str, Any]:
    """Open ``request`` and decode a JSON object, retrying transient failures.

    Every provider usage fetch routes through here so they share one policy:
    the first attempt plus ``_USAGE_FETCH_RETRIES`` retries with exponential
    backoff absorb occasional connection failures, rate limits, and upstream
    server errors, so a transient blip never surfaces as a lingering
    ``source unavailable`` row. Permanent client errors such as an expired
    OAuth session (4xx other than 408/429) fail immediately without wasting
    retries. The token/key travels only in ``request``'s headers and is never
    written to the cache, output, or URL.
    """
    last_attempt = _USAGE_FETCH_RETRIES
    for attempt in range(last_attempt + 1):
        try:
            with opener(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(f"{provider_label} usage response was not a JSON object")
            return payload
        except HTTPError as exc:
            retryable = exc.code in (408, 429) or 500 <= exc.code <= 599
            if attempt < last_attempt and retryable:
                sleeper(_USAGE_FETCH_BACKOFF_SECONDS * (2 ** attempt))
                continue
            raise
        except OSError:
            if attempt < last_attempt:
                sleeper(_USAGE_FETCH_BACKOFF_SECONDS * (2 ** attempt))
                continue
            raise
    raise AssertionError("usage retry loop exited unexpectedly")


def fetch_claude_usage_payload(
    access_token: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch the experimental Claude Code OAuth usage payload."""
    request = Request(
        _CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Anthropic-beta": "oauth-2025-04-20",
        },
    )
    return _fetch_usage_payload(request, "Claude", opener, sleeper)


def fetch_codex_usage_payload(
    access_token: str,
    account_id: str | None,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch Codex subscription limits using an existing, opt-in CLI OAuth session."""
    headers = {"Authorization": f"Bearer {access_token}"}
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id
    request = Request(_CODEX_USAGE_URL, headers=headers)
    return _fetch_usage_payload(request, "Codex", opener, sleeper)


def fetch_kimi_usage_payload(
    access_token: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch Kimi Coding Plan usage using an existing, opt-in CLI OAuth session."""
    request = Request(
        _KIMI_USAGE_URL,
        headers={"Authorization": f"Bearer {access_token}"},
    )
    return _fetch_usage_payload(request, "Kimi", opener, sleeper)


def fetch_minimax_usage_payload(
    api_key: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch MiniMax Token Plan remaining allowance using a Coding Plan Subscription Key.

    The key is sent only as an HTTPS ``Authorization: Bearer`` header. The
    international host (``api.minimax.io``) is used by default; the CN host
    (``api.minimaxi.com``) serves the same path. The Subscription Key is
    never written to the dashboard cache or rendered output.
    """
    request = Request(
        _MINIMAX_USAGE_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "MM-API-Source": _MINIMAX_API_SOURCE,
        },
    )
    return _fetch_usage_payload(request, "MiniMax", opener, sleeper)


def fetch_gemini_project_id(
    access_token: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> str | None:
    """Resolve the active Code Assist / Antigravity project ID via ``loadCodeAssist``."""
    body = json.dumps(
        {
            "metadata": {
                "ideType": "ANTIGRAVITY",
                "platform": "PLATFORM_UNSPECIFIED",
                "pluginType": "GEMINI",
            }
        }
    ).encode("utf-8")
    request = Request(
        _GEMINI_LOAD_CODE_ASSIST_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": _GEMINI_ANTIGRAVITY_USER_AGENT,
        },
        method="POST",
    )
    payload = _fetch_usage_payload(request, "Gemini", opener, sleeper)
    project = payload.get("cloudaicompanionProject")
    return project if isinstance(project, str) and project.strip() else None


def fetch_gemini_quota_summary(
    access_token: str,
    project: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """Fetch Antigravity's grouped 5-hour + weekly quota summary if available.

    Tries ``daily-cloudcode-pa`` before production ``cloudcode-pa`` and prefers
    the first response that includes a Gemini model group.
    """
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": _GEMINI_ANTIGRAVITY_USER_AGENT,
    }
    body = json.dumps({"project": project}).encode("utf-8")
    fallback_summary: dict[str, Any] | None = None
    for url in _GEMINI_QUOTA_SUMMARY_URLS:
        request = Request(url, data=body, headers=headers, method="POST")
        try:
            payload = _fetch_usage_payload(request, "Gemini", opener, sleeper)
        except (OSError, ValueError):
            continue
        groups = payload.get("groups")
        if not isinstance(groups, list) or not groups:
            continue
        has_gemini = any(
            isinstance(g, dict)
            and (
                "gemini" in str(g.get("displayName") or "").lower()
                or any(
                    isinstance(b, dict)
                    and "gemini" in str(b.get("bucketId") or "").lower()
                    for b in (g.get("buckets") or [])
                )
            )
            for g in groups
        )
        if has_gemini:
            return payload
        if fallback_summary is None:
            fallback_summary = payload
    return fallback_summary


def fetch_gemini_usage_payload(
    access_token: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
    project: str | None = None,
) -> dict[str, Any]:
    """Fetch Gemini subscription rate limits using an existing OAuth session.

    When ``project`` is omitted, tries the bare ``{}`` body first for
    compatibility with older backends; if Google responds with HTTP 403
    (which Antigravity consumer tokens require a ``project`` field to pass),
    resolves ``cloudaicompanionProject`` via ``loadCodeAssist``, tries
    ``retrieveUserQuotaSummary`` (which exposes both 5-hour and weekly Gemini
    pools), and falls back to ``retrieveUserQuota`` with ``{"project": ...}``.
    """
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    if project:
        summary = fetch_gemini_quota_summary(
            access_token, project, opener=opener, sleeper=sleeper
        )
        if summary is not None:
            return summary
        headers["User-Agent"] = _GEMINI_ANTIGRAVITY_USER_AGENT
        body = json.dumps({"project": project}).encode("utf-8")
        request = Request(_GEMINI_USAGE_URL, data=body, headers=headers, method="POST")
        return _fetch_usage_payload(request, "Gemini", opener, sleeper)

    request = Request(
        _GEMINI_USAGE_URL,
        data=b"{}",
        headers=headers,
        method="POST",
    )
    try:
        return _fetch_usage_payload(request, "Gemini", opener, sleeper)
    except HTTPError as exc:
        if exc.code != 403:
            raise
        try:
            resolved_project = fetch_gemini_project_id(
                access_token, opener=opener, sleeper=sleeper
            )
        except (OSError, ValueError):
            raise exc
        if not resolved_project:
            raise exc
        summary = fetch_gemini_quota_summary(
            access_token, resolved_project, opener=opener, sleeper=sleeper
        )
        if summary is not None:
            return summary
        retry_headers = {
            **headers,
            "User-Agent": _GEMINI_ANTIGRAVITY_USER_AGENT,
        }
        retry_request = Request(
            _GEMINI_USAGE_URL,
            data=json.dumps({"project": resolved_project}).encode("utf-8"),
            headers=retry_headers,
            method="POST",
        )
        return _fetch_usage_payload(retry_request, "Gemini", opener, sleeper)


def refresh_grok_access_token(
    refresh_token: str,
    client_id: str,
    opener: Callable[..., Any] = urlopen,
) -> dict[str, Any]:
    """Exchange a Grok OIDC refresh token for a fresh access token."""
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
    ).encode("utf-8")
    request = Request(
        _GROK_OAUTH_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with opener(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise ValueError("Grok token refresh response did not contain an access token")
    return payload


def _grok_select_auth_entry(payload: dict[str, Any]) -> dict[str, Any]:
    """Locate the active OIDC session object inside ``~/.grok/auth.json``."""
    direct = payload.get("key") or payload.get("access_token")
    if isinstance(direct, str) and direct:
        return payload

    preferred: dict[str, Any] | None = None
    fallback: dict[str, Any] | None = None
    for entry_key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        token = entry.get("key") or entry.get("access_token")
        if not isinstance(token, str) or not token:
            continue
        issuer = str(entry.get("oidc_issuer") or entry_key).lower()
        if "auth.x.ai" in issuer and preferred is None:
            preferred = entry
        elif fallback is None:
            fallback = entry
    selected = preferred or fallback
    if selected is None:
        raise ValueError("Grok credentials did not contain an OAuth access token")
    return selected


def load_grok_oauth_token(
    credentials_path: Path,
    opener: Callable[..., Any] = urlopen,
) -> str:
    """Read a usable Grok CLI OIDC access token, refreshing it if expired."""
    payload = _read_credentials_json(credentials_path)
    entry = _grok_select_auth_entry(payload)
    token = entry.get("key") or entry.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("Grok credentials did not contain an OAuth access token")

    expires_at = entry.get("expires_at")
    now_ts = datetime.now(timezone.utc).timestamp()
    expiry_epoch = _iso_epoch(expires_at) if isinstance(expires_at, str) else _finite_number(expires_at)
    if expiry_epoch is None or expiry_epoch > now_ts + _GROK_EXPIRY_MARGIN_SECONDS:
        return token

    refresh_token = entry.get("refresh_token")
    client_id = entry.get("oidc_client_id") or entry.get("client_id")
    if not (isinstance(refresh_token, str) and refresh_token and isinstance(client_id, str) and client_id):
        raise ValueError("Grok access token has expired and no refresh token is available")

    refreshed = refresh_grok_access_token(refresh_token, client_id, opener=opener)
    new_token = refreshed["access_token"]
    if "key" in entry:
        entry["key"] = new_token
    else:
        entry["access_token"] = new_token
    if isinstance(refreshed.get("refresh_token"), str) and refreshed["refresh_token"]:
        entry["refresh_token"] = refreshed["refresh_token"]
    expires_in = refreshed.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        exp_dt = datetime.fromtimestamp(now_ts + float(expires_in), tz=timezone.utc)
        entry["expires_at"] = exp_dt.isoformat().replace("+00:00", "Z")
    _write_credentials_json(credentials_path, payload)
    return new_token


def fetch_grok_usage_payload(
    access_token: str,
    opener: Callable[..., Any] = urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch Grok plan credit usage using an existing Grok CLI OIDC session."""
    request = Request(
        _GROK_USAGE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
    )
    return _fetch_usage_payload(request, "Grok", opener, sleeper)


def _decode_grokbot_blob_name(path: Path) -> str | None:
    """Decode a Grok Bot ``sand-client-persistence`` base32 ``.blob`` filename."""
    if path.suffix.lower() != ".blob":
        return None
    stem = path.stem.upper()
    if not stem:
        return None
    padded = stem + "=" * ((8 - len(stem) % 8) % 8)
    try:
        return base64.b32decode(padded, casefold=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _default_grokbot_persistence_dirs() -> list[Path]:
    """Return standard per-OS locations for Grok Bot's local persistence store."""
    home = Path.home()
    dirs: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "Grok Bot" / "sand-client-persistence")
    dirs.extend(
        [
            home / "AppData" / "Roaming" / "Grok Bot" / "sand-client-persistence",
            home / "Library" / "Application Support" / "Grok Bot" / "sand-client-persistence",
            Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
            / "Grok Bot"
            / "sand-client-persistence",
        ]
    )
    deduped: list[Path] = []
    for directory in dirs:
        if directory not in deduped:
            deduped.append(directory)
    return deduped


def _load_grokbot_usage_from_dir(directory: Path) -> dict[str, Any] | None:
    """Locate and read the active account's ``weekly-usage.cache`` blob (read-only)."""
    if not directory.is_dir():
        return None
    active_account_encoded: str | None = None
    usage_candidates: list[tuple[str, Path]] = []
    for entry in directory.iterdir():
        if not entry.is_file() or entry.is_symlink():
            continue
        decoded = _decode_grokbot_blob_name(entry)
        if not decoded:
            continue
        if decoded == _GROKBOT_ACCOUNT_SLOT_KEY:
            try:
                slot_doc = _read_credentials_json(entry)
                val = slot_doc.get("value")
                if isinstance(val, str) and val.strip():
                    active_account_encoded = quote(val.strip(), safe="")
            except (OSError, ValueError):
                pass
        elif decoded.endswith(_GROKBOT_WEEKLY_CACHE_SUFFIX):
            usage_candidates.append((decoded, entry))

    if not usage_candidates:
        return None

    chosen: Path | None = None
    if active_account_encoded:
        expected_key = f"sand.client.slice.account.{active_account_encoded}{_GROKBOT_WEEKLY_CACHE_SUFFIX}"
        for decoded, entry in usage_candidates:
            if decoded == expected_key:
                chosen = entry
                break
    if chosen is None:
        usage_candidates.sort(key=lambda item: item[1].stat().st_mtime, reverse=True)
        chosen = usage_candidates[0][1]
    return _read_credentials_json(chosen)


def load_grokbot_usage_payload(cache_path: Path) -> dict[str, Any]:
    """Read Grok Bot's local weekly-usage cache document (read-only, no credentials)."""
    if cache_path.is_file():
        return _read_credentials_json(cache_path)

    candidate_dirs: list[Path] = []
    if cache_path.is_dir():
        nested = cache_path / "sand-client-persistence"
        if nested.is_dir():
            candidate_dirs.append(nested)
        candidate_dirs.append(cache_path)
    for fallback in _default_grokbot_persistence_dirs():
        if fallback not in candidate_dirs:
            candidate_dirs.append(fallback)

    for directory in candidate_dirs:
        payload = _load_grokbot_usage_from_dir(directory)
        if payload is not None:
            return payload
    raise FileNotFoundError(f"Grok Bot weekly-usage cache not found under {cache_path}")


def collect_claude_windows(
    credentials_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_claude_usage_payload,
    now_epoch: float | None = None,
) -> list[QuotaWindow]:
    """Read local Claude CLI OAuth state and normalize its current usage."""
    token = load_claude_oauth_token(credentials_path)
    payload = fetcher(token)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return claude_windows_from_payload(payload, now_epoch)


def collect_codex_windows(
    credentials_path: Path,
    fetcher: Callable[[str, str | None], dict[str, Any]] = fetch_codex_usage_payload,
    now_epoch: float | None = None,
) -> list[QuotaWindow]:
    """Read local Codex CLI OAuth state and normalize its current rate limits."""
    token, account_id = load_codex_oauth_state(credentials_path)
    payload = fetcher(token, account_id)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return codex_windows_from_payload(payload, now_epoch)


def collect_kimi_windows(
    credentials_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_kimi_usage_payload,
    now_epoch: float | None = None,
) -> list[QuotaWindow]:
    """Read local Kimi CLI OAuth state and normalize its current rate limits."""
    token = load_kimi_oauth_token(credentials_path)
    payload = fetcher(token)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return kimi_windows_from_payload(payload, now_epoch)


def collect_minimax_windows(
    key_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_minimax_usage_payload,
    now_epoch: float | None = None,
) -> list[QuotaWindow]:
    """Read the local Subscription Key and normalize MiniMax Token Plan usage."""
    key = load_minimax_subscription_key(key_path)
    payload = fetcher(key)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return minimax_windows_from_payload(payload, now_epoch)


def collect_gemini_windows(
    credentials_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_gemini_usage_payload,
    now_epoch: float | None = None,
    opener: Callable[..., Any] = urlopen,
) -> list[QuotaWindow]:
    """Read local Gemini OAuth state and normalize its current rate limits."""
    token = load_gemini_oauth_token(credentials_path, opener=opener)
    payload = fetcher(token)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return gemini_windows_from_payload(payload, now_epoch)


def collect_grok_windows(
    credentials_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_grok_usage_payload,
    now_epoch: float | None = None,
    opener: Callable[..., Any] = urlopen,
) -> list[QuotaWindow]:
    """Read local Grok CLI OIDC state and normalize its current credit usage."""
    token = load_grok_oauth_token(credentials_path, opener=opener)
    payload = fetcher(token)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return grok_windows_from_payload(payload, now_epoch)


def collect_grokbot_windows(
    cache_path: Path,
    now_epoch: float | None = None,
) -> list[QuotaWindow]:
    """Read Grok Bot's local weekly-usage cache and normalize its weekly quota."""
    payload = load_grokbot_usage_payload(cache_path)
    if now_epoch is None:
        now_epoch = datetime.now(timezone.utc).timestamp()
    return grokbot_windows_from_payload(payload, now_epoch)


def _to_epoch(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _iso_epoch(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return _finite_number(_to_epoch(value))
    except (ValueError, OverflowError, OSError):
        return None


def _elapsed_percent(
    reset_epoch: float | None, duration_seconds: object, now_epoch: float
) -> float | None:
    """Measure period progress at the same instant as the usage snapshot."""
    duration = _finite_number(duration_seconds)
    reset = _finite_number(reset_epoch)
    now = _finite_number(now_epoch)
    if reset is None or now is None or duration is None or duration <= 0:
        return None
    return max(0.0, min(100.0, (1 - (reset - now) / duration) * 100))


def _countdown(target_epoch: float | None, now_epoch: float) -> str | None:
    target = _finite_number(target_epoch)
    now = _finite_number(now_epoch)
    if target is None or now is None or not math.isfinite(target - now):
        return None
    seconds = max(0, int(target - now))
    days, seconds = divmod(seconds, 86_400)
    hours, seconds = divmod(seconds, 3_600)
    minutes = seconds // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


# Top-level Claude payload keys the dashboard surfaces, mapped to the
# canonical lowercase ``provider.windows`` label that matches
# ``_configured_adapter_rows``. ``prefer_dollars`` buckets (e.g. paid
# ``extra_usage``) carry dollar figures alongside percent; the renderer
# falls back to percent only when dollars are absent.
_CLAUDE_BUCKETS: tuple[tuple[str, str, bool], ...] = (
    ("five_hour", "5-hour", False),
    ("seven_day", "weekly", False),
    ("seven_day_opus", "weekly-opus", False),
    ("seven_day_sonnet", "weekly-sonnet", False),
    ("seven_day_oauth_apps", "weekly-oauth", False),
    ("extra_usage", "extra-usage", True),
)


def _claude_dollar_pair(bucket: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract ``(used, limit)`` dollar figures from an ``extra_usage`` bucket.

    Anthropic's current shape uses ``used_credits`` + ``monthly_limit`` plus
    a ``decimal_places`` scale factor (e.g. ``decimal_places: 2`` means the
    raw credit values are integer hundredths of the billing currency). Older
    callers may pass ``used_dollars`` / ``limit_dollars`` directly. When
    neither pair is fully populated we return ``(None, None)`` so the caller
    can fall back to the percent-only branch.
    """
    used = bucket.get("used_credits")
    limit = bucket.get("monthly_limit")
    if not (isinstance(used, (int, float)) and isinstance(limit, (int, float))):
        used = bucket.get("used_dollars")
        limit = bucket.get("limit_dollars")
        if not (isinstance(used, (int, float)) and isinstance(limit, (int, float))):
            return None, None
    decimal_places = bucket.get("decimal_places")
    scale = 10 ** int(decimal_places) if isinstance(decimal_places, int) and decimal_places >= 0 else 1
    return float(used) / scale, float(limit) / scale


def claude_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize the Claude Code OAuth usage-payload shape into quota rows.

    The dashboard surfaces all subscription-quota buckets Anthropic exposes in
    a single response: the rolling 5-hour session, the all-models weekly, the
    per-model weekly breakouts (Opus, Sonnet), the OAuth-apps weekly, and the
    paid extra-usage dollar bucket. Each bucket is included only when it has
    at least one usable numeric signal so the cache never stores empty rows.
    """
    windows: list[QuotaWindow] = []
    for key, label, prefer_dollars in _CLAUDE_BUCKETS:
        bucket = payload.get(key)
        if not isinstance(bucket, dict):
            continue
        utilization = bucket.get("utilization")
        reset_epoch = _iso_epoch(bucket.get("resets_at"))
        resets_in = _countdown(reset_epoch, now_epoch)
        if prefer_dollars:
            used_dollars, limit_dollars = _claude_dollar_pair(bucket)
            used_percent = (
                round(utilization)
                if isinstance(utilization, (int, float))
                else None
            )
            if used_dollars is None and used_percent is None:
                continue
            windows.append(
                QuotaWindow(
                    provider="Claude",
                    label=label,
                    used_percent=used_percent,
                    resets_in=resets_in,
                    source="claude_oauth",
                    used_dollars=used_dollars,
                    limit_dollars=limit_dollars,
                )
            )
            continue
        if not isinstance(utilization, (int, float)):
            continue
        windows.append(
            QuotaWindow(
                provider="Claude",
                label=label,
                used_percent=round(utilization),
                resets_in=resets_in,
                source="claude_oauth",
                elapsed_percent=_elapsed_percent(
                    reset_epoch, 18_000 if key == "five_hour" else 604_800, now_epoch
                ),
            )
        )
    return windows


def codex_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize the Codex CLI OAuth usage payload into a weekly quota row.

    The Codex OAuth endpoint exposes the active subscription window as
    ``primary_window``; ``secondary_window`` is not populated for OAuth
    users, so it is intentionally ignored here.
    """
    rate_limit = payload.get("rate_limit")
    if not isinstance(rate_limit, dict):
        return []
    primary = rate_limit.get("primary_window")
    if not isinstance(primary, dict):
        return []
    used = primary.get("used_percent")
    if not isinstance(used, (int, float)):
        return []
    reset_at = _finite_number(primary.get("reset_at"))
    resets_in = _countdown(reset_at, now_epoch)
    duration = _finite_number(primary.get("limit_window_seconds"))
    if duration is None or duration <= 0:
        duration = 604_800
    return [
        QuotaWindow(
            provider="Codex",
            label="weekly",
            used_percent=round(used),
            resets_in=resets_in,
            source="codex_oauth",
            elapsed_percent=_elapsed_percent(reset_at, duration, now_epoch),
        )
    ]


def _kimi_used_percent(limit: object, used: object) -> int | None:
    """Kimi reports ``limit``/``used`` as numeric strings; cast defensively."""
    try:
        limit_value = float(limit)  # type: ignore[arg-type]
        used_value = float(used)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if limit_value <= 0:
        return None
    return round(used_value * 100 / limit_value)


def _kimi_five_hour_window(payload: dict[str, Any], now_epoch: float) -> QuotaWindow | None:
    """Find the ``limits[]`` entry whose window is the 300-minute (5-hour) bucket."""
    limits = payload.get("limits")
    if not isinstance(limits, list):
        return None
    for entry in limits:
        if not isinstance(entry, dict):
            continue
        window = entry.get("window")
        detail = entry.get("detail")
        if not isinstance(window, dict) or not isinstance(detail, dict):
            continue
        if window.get("timeUnit") != "TIME_UNIT_MINUTE" or window.get("duration") != 300:
            continue
        limit = detail.get("limit")
        remaining = detail.get("remaining")
        try:
            used = float(limit) - float(remaining)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        used_percent = _kimi_used_percent(limit, used)
        if used_percent is None:
            return None
        reset_epoch = _iso_epoch(detail.get("resetTime"))
        return QuotaWindow(
            provider="Kimi",
            label="5-hour",
            used_percent=used_percent,
            resets_in=_countdown(reset_epoch, now_epoch),
            source="kimi_oauth",
            elapsed_percent=_elapsed_percent(reset_epoch, 18_000, now_epoch),
        )
    return None


def kimi_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize the Kimi ``/coding/v1/usages`` payload into 5-hour and weekly rows.

    The response carries a top-level ``usage`` object (limit/used/remaining as
    numeric strings, with ``resetTime``) which is the 7-day (weekly) quota, and
    a separate ``limits`` array holding the rolling 5-hour window as the entry
    whose ``window.duration`` is 300 minutes. There is no monthly bucket in
    this endpoint's response even though the Kimi billing page shows one.
    """
    windows: list[QuotaWindow] = []

    five_hour = _kimi_five_hour_window(payload, now_epoch)
    if five_hour is not None:
        windows.append(five_hour)

    usage = payload.get("usage")
    if isinstance(usage, dict):
        used_percent = _kimi_used_percent(usage.get("limit"), usage.get("used"))
        if used_percent is not None:
            reset_epoch = _iso_epoch(usage.get("resetTime"))
            windows.append(
                QuotaWindow(
                    provider="Kimi",
                    label="weekly",
                    used_percent=used_percent,
                    resets_in=_countdown(reset_epoch, now_epoch),
                    source="kimi_oauth",
                    elapsed_percent=_elapsed_percent(reset_epoch, 604_800, now_epoch),
                )
            )

    return windows


def minimax_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize the MiniMax ``/v1/token_plan/remains`` payload into a 5-hour row.

    The response is wrapped as ``{base_resp, data: {model_remains: [...]}}``;
    the wrapper is unwrapped transparently. ``model_remains`` is an array of
    per-model quota entries; the parser prefers chat models (model_name
    starts with ``MiniMax-M`` case-insensitive) and falls back to the first
    entry with a positive ``current_interval_total_count``.

    Quota is read from ``current_interval_usage_count`` and
    ``current_interval_total_count``. The reset countdown is derived from
    ``end_time`` (epoch seconds or ISO string).
    """
    if isinstance(payload.get("data"), dict):
        payload = payload["data"]
    if not isinstance(payload, dict):
        return []

    model_remains = payload.get("model_remains")
    if not isinstance(model_remains, list):
        return []

    chat_record: dict[str, Any] | None = None
    fallback_record: dict[str, Any] | None = None
    for entry in model_remains:
        if not isinstance(entry, dict):
            continue
        name = entry.get("model_name")
        if not isinstance(name, str) or not name:
            continue
        if not _minimax_entry_has_quota(entry):
            continue
        # Prefer the text/general entry, then any other quota-bearing model.
        lowered = name.lower()
        if lowered in {"general", "minimax-m"} or lowered.startswith("minimax-m"):
            if chat_record is None:
                chat_record = entry
        elif fallback_record is None:
            fallback_record = entry

    record = chat_record or fallback_record
    if record is None:
        return []

    used_percent = _minimax_used_percent(record)
    if used_percent is None:
        return []

    reset_epoch = _minimax_reset_epoch(record.get("end_time"))
    start_epoch = _minimax_reset_epoch(record.get("start_time"))
    duration = (
        reset_epoch - start_epoch
        if reset_epoch is not None and start_epoch is not None and reset_epoch > start_epoch
        else 18_000
    )
    resets_in = _countdown(reset_epoch, now_epoch)
    return [
        QuotaWindow(
            provider="MiniMax",
            label="5-hour",
            used_percent=used_percent,
            resets_in=resets_in,
            source="minimax_oauth",
            elapsed_percent=_elapsed_percent(reset_epoch, duration, now_epoch),
        )
    ]


def _minimax_entry_has_quota(entry: dict[str, Any]) -> bool:
    """Return True if the entry carries any quota signal the parser can use."""
    total = entry.get("current_interval_total_count")
    if isinstance(total, (int, float)) and total > 0:
        return True
    for key in (
        "current_interval_remaining_percent",
        "usage_percent",
        "usagePercent",
    ):
        value = entry.get(key)
        if isinstance(value, (int, float)):
            return True
    return False


def _minimax_used_percent(record: dict[str, Any]) -> int | None:
    """Derive used-percent from count fields first, then remaining-percent fallback."""
    used = record.get("current_interval_usage_count")
    total = record.get("current_interval_total_count")
    if isinstance(used, (int, float)) and isinstance(total, (int, float)) and total > 0:
        return round(used * 100 / total)
    for key in (
        "current_interval_remaining_percent",
        "usage_percent",
        "usagePercent",
    ):
        value = record.get(key)
        if isinstance(value, (int, float)):
            return round(max(0, min(100, 100 - value)))
    return None


def _minimax_window_label(record: dict[str, Any]) -> str:
    """Derive a compact window label from start/end timestamps when present.

    Retained for diagnostic use; the dashboard currently pins the label to
    ``5-hour`` so it matches the provider config regardless of the live
    window's actual remaining duration.
    """
    start = record.get("start_time")
    end = record.get("end_time")
    if (
        isinstance(start, (int, float))
        and isinstance(end, (int, float))
        and end > start
    ):
        start_epoch = _minimax_to_epoch(start)
        end_epoch = _minimax_to_epoch(end)
        duration_hours = (end_epoch - start_epoch) / 3_600
        if duration_hours >= 1:
            return f"{round(duration_hours)}h"
        duration_minutes = round(duration_hours * 60)
        if duration_minutes > 0:
            return f"{duration_minutes}m"
    return "5h"


def _minimax_reset_epoch(value: object) -> float | None:
    number = _finite_number(value)
    if number is not None and number >= 0:
        return _minimax_to_epoch(number)
    return _iso_epoch(value)


def _minimax_to_epoch(value: int | float) -> float:
    """Normalize a MiniMax timestamp to epoch seconds.

    MiniMax emits 13-digit epoch-millisecond values for current-era dates.
    Older 10-digit epoch-second values are accepted unchanged.
    """
    return value / 1000 if value > 1e12 else float(value)


def _extract_gemini_used_percent(bucket: dict[str, Any]) -> int | None:
    rem_frac = bucket.get("remainingFraction")
    if rem_frac is None:
        rem_frac = bucket.get("remaining_fraction")
    if isinstance(rem_frac, (int, float)):
        return round(max(0.0, min(1.0, 1.0 - float(rem_frac))) * 100)
    utilization = bucket.get("utilization")
    if isinstance(utilization, (int, float)):
        return round(utilization)
    used_percent = bucket.get("used_percent")
    if used_percent is None:
        used_percent = bucket.get("usedPercent")
    if isinstance(used_percent, (int, float)):
        return round(used_percent)
    used = bucket.get("used")
    limit = bucket.get("limit")
    if limit is None:
        limit = bucket.get("total")
    if isinstance(used, (int, float)) and isinstance(limit, (int, float)) and limit > 0:
        return round(used * 100 / limit)
    remaining_percent = bucket.get("remaining_percent")
    if remaining_percent is None:
        remaining_percent = bucket.get("remainingPercent")
    if isinstance(remaining_percent, (int, float)):
        return round(max(0, min(100, 100 - remaining_percent)))
    return None


def _gemini_timing(
    bucket: dict[str, Any], label: str, now_epoch: float
) -> tuple[str | None, float | None]:
    reset_epoch = None
    for key in ("resets_at", "reset_at", "resetTime"):
        value = bucket.get(key)
        reset_epoch = _iso_epoch(value)
        if reset_epoch is None:
            number = _finite_number(value)
            if number is not None and number > 0:
                reset_epoch = number
        if reset_epoch is not None:
            break

    duration = None
    for period in (label, bucket.get("duration"), bucket.get("window")):
        if not isinstance(period, str):
            continue
        period = period.lower()
        if any(k in period for k in ("5h", "5-hour", "5_hour", "five_hour", "session", "300m")):
            duration = 18_000
        elif any(k in period for k in ("7d", "weekly", "7-day", "7_day", "seven_day")):
            duration = 604_800
        elif any(k in period for k in ("daily", "24-hour", "24_hour", "24h")):
            duration = 86_400
        if duration is not None:
            break

    resets_in = _countdown(reset_epoch, now_epoch)
    if resets_in is None:
        value = bucket.get("resets_in")
        if isinstance(value, str) and value.strip():
            resets_in = value.strip()
    return resets_in, _elapsed_percent(reset_epoch, duration, now_epoch)


def _gemini_summary_windows(
    groups: list[Any], now_epoch: float
) -> list[QuotaWindow]:
    """Parse ``retrieveUserQuotaSummary`` grouped 5-hour/weekly quota payloads."""
    gemini_group: dict[str, Any] | None = None
    fallback_group: dict[str, Any] | None = None
    other_groups: list[dict[str, Any]] = []

    for group in groups:
        if not isinstance(group, dict):
            continue
        buckets = group.get("buckets")
        if not isinstance(buckets, list) or not buckets:
            continue
        name_low = str(group.get("displayName") or "").lower()
        has_gemini_bucket = any(
            isinstance(b, dict) and "gemini" in str(b.get("bucketId") or "").lower()
            for b in buckets
        )
        if ("gemini" in name_low or has_gemini_bucket) and gemini_group is None:
            gemini_group = group
        else:
            if fallback_group is None:
                fallback_group = group
            other_groups.append(group)

    primary_group = gemini_group or fallback_group
    if primary_group is None:
        return []

    def _bucket_period_label(bucket: dict[str, Any]) -> str | None:
        hint = " ".join(
            str(bucket.get(k) or "")
            for k in ("window", "bucketId", "displayName")
        ).lower()
        if any(k in hint for k in ("5h", "5-hour", "5_hour", "five hour", "five_hour")):
            return "5-hour"
        if any(k in hint for k in ("weekly", "7d", "7-day", "7_day")):
            return "weekly"
        if any(k in hint for k in ("daily", "24h", "24-hour", "24_hour")):
            return "daily"
        return None

    windows: list[QuotaWindow] = []
    added: set[str] = set()
    by_label: dict[str, QuotaWindow] = {}

    for bucket in primary_group.get("buckets", []):
        if not isinstance(bucket, dict):
            continue
        used_percent = _extract_gemini_used_percent(bucket)
        if used_percent is None:
            continue
        label = _bucket_period_label(bucket)
        if label is None or label in added:
            continue
        resets_in, elapsed_percent = _gemini_timing(bucket, label, now_epoch)
        row = QuotaWindow(
            provider="Gemini",
            label=label,
            used_percent=used_percent,
            resets_in=resets_in,
            source="gemini_oauth",
            elapsed_percent=elapsed_percent,
        )
        added.add(label)
        by_label[label] = row
        windows.append(row)

    # Order 5-hour before weekly so it matches Claude/Kimi layout.
    order = {"5-hour": 0, "weekly": 1, "daily": 2}
    windows.sort(key=lambda w: order.get(w.label, 99))

    # Provide a backwards-compatible 'daily' alias for configs still requesting it.
    if "daily" not in added and windows:
        alias_src = by_label.get("5-hour") or by_label.get("weekly") or windows[0]
        windows.append(
            QuotaWindow(
                provider="Gemini",
                label="daily",
                used_percent=alias_src.used_percent,
                resets_in=alias_src.resets_in,
                source="gemini_oauth",
                elapsed_percent=alias_src.elapsed_percent,
            )
        )

    # Surface secondary groups (e.g., 3p-5h / 3p-weekly) by bucketId for opt-in configs.
    for group in other_groups:
        if group is primary_group:
            continue
        for bucket in group.get("buckets", []):
            if not isinstance(bucket, dict):
                continue
            bid = bucket.get("bucketId")
            if not isinstance(bid, str) or not bid.strip():
                continue
            norm_id = bid.strip().lower()
            if norm_id in added:
                continue
            used_percent = _extract_gemini_used_percent(bucket)
            if used_percent is None:
                continue
            period = _bucket_period_label(bucket) or norm_id
            resets_in, elapsed_percent = _gemini_timing(bucket, period, now_epoch)
            added.add(norm_id)
            windows.append(
                QuotaWindow(
                    provider="Gemini",
                    label=norm_id,
                    used_percent=used_percent,
                    resets_in=resets_in,
                    source="gemini_oauth",
                    elapsed_percent=elapsed_percent,
                )
            )

    return windows


def gemini_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize Gemini usage payload into quota rows (5-hour, weekly, daily, pro, flash, etc.)."""
    if isinstance(payload.get("groups"), list):
        summary_windows = _gemini_summary_windows(payload["groups"], now_epoch)
        if summary_windows:
            return summary_windows

    windows: list[QuotaWindow] = []

    array_candidates = ["buckets", "limits", "quota_buckets", "quotaMetrics"]
    array_data: list[Any] | None = None
    for key in array_candidates:
        if isinstance(payload.get(key), list):
            array_data = payload[key]
            break

    if array_data is not None:
        parsed_entries = []
        has_model_bucket = False
        for entry in array_data:
            if not isinstance(entry, dict):
                continue
            used_percent = _extract_gemini_used_percent(entry)
            if used_percent is None:
                continue
            if isinstance(entry.get("modelId"), str) and entry["modelId"].strip():
                has_model_bucket = True
            raw_label = str(
                entry.get("label")
                or entry.get("modelId")
                or entry.get("duration")
                or entry.get("window")
                or ""
            ).lower()
            resets_in, elapsed_percent = _gemini_timing(entry, raw_label, now_epoch)
            parsed_entries.append((raw_label, used_percent, resets_in, elapsed_percent))

        if parsed_entries:
            primary = None
            for item in parsed_entries:
                if "pro" in item[0]:
                    primary = item
                    break
            if primary is None:
                gemini_entries = [
                    item
                    for item in parsed_entries
                    if "gemini" in item[0] and not item[0].startswith("tab_")
                ]
                if gemini_entries:
                    primary = max(
                        gemini_entries,
                        key=lambda item: (item[1], 0 if "lite" in item[0] else 1),
                    )
            if primary is None:
                primary = parsed_entries[0]

            added_labels = set()
            for raw_label, used_percent, resets_in, elapsed_percent in parsed_entries:
                norm_labels = []
                if "pro" in raw_label:
                    norm_labels.extend(["pro", "daily", "24-hour"])
                elif "flash-lite" in raw_label:
                    norm_labels.append("flash-lite")
                elif "flash" in raw_label:
                    norm_labels.append("flash")
                if any(k in raw_label for k in ("5h", "5-hour", "5_hour", "session", "300m")):
                    norm_labels.append("5-hour")
                if any(k in raw_label for k in ("7d", "weekly", "7-day", "7_day")):
                    norm_labels.append("weekly")

                for norm in norm_labels:
                    if norm not in added_labels:
                        added_labels.add(norm)
                        windows.append(
                            QuotaWindow(
                                provider="Gemini",
                                label=norm,
                                used_percent=used_percent,
                                resets_in=resets_in,
                                source="gemini_oauth",
                                elapsed_percent=elapsed_percent,
                            )
                        )

            needs_daily_fallback = not windows or (
                has_model_bucket and not ({"5-hour", "weekly"} & added_labels)
            )
            if needs_daily_fallback and primary:
                for fallback_label in ("daily", "24-hour"):
                    if fallback_label not in added_labels:
                        added_labels.add(fallback_label)
                        windows.append(
                            QuotaWindow(
                                provider="Gemini",
                                label=fallback_label,
                                used_percent=primary[1],
                                resets_in=primary[2],
                                source="gemini_oauth",
                                elapsed_percent=primary[3],
                            )
                        )

            if windows:
                return windows

    bucket_mappings: tuple[tuple[tuple[str, ...], str], ...] = (
        (("five_hour", "5-hour", "5_hour", "session"), "5-hour"),
        (("seven_day", "weekly", "7-day", "7_day"), "weekly"),
        (("daily", "24-hour", "24_hour"), "daily"),
        (("pro", "gemini-pro"), "pro"),
        (("flash", "gemini-flash"), "flash"),
    )
    for keys, label in bucket_mappings:
        bucket = None
        for k in keys:
            if isinstance(payload.get(k), dict):
                bucket = payload[k]
                break
        if bucket is None:
            continue

        used_percent = _extract_gemini_used_percent(bucket)
        if used_percent is None:
            continue

        resets_in, elapsed_percent = _gemini_timing(bucket, label, now_epoch)
        windows.append(
            QuotaWindow(
                provider="Gemini",
                label=label,
                used_percent=used_percent,
                resets_in=resets_in,
                source="gemini_oauth",
                elapsed_percent=elapsed_percent,
            )
        )

    return windows


def _camel_to_kebab(name: str) -> str:
    """Convert product identifiers like ``GrokBuild`` to canonical ``grok-build``."""
    step1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1-\2", name.strip())
    return re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", step1).lower()


def grok_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize the Grok ``/v1/billing?format=credits`` payload into quota rows.

    Emits the active plan period (typically ``weekly``) from ``creditUsagePercent``
    plus opt-in per-product breakdowns from ``productUsage`` (e.g. ``grok-build``,
    ``grok-chat``, ``grok-tasks``, ``grok-voice``).
    """
    config = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    if not isinstance(config, dict):
        return []

    used_num = _finite_number(config.get("creditUsagePercent"))
    if used_num is None:
        return []
    used_percent = round(max(0.0, min(100.0, used_num)))

    period = config.get("currentPeriod") if isinstance(config.get("currentPeriod"), dict) else {}
    period_type = str(period.get("type") or "").upper()
    if "DAILY" in period_type:
        label = "daily"
        fallback_duration: float | None = 86_400
    elif "MONTHLY" in period_type:
        label = "monthly"
        fallback_duration = None
    else:
        label = "weekly"
        fallback_duration = 604_800

    start_epoch = _iso_epoch(period.get("start")) or _iso_epoch(config.get("billingPeriodStart"))
    end_epoch = _iso_epoch(period.get("end")) or _iso_epoch(config.get("billingPeriodEnd"))
    duration = (
        end_epoch - start_epoch
        if start_epoch is not None and end_epoch is not None and end_epoch > start_epoch
        else fallback_duration
    )
    resets_in = _countdown(end_epoch, now_epoch)
    elapsed_percent = _elapsed_percent(end_epoch, duration, now_epoch)

    windows: list[QuotaWindow] = [
        QuotaWindow(
            provider="Grok",
            label=label,
            used_percent=used_percent,
            resets_in=resets_in,
            source="grok_oauth",
            elapsed_percent=elapsed_percent,
        )
    ]

    product_usage = config.get("productUsage")
    if isinstance(product_usage, list):
        seen = {label}
        for entry in product_usage:
            if not isinstance(entry, dict):
                continue
            product = entry.get("product")
            pct = _finite_number(entry.get("usagePercent"))
            if not isinstance(product, str) or not product.strip() or pct is None:
                continue
            prod_label = _camel_to_kebab(product)
            if prod_label in seen:
                continue
            seen.add(prod_label)
            windows.append(
                QuotaWindow(
                    provider="Grok",
                    label=prod_label,
                    used_percent=round(max(0.0, min(100.0, pct))),
                    resets_in=resets_in,
                    source="grok_oauth",
                    elapsed_percent=elapsed_percent,
                )
            )
    return windows


def grokbot_windows_from_payload(
    payload: dict[str, Any], now_epoch: float
) -> list[QuotaWindow]:
    """Normalize Grok Bot's ``weekly-usage.cache`` persistence payload."""
    value = payload.get("value") if isinstance(payload.get("value"), dict) else payload
    if not isinstance(value, dict):
        return []
    kind = value.get("kind")
    if isinstance(kind, str) and kind != "present":
        return []

    reading = value.get("reading") if isinstance(value.get("reading"), dict) else value
    usage = reading.get("usage") if isinstance(reading.get("usage"), dict) else reading
    if not isinstance(usage, dict):
        return []

    used_num = _finite_number(usage.get("percentUsed"))
    if used_num is None:
        return []
    used_percent = round(max(0.0, min(100.0, used_num)))

    reset_raw = _finite_number(usage.get("nextResetMs"))
    reset_epoch: float | None = None
    if reset_raw is not None and reset_raw > 0:
        reset_epoch = reset_raw / 1000 if reset_raw > 1e11 else reset_raw
    if reset_epoch is not None and reset_epoch <= now_epoch:
        # Cached reading belongs to a previous weekly window that already reset.
        return []

    resets_in = _countdown(reset_epoch, now_epoch)
    elapsed_percent = _elapsed_percent(reset_epoch, 604_800, now_epoch)
    return [
        QuotaWindow(
            provider="GrokBot",
            label="weekly",
            used_percent=used_percent,
            resets_in=resets_in,
            source="grokbot_cache",
            elapsed_percent=elapsed_percent,
        )
    ]
