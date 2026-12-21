resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "${var.name_prefix}-images"
  format        = "DOCKER"
  description   = "Images"
  depends_on    = [google_project_service.artifactregistry]
}

resource "google_compute_instance" "batch_worker" {
  name         = "${var.name_prefix}-batch-worker"
  machine_type = "e2-medium"
  zone         = "${var.region}-b"
  tags         = ["batch-worker"]

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 20
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.app_subnet.id
  }

  service_account {
    email  = google_service_account.batch_worker.email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    enable-oslogin = "TRUE"
  }
  depends_on = [google_project_service.compute]
}

resource "google_cloud_run_v2_service" "orders_api" {
  name                = "${var.name_prefix}-orders-api"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"

  template {
    service_account = google_service_account.orders_api.email

    scaling {
      min_instance_count = 0
      max_instance_count = 10
    }

    containers {
      image = "europe-west2-docker.pkg.dev/acme/images/orders:1.0.0"

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
      }

      env {
        name  = "ORDERS_DB_CONNECTION_NAME"
        value = google_sql_database_instance.orders_db.connection_name
      }

      env {
        name  = "ORDERS_DB_HOST"
        value = google_sql_database_instance.orders_db.private_ip_address
      }

      env {
        name  = "CACHE_HOST"
        value = google_redis_instance.cache.host
      }

      env {
        name  = "CACHE_PORT"
        value = google_redis_instance.cache.port
      }

      env {
        name  = "CACHE_CA_CERTIFICATE"
        value = join("\n", google_redis_instance.cache.server_ca_certs[*].cert)
      }

      env {
        name  = "ORDER_EVENTS_TOPIC"
        value = google_pubsub_topic.order_events.id
      }

      env {
        name  = "STRIPE_KEY_SECRET"
        value = google_secret_manager_secret.stripe_key.id
      }

      env {
        name  = "SESSIONS_DATABASE"
        value = google_firestore_database.sessions.name
      }
    }

    vpc_access {
      network_interfaces {
        network    = google_compute_network.vpc_network.id
        subnetwork = google_compute_subnetwork.app_subnet.id
      }

      egress = "PRIVATE_RANGES_ONLY"
    }
  }

  depends_on = [google_project_service.run]
}

resource "google_cloudfunctions2_function" "receipt_mailer" {
  name     = "${var.name_prefix}-receipt-mailer"
  location = var.region

  build_config {
    runtime     = "python312"
    entry_point = "handler"

    source {
      storage_source {
        bucket = google_storage_bucket.function_source.name
        object = google_storage_bucket_object.receipt_mailer.name
      }
    }
  }

  service_config {
    max_instance_count    = 10
    available_memory      = "256M"
    timeout_seconds       = 60
    service_account_email = google_service_account.receipt_mailer.email
    environment_variables = {
      RECEIPTS_BUCKET = google_storage_bucket.receipts.name
    }
    ingress_settings = "ALLOW_INTERNAL_ONLY"
  }

  depends_on = [
    google_project_service.cloudfunctions,
    google_project_service.cloudbuild,
    google_project_service.run,
    google_project_service.artifactregistry,
    google_project_service.eventarc,
    google_project_service.pubsub,
    google_project_iam_member.receipt_mailer_eventarc_eventreceiver,
  ]

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.order_events.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.receipt_mailer.email
  }
}

data "archive_file" "receipt_mailer" {
  type        = "zip"
  source_dir  = "${path.module}/functions/receipt_mailer"
  output_path = "${path.module}/.build/receipt_mailer.zip"
}

resource "google_storage_bucket" "function_source" {
  name                        = "${var.name_prefix}-fn-source-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
}

resource "google_storage_bucket_object" "receipt_mailer" {
  name   = "receipt_mailer-${data.archive_file.receipt_mailer.output_md5}.zip"
  bucket = google_storage_bucket.function_source.name
  source = data.archive_file.receipt_mailer.output_path
}
