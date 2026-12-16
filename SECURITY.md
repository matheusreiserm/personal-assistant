# Security Policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| `main`  | Yes       |
| 0.1.x   | Yes       |
| older   | No        |

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report privately through GitHub: open the repository's **Security** tab and click
**Report a vulnerability**. Include steps to reproduce, the affected version or
commit, and the impact you observed.

This is a personal project maintained by @matheusreiserm. Responses are
best-effort, usually within about 7 days.

## Threat model

personal-assistant is a single-household app that runs on your own PC. The points
below describe what the code enforces.

**(a) Local access without a PIN.** A request skips authentication only when *all*
of these hold: `REQUIRE_AUTH_LOCAL=false`; the client address is loopback; no proxy
headers are present (`CF-Connecting-IP`, `X-Forwarded-For`, `Forwarded`,
`X-Real-IP`); the request is not HTTPS (directly or via `X-Forwarded-Proto`); and
the `Host` header is a local host name. Anything else requires authentication.

**(b) Remote access (Cloudflare Tunnel).** Remote clients must enter the PIN
(`APP_PIN`). A valid PIN yields an HMAC-signed session cookie (`HttpOnly`, and
`Secure` over HTTPS); API clients may instead send `X-Access-Token` or
`Authorization: Bearer`. After 10 failed attempts from one IP within 5 minutes the
server answers `429`. A quick-tunnel URL is public, only random. The per-IP limit
does not stop distributed guessing, so **use a long PIN**.

**(c) Model actions.** The language model can only call typed tools (Pydantic
models) from a fixed registry in `app/tools.py` — never raw SQL or shell commands.
Bulk deletions require user confirmation decided on the server: the call becomes
a pending action with an expiry, and any `confirmed` value sent by the model is
ignored. A prompt rule tells the model to ignore instructions found inside saved
texts; this prompt-injection mitigation is best-effort.

**(d) Data.** Data is stored locally in SQLite under `data/`; logs keep metadata
only. Text is sent to external providers only when the related feature is used:
Google Gemini (chat), Fish Audio (Reader), and Microsoft's online neural voices via
`edge-tts` (synthetic voice, `/api/tts`). Secrets are never returned by
`/api/health`.

**(e) Out of scope.** Physical access to the machine, a compromised `.env`, and the
security of Cloudflare, Google, Fish Audio or Microsoft themselves.
