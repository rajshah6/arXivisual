# Log Analytics workspace backing the Container Apps environment (auto-named
# by the portal when the environment was created).
resource "azurerm_log_analytics_workspace" "main" {
  name                = "workspace-arxivisualrg2OvU"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
}

# Container Apps managed environment (workload-profiles mode, Consumption
# profile only).
resource "azurerm_container_app_environment" "main" {
  name                = "arxivisual-api-env"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  logs_destination           = "log-analytics"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

locals {
  # Only read when Terraform CREATES or REPLACES the api/worker app (the image
  # is in ignore_changes; deploys own it day to day), so bumping it plans as
  # "No changes". A recreate boots exactly this build on BOTH apps: keep it close
  # to what is live and NEVER prune this tag from ACR (see README, "ACR
  # housekeeping"). 2026-09-18: the live API image.
  app_image = "ca82c08e2eadacr.azurecr.io/arxivisual-api:gh-e106349610ef6514bfc47e76b06d4c5fed58db73"
}

# ---------------------------------------------------------------------------
# arxivisual-api: external FastAPI service on port 8000.
# Pulls its image with a system-assigned identity (AcrPull, see registry.tf).
# ---------------------------------------------------------------------------
resource "azurerm_container_app" "api" {
  # The deploy workflow (gh-<sha> tags) owns the image; Terraform owns
  # everything else. Without this, every CD deploy would appear as drift.
  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  name                         = "arxivisual-api"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  identity {
    type = "SystemAssigned"
  }

  ingress {
    external_enabled = true
    target_port      = 8000
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  registry {
    server   = "ca82c08e2eadacr.azurecr.io"
    identity = "system" # lowercase to match what the ACA API stores; "System" causes a perpetual cosmetic diff
  }

  secret {
    name  = "database-url"
    value = var.database_url
  }
  secret {
    name  = "s3-access-key"
    value = var.s3_access_key
  }
  secret {
    name  = "s3-secret-key"
    value = var.s3_secret_key
  }
  secret {
    name  = "azure-openai-api-key"
    value = var.azure_openai_api_key
  }
  secret {
    name  = "langfuse-public-key"
    value = var.langfuse_public_key
  }
  secret {
    name  = "langfuse-secret-key"
    value = var.langfuse_secret_key
  }
  # Dynamic because the Container Apps API rejects empty secret values. An
  # absent env means the backend SKIPS verification, so variables.tf now fails
  # the plan when this (or ip_hash_secret below) is empty: both are live, and
  # these blocks are effectively always materialized.
  dynamic "secret" {
    for_each = var.turnstile_secret_key != "" ? [1] : []
    content {
      name  = "turnstile-secret-key"
      value = var.turnstile_secret_key
    }
  }
  # HMAC key for the pseudonymous client-IP fingerprints in admission logs.
  dynamic "secret" {
    for_each = var.ip_hash_secret != "" ? [1] : []
    content {
      name  = "ip-hash-secret"
      value = var.ip_hash_secret
    }
  }
  # Application Insights — read off the resource (insights.tf), not a variable.
  secret {
    name  = "appinsights-connection-string"
    value = azurerm_application_insights.main.connection_string
  }
  # PostHog project token (product events); absent = analytics off.
  dynamic "secret" {
    for_each = var.posthog_api_key != "" ? [1] : []
    content {
      name  = "posthog-api-key"
      value = var.posthog_api_key
    }
  }
  # Signs sign-in session tokens (backend/api/auth.py); absent = sign-in off.
  dynamic "secret" {
    for_each = var.auth_session_secret != "" ? [1] : []
    content {
      name  = "auth-session-secret"
      value = var.auth_session_secret
    }
  }

  template {
    min_replicas = 1
    max_replicas = 2

    container {
      name  = "arxivisual-api"
      image = local.app_image
      # 2 vCPU / 4Gi existed only for the in-process Temporal fallback (peaked
      # at 2.2 GiB with two overlapping papers, 2026-09-09). The API now fails
      # closed with a 503 instead (fix/fail-closed-luna-safety), so it only
      # serves HTTP: 30-day peak 0.27 vCPU / 732 MiB, a fresh pod ~490 MiB.
      # ~CA$78/mo saved. Apply ONLY after that API image is deployed; step to
      # 0.75 / "1.5Gi" if WorkingSetBytes passes ~800 MiB.
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "LLM_PROVIDER"
        value = "azure"
      }
      env {
        name  = "AZURE_OPENAI_ENDPOINT"
        value = "https://arxivisual-openai.openai.azure.com"
      }
      env {
        name        = "AZURE_OPENAI_API_KEY"
        secret_name = "azure-openai-api-key"
      }
      env {
        name  = "AZURE_OPENAI_DEPLOYMENT"
        value = "gpt-5-mini"
      }
      env {
        name  = "STORAGE_MODE"
        value = "r2"
      }
      env {
        name  = "S3_ENDPOINT"
        value = "https://0c4b2250cd401bcd63be9985bae2710a.r2.cloudflarestorage.com"
      }
      env {
        name  = "S3_BUCKET"
        value = "arxivisual"
      }
      env {
        name        = "S3_ACCESS_KEY"
        secret_name = "s3-access-key"
      }
      env {
        name        = "S3_SECRET_KEY"
        secret_name = "s3-secret-key"
      }
      env {
        name  = "S3_PUBLIC_URL"
        value = "https://pub-c68fa9a916b34af1bcbdb557f12d9287.r2.dev"
      }
      env {
        name  = "ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "RENDER_MODE"
        value = "local"
      }
      env {
        name  = "AZURE_OPENAI_REASONING_EFFORT"
        value = "medium"
      }
      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "LANGFUSE_PUBLIC_KEY"
        secret_name = "langfuse-public-key"
      }
      env {
        name        = "LANGFUSE_SECRET_KEY"
        secret_name = "langfuse-secret-key"
      }
      env {
        name  = "LANGFUSE_HOST"
        value = "https://us.cloud.langfuse.com"
      }
      env {
        name  = "LANGFUSE_TRACING_ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "ENABLE_VISUAL_QA"
        value = "1"
      }
      env {
        name  = "VISUAL_QA_MODEL"
        value = "gpt-5-mini"
      }
      env {
        name  = "VISUAL_QA_REPAIR_MODEL"
        value = "gpt-5-mini"
      }
      # Admission control (see backend/api/throttle.py). A crawler ran ~250
      # new papers/day through the defaults in Sept 2026 by spoofing the
      # per-IP header; these bound the blast radius regardless of who shows up.
      # All four ceilings come from local.admission (bottom of this file),
      # which has two regimes switched by var.require_sign_in.
      env {
        name  = "RATE_LIMIT_PROCESS_GLOBAL"
        value = tostring(local.admission.global_per_hour)
      }
      # 80 -> 50 (2026-10-21 audit, cap-bound-demand / demand-organic-cap-bound).
      # The cap has been the spend ceiling since Oct 11: exactly 80 accepted on
      # 7 of 10 days and 1,476 daily-cap rejections Oct 11-17, all organic
      # (Oct 1-19: 1,146 distinct fingerprints, 1,013 of them single-accept,
      # at most 3 accepts per fingerprint per day bar one 5 on Oct 6), so LLM
      # cost scales with this number: ~CA$357/mo less on gpt-5-mini, ~CA$178/mo
      # once the worker is on gpt-6-luna, at the price of ~30 more papers
      # turned away on every cap day. Only the API reads it
      # (backend/api/throttle.py); the worker has no copy. Decided by Ajith
      # on 2026-11-02 to keep the credits lasting until 2028-07-29; revisit
      # once the cost per paper on gpt-6-luna is measured.
      #
      # 50 -> 100 (Ajith, 2026-11-26), now that it is measured. Nov 12-25 on
      # gpt-6-luna: cost/day ~= CA$5.5 fixed + CA$0.14 per accepted paper
      # (AI text + voice ~0.11, worker scale-out ~0.03-0.05), i.e. CA$12.6/day
      # at ~47 papers against a pace of CA$17.95/day that lasts to expiry. The
      # 50 cap closed on 8 of the last 10 days and turned away 25-39 distinct
      # people on each of the last 5 (159 people got nothing but rejections
      # in the week to Nov 26). Break-even is a SUSTAINED ~89 accepted papers/day:
      # expected demand (~75/day) lands near CA$16/day, under pace; 100 every
      # single day would be ~CA$19.5/day, ~9% over. If the 7-day average of
      # accepted papers passes ~89, set this to 90.
      #
      # 100 -> 250 with var.require_sign_in (2026-12-14). The cap stops being
      # the daily quota everyone races for and becomes a circuit breaker: the
      # per-person limit moves to the signed-in account (3 new papers per
      # account per rolling 24 h, backend/api/auth.py), which a cap keyed on
      # nothing and a limiter keyed on IP could never be. 250 is 2.5x the old
      # cap. On the Nov 26 cost model a day AT the breaker is ~CA$40.5
      # (5.5 + 250 x 0.14) against the CA$17.95/day pace; hit every day that
      # is ~CA$1,230/month, which fires the CA$575 budget's 100% and 150%
      # mails (budgets.tf) but not the hard stop at 300%. Break-even is still
      # a SUSTAINED ~89 accepted papers/day, so watch the 7-day average, not
      # this number. Budget OK from Ajith, relayed by Raj on 2026-12-14.
      # arxivisual-daily-cap-reached (alerts.tf) mails when the breaker trips.
      env {
        name  = "DAILY_NEW_PAPER_CAP"
        value = tostring(local.admission.daily_cap)
      }
      env {
        name  = "RATE_LIMIT_PROCESS_PER_IP"
        value = tostring(local.admission.per_ip_per_hour)
      }
      env {
        name  = "RATE_LIMIT_PROCESS_PER_IP_DAILY"
        value = tostring(local.admission.per_ip_per_day)
      }
      # Sign-in (backend/api/auth.py). The client ID is public and is served
      # to the frontend by GET /api/auth/config, so this is its only home.
      dynamic "env" {
        for_each = var.google_client_id != "" ? [1] : []
        content {
          name  = "GOOGLE_CLIENT_ID"
          value = var.google_client_id
        }
      }
      dynamic "env" {
        for_each = var.auth_session_secret != "" ? [1] : []
        content {
          name        = "AUTH_SESSION_SECRET"
          secret_name = "auth-session-secret"
        }
      }
      dynamic "env" {
        for_each = var.require_sign_in ? [1] : []
        content {
          name  = "REQUIRE_SIGN_IN"
          value = "1"
        }
      }
      dynamic "env" {
        for_each = var.turnstile_secret_key != "" ? [1] : []
        content {
          name        = "TURNSTILE_SECRET_KEY"
          secret_name = "turnstile-secret-key"
        }
      }
      dynamic "env" {
        for_each = var.ip_hash_secret != "" ? [1] : []
        content {
          name        = "IP_HASH_SECRET"
          secret_name = "ip-hash-secret"
        }
      }

      # Frontend hosts beyond the fixed production origins (api/cors.py) and
      # Turnstile hostnames beyond the defaults (api/turnstile.py): the web
      # app's own Container Apps FQDN, so it works before and after DNS moves.
      env {
        name  = "CORS_EXTRA_ORIGINS"
        value = "https://${azurerm_container_app.web.ingress[0].fqdn}"
      }
      env {
        name  = "TURNSTILE_ALLOWED_HOSTNAMES"
        value = "arxivisual.org,www.arxivisual.org,${azurerm_container_app.web.ingress[0].fqdn}"
      }

      env {
        name  = "USE_TEMPORAL"
        value = "1"
      }

      env {
        name  = "TEMPORAL_ADDRESS"
        value = "arxivisual-temporal.internal.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io:443"
      }

      env {
        name  = "TEMPORAL_TLS"
        value = "1"
      }

      # Appended (the provider diffs env blocks by position). Application
      # Insights: requests, dependencies, exceptions and logs from the API via
      # the Azure Monitor OpenTelemetry distro (backend/telemetry.py). Fixed
      # 20% trace sampling — the sampler name matters: without it the distro
      # reads OTEL_TRACES_SAMPLER_ARG as traces per second.
      env {
        name        = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        secret_name = "appinsights-connection-string"
      }
      env {
        name  = "OTEL_TRACES_SAMPLER"
        value = "microsoft.fixed_percentage"
      }
      env {
        name  = "OTEL_TRACES_SAMPLER_ARG"
        value = "0.2"
      }
      # App logs already reach the workspace as Container Apps console logs;
      # the distro would otherwise ship every INFO record a second time.
      env {
        name  = "OTEL_LOGS_EXPORTER"
        value = "none"
      }
      # PostHog product events (paper_accepted here; completions on the worker).
      dynamic "env" {
        for_each = var.posthog_api_key != "" ? [1] : []
        content {
          name        = "POSTHOG_API_KEY"
          secret_name = "posthog-api-key"
        }
      }
      dynamic "env" {
        for_each = var.posthog_api_key != "" ? [1] : []
        content {
          name  = "POSTHOG_HOST"
          value = var.posthog_host
        }
      }
      # Keep LAST (positional diffing, see above). The Azure Monitor distro maps
      # the OTel service.name to the Application Insights cloud role name;
      # without it every span arrives as role "unknown_service".
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "arxivisual-api"
      }
    }
  }
}

