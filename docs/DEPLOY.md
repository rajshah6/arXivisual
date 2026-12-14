# Deploying arXivisual

Production runs in two pieces, both in the same Azure Container Apps environment (`arxivisual-api-env`, resource group `arxivisual-rg`, Terraform in [infra/](../infra/)):

| Part | Stack | Host |
|------|-------|------|
| Backend | FastAPI in Docker ([backend/Dockerfile](../backend/Dockerfile)) | Container App `arxivisual-api` (+ `arxivisual-worker`, `arxivisual-temporal`) |
| Frontend | Next.js 16 server (SSR, `output: "standalone"`) in Docker ([frontend/Dockerfile](../frontend/Dockerfile)) | Container App `arxivisual-web`, serving `arxivisual.org` |

Deploys are manual GitHub Actions runs (no push-to-deploy): `deploy-backend.yml` and `deploy-frontend.yml`, both authenticating to Azure with OIDC.

The backend image bundles Manim's system dependencies (FFmpeg, Cairo, Pango, a TeX Live install for `MathTex`), so it is large (~3 GB) and takes several minutes to build.

---

## Backend: Azure Container Apps

### 1. Build the image in ACR

Build remotely in Azure Container Registry — no local Docker needed. From the repo root:

```bash
az acr build -r ca82c08e2eadacr -t arxivisual-api:<tag> backend
```

Use a descriptive, dated tag (e.g. `tts-langfuse-20260825`) so rollbacks are unambiguous. The build context is the `backend/` directory; the Dockerfile installs the exact locked dependency set with `uv sync --frozen`, so a stale `uv.lock` fails the build instead of shipping silently (CI enforces the same invariant).

### 2. Deploy the new image

```bash
az containerapp update \
  -n arxivisual-api \
  -g arxivisual-rg \
  --image ca82c08e2eadacr.azurecr.io/arxivisual-api:<tag>
```

This creates a new revision and shifts traffic to it. The app runs a single always-on replica; a paper job's Manim renders are CPU-bound, so the replica is sized accordingly (2 vCPU / 4 Gi).

### 3. Verify

```bash
curl https://arxivisual-api.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io/api/health
```

`GET /api/health` reports database, Manim, and storage connectivity; expect `"status": "healthy"` with `"database": "connected"`, `"manim": "available (...)"`, and `"storage": "r2: connected"`. Also confirm `POST /api/render` returns 404 (see `RENDER_API_SECRET` below).

### Environment variables and secrets

Set these on the Container App (secrets referenced via `secretref:`; the rest as plain env vars). [backend/.env.example](../backend/.env.example) documents each one.

