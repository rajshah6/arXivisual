# Security Policy

## Reporting a Vulnerability

Please report vulnerabilities privately — do not open a public issue.

- **Preferred:** [GitHub Security Advisories](https://github.com/rajshah6/arXivisual/security/advisories/new) ("Report a vulnerability" on this repository)
- **Alternatively:** contact a maintainer directly (see the Creators section of the [README](README.md))

Include steps to reproduce and the impact you believe the issue has. We'll acknowledge reports as quickly as we can and keep you updated while we work on a fix. Please give us reasonable time to remediate before any public disclosure.

## Scope

- The backend API (the arXivisual API deployed on Azure Container Apps)
- The frontend at [arxivisual.org](https://www.arxivisual.org)

Out of scope: denial of service via volume alone (processing papers is intentionally expensive), and issues in third-party services we depend on (arXiv, Azure, Cloudflare, Langfuse) — report those upstream.

## Notes for Researchers

- `POST /api/render` executes caller-supplied Manim/Python code by design, for development only. In production it is disabled entirely unless the operator configures `RENDER_API_SECRET` and the caller presents it via the `X-Render-Secret` header; it returns 404 either way. Confirming that 404 is fine; attempting to bypass it on the production deployment is in scope to report, not to exploit further.
- Please don't test against production data beyond what's needed to demonstrate an issue.

## Bounty

This is a small open-source project — we do not offer a bug bounty. We will gladly credit reporters in the fix's release notes if desired.

## Abuse Controls (cost-bounded admission)

`POST /api/process` spends real money per accepted paper, and this repository is public, so the
limits are designed to hold even when the attacker has read them:

1. **Proof-of-humanity** — Cloudflare Turnstile, verified server-side (browser → API → siteverify).
   Direct API scripts never pass; verification fails closed if Cloudflare is unreachable.
2. **Durable daily cap** — `DAILY_NEW_PAPER_CAP` new-paper jobs per UTC day, counted from Postgres so
   it survives restarts and replicas. Already-visualized papers are always served for free.
3. **Sliding windows** — per-IP hourly and per-IP daily in memory; the global window is counted from the jobs table so every replica enforces the same number. Client identity is the rightmost
   `X-Forwarded-For` hop (appended by the ingress); client-supplied prefixes are ignored.
4. **Sign-in and a per-account quota** — an IP address is not a person, so the per-person limit hangs on a
   Google account: the API verifies Google's signed ID token itself (signature, audience, issuer, expiry,
   verified email) and issues its own bearer session. Each account gets `RATE_LIMIT_PROCESS_PER_USER_DAILY`
   new papers per rolling 24 hours, counted from Postgres and re-counted under a row lock at insert, so
   parallel requests cannot overshoot it. Required for new papers once `REQUIRE_SIGN_IN` is set; watching
   never needs an account. The email is stored to grant access by hand and is never logged or sent to analytics.

Submissions are logged with a hashed client fingerprint (never raw IPs) for abuse forensics.
Need bulk or programmatic access? Open an issue — that is a conversation, not a rate-limit race.
