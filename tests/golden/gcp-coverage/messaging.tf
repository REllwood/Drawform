resource "google_pubsub_topic" "events" {
  name = "${var.name_prefix}-events"
  depends_on = [
    google_project_service.pubsub,
    google_kms_crypto_key_iam_member.cloud_kms_events_agent,
  ]
  kms_key_name = google_kms_crypto_key.cloud_kms.id
}

resource "google_cloud_tasks_queue" "cloud_tasks" {
  name       = "${var.name_prefix}-cloud-tasks"
  location   = var.region
  depends_on = [google_project_service.cloudtasks]
}

resource "google_pubsub_topic" "work_queue" {
  name       = "${var.name_prefix}-work-queue"
  depends_on = [google_project_service.pubsub]
}

resource "google_pubsub_subscription" "work_queue" {
  name                       = "${var.name_prefix}-work-queue"
  topic                      = google_pubsub_topic.events.id
  ack_deadline_seconds       = 60
  message_retention_duration = "604800s"

  expiration_policy {
    ttl = ""
  }
}