| Variable | Value / purpose |
|----------|-----------------|
| `AZURE_OPENAI_ENDPOINT` | Azure OpenAI resource endpoint (LLM + TTS both route through it) |
| `AZURE_OPENAI_API_KEY` | **secret** — API key for the resource |
| `AZURE_OPENAI_DEPLOYMENT` | Deployment name of the pipeline model (production uses `gpt-5-mini`; code defaults to `gpt-5`) |
| `AZURE_OPENAI_REASONING_EFFORT` | `low` \| `medium` \| `high` only: gpt-6-luna rejects `minimal` and gpt-5-mini rejects `none`/`xhigh`, so anything else would break one deployment or the rollback between them; the backend logs a warning and uses `low` instead. Reasoning tokens dominate output cost, so this is the main cost lever. `VISUAL_QA_REASONING_EFFORT` (default `medium`) does the same for the visual-QA judge and repair |
| `DATABASE_URL` | **secret** — Postgres flexible server URL, `postgresql://...?ssl=require`. Unset falls back to ephemeral SQLite, which is wiped on every redeploy |
| `STORAGE_MODE` | `r2` — videos go to Cloudflare R2 instead of the container filesystem |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_PUBLIC_URL` | R2 credentials (keys as **secrets**) and the public URL videos are served from |
| `RENDER_MODE` | `local` — Manim renders in-container via subprocess (a Modal.com path exists in code but is not used in production) |
| `ENVIRONMENT` | `production` — disables the raw-code `POST /api/render` endpoint unless `RENDER_API_SECRET` is also set |
| `RENDER_API_SECRET` | **secret**, optional — when set, `POST /api/render` accepts requests carrying it in the `X-Render-Secret` header; when unset in production, the endpoint is fully disabled (404) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | **secrets** — enable LLM tracing when both are present |
| `TURNSTILE_SECRET_KEY` | **secret** — server-side human verification on `POST /api/process`; fails closed when set |
| `DAILY_NEW_PAPER_CAP`, `RATE_LIMIT_PROCESS_GLOBAL`, `RATE_LIMIT_PROCESS_PER_IP_DAILY`, `IP_HASH_SECRET` | admission control knobs (see `backend/CLAUDE.md`) |
| `GOOGLE_CLIENT_ID` | Google OAuth client ID (public) for sign-in; the frontend reads it from `GET /api/auth/config`, so it is set here only. Terraform: `google_client_id`, `auth_session_secret`, `require_sign_in` — see [Sign-in rollout order](#sign-in-rollout-order-matters) |
| `AUTH_SESSION_SECRET` | **secret**, at least 32 characters — signs session tokens; rotating it signs everyone out |
| `REQUIRE_SIGN_IN` | `1` = starting a new paper needs a signed-in account (set only after the two above; otherwise every start is refused) |
| `RATE_LIMIT_PROCESS_PER_USER_DAILY` | new papers per account per rolling 24 h (default 3) |
| `LANGFUSE_HOST` | Langfuse region host (e.g. `https://us.cloud.langfuse.com`) |
| `LANGFUSE_TRACING_ENVIRONMENT` | `production` — keeps prod traces separate from dev |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | **secret** (Terraform writes it from `azurerm_application_insights.main`, [infra/insights.tf](../infra/insights.tf)) — turns on Azure Application Insights for the API and worker via the Azure Monitor OpenTelemetry distro (requests, outbound HTTP dependencies, exceptions, logs). Unset = off. Langfuse keeps its own tracer provider, so its LLM traces never reach App Insights and are never sampled by it ([backend/telemetry.py](../backend/telemetry.py)) |
| `OTEL_LOGS_EXPORTER` | `none` — app logs already reach the workspace as Container Apps console logs; without this the distro ships every INFO record a second time (unsampled) |
| `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` | `microsoft.fixed_percentage` / `0.2` — keep 20% of App Insights request traces. Set both: with the sampler name absent the distro defaults to rate limiting and reads the argument as traces *per second* |
| `POSTHOG_API_KEY` | **secret**, optional (`posthog_api_key` in Terraform) — PostHog project token; enables the server-side product events `paper_accepted` (API, distinct_id = the pseudonymous client fingerprint), `paper_completed` and `paper_failed_server` (whichever process finishes the job — the worker on the Temporal path, the API on the in-process fallback; distinct_id = job id, no person profile). Unset = no events, no client started |
| `POSTHOG_HOST` | PostHog ingestion host; default `https://us.i.posthog.com` (EU: `https://eu.i.posthog.com`). Only set alongside the token |
| `VOICEOVER_TTS_SERVICE`, `VOICEOVER_VOICE_NAME`, `VOICEOVER_TTS_MODEL` | Optional TTS overrides. Defaults (`openai` / `nova` / `gpt-4o-mini-tts`) reuse the `AZURE_OPENAI_*` credentials at render time — no extra key needed. The TTS model must match an Azure deployment name |

### Rollback

List available tags, newest first:

```bash
az acr repository show-tags -n ca82c08e2eadacr \
  --repository arxivisual-api --orderby time_desc -o table
```

Then redeploy the previous tag with the same `az containerapp update ... --image` command. Environment variables and secrets live on the app, not the image, so no reconfiguration is needed. Alternatively, reactivate a prior revision directly:

```bash
az containerapp revision list -n arxivisual-api -g arxivisual-rg -o table
az containerapp revision activate -n arxivisual-api -g arxivisual-rg --revision <name>
```