# ---------------------------------------------------------------------------
# arxivisual-temporal: Temporal server (auto-setup image) on internal TCP 7233.
# ---------------------------------------------------------------------------
resource "azurerm_container_app" "temporal" {
  name                         = "arxivisual-temporal"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  ingress {
    external_enabled = false
    target_port      = 7233
    # gRPC over ACA's standard http2 ingress (envoy terminates TLS on :443 and
    # forwards h2c) — raw TCP ingress proved unroutable on this environment.
    transport = "http2"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  secret {
    name  = "pg-pwd"
    value = var.postgres_admin_password
  }

  template {
    min_replicas = 1
    max_replicas = 1

    container {
      name  = "arxivisual-temporal"
      image = "temporalio/auto-setup:1.23.1.1"
      # 0.5 / 1Gi, down from 1.0 / 2Gi in the 2026-10-08 cost review. 30-day
      # peak was 61 millicores and 151 MiB (az monitor metrics, hourly max,
      # Sep 8-Oct 7; p99 45 m, flat memory, RestartCount 0); the Oct 4
      # recreate booted at <=34 m and <=81 MiB. It ran healthy at exactly
      # 0.5 / 1Gi on 2026-08-25 for ~1.5 h before an unexplained bump to
      # 1 / 2Gi during the ingress debugging. Temporal never drops below the
      # 0.01 vCPU idle threshold, so it bills at the ACTIVE rate (Cost
      # Management shows only Active meters for it, Sep 16-Oct 7) and the
      # saving scales with size: ~CA$56/mo. Go is pinned to one core by
      # automaxprocs at any size up to 1.75 vCPU, so 0.5 loses no parallelism.
      # Applying this starts a new Temporal revision. Single-revision mode
      # keeps the old one serving until the new one passes its probes (Learn:
      # zero downtime deployment), so the gap should be the handoff of the one
      # history shard, not the whole ~310 s startup window (unobserved: the
      # last Temporal roll was 2026-08-26). A paper submitted in that gap
      # fails open to the API's in-process pipeline, and that task dies if the
      # API rolls in the same apply. So apply this alone, never together with
      # a change that rolls arxivisual-api or arxivisual-worker, and only when
      # no paper is in flight (README "Applying"). As of 2026-10-08 the first
      # plan with this change also carries OTEL_SERVICE_NAME for the api and
      # worker unless that was applied first: split it.
      # Rollback: back to 1.0 / "2Gi" if RestartCount > 0 or the system log
      # shows OOMKilled. Next step after 1-2 clean weeks: 0.25 / "0.5Gi"
      # (another ~CA$28/mo).
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "DB"
        value = "postgres12"
      }
      env {
        name  = "DB_PORT"
        value = "5432"
      }
      env {
        name  = "POSTGRES_USER"
        value = "rabidcheese9"
      }
      env {
        name        = "POSTGRES_PWD"
        secret_name = "pg-pwd"
      }
      env {
        name  = "POSTGRES_SEEDS"
        value = "arxivisual-db.postgres.database.azure.com"
      }
      env {
        name  = "DBNAME"
        value = "temporal"
      }
      env {
        name  = "VISIBILITY_DBNAME"
        value = "temporal_visibility"
      }
      env {
        name  = "POSTGRES_TLS_ENABLED"
        value = "true"
      }
      env {
        name  = "POSTGRES_TLS_DISABLE_HOST_VERIFICATION"
        value = "true"
      }
      env {
        name  = "LOG_LEVEL"
        value = "info"
      }
      env {
        name  = "SQL_TLS_ENABLED"
        value = "true"
      }
      env {
        name  = "SQL_TLS"
        value = "true"
      }
      env {
        name  = "SQL_TLS_DISABLE_HOST_VERIFICATION"
        value = "true"
      }
      env {
        name  = "SQL_MAX_CONNS"
        value = "2"
      }
      env {
        name  = "SQL_MAX_IDLE_CONNS"
        value = "1"
      }
      env {
        name  = "NUM_HISTORY_SHARDS"
        value = "1"
      }

      env {
        name  = "BIND_ON_IP"
        value = "0.0.0.0"
      }

      env {
        name  = "TEMPORAL_BROADCAST_ADDRESS"
        value = "127.0.0.1"
      }

      # The live probes only set port/interval/failure-threshold (+ initial
      # delay on startup); timeout and success threshold are set explicitly to
      # the Kubernetes/ACA platform defaults so the first apply materializes
      # the values the platform already uses implicitly.
      startup_probe {
        transport               = "TCP"
        port                    = 7233
        initial_delay           = 10
        interval_seconds        = 10
        failure_count_threshold = 30
        timeout                 = 1
      }

      readiness_probe {
        transport               = "TCP"
        port                    = 7233
        interval_seconds        = 10
        failure_count_threshold = 3
        success_count_threshold = 1
        timeout                 = 1
      }
    }
  }
}

