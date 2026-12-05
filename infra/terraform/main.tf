# Serverless deployment on Google Cloud Run.
#
#   cd infra/terraform
#   terraform init
#   terraform apply -var project_id=my-project
#
# What gets created:
#   - required APIs
#   - Artifact Registry repo for images
#   - a dedicated least-privilege runtime service account
#   - Secret Manager secrets (empty containers; values are added out of band)
#   - the Cloud Run service (autoscaling 0..N, probes, secrets as env vars)
#   - a CI service account the GitHub Actions deploy workflow impersonates

locals {
  all_secrets = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "API_KEYS"]

  apis = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "aiplatform.googleapis.com",
    "iamcredentials.googleapis.com",
  ]
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  repository_id = var.service_name
  location      = var.region
  format        = "DOCKER"
  description   = "Container images for ${var.service_name}"
  depends_on    = [google_project_service.apis]

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }
}

# --- Identity: one service account per workload, minimum roles -------------
resource "google_service_account" "runtime" {
  account_id   = "${var.service_name}-run"
  display_name = "Runtime identity for ${var.service_name}"
}

resource "google_project_iam_member" "runtime_vertex" {
  project = var.project_id
  role    = "roles/aiplatform.user" # call Gemini / Claude on Vertex AI without any API key
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

# --- Secrets ----------------------------------------------------------------
resource "google_secret_manager_secret" "env" {
  for_each  = toset(local.all_secrets)
  secret_id = "${var.service_name}-${lower(replace(each.value, "_", "-"))}"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "runtime_access" {
  for_each  = google_secret_manager_secret.env
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

# --- The service --------------------------------------------------------------
resource "google_cloud_run_v2_service" "api" {
  name                = var.service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false
  depends_on          = [google_project_service.apis, google_secret_manager_secret_iam_member.runtime_access]

  template {
    service_account                  = google_service_account.runtime.email
    max_instance_request_concurrency = 20 # agent calls are I/O bound; tune with load tests
    timeout                          = "120s"

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    containers {
      image = var.image
      ports {
        container_port = 8080
      }
      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true # only billed for CPU while handling requests
      }

      env {
        name  = "LLM_PROVIDERS"
        value = var.llm_providers
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "LOG_LEVEL"
        value = "INFO"
      }

      dynamic "env" {
        for_each = toset(var.secret_env)
        content {
          name = env.value
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.env[env.value].secret_id
              version = "latest"
            }
          }
        }
      }

      startup_probe {
        http_get {
          path = "/readyz"
        }
        period_seconds    = 3
        failure_threshold = 10
      }
      liveness_probe {
        http_get {
          path = "/healthz"
        }
        period_seconds = 30
      }
    }
  }

  # Split of responsibilities: Terraform owns the infrastructure, the CD pipeline owns which
  # image is running. Without this, every `terraform apply` would roll back the last deploy.
  lifecycle {
    ignore_changes = [template[0].containers[0].image, client, client_version]
  }
}

resource "google_cloud_run_v2_service_iam_member" "public" {
  count    = var.public ? 1 : 0
  name     = google_cloud_run_v2_service.api.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# --- CI/CD identity (used by .github/workflows/deploy.yml) ---------------------
resource "google_service_account" "ci" {
  account_id   = "${var.service_name}-ci"
  display_name = "GitHub Actions deployer for ${var.service_name}"
}

resource "google_project_iam_member" "ci_roles" {
  for_each = toset(["roles/run.admin", "roles/artifactregistry.writer"])
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.ci.email}"
}

resource "google_service_account_iam_member" "ci_act_as_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.ci.email}"
}

# Keyless CI auth: GitHub's OIDC token is exchanged for short-lived GCP credentials.
# No long-lived JSON key to leak, rotate or explain to the CISO.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  attribute_condition                = "assertion.repository == \"${var.github_repo}\""

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "ci_wif" {
  service_account_id = google_service_account.ci.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repo}"
}