### ACR housekeeping

The registry is **Basic tier (10 GB)** and each image is ~3 GB (TeX Live), so it fills up after a few deploys. Periodically delete superseded tags, always keeping the live tag plus one rollback tag:

```bash
az acr repository delete -n ca82c08e2eadacr --image arxivisual-api:<old-tag>
```

---

## Frontend: Azure Container Apps

### 1. Build and deploy

```bash
gh workflow run deploy-frontend.yml          # from main, once CI is green
gh run watch                                 # ~4 minutes
```

[.github/workflows/deploy-frontend.yml](../.github/workflows/deploy-frontend.yml) builds `frontend/` in ACR as `arxivisual-web:gh-<sha>`, rolls the `arxivisual-web` Container App to it, then polls `/healthz` until the response carries that commit — in single-revision mode the old revision keeps serving until the new one passes its probes, so a plain 200 would prove nothing.

Build-time inputs come from **GitHub repository variables** (`gh variable set NAME --body VALUE`), not container env vars, because `next build` inlines them into the bundles:

| Repository variable | Value |
|----------|-------|
| `NEXT_PUBLIC_API_URL` | The backend origin (the Azure Container Apps API URL above). Unset: production builds fall back to it anyway ([frontend/lib/api.ts](../frontend/lib/api.ts)) |
| `NEXT_PUBLIC_TURNSTILE_SITE_KEY` | Cloudflare Turnstile site key (public). Unset = no widget, backend must have no secret either |
| `NEXT_PUBLIC_POSTHOG_KEY` | PostHog project token (`phc_…`, public). Unset = no product analytics and no `/ingest` proxy (see [Analytics](#analytics)) |
| `NEXT_PUBLIC_POSTHOG_HOST` | PostHog UI host: `https://us.posthog.com` (default when unset) or `https://eu.posthog.com`; also selects the ingest region the proxy forwards to |
| `NEXT_PUBLIC_CLARITY_PROJECT_ID` | Microsoft Clarity project id (public). Unset = no Clarity tag and no cookie consent bar |

The image also bakes in `APP_COMMIT_SHA` (reported by `/healthz`). Nothing else is configurable at runtime; the container listens on `:3000` as a non-root user.

First-time bootstrap (the app does not exist yet): run the workflow with `roll=false` so the image exists, then `terraform apply` with `web_image_tag = "gh-<sha>"` (see [infra/README.md](../infra/README.md)); every later deploy is the plain workflow run.

### 2. Verify

```bash
WEB=https://arxivisual-web.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io
curl -s $WEB/healthz                                  # {"status":"ok","commit":"<sha>","uptime_s":N}
curl -s -o /dev/null -w '%{http_code}\n' $WEB/explore   # 200
curl -s $WEB/abs/1706.03762 | grep -o '<title>[^<]*'    # "Attention Is All You Need · arXivisual" (server-rendered)
```

The last line is the SSR payoff: the paper route's server component fetches the paper's title/abstract from the API (3 s timeout, 10 min cache, any failure falls back to a generic title) so links unfurl with the paper, not the site card.

### 3. Rollback

```bash
az acr repository show-tags -n ca82c08e2eadacr --repository arxivisual-web --orderby time_desc -o table
az containerapp update -n arxivisual-web -g arxivisual-rg \
  --image ca82c08e2eadacr.azurecr.io/arxivisual-web:<previous-tag>
```

or `az containerapp revision activate` as for the backend. Images are ~400 MB on disk (~120 MB compressed in ACR; the Node base image is most of it). Prune *older* `arxivisual-web` tags with `az acr repository delete --image arxivisual-web:<old-tag>` — never the newest one: it shares its manifest with `latest`, which Terraform creates or replaces the app from, and deleting a tag deletes the manifest and every tag on it.

### 4. Custom domain and DNS (Porkbun)

`arxivisual.org` and `www.arxivisual.org` are custom domains on `arxivisual-web` with free Azure-managed (DigiCert) certificates ([infra/frontend.tf](../infra/frontend.tf), gated by `web_custom_domains_enabled`). Container Apps validates ownership through DNS, so the records must resolve **before** the apply that enables the domains — every phase fails without them, the certificate one only after a 30-minute wait. At Porkbun (DNS → arxivisual.org):

| Type | Host | Answer | Why |
|------|------|--------|-----|
| `CNAME` | `www` | `arxivisual-web.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io` | routes www to the app |
| `TXT` | `asuid.www` | the environment's custom-domain verification id | proves ownership of www |
| `A` | *(blank / apex)* | `20.10.252.218` (the environment's static IP) | apex cannot be a CNAME |
| `TXT` | `asuid` | the same verification id | proves ownership of the apex |

`terraform output web_dns_records` prints exactly these four rows once the app exists; or read the two values directly:

```bash
az containerapp env show -n arxivisual-api-env -g arxivisual-rg \
  --query '{ip:properties.staticIp, asuid:properties.customDomainConfiguration.customDomainVerificationId}'
```

Rules that matter: the `www` CNAME must point *directly* at the app FQDN (an intermediate CNAME or ALIAS blocks issuance and renewal); the apex must be an `A` record, not an ALIAS; if the zone ever gets a `CAA` record, add `0 issue digicert.com` next to it (as of the migration the zone has none — do not add one). Remove the old `www` CNAME to `vercel-dns` and any apex records Vercel asked for at the same time — a hostname resolving to two places validates nowhere. Certificates are issued a few minutes after validation and renew automatically as long as the records and public HTTP ingress stay in place.

### 5. Cut-over order (Vercel → Azure)

1. Merge, run `deploy-frontend.yml` with `roll=false`, then `terraform apply` with the defaults (`web_image_tag = "latest"`, `web_custom_domains_enabled = false`) (creates `arxivisual-web`, and sets `CORS_EXTRA_ORIGINS` + `TURNSTILE_ALLOWED_HOSTNAMES` on the API app so the new host may call it). Verify on the `azurecontainerapps.io` URL (step 2). Add that hostname to the Turnstile widget's allowed hostnames in the Cloudflare dashboard if you want the Start flow to work there too.
2. Create the four Porkbun records from `terraform output web_dns_records`; wait until `dig +short www.arxivisual.org` answers with the app FQDN, `dig +short arxivisual.org` with the static IP, and `dig +short TXT asuid.arxivisual.org` with the verification id. Apply with `web_custom_domains_enabled = true` (issuance takes a few minutes; the apply waits), then confirm `az containerapp hostname list -n arxivisual-web -g arxivisual-rg -o table` shows `SniEnabled` for both names.
3. `curl -sI https://www.arxivisual.org` and `https://arxivisual.org` return 200 with a valid certificate. Only now remove the domain from the Vercel project and delete the project — nothing in the backend references Vercel any more.

Rollback of the cut-over is the DNS change in reverse (point `www` back at `vercel-dns` while the Vercel project still exists). Note that removing a bound domain from Terraform needs a manual unbind first (`az containerapp hostname delete`): the azapi binding step has no delete behaviour.

### 6. Local production image

```bash
docker build -t arxivisual-web:local --build-arg NEXT_PUBLIC_API_URL=<api url> frontend
docker run --rm -p 3000:3000 arxivisual-web:local
```

---

## Analytics

Two client-side tools, each compiled in only when its repository variable (table above) is set. Local dev and CI run without either: no init code runs, no `/ingest` rewrite exists, and no request ever leaves for `*.posthog.com` or `clarity.ms`.

**PostHog — product analytics, cookies only with consent.** [frontend/instrumentation-client.ts](../frontend/instrumentation-client.ts) initialises `posthog-js` with `cookieless_mode: "on_reject"`, `opt_out_capturing_by_default: true` and `person_profiles: "never"`. A visitor who accepts the notice ([frontend/components/ConsentBar.tsx](../frontend/components/ConsentBar.tsx)) gets a first-party cookie and is recognised across days; everyone else is still counted, through a hash computed on PostHog's servers that changes daily. Session replay is off in code. Vercel's production build has no `NEXT_PUBLIC_POSTHOG_KEY`, so [frontend/next.config.ts](../frontend/next.config.ts) falls back to the public project token when `VERCEL_ENV=production`. Autocapture is off. Collected: pageviews and pageleaves (one per App Router navigation, via the dated `defaults`), web vitals, and the product events below, fired from client components through [frontend/lib/analytics.ts](../frontend/lib/analytics.ts):

| Event | Fired when | Properties |
|-------|------------|------------|
| `paper_start` | Start clicked on an unprocessed paper (`processArxivPaper` called) | `arxiv_id` |
| `paper_ready` | the status poll reaches `completed` | `arxiv_id`, `videos` (sections with a playable video) |
| `paper_failed` | the poll reaches `failed` (or `completed` with no paper) | `arxiv_id`, `reason`, `partial` (text survived, only videos failed) |
| `paper_open` | a gallery card is clicked on `/explore` | `arxiv_id`, `position` |
| `sign_in_prompt` | the start screen asks for sign-in (required, or the API answered 401) | `arxiv_id` |
| `sign_in` | a Google sign-in was accepted by the API | `arxiv_id` |
| `sign_in_failed` | the API refused the Google credential or the account | `arxiv_id`, `reason` |

`sign_in_prompt` → `sign_in` → `paper_start` is the funnel through the sign-in wall; none of the sign-in events carries an email or account id, and the signed-in address on the page is masked from Clarity replays (`data-clarity-mask`). The backend emits server-side counterparts (`paper_accepted` — with `signed_in` — `paper_completed`, `paper_failed_server`). Browser traffic goes to `/ingest/*` on our own origin; [frontend/next.config.ts](../frontend/next.config.ts) rewrites it to PostHog's US ingest/assets hosts, or the EU ones when `NEXT_PUBLIC_POSTHOG_HOST` contains `eu.` (`skipTrailingSlashRedirect` is on because the SDK posts to `/ingest/e/`). Two project toggles must be ON in the PostHog UI, otherwise cookieless events are dropped at ingestion / vitals never arrive: **Settings → Web analytics → Cookieless server hash mode** and **Settings → Autocapture → Web vitals**. Dashboards live in that PostHog project (`NEXT_PUBLIC_POSTHOG_HOST`): Web analytics for traffic, Product analytics for the events above.

**Microsoft Clarity — session replays and heatmaps, with consent.** Initialised from the same file via `@microsoft/clarity`. Clarity *does* set cookies (first-party `_clck`, `_clsk`), but only after consent: [frontend/components/ConsentBar.tsx](../frontend/components/ConsentBar.tsx) is the notice — a small bar at the bottom of every page until the visitor picks Accept or Decline, remembered in `localStorage`, never blocking the page. Accept calls Clarity's `consentV2` with `analytics_Storage: "granted"` and `ad_Storage: "denied"` (ads are never granted); Decline sends both denied, so Clarity keeps running cookieless (one id per page view, no cross-page replays); a remembered answer is replayed on every load before Clarity could set anything. Clarity's Consent Mode is on by default for EEA/UK/CH visitors only — enable it for the whole project in the Clarity project settings so every visitor is cookieless until they accept. Dashboard: https://clarity.microsoft.com → the project.

Checking a deployed build: with the key set, `curl -sI https://arxivisual.org/ingest/static/array.js` answers with a PostHog response (not a Next 404); with neither variable set, the served pages make no analytics request at all.

## CI

[.github/workflows/ci.yml](../.github/workflows/ci.yml) runs on every push and PR: backend ruff + pytest on Python 3.11 and 3.13 (offline, dummy provider credentials), frontend typecheck + lint + build (all hard gates), and Docker image builds for both halves gated on changes to their build inputs (backend: Dockerfile, `pyproject.toml`, `uv.lock`; frontend: Dockerfile, `.dockerignore`, `package*.json`, `next.config.ts`). Deploys are the manual workflows above — CI validates that the images still build but does not push them.

## Turnstile rollout order (matters)

1. Set the `NEXT_PUBLIC_TURNSTILE_SITE_KEY` repository variable and run `deploy-frontend.yml` — the widget appears and sends
   tokens; the backend ignores them while it has no secret (harmless).
2. Confirm the deployed bundle contains the widget (search for "Verifying you're human").
3. Only then set `turnstile_secret_key` (Terraform) / the `turnstile-secret-key` Container App secret.
   Doing this first turns every Start click into a 403 for humans.

## Sign-in rollout order (matters)

Starting a new paper can require a Google sign-in, with a per-account daily quota (`backend/api/auth.py`). It goes
live in four steps, each inert until the next. The frontend has **no** build variable for it: it asks the API
(`GET /api/auth/config`), so everything is switched from Terraform.

1. **Deploy the API** (`deploy-backend.yml`). With no `GOOGLE_CLIENT_ID` it behaves exactly as before and creates
   the `users` and `job_owners` tables at startup.
2. **Create the Google client and wire it in.** The client exists (its ID, which is public, is in
   `infra/terraform.tfvars.example`); the console steps are here for a rebuild or a second environment.
   Google Cloud Console → APIs & Services → OAuth consent screen:
   authorized domain `arxivisual.org` (the bare domain, no `www.`), privacy policy link
   `https://www.arxivisual.org/privacy` (required to publish), audience External, then **Publish app** (in
   "Testing" only listed test users can sign in; add no logo, it triggers a review). Clients → Create client → Web application, with these Authorized JavaScript origins and no
   redirect URIs: `https://arxivisual.org`, `https://www.arxivisual.org`, the web app's `azurecontainerapps.io`
   URL, `http://localhost:3000`, `http://localhost`. Put the client ID in `google_client_id` and a fresh
   `auth_session_secret` (`python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`) in `terraform.tfvars`,
   leave `require_sign_in = false`, plan and apply. Expect on `arxivisual-api`: `+ secret auth-session-secret`,
   `+ GOOGLE_CLIENT_ID`, `+ AUTH_SESSION_SECRET`, and `+ RATE_LIMIT_PROCESS_PER_IP=5` /
   `+ RATE_LIMIT_PROCESS_PER_IP_DAILY=3` (the code defaults, now explicit). Sign-in exists; nothing requires it.
3. **Deploy the frontend** (`deploy-frontend.yml`) and try it on production before anyone has to use it: open an
   un-animated paper with `?signin=1` (e.g. `/abs/<id>?signin=1`). The Google button appears; sign in, check
   "Signed in as …, 3 of 3 new papers left today", start the paper. Without the parameter the page is unchanged.
4. **Require it.** Set `require_sign_in = true`, plan and apply. Expect: `+ REQUIRE_SIGN_IN=1`,
   `DAILY_NEW_PAPER_CAP 100 -> 250`, `RATE_LIMIT_PROCESS_GLOBAL 6 -> 30`, `RATE_LIMIT_PROCESS_PER_IP 5 -> 10`,
   `RATE_LIMIT_PROCESS_PER_IP_DAILY 3 -> 20` (`local.admission` in `infra/container_apps.tf`: the ceilings loosen
   only together with the per-account limit) and `+ arxivisual-daily-cap-reached` (alert). Doing this before step 3
   turns every Start click into a 401 nobody can get past.

Rolling back is step 4 in reverse: `require_sign_in = false` restores anonymous starts and the old ceilings in one
apply. Keep all three variables in `terraform.tfvars` from then on — an apply without them plans exactly that
rollback.

Giving an account more than the default 3 a day (the person signs in once first), from `backend/` with the
production `DATABASE_URL` exported:

```bash
uv run python -m tools.account_access grant someone@university.edu --unlimited   # or --limit 20
uv run python -m tools.account_access list                                       # who has non-default access
uv run python -m tools.account_access delete someone@university.edu              # a deletion request (see /privacy)
```
