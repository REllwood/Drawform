resource "google_kms_key_ring" "cloud_kms" {
  name       = "${var.name_prefix}-cloud-kms"
  location   = var.region
  depends_on = [google_project_service.cloudkms]
}

resource "google_kms_crypto_key" "cloud_kms" {
  name            = "cloud-kms"
  key_ring        = google_kms_key_ring.cloud_kms.id
  rotation_period = "7776000s"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_secret_manager_secret" "secret_manager" {
  secret_id = "${var.name_prefix}-secret-manager"

  replication {
    auto {}
  }

  depends_on = [google_project_service.secretmanager]
}

resource "google_kms_crypto_key_iam_member" "cloud_kms_storage_agent" {
  crypto_key_id = google_kms_crypto_key.cloud_kms.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"
}

resource "google_project_service_identity" "pubsub" {
  provider   = google-beta
  project    = var.project_id
  service    = "pubsub.googleapis.com"
  depends_on = [google_project_service.pubsub]
}

resource "google_kms_crypto_key_iam_member" "cloud_kms_pubsub_agent" {
  crypto_key_id = google_kms_crypto_key.cloud_kms.id
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = google_project_service_identity.pubsub.member
}
