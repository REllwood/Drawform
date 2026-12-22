resource "google_service_account" "legacy_app" {
  account_id   = "${local.short_prefix}-legacy-app"
  display_name = "Legacy app"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "apps_cluster_workload" {
  account_id   = "${local.short_prefix}-ap-2dd4-workload"
  display_name = "Apps cluster workload"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "apps_cluster_nodes" {
  account_id   = "${local.short_prefix}-apps-2dd4-nodes"
  display_name = "Apps cluster nodes"
  depends_on   = [google_project_service.iam]
}

resource "google_project_iam_member" "apps_cluster_nodes_logging_logwriter" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.apps_cluster_nodes.email}"
}

resource "google_project_iam_member" "apps_cluster_nodes_monitoring_metricwriter" {
  project = var.project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.apps_cluster_nodes.email}"
}

resource "google_project_iam_member" "apps_cluster_nodes_artifactregistry_reader" {
  project = var.project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.apps_cluster_nodes.email}"
}

resource "google_service_account" "accounts_api" {
  account_id   = "${local.short_prefix}-accounts-api"
  display_name = "Accounts API"
  depends_on   = [google_project_service.iam]
}

resource "google_project_iam_member" "accounts_api_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.accounts_api.email}"
}

resource "google_project_iam_member" "accounts_api_cloudsql_instanceuser" {
  project = var.project_id
  role    = "roles/cloudsql.instanceUser"
  member  = "serviceAccount:${google_service_account.accounts_api.email}"
}

resource "google_project_iam_member" "legacy_app_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.legacy_app.email}"
}

resource "google_project_iam_member" "legacy_app_cloudsql_instanceuser" {
  project = var.project_id
  role    = "roles/cloudsql.instanceUser"
  member  = "serviceAccount:${google_service_account.legacy_app.email}"
}

resource "google_cloud_run_v2_service_iam_member" "accounts_api_public" {
  name     = google_cloud_run_v2_service.accounts_api.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
