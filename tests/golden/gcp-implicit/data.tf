resource "google_sql_database_instance" "accounts" {
  name                = "${var.name_prefix}-accounts"
  database_version    = "MYSQL_8_0"
  region              = var.region
  deletion_protection = var.deletion_protection

  settings {
    tier                        = "db-custom-1-3840"
    edition                     = "ENTERPRISE"
    availability_type           = "ZONAL"
    disk_type                   = "PD_SSD"
    disk_size                   = 20
    disk_autoresize             = true
    deletion_protection_enabled = var.deletion_protection

    backup_configuration {
      enabled            = true
      binary_log_enabled = true
    }

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }

    database_flags {
      name  = "cloudsql_iam_authentication"
      value = "on"
    }
  }

  depends_on = [
    google_project_service.sqladmin,
    google_service_networking_connection.main,
  ]
}

resource "google_sql_database" "accounts" {
  name     = "accounts"
  instance = google_sql_database_instance.accounts.name
}

resource "google_redis_instance" "sessions" {
  name                    = "${var.name_prefix}-sessions"
  tier                    = "BASIC"
  memory_size_gb          = 1
  region                  = var.region
  redis_version           = "REDIS_7_2"
  authorized_network      = google_compute_network.main.id
  connect_mode            = "DIRECT_PEERING"
  transit_encryption_mode = "SERVER_AUTHENTICATION"
  depends_on              = [google_project_service.redis]
}

resource "google_sql_user" "accounts_accounts_api" {
  name     = google_service_account.accounts_api.email
  instance = google_sql_database_instance.accounts.name
  type     = "CLOUD_IAM_SERVICE_ACCOUNT"
}

resource "google_sql_user" "accounts_legacy_app" {
  name     = google_service_account.legacy_app.email
  instance = google_sql_database_instance.accounts.name
  type     = "CLOUD_IAM_SERVICE_ACCOUNT"
}