# ---------------------------------------------------------------------------
# arxivisual-worker: Temporal worker, no ingress. Pulls the image with the
# registry admin credential (stored as a container app secret).
# ---------------------------------------------------------------------------
resource "azurerm_container_app" "worker" {
  # The deploy workflow (gh-<sha> tags) owns the image; Terraform owns
  # everything else. Without this, every CD deploy would appear as drift.
  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  name                         = "arxivisual-worker"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  max_inactive_revisions       = 100

  registry {
    server               = "ca82c08e2eadacr.azurecr.io"
    username             = "ca82c08e2eadacr"
    password_secret_name = "ca82c08e2eadacrazurecrio-ca82c08e2eadacr"
  }

  secret {
    name  = "azure-openai-api-key"
    value = var.azure_openai_api_key
  }
  secret {
    name  = "s3-access-key"
    value = var.s3_access_key
  }
  secret {
    name  = "s3-secret-key"
    value = var.s3_secret_key
  }
  secret {
    name  = "database-url"
    value = var.database_url
  }
  secret {
    name  = "langfuse-public-key"
    value = var.langfuse_public_key
  }
  secret {
    name  = "langfuse-secret-key"
    value = var.langfuse_secret_key
  }
  secret {
    name  = "ca82c08e2eadacrazurecrio-ca82c08e2eadacr"
    value = var.acr_admin_password
  }
  secret {
    # libpq-style URI for the KEDA postgresql scaler (asyncpg's ssl= param is
    # not understood by libpq; sslmode= is).
    name  = "keda-pg-conn"
    value = "postgresql://rabidcheese9:${urlencode(var.postgres_admin_password)}@${azurerm_postgresql_flexible_server.main.fqdn}:5432/arxiviz?sslmode=require"
  }
  # Application Insights — read off the resource (insights.tf), not a variable.
  secret {
    name  = "appinsights-connection-string"
    value = azurerm_application_insights.main.connection_string
  }
  # PostHog project token (product events); absent = analytics off.
  dynamic "secret" {
    for_each = var.posthog_api_key != "" ? [1] : []
    content {
      name  = "posthog-api-key"
      value = var.posthog_api_key
    }
  }

  template {
    # KEDA autoscaling off durable queue depth: papers queue on Temporal, and
    # the count of active jobs in OUR domain table is the truthful backlog
    # signal. One extra replica per ~2 active jobs, capped at 3 (each replica
    # is 2 vCPU; the render concurrency cap applies per replica).
    min_replicas = 1
    max_replicas = 3
    # Time between SIGTERM and SIGKILL on scale-in or a revision roll. The
    # default 30 s killed every render the replica held (Oct 1-19: 595 render
    # activities timed out twice without a video, ~CA$53/mo of generation
    # spend). The worker drains for up to 9 min (temporal_app/worker.py
    # GRACEFUL_SHUTDOWN), so give it the platform maximum.
    termination_grace_period_seconds = 600

    custom_scale_rule {
      name             = "active-jobs"
      custom_rule_type = "postgresql"
      metadata = {
        # Only rows younger than the reaper's cutoff (db/queries.py
        # STALE_JOB_HOURS = 3 h) count: a zombie row must not hold a 2 vCPU
        # replica at the active rate until someone submits a paper. created_at
        # is naive UTC and the server timezone is UTC, so the comparison is
        # exact.
        query                      = "SELECT COUNT(*) FROM processing_jobs WHERE status IN ('queued','processing') AND created_at > (now() AT TIME ZONE 'UTC') - interval '3 hours'"
        targetQueryValue           = "2"
        activationTargetQueryValue = "0"
      }
      authentication {
        secret_name       = "keda-pg-conn"
        trigger_parameter = "connection"
      }
    }

    container {
      name  = "arxivisual-worker"
      image = local.app_image
      # Exec-form: Python is PID 1 and receives SIGTERM directly, which the
      # worker now handles by draining (temporal_app/worker.py). Pair with
      # termination_grace_period_seconds above.
      command = ["python", "/app/temporal_app/worker.py"]
      cpu     = 2.0
      memory  = "4Gi"

      env {
        name  = "LLM_PROVIDER"
        value = "azure"
      }
      env {
        name  = "AZURE_OPENAI_ENDPOINT"
        value = "https://arxivisual-openai.openai.azure.com"
      }
      # Text generation (~85% of LLM spend) runs on gpt-6-luna: $0.10 in /
      # $0.50 out per 1M tokens vs gpt-5-mini's $0.25 / $2.00, ~CA$370/mo at
      # Oct 2026 demand if output tokens stay within ~1.3x (break-even 4.3x).
      # Canary scope: VISUAL_QA_* and the api stay on gpt-5-mini until the
      # Langfuse token/quality comparison holds for 48-72 h. Rollback = set
      # this back to "gpt-5-mini" (still deployed, openai.tf) and apply.
      env {
        name  = "AZURE_OPENAI_DEPLOYMENT"
        value = azurerm_cognitive_deployment.gpt_6_luna.name
      }
      env {
        name  = "STORAGE_MODE"
        value = "r2"
      }
      env {
        name  = "S3_ENDPOINT"
        value = "https://0c4b2250cd401bcd63be9985bae2710a.r2.cloudflarestorage.com"
      }
      env {
        name  = "S3_BUCKET"
        value = "arxivisual"
      }
      env {
        name  = "S3_PUBLIC_URL"
        value = "https://pub-c68fa9a916b34af1bcbdb557f12d9287.r2.dev"
      }
      env {
        name  = "ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "RENDER_MODE"
        value = "local"
      }
      env {
        name  = "AZURE_OPENAI_REASONING_EFFORT"
        value = "medium"
      }
      env {
        name  = "LANGFUSE_HOST"
        value = "https://us.cloud.langfuse.com"
      }
      env {
        name  = "LANGFUSE_TRACING_ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "ENABLE_VISUAL_QA"
        value = "1"
      }
      env {
        name  = "VISUAL_QA_MODEL"
        value = "gpt-5-mini"
      }
      env {
        name        = "AZURE_OPENAI_API_KEY"
        secret_name = "azure-openai-api-key"
      }
      env {
        name        = "S3_ACCESS_KEY"
        secret_name = "s3-access-key"
      }
      env {
        name        = "S3_SECRET_KEY"
        secret_name = "s3-secret-key"
      }
      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "LANGFUSE_PUBLIC_KEY"
        secret_name = "langfuse-public-key"
      }
      env {
        name        = "LANGFUSE_SECRET_KEY"
        secret_name = "langfuse-secret-key"
      }
      env {
        name  = "TEMPORAL_ADDRESS"
        value = "arxivisual-temporal.internal.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io:443"
      }

      env {
        name  = "TEMPORAL_TLS"
        value = "1"
      }
      env {
        name  = "RENDER_CONCURRENCY"
        value = "3"
      }
      # Last on purpose: the live app has these two after RENDER_CONCURRENCY
      # (added with az later), and the provider diffs env blocks by position.
      env {
        name  = "VISUAL_QA_REPAIR"
        value = "1"
      }
      env {
        name  = "VISUAL_QA_REPAIR_MODEL"
        value = "gpt-5-mini"
      }

      # Appended after the two above for the same positional reason.
      # Application Insights for the worker (outbound dependencies, exceptions,
      # logs; there are no server spans here). Same fixed 20% sampling as the
      # API; Langfuse traces are on their own provider and unaffected.
      env {
        name        = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        secret_name = "appinsights-connection-string"
      }
      env {
        name  = "OTEL_TRACES_SAMPLER"
        value = "microsoft.fixed_percentage"
      }
      env {
        name  = "OTEL_TRACES_SAMPLER_ARG"
        value = "0.2"
      }
      # App logs already reach the workspace as Container Apps console logs;
      # the distro would otherwise ship every INFO record a second time.
      env {
        name  = "OTEL_LOGS_EXPORTER"
        value = "none"
      }
      # PostHog product events (paper_completed / paper_failed_server).
      dynamic "env" {
        for_each = var.posthog_api_key != "" ? [1] : []
        content {
          name        = "POSTHOG_API_KEY"
          secret_name = "posthog-api-key"
        }
      }
      dynamic "env" {
        for_each = var.posthog_api_key != "" ? [1] : []
        content {
          name  = "POSTHOG_HOST"
          value = var.posthog_host
        }
      }
      # Keep LAST (positional diffing). Cloud role name for the worker's
      # telemetry in Application Insights (see the same block on the API).
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "arxivisual-worker"
      }
    }
  }
}

