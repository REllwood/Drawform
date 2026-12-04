resource "google_service_account" "legacy_app" {
  account_id   = trimsuffix(substr("${var.name_prefix}-legacy-app", 0, 30), "-")
  display_name = "Legacy app"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "apps_cluster_workload" {
  account_id   = trimsuffix(substr("${var.name_prefix}-apps-cluster-workloa", 0, 30), "-")
  display_name = "Apps cluster workload"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "accounts_api" {
  account_id   = trimsuffix(substr("${var.name_prefix}-accounts-api", 0, 30), "-")
  display_name = "Accounts API"
  depends_on   = [google_project_service.iam]
}

resource "google_cloud_run_v2_service_iam_member" "accounts_api_public" {
  name     = google_cloud_run_v2_service.accounts_api.name
  location = google_cloud_run_v2_service.accounts_api.location
  role     = "roles/run.invoker"
  member   = "allUsers"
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
