# Supported providers

Ration Dashboard tracks **paid coding-plan subscription quota windows** — how much
of a rolling allowance is used and when it resets — not pay-as-you-go API spend.
Each provider below has an opt-in adapter that reads your **existing local CLI
credentials** and calls an observed usage endpoint.

Every route is an **observed backend interface rather than a documented
consumer-quota API**, so all adapters are opt-in, experimental, and may stop
working if a provider changes its backend.

| Provider | Adapter | Windows tracked | Credential source (default) | Usage endpoint | Credential handling |
|----------|---------|-----------------|-----------------------------|----------------|---------------------|
| **Claude** (Claude Code) | `claude_oauth` | `5-hour`, `weekly`, `extra-usage` | `~/.claude/.credentials.json` | `api.anthropic.com/api/oauth/usage` | Read-only |
| **Codex** (Codex CLI) | `codex_oauth` | `weekly` | `~/.codex/auth.json` | `chatgpt.com/backend-api/wham/usage` | Read-only |
| **Kimi** (Kimi CLI) | `kimi_oauth` | `5-hour`, `weekly` | `~/.kimi-code/credentials/kimi-code.json` | `api.kimi.com/coding/v1/usages` | **Refreshes + rewrites** its own credential file |
| **MiniMax** (Token Plan) | `minimax_oauth` | `5-hour` | `~/.minimax/subscription.key` | `api.minimax.io/v1/token_plan/remains` | Read-only (Subscription Key) |
| **Gemini** (Gemini / Antigravity) | `gemini_oauth` | `5-hour`, `weekly` | `~/.gemini/credentials.json` (plus Antigravity OS keyring fallback) | `daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary` | **Refreshes + rewrites** file credentials; OS keyring is read-only |
| **Grok** (Grok CLI) | `grok_oauth` | `weekly` | `~/.grok/auth.json` | `cli-chat-proxy.grok.com/v1/billing?format=credits` | **Refreshes + rewrites** its own credential file when expired |
| **GrokBot** (Grok Bot desktop) | `grokbot_cache` | `weekly` | `~/AppData/Roaming/Grok Bot/sand-client-persistence` | Local persistence cache (no network) | Read-only (no credentials read) |

## Notes

- **Windows** are the buckets the dashboard renders for that provider. Claude also
  exposes opt-in per-model / per-surface weekly breakouts (`weekly-opus`,
  `weekly-sonnet`, `weekly-oauth`) that render only on plans that carry those
  limits — add them to a provider's `windows` to surface them.
- **Read-only** adapters never write, cache, or refresh credentials; the token
  travels only in an HTTPS `Authorization` header, never in a URL.
- **Kimi** and **Gemini** issue short-lived access tokens, so their adapters may
  exchange a `refresh_token` and atomically rewrite the rotated credentials back
  to the same file — the same refresh the provider's own CLI performs. The rotated
  file is written owner-only (`0600`). No other adapter writes credentials.
- **Manual** entries (`adapter: "manual"`) let you track any provider by hand with
  `manual_usage` values; a `manual`-sourced row is always labelled as such and is
  never blurred into a provider-verified reading.

For per-adapter detail (short-lived tokens, endpoint quirks, sign-in recovery),
see the corresponding section in the [README](README.md).
