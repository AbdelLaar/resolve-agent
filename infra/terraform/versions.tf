terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }

  # Remote state: shared, locked, versioned. Never keep team state on a laptop.
  # Create the bucket once (gsutil mb gs://<project>-tfstate), then uncomment:
  # backend "gcs" {
  #   bucket = "<project>-tfstate"
  #   prefix = "resolve-agent"
  # }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
