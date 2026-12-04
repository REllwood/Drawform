provider "google" {
  project        = var.project_id
  region         = var.region
  default_labels = merge({ project = var.name_prefix, managed-by = "terraform" }, var.labels)
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}
