# $0 infrastructure-as-code target: Terraform deploys the Helm chart onto a local
# Kubernetes cluster (kind). Same workflow as a cloud deployment (init, plan, apply,
# state, drift), without a cloud account or a bill. CI runs exactly this on every push.
#
#   kind create cluster --name resolve
#   docker build -t resolve-agent:dev . && kind load docker-image resolve-agent:dev --name resolve
#   cd infra/terraform-local && terraform init && terraform apply
#   kubectl port-forward svc/resolve-resolve 8080:80      # then open http://localhost:8080

terraform {
  required_version = ">= 1.6"
  required_providers {
    helm = {
      source  = "hashicorp/helm"
      version = "~> 2.17"
    }
  }
}

variable "kube_context" {
  description = "kubectl context to deploy into (kind names it kind-<cluster>)"
  type        = string
  default     = "kind-resolve"
}

variable "image_repository" {
  type    = string
  default = "resolve-agent"
}

variable "image_tag" {
  type    = string
  default = "dev"
}

variable "llm_providers" {
  type    = string
  default = "mock"
}

provider "helm" {
  kubernetes {
    config_path    = "~/.kube/config"
    config_context = var.kube_context
  }
}

resource "helm_release" "resolve" {
  name             = "resolve"
  chart            = "${path.module}/../helm/resolve"
  namespace        = "resolve"
  create_namespace = true
  wait             = true
  timeout          = 300

  values = [yamlencode({
    image = {
      repository = var.image_repository
      tag        = var.image_tag
      pullPolicy = "Never" # image was side-loaded into kind; never pull from a registry
    }
    config = {
      LLM_PROVIDERS = var.llm_providers
    }
    # Small footprint so it fits on a laptop / free CI runner.
    autoscaling = {
      enabled     = true
      minReplicas = 1
      maxReplicas = 2
    }
  })]
}

output "service" {
  value = "resolve-resolve.${helm_release.resolve.namespace}.svc.cluster.local"
}
