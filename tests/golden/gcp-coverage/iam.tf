resource "google_service_account" "bastion" {
  account_id   = trimsuffix(substr("${var.name_prefix}-bastion", 0, 30), "-")
  display_name = "Bastion"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "web_mig" {
  account_id   = trimsuffix(substr("${var.name_prefix}-web-mig", 0, 30), "-")
  display_name = "Web MIG"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "platform_workload" {
  account_id   = trimsuffix(substr("${var.name_prefix}-platform-workload", 0, 30), "-")
  display_name = "Platform workload"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "platform_nodes" {
  account_id   = trimsuffix(substr("${var.name_prefix}-platform-nodes", 0, 30), "-")
  display_name = "Platform nodes"
  depends_on   = [google_project_service.iam]
}

resource "google_project_iam_member" "platform_nodes_logging_logwriter" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.platform_nodes.email}"
}

resource "google_project_iam_member" "platform_nodes_monitoring_metricwriter" {
  project = var.project_id
  role    = "roles/monitoring.metricWriter"
  member  = "serviceAccount:${google_service_account.platform_nodes.email}"
}

resource "google_project_iam_member" "platform_nodes_artifactregistry_reader" {
  project = var.project_id
  role    = "roles/artifactregistry.reader"
  member  = "serviceAccount:${google_service_account.platform_nodes.email}"
}

resource "google_service_account" "partner_svc" {
  account_id   = trimsuffix(substr("${var.name_prefix}-partner-svc", 0, 30), "-")
  display_name = "Partner svc"
  depends_on   = [google_project_service.iam]
}

resource "google_cloud_run_v2_service_iam_member" "partner_svc_public" {
  name     = google_cloud_run_v2_service.partner_svc.name
  location = google_cloud_run_v2_service.partner_svc.location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_service_account" "hooks" {
  account_id   = trimsuffix(substr("${var.name_prefix}-hooks", 0, 30), "-")
  display_name = "Hooks"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "resizer" {
  account_id   = trimsuffix(substr("${var.name_prefix}-resizer", 0, 30), "-")
  display_name = "Resizer"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "partner_api_gateway" {
  account_id   = trimsuffix(substr("${var.name_prefix}-partner-api-gateway", 0, 30), "-")
  display_name = "Partner API Gateway"
  depends_on   = [google_project_service.iam]
}

data "google_project" "current" {
  project_id = var.project_id
}

data "google_storage_project_service_account" "gcs" {
  project = var.project_id
}

resource "google_cloud_run_v2_service_iam_member" "hooks_public" {
  name     = google_cloudfunctions2_function.hooks.service_config[0].service
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_storage_bucket_iam_member" "static_public_read" {
  bucket = google_storage_bucket.static.name
  role   = "roles/storage.objectViewer"
  member = "allUsers"
}

resource "google_cloud_run_v2_service_iam_member" "partner_api_gateway_partner_svc" {
  name     = google_cloud_run_v2_service.partner_svc.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.partner_api_gateway.email}"
}

resource "google_cloud_run_v2_service_iam_member" "partner_api_gateway_hooks" {
  name     = google_cloudfunctions2_function.hooks.service_config[0].service
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.partner_api_gateway.email}"
}

resource "google_cloud_tasks_queue_iam_member" "partner_svc_cloud_tasks" {
  name     = google_cloud_tasks_queue.cloud_tasks.name
  location = google_cloud_tasks_queue.cloud_tasks.location
  role     = "roles/cloudtasks.enqueuer"
  member   = "serviceAccount:${google_service_account.partner_svc.email}"
}

resource "google_pubsub_topic_iam_member" "partner_svc_events" {
  topic  = google_pubsub_topic.events.name
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${google_service_account.partner_svc.email}"
}

resource "google_project_iam_member" "gcs_pubsub_publisher" {
  project = var.project_id
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"
}

resource "google_storage_bucket_iam_member" "resizer_uploads_events" {
  bucket = google_storage_bucket.uploads.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.resizer.email}"
}

resource "google_project_iam_member" "resizer_eventarc_eventreceiver" {
  project = var.project_id
  role    = "roles/eventarc.eventReceiver"
  member  = "serviceAccount:${google_service_account.resizer.email}"
}

resource "google_cloud_run_v2_service_iam_member" "resizer_uploads_invoker" {
  name     = google_cloudfunctions2_function.resizer.service_config[0].service
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.resizer.email}"
}

resource "google_project_iam_member" "platform_datastore_user" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.platform_workload.email}"

  condition {
    title      = "profiles only"
    expression = "resource.name == \"projects/${var.project_id}/databases/${google_firestore_database.profiles.name}\""
  }
}

resource "google_secret_manager_secret_iam_member" "platform_secret_manager" {
  secret_id = google_secret_manager_secret.secret_manager.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.platform_workload.email}"
}

resource "google_artifact_registry_repository_iam_member" "platform_artifact_registry" {
  location   = google_artifact_registry_repository.artifact_registry.location
  repository = google_artifact_registry_repository.artifact_registry.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.platform_workload.email}"
}

resource "google_project_iam_member" "web_mig_datastore_viewer" {
  project = var.project_id
  role    = "roles/datastore.viewer"
  member  = "serviceAccount:${google_service_account.web_mig.email}"

  condition {
    title      = "profiles only"
    expression = "resource.name == \"projects/${var.project_id}/databases/${google_firestore_database.profiles.name}\""
  }
}

resource "google_pubsub_subscription_iam_member" "partner_svc_work_queue_subscriber" {
  subscription = google_pubsub_subscription.work_queue.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_service_account.partner_svc.email}"
}
