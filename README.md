<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo-dark.png">
  <img src="logo.png" alt="Ration" width="200">
</picture>

# Quota windows for paid coding plans

[![CI](https://github.com/dermottcreegan/ration/actions/workflows/ci.yml/badge.svg)](https://github.com/dermottcreegan/ration/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

How much of each subscription you have spent, and when it resets — every
provider in one window you can keep pinned on top, or in one fixed-height
terminal pane that never scrolls.

## Visual dashboard

![The ration ui window in the Compact HUD layout with Status Traffic colours, showing used bars and elapsed-time needles for seven providers](screenshot-ui.png)

```sh
# Visual local dashboard (opens in a frameless Edge/Chrome app window)
ration ui --fixture example-quota.json
# Or on Windows with your live providers.local.json (add --always-on-top to pin it):
.\scripts\wmux-ui.cmd
.\scripts\wmux-ui.cmd --always-on-top
```

`ration ui` serves a self-contained local dashboard over `127.0.0.1` backed by
the same collection, cache, and query layers (no extra dependencies, no CDN
requests, and no credentials sent to the browser). You can switch live between
**Combined + Needle**, **Stacked Dual Bars**, and **Compact HUD** layouts,
choose **Provider Dual-Tone** (distinct used + remaining colour pair per
provider), **Brand + Cool Left**, or **Status Traffic** colour schemes, adjust
bar height, pin the window **Always on Top** (`--always-on-top` or the **Pin**
button / `t` key on Windows), and toggle light/dark themes. Pass `--browser` to
open in a regular tab or `--no-open` to serve headless.

## Terminal view

![Ration tracking five providers in a terminal pane, with used/remaining bars and reset countdowns](screenshot.png)

It runs in Wmux, tmux, Windows Terminal, or a normal Linux terminal.

<details>
<summary>Example of the paired-bar terminal view</summary>

```text
Provider  Session      Metric  Progress / remaining

Claude    Weekly       Used    [██████    ] 60% used  40% left
                       Elapsed [████      ] 40% elapsed; 4d 4h left; 20pp ahead

Codex     Weekly       Used    [██        ] 20% used  80% left
                       Elapsed [██████    ] 60% elapsed; 2d 19h left; 40pp behind

Last Refresh: 12:30:00
```

</details>

The dashboard redraws the same fixed number of lines using standard ANSI cursor control, so it does **not scroll** during refresh.

Choose the layout with `--display` (also works with provider configs and watch mode):

```sh
# Original compact layout: one row per quota, hash/dot usage bar and reset countdown
ration --fixture example-quota.json --display classic --watch

# Solid usage + elapsed-time bars with pacing (default)
ration --fixture example-quota.json --display paired --watch

# Slim line meters: coloured heavy fill, thin grey remaining track
ration --fixture example-quota.json --display lines --watch
```

Python callers can pass `display="classic"`, `display="paired"`, or
`display="lines"` to `render_frame`; omitting it keeps the paired view.
All modes use the same quota data, cache, colour thresholds, and refresh behavior. The classic view
does not require Unicode block glyphs. Display selection does not change
the query API.

In the default paired view, each quota has two vertically aligned **solid Unicode bars** on the same
0–100% scale: **Used** and **Elapsed**. Fractional cells make small changes
visible. The elapsed row also shows time remaining until reset.

The `lines` view keeps the same two-row comparison with low block strokes:
`▂` (quarter-height) for consumed/elapsed and `▁` (eighth-height) for the
remaining track, without brackets. Both align along the bottom of the cell.
Line usage fill uses vivid green below 50%, amber from 50–79%, and red at
80% or above (explicit RGB colours, requiring a true-colour terminal).
Elapsed fill stays cyan; the remaining track is grey. These strokes give
the fill a visibly thicker profile than box-drawing lines across terminal
fonts. With `--no-colour`, stroke height still distinguishes fill from track.
Line meters have ten steps; the solid `paired` view retains finer
fractional-cell precision. Unknown values remain `??????????`, not empty tracks.

**Ahead** means usage exceeds elapsed time (consuming faster than an even
schedule); **behind** means slower consumption, potentially leaving quota
unused at reset. `pp` means percentage points. This is a linear pacing guide,
not a prediction of future demand. Time bars are cyan; usage bars retain their
green/yellow/red utilization thresholds. `--no-colour` removes ANSI colours,
not the solid glyphs; use a terminal font with Unicode block support.

Timing is calculated at the same refresh as usage and remains frozen with
cached readings. Missing reset/duration information shows `time unknown`
and no pace claim; it is never treated as 0% elapsed. Paid-overage buckets
without a known billing period likewise have unknown timing.

When a provider cannot be reached, its rows fall back to the last known good
reading and are labelled `(cached HH:MM)`, with the footer reporting
`(partial)`. A stale or missing figure is always marked as such rather than
quietly shown as current.

A first run has no cache to fall back on, so a provider that is briefly
rate-limited shows as `unknown` with a note that it should recover on the next
refresh. This is normal and needs no action.

## Status

`0.1.0` is an early local-first prototype:

- [x] Aligned solid usage/elapsed-time bars with fractional-cell precision and pacing.
- [x] Non-scrolling refresh loop.
- [x] Combine any number of normalized local JSON feeds.
- [x] Experimental, explicit opt-in Claude Code, Codex CLI, Kimi CLI, MiniMax Subscription Key, and Gemini OAuth usage adapters.
- [x] Credential-free last-known-good cache, visibly labelled `stale` on refresh failure; a first failure renders `unavailable` without a traceback.

It deliberately focuses on **consumer/coding subscriptions**, not API spend. Provider connections must state whether a value is provider-reported, locally observed, manually supplied, or unavailable.

See [`supported-providers.md`](supported-providers.md) for the full list of adapters, the quota windows each one tracks, and how each handles credentials.

> **Every provider adapter is opt-in, experimental, and may stop working.**
> No provider publishes a consumer-quota API, so each adapter reads an observed
> backend interface and can break without warning if that backend changes. This
> applies to all adapters below; the per-adapter sections note only the risks
> specific to that provider.

## Quick start

Python 3.11 or newer is required; there are no third-party runtime
dependencies. Install the package to get the `ration` command, then try it
against credential-free example data:

```bash
pip install .
ration --fixture example-quota.json --watch
```

Stop the dashboard with `Ctrl+C`.

Every example below uses `ration`. Without installing, run the module
directly instead — `python3 -m ration_dashboard` (or `py -3 -m
ration_dashboard` on Windows) accepts exactly the same options.

### macOS and Ubuntu

From the repository root, run the portable launcher:

```bash
sh scripts/ration.sh
```

On its first run, the launcher copies `providers.example.json` to the private,
git-ignored `providers.local.json`. Review that file if any provider CLI stores
its credentials somewhere other than the default path. The launcher then
starts the dashboard in watch mode.

Pass normal dashboard options after the script name. For example:

```bash
# Render once instead of watching continuously
sh scripts/ration.sh --once

# Refresh every 30 seconds
sh scripts/ration.sh --watch --refresh-seconds 30
```

The launcher uses `python3` by default. Set `PYTHON` when a different executable
is needed, such as a virtual environment:

```bash
PYTHON="$PWD/.venv/bin/python" sh scripts/ration.sh
```

The same command works in macOS Terminal, iTerm2, Ubuntu Terminal, and a
persistent `tmux` pane. The cache is stored under `$XDG_STATE_HOME` when set,
or `~/.local/state/ration/cache.json` otherwise.

### Windows

Windows command launchers are included for Wmux or Windows Terminal:

```text
scripts\wmux-demo.cmd      example data, no credentials
scripts\wmux-claude.cmd    Claude Code
scripts\wmux-codex.cmd     Codex CLI
scripts\wmux-kimi.cmd      Kimi CLI
scripts\wmux-minimax.cmd   MiniMax Token Plan
scripts\wmux-gemini.cmd    Gemini CLI
scripts\wmux-all.cmd       every configured provider
```

Each per-provider launcher attempts that adapter alone, using the credentials of
the Windows account running Wmux. `wmux-all.cmd` also creates a private
`providers.local.json` from the non-secret template if necessary.

`wmux-all.cmd` forwards command-line options to the dashboard. For example:

```bat
scripts\wmux-all.cmd --display lines
```

Use `--no-colour` if your terminal does not support ANSI colours.

## Provider configuration

`providers.example.json` is the checked-in template; `providers.local.json` is private and git-ignored. Every tracked provider has one entry with its displayed name, adapter type, expected session windows, optional HTTPS usage endpoint, and credential **path** (not a key).

```bash
# macOS / Ubuntu
cp providers.example.json providers.local.json
${EDITOR:-nano} providers.local.json
ration --providers-config providers.local.json --watch
```

```bat
rem Windows
copy providers.example.json providers.local.json
notepad providers.local.json
ration --providers-config providers.local.json --watch
```

The top-level `refresh_minutes` controls watch frequency (default five minutes). `--refresh-seconds` remains available as an explicit one-off override. The `usage_endpoint` value is reference metadata only: the Claude/Codex adapters retain their own allowlisted endpoints and will not send OAuth credentials to an arbitrary URL from configuration.

**Never put an OAuth access token, refresh token, API key, cookie, or account ID in this JSON.** The loader rejects inline OAuth fields. OAuth adapters receive only a local `credential_path` reference; manual providers use the `manual_usage` values. Claude, Codex, and MiniMax only read their credential files. Kimi and Gemini can refresh an expired OAuth session and write the rotated credentials back to the same file, as described in their adapter sections. The default Codex entry selects only `weekly` because the Codex OAuth endpoint exposes only the weekly subscription window; configure additional `windows` to surface whatever the adapter reports.

The Claude entry opts into the buckets Anthropic ships for every plan by default: `5-hour` (rolling session), `weekly` (all-models aggregate), and `extra-usage` (paid overage — rendered as `$used  $remaining left` instead of percent). Anthropic's response also carries three **opt-in** per-model / per-surface weekly breakouts — `weekly-opus`, `weekly-sonnet`, `weekly-oauth` — that are only populated on plans with those limits. Add any of those labels to `windows` to surface them; omit them and the rows do not render at all.

## Combining providers

Each `--fixture` file must use this normalized, credential-free format:

```json
{
  "refreshed_at": "2026-07-21T20:42:16+01:00",
  "windows": [
    {
      "provider": "Kimi",
      "label": "weekly",
      "used_percent": 38,
      "resets_in": "3d 23h",
      "elapsed_percent": 43.5,
      "source": "provider_reported"
    }
  ]
}
```

Pass `--fixture` repeatedly to combine feeds:

```bash
ration \
  --fixture claude.json \
  --fixture codex.json \
  --fixture kimi.json \
  --watch
```

`used_percent` may be `null` when a source cannot reliably supply it. The dashboard will show an unknown grey bar rather than inventing a figure.

`elapsed_percent` is optional (`null` means unknown), in the range 0–100,
measured at the same instant as usage and `resets_in`. It is accepted in
fixture rows and `manual_usage` entries, persisted in the credential-free
cache, and exposed on each `ration query` window / Python `WindowUsage`.
Old fixtures and caches still load, with timing shown as unknown. Live
adapters derive it from reset timestamps and known quota durations; human
countdown strings alone are not used to invent a period.

## Query API

The dashboard renders a frame for a person to read. `ration query` answers the
same questions as structured JSON, so a script or an agent can check remaining
capacity without parsing the rendered frame.

List the configured model names. This reads configuration only — no
credentials are touched and no upstream is contacted:

```bash
ration query --list --providers-config providers.local.json
```

```json
{ "models": ["claude", "codex", "kimi", "minimax", "gemini"] }
```

Query every configured model and all of its windows (`5-hour`, `weekly`,
`extra-usage`, and any others that provider defines):

```bash
ration query --providers-config providers.local.json
```

Query a single model, by id or display name (case-insensitive):

```bash
ration query claude --providers-config providers.local.json
```

```json
{
  "refreshed_at": "22:56:16 BST",
  "stale": false,
  "model": {
    "id": "claude",
    "display_name": "Claude",
    "adapter": "claude_oauth",
    "windows": [
      {
        "label": "5-hour",
        "used_percent": 14,
        "remaining_percent": 86,
        "resets_in": "3h 53m",
        "source": "claude_oauth",
        "used_dollars": null,
        "limit_dollars": null,
        "cached_at": null,
        "elapsed_percent": 22.333333333333332,
        "available": true
      }
    ]
  }
}
```

Add `--indent 0` for a single compact line, which is easier to pipe into `jq`:

```bash
ration query --providers-config providers.local.json --indent 0 | jq '.models[].id'
```

An unknown model name exits `2` and lists the configured names on stderr.

### Reading the output

- `used_percent` / `remaining_percent` are `null` when the figure is genuinely
  unknown. Treat `null` as *unknown*, never as `0`.
- `available` is `true` only when the window carries a real reading. Use it as
  the guard before acting on a number.
- `used_dollars` / `limit_dollars` are populated for paid-overage buckets
  (Claude's `extra-usage`), which are measured in currency rather than percent.
- `cached_at` is set when the reading came from the last-known-good snapshot
  rather than the just-completed refresh, and `stale` reports the same at the
  snapshot level. Queries go through the same cache as the dashboard, so a
  briefly rate-limited provider reports its last good value instead of dropping
  to unknown.

The same data is available in Python:

```python
from pathlib import Path
from ration_dashboard.api import load_config, list_model_names, query_models
from ration_dashboard.__main__ import collect_configured_windows

config = load_config(Path("providers.local.json"))
list_model_names(config)

snapshot = query_models(
    config,
    Path("cache.json"),
    refresher=lambda: collect_configured_windows(config),
    refreshed_at="now",
)
claude = snapshot.model("claude")

# Always guard on `available` before trusting a number: a rate-limited or
# unreachable provider reports `None`, which means *unknown*, not zero.
window = claude.five_hour
if window is not None and window.available:
    print(f"Claude 5-hour: {window.remaining_percent}% left, resets in {window.resets_in}")
else:
    print("Claude 5-hour: no reading available")
```

`snapshot.stale` reflects the refresh as a whole, so it stays `False` when only
*some* providers fail. To judge one model, check that model's own windows with
`available`.

## Claude adapter

The Claude adapter reads only the existing local Claude Code OAuth access token from the default Claude credentials file and sends it in an HTTPS authorization header. It does not print, cache, or write the token.

To smooth over occasional upstream/network blips, the usage request is retried
once after a short delay for connection errors, HTTP 408/429, and HTTP 5xx
responses. Authentication and other permanent client errors are not retried.

```bash
ration --claude --watch
```

Run it in the same operating-system account where Claude Code is authenticated.

Each Anthropic usage response carries every labelled quota bucket the subscription exposes (rolling 5-hour session, all-models weekly, weekly breakouts for Opus and Sonnet, weekly OAuth-apps, and the paid `extra_usage` dollar bucket). The adapter parses them all in a single call, so picking up a new row costs no extra API traffic.

## Codex adapter

The Codex adapter reads only the existing Codex CLI OAuth `access_token` and optional account ID from its normal local authentication file. It sends the token only as an HTTPS authorization header; it never logs, caches, refreshes, or writes credentials.

```bash
ration --codex --watch
```

It normalizes the Codex OAuth subscription window as `weekly` (the Codex OAuth usage endpoint exposes only the weekly allowance; the 5-hour session window is not populated for OAuth users). On a 401/403 or missing credentials, sign in using the official `codex` CLI; the dashboard will not modify its auth state.

## Kimi adapter

The Kimi adapter reads the existing Kimi CLI OAuth credentials from its normal local authentication file and sends the `access_token` only as an HTTPS `Authorization: Bearer` header to `https://api.kimi.com/coding/v1/usages`. It never logs or caches credentials.

```bash
ration --kimi --watch
```

The Kimi CLI's credentials file lives at `~/.kimi-code/credentials/kimi-code.json` (older installs may still have a stale copy under `~/.kimi/credentials/kimi-code.json` from before a CLI migration; the dashboard reads the `~/.kimi-code/...` path by default). It exposes a rolling 5-hour window (the `limits[]` entry whose window duration is 300 minutes) and a 7-day weekly window (the top-level `usage` object); there is currently no monthly bucket in this endpoint's response even though the Kimi billing page shows a monthly "Total usage" figure.

**Kimi's `access_token` is short-lived (observed `expires_in: 900`, i.e. 15 minutes)**, unlike Claude/Codex/MiniMax tokens which stay valid far longer. When the stored token is expired (or within 60 seconds of expiring) and a `refresh_token` is present, the dashboard exchanges it at `https://auth.kimi.com/api/oauth/token` using the Kimi CLI's own public OAuth client id, then atomically writes the rotated `access_token`/`refresh_token`/`expires_at` back to the same credentials file — the same refresh flow the Kimi CLI itself performs. This keeps the row live without the CLI running. If no `refresh_token` is available (or the server rejects it), sign in again with `kimi login`.

## MiniMax adapter

The MiniMax adapter reads a MiniMax Token Plan **Subscription Key** (`sk-cp-…`) from a separate, read-only local file and sends it only as an HTTPS `Authorization: Bearer` header to the public coding-plan endpoint at `https://api.minimax.io/v1/token_plan/remains`. The dashboard never writes the key to the cache, the rendered output, or the URL.

```bash
ration --minimax --watch
```

The Subscription Key lives in a plain-text file you control (default `~/.minimax/subscription.key`). **Never put the Subscription Key itself in `providers.local.json`** — the file is git-ignored but it ships in portable bundles and is shown to `notepad` in the quickstart.

```json
{
  "id": "minimax",
  "display_name": "MiniMax",
  "adapter": "minimax_oauth",
  "credential_path": "~/.minimax/subscription.key",
  "windows": ["5-hour"]
}
```

The endpoint is a JSON document with a `data.model_remains` array. The adapter unwraps the envelope, prefers the `general` chat-model entry, derives used percent from `current_interval_usage_count` / `current_interval_total_count` (falling back to inverting `current_interval_remaining_percent` when counts are absent), and reads the reset countdown from `end_time`. The window label is pinned to `5-hour` (the Token Plan window) regardless of the live window's actual remaining duration.

## Gemini adapter

The Gemini adapter reads OAuth state created by Gemini-compatible Google clients
and queries Antigravity's `retrieveUserQuotaSummary` endpoint (with fallback to
`retrieveUserQuota`) using an HTTPS `Authorization: Bearer` header. It never
logs or caches credentials.

```bash
ration --gemini --watch
```

The public provider template enables the adapter with `5-hour` and `weekly`
windows (matching Antigravity's rolling 5-hour and 7-day Gemini model pools).
The collector also recognizes legacy `daily`, `pro`, and `flash` buckets as
well as opt-in third-party pool IDs (`3p-5h`, `3p-weekly`).

When the stored access token is expired (or within 60 seconds of expiring) and
a refresh token is present, the dashboard refreshes the Google OAuth session
and writes the updated access token, refresh token (when rotated), and expiry
metadata back to the credential file. It checks the explicitly configured path
first, then known Gemini, Antigravity, and gcloud credential locations, and
finally falls back (read-only) to the Antigravity OS keyring entry
(`gemini:antigravity` on Windows). When `retrieveUserQuota` requires a Code
Assist project ID (HTTP 403), the adapter resolves `cloudaicompanionProject`
via `loadCodeAssist` and fetches `retrieveUserQuotaSummary` on
`daily-cloudcode-pa.googleapis.com` (falling back to `cloudcode-pa.googleapis.com`
and `retrieveUserQuota`). This adapter additionally depends on observed *client
credential formats*, not just an observed endpoint.

## Grok adapter

The Grok adapter reads the existing Grok CLI OIDC session from `~/.grok/auth.json`
and sends the bearer token over HTTPS to
`https://cli-chat-proxy.grok.com/v1/billing?format=credits`. It tracks the
active `weekly` credit usage percentage and period boundaries (and also parses
opt-in per-product rows such as `grok-build`, `grok-chat`, `grok-tasks`, and
`grok-voice`).

```bash
ration --grok --watch
```

When the stored access token is expired and both `refresh_token` and
`oidc_client_id` are present, the adapter exchanges it at
`https://auth.x.ai/oauth2/token` and atomically writes the rotated credentials
back to `~/.grok/auth.json` (`0600`).

## GrokBot adapter

The GrokBot adapter reads Grok Bot desktop's local `weekly-usage.cache` blob
under its `sand-client-persistence` directory (read-only, no credentials read
and no network calls). It matches the active account slot when present and
reports the current `weekly` percentage, reset countdown, and elapsed progress,
ignoring readings whose reset timestamp has already passed.

```bash
ration --grokbot --watch
```

## Security and privacy

- Never commit credentials, browser cookies, local usage files, or `quota.json`.
- The repository contains examples only; the `.gitignore` excludes common local files.
- Do not treat API cost/rate-limit data as consumer subscription allowance.
- Do not show stale cached data as current; show refresh time and source state.
- Provider adapters are opt-in. Claude, Codex, and MiniMax are read-only; Kimi
  and Gemini may refresh and atomically rewrite their own OAuth credential files.

## Development

```bash
python -m unittest discover -s tests -v
```

CLI tests use temporary `--cache` paths. Keep fixture/demo test data isolated
from the real dashboard cache: otherwise a failed live refresh can display
test percentages as last-known-good subscription usage.

## Licence

MIT. See [`LICENSE`](LICENSE).