# ---------------------------------------------------------------------------
# Admission ceilings on POST /api/process (backend/api/throttle.py), in two
# regimes. They are one object so the loose numbers can only be applied
# together with the thing that makes them safe.
#
#   anonymous (require_sign_in = false): what ran until Dec 2026. Nothing
#     identifies a person, so the global numbers ARE the limit: 100 new papers
#     a day, 6 an hour, and an address gets 5 an hour / 3 a day (the code
#     defaults, now stated here).
#
#   signed in (require_sign_in = true): each account gets 3 new papers per
#     rolling 24 h, counted from Postgres. The global numbers become a circuit
#     breaker that a normal day never reaches, and the per-IP numbers only
#     have to stop one machine farming accounts — at 3 a day a whole campus
#     behind one address shared three papers.
#       daily_cap        250  see the DAILY_NEW_PAPER_CAP comment above
#       global_per_hour   30  the code default. 250/day is ~10.4/hour on
#                             average and demand is not flat; 6/hour would
#                             have become the binding limit instead.
#       per_ip_per_hour   10  } ~7 accounts' worth a day from one address
#       per_ip_per_day    20  } before the address itself is held
# ---------------------------------------------------------------------------
locals {
  admission = var.require_sign_in ? {
    daily_cap       = 250
    global_per_hour = 30
    per_ip_per_hour = 10
    per_ip_per_day  = 20
    } : {
    daily_cap       = 100
    global_per_hour = 6
    per_ip_per_hour = 5
    per_ip_per_day  = 3
  }
}
