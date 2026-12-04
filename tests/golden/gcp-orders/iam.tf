resource "google_service_account" "batch_worker" {
  account_id   = trimsuffix(substr("${var.name_prefix}-batch-worker", 0, 30), "-")
  display_name = "Batch worker"
  depends_on   = [google_project_service.iam]
}

resource "google_service_account" "orders_api" {
  account_id   = trimsuffix(substr("${var.name_prefix}-orders-api", 0, 30), "-")
  display_name = "Orders API"
  depends_on   = [google_project_service.iam]
}

resource "google_cloud_run_v2_service_iam_member" "orders_api_public" {
  name     = google_cloud_run_v2_service.orders_api.name
  location = google_cloud_run_v2_service.orders_api.location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_service_account" "receipt_mailer" {
  account_id   = trimsuffix(substr("${var.name_prefix}-receipt-mailer", 0, 30), "-")
  display_name = "Receipt mailer"
  depends_on   = [google_project_service.iam]
}

resource "google_storage_bucket_iam_member" "web_assets_public_read" {
  bucket = google_storage_bucket.web_assets.name
  role   = "roles/storage.objectViewer"
  member = "allUsers"
}

resource "google_project_iam_member" "orders_api_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.orders_api.email}"
}

resource "google_project_iam_member" "orders_api_cloudsql_instanceuser" {
  project = var.project_id
  role    = "roles/cloudsql.instanceUser"
  member  = "serviceAccount:${google_service_account.orders_api.email}"
}

resource "google_pubsub_topic_iam_member" "orders_api_order_events" {
  topic  = google_pubsub_topic.order_events.name
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${google_service_account.orders_api.email}"
}

resource "google_project_iam_member" "receipt_mailer_eventarc_eventreceiver" {
  project = var.project_id
  role    = "roles/eventarc.eventReceiver"
  member  = "serviceAccount:${google_service_account.receipt_mailer.email}"
}

resource "google_cloud_run_v2_service_iam_member" "receipt_mailer_order_events_invoker" {
  name     = google_cloudfunctions2_function.receipt_mailer.service_config[0].service
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.receipt_mailer.email}"
}

resource "google_storage_bucket_iam_member" "receipt_mailer_receipts" {
  bucket = google_storage_bucket.receipts.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.receipt_mailer.email}"
}

resource "google_secret_manager_secret_iam_member" "orders_api_stripe_key" {
  secret_id = google_secret_manager_secret.stripe_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.orders_api.email}"
}

resource "google_project_iam_member" "orders_api_datastore_user" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.orders_api.email}"

  condition {
    title      = "sessions only"
    expression = "resource.name == \"projects/${var.project_id}/databases/${google_firestore_database.sessions.name}\""
  }
}

resource "google_artifact_registry_repository_iam_member" "orders_api_images" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.orders_api.email}"
}

resource "google_project_iam_member" "batch_worker_cloudsql_client" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.batch_worker.email}"
}

resource "google_project_iam_member" "batch_worker_cloudsql_instanceuser" {
  project = var.project_id
  role    = "roles/cloudsql.instanceUser"
  member  = "serviceAccount:${google_service_account.batch_worker.email}"
}
