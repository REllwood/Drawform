resource "google_storage_bucket" "static" {
  name                        = "${var.name_prefix}-static-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "inherited"
  force_destroy               = false

  versioning {
    enabled = true
  }

  encryption {
    default_kms_key_name = google_kms_crypto_key.cloud_kms.id
  }

  depends_on = [google_kms_crypto_key_iam_member.cloud_kms_storage_agent]
}

resource "random_id" "suffix" {
  byte_length = 3
}

resource "google_storage_bucket" "uploads" {
  name                        = "${var.name_prefix}-uploads-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }
}

resource "google_firestore_database" "profiles" {
  name                    = "${var.name_prefix}-profiles"
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = var.deletion_protection ? "DELETE_PROTECTION_ENABLED" : "DELETE_PROTECTION_DISABLED"
  depends_on              = [google_project_service.firestore]
}
