resource "google_storage_bucket" "receipts" {
  name                        = "${var.name_prefix}-receipts-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }
}

resource "random_id" "suffix" {
  byte_length = 3
}

resource "google_storage_bucket" "web_assets" {
  name                        = "${var.name_prefix}-web-assets-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "inherited"
  force_destroy               = false

  versioning {
    enabled = true
  }

  website {
    main_page_suffix = "index.html"
  }
}

resource "google_firestore_database" "sessions" {
  name                    = "${var.name_prefix}-sessions"
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = var.deletion_protection ? "DELETE_PROTECTION_ENABLED" : "DELETE_PROTECTION_DISABLED"
  depends_on              = [google_project_service.firestore]
}

resource "google_sql_database_instance" "orders_db" {
  name                = "${var.name_prefix}-orders-db"
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.deletion_protection

  settings {
    tier                        = "db-custom-1-3840"
    edition                     = "ENTERPRISE"
    availability_type           = "REGIONAL"
    disk_type                   = "PD_SSD"
    disk_size                   = 20
    disk_autoresize             = true
    deletion_protection_enabled = var.deletion_protection

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
    }

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.vpc_network.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }

    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "on"
    }
  }

  depends_on = [
    google_project_service.sqladmin,
    google_service_networking_connection.vpc_network,
  ]
}

resource "google_sql_database" "orders_db" {
  name     = "orders_db"
  instance = google_sql_database_instance.orders_db.name
}

resource "google_redis_instance" "cache" {
  name                    = "${var.name_prefix}-cache"
  tier                    = "BASIC"
  memory_size_gb          = 1
  region                  = var.region
  redis_version           = "REDIS_7_2"
  authorized_network      = google_compute_network.vpc_network.id
  connect_mode            = "DIRECT_PEERING"
  transit_encryption_mode = "SERVER_AUTHENTICATION"
  depends_on              = [google_project_service.redis]
}

resource "google_sql_user" "orders_db_orders_api" {
  name     = trimsuffix(google_service_account.orders_api.email, ".gserviceaccount.com")
  instance = google_sql_database_instance.orders_db.name
  type     = "CLOUD_IAM_SERVICE_ACCOUNT"
}

resource "google_sql_user" "orders_db_batch_worker" {
  name     = trimsuffix(google_service_account.batch_worker.email, ".gserviceaccount.com")
  instance = google_sql_database_instance.orders_db.name
  type     = "CLOUD_IAM_SERVICE_ACCOUNT"
}
