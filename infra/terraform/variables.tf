variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "Region for Cloud Run and Artifact Registry"
  type        = string
  default     = "europe-west3" # Frankfurt: keep EU customer data in the EU
}

variable "service_name" {
  type    = string
  default = "resolve-agent"
}

variable "image" {
  description = "Full container image reference. CI passes the immutable digest/sha tag."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello" # placeholder for the very first apply
}

variable "llm_providers" {
  description = "Comma-separated provider chain, e.g. \"anthropic,vertex,mock\""
  type        = string
  default     = "mock"
}

# Env vars to load from Secret Manager, e.g. ["ANTHROPIC_API_KEY", "API_KEYS"].
# Terraform creates the (empty) secrets; add a value out of band, e.g.
#   echo -n "sk-..." | gcloud secrets versions add resolve-agent-anthropic-api-key --data-file=-
# and only then list the variable here. Secret VALUES never go in Terraform state or git.
variable "secret_env" {
  description = "Env var names loaded from Secret Manager (see comment above)"
  type        = list(string)
  default     = []
}

variable "min_instances" {
  description = "0 = scale to zero (cheapest; cold starts). 1+ = always warm."
  type        = number
  default     = 0
}

variable "max_instances" {
  type    = number
  default = 5
}

variable "github_repo" {
  description = "GitHub repository allowed to deploy, as owner/name"
  type        = string
  default     = "your-github-user/resolve-agent"
}

variable "public" {
  description = "Allow unauthenticated invocations (the app still enforces API keys if API_KEYS is set)"
  type        = bool
  default     = true
}
