resource "google_secret_manager_secret" "stripe_key" {
  secret_id = "${var.name_prefix}-stripe-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.secretmanager]
}
