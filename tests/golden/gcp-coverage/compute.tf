resource "google_artifact_registry_repository" "artifact_registry" {
  location      = var.region
  repository_id = "${var.name_prefix}-artifact-registry"
  format        = "DOCKER"
  description   = "Artifact Registry"
  depends_on    = [google_project_service.artifactregistry]
}

resource "google_compute_instance" "bastion" {
  name         = "${var.name_prefix}-bastion"
  machine_type = "e2-small"
  zone         = "${var.region}-b"
  tags         = ["bastion"]

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 20
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.apps.id

    access_config {}
  }

  service_account {
    email  = google_service_account.bastion.email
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

resource "google_compute_instance_template" "web_mig" {
  name_prefix  = "${var.name_prefix}-web-mig-"
  machine_type = "e2-standard-2"
  tags         = ["web-mig", "web-firewall"]

  disk {
    source_image = "debian-cloud/debian-12"
    auto_delete  = true
    boot         = true
    disk_size_gb = 20
  }

  network_interface {
    subnetwork = google_compute_subnetwork.apps.id
  }

  service_account {
    email  = google_service_account.web_mig.email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    enable-oslogin = "TRUE"
  }

  lifecycle {
    create_before_destroy = true
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_region_instance_group_manager" "web_mig" {
  name               = "${var.name_prefix}-web-mig"
  base_instance_name = "web-mig"
  region             = var.region

  version {
    instance_template = google_compute_instance_template.web_mig.self_link_unique
  }

  named_port {
    name = "port-80"
    port = 80
  }
}

resource "google_compute_region_autoscaler" "web_mig" {
  name   = "${var.name_prefix}-web-mig"
  region = var.region
  target = google_compute_region_instance_group_manager.web_mig.id

  autoscaling_policy {
    min_replicas    = 1
    max_replicas    = 6
    cooldown_period = 60

    cpu_utilization {
      target = 0.6
    }
  }
}

resource "google_container_cluster" "platform" {
  name                = "${var.name_prefix}-platform"
  location            = var.region
  network             = google_compute_network.core_vpc_network.id
  subnetwork          = google_compute_subnetwork.apps.id
  deletion_protection = var.deletion_protection
  initial_node_count  = 0

  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  ip_allocation_policy {}

  release_channel {
    channel = "REGULAR"
  }

  depends_on = [
    google_project_service.container,
    google_project_iam_member.platform_nodes_logging_logwriter,
    google_project_iam_member.platform_nodes_monitoring_metricwriter,
  ]
}

resource "google_container_node_pool" "platform" {
  name       = "default"
  cluster    = google_container_cluster.platform.id
  location   = var.region
  node_count = 1

  node_config {
    machine_type    = "e2-standard-2"
    service_account = google_service_account.platform_nodes.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]

    workload_metadata_config {
      mode = "GKE_METADATA"
    }
  }
}

resource "google_cloud_run_v2_service" "partner_svc" {
  name                = "${var.name_prefix}-partner-svc"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.partner_svc.email

    scaling {
      min_instance_count = 0
      max_instance_count = 10
    }

    containers {
      image = "us-docker.pkg.dev/cloudrun/container/hello"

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
        name  = "CLOUD_TASKS_QUEUE"
        value = google_cloud_tasks_queue.cloud_tasks.id
      }

      env {
        name  = "EVENTS_TOPIC"
        value = google_pubsub_topic.events.id
      }

      env {
        name  = "WORK_QUEUE_SUBSCRIPTION"
        value = google_pubsub_subscription.work_queue.id
      }
    }
  }

  depends_on = [google_project_service.run]
}

resource "google_cloudfunctions2_function" "hooks" {
  name     = "${var.name_prefix}-hooks"
  location = var.region

  build_config {
    runtime     = "nodejs22"
    entry_point = "handler"

    source {
      storage_source {
        bucket = google_storage_bucket.function_source.name
        object = google_storage_bucket_object.hooks.name
      }
    }
  }

  service_config {
    max_instance_count    = 10
    available_memory      = "256M"
    timeout_seconds       = 60
    service_account_email = google_service_account.hooks.email
    ingress_settings      = "ALLOW_ALL"
  }

  depends_on = [
    google_project_service.cloudfunctions,
    google_project_service.cloudbuild,
    google_project_service.run,
    google_project_service.artifactregistry,
  ]
}

data "archive_file" "hooks" {
  type        = "zip"
  source_dir  = "${path.module}/functions/hooks"
  output_path = "${path.module}/.build/hooks.zip"
}

resource "google_storage_bucket" "function_source" {
  name                        = "${var.name_prefix}-fn-source-${random_id.suffix.hex}"
  location                    = upper(var.region)
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
}

resource "google_storage_bucket_object" "hooks" {
  name   = "hooks-${data.archive_file.hooks.output_md5}.zip"
  bucket = google_storage_bucket.function_source.name
  source = data.archive_file.hooks.output_path
}

resource "google_cloudfunctions2_function" "resizer" {
  name     = "${var.name_prefix}-resizer"
  location = var.region

  build_config {
    runtime     = "python312"
    entry_point = "handler"

    source {
      storage_source {
        bucket = google_storage_bucket.function_source.name
        object = google_storage_bucket_object.resizer.name
      }
    }
  }

  service_config {
    max_instance_count    = 10
    available_memory      = "256M"
    timeout_seconds       = 60
    service_account_email = google_service_account.resizer.email
    ingress_settings      = "ALLOW_INTERNAL_ONLY"
  }

  depends_on = [
    google_project_service.cloudfunctions,
    google_project_service.cloudbuild,
    google_project_service.run,
    google_project_service.artifactregistry,
    google_project_service.eventarc,
    google_project_service.pubsub,
    google_project_iam_member.resizer_eventarc_eventreceiver,
    google_project_iam_member.gcs_pubsub_publisher,
  ]

  event_trigger {
    trigger_region = var.region
    event_type     = "google.cloud.storage.object.v1.finalized"

    event_filters {
      attribute = "bucket"
      value     = google_storage_bucket.uploads.name
    }

    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.resizer.email
  }
}

data "archive_file" "resizer" {
  type        = "zip"
  source_dir  = "${path.module}/functions/resizer"
  output_path = "${path.module}/.build/resizer.zip"
}

resource "google_storage_bucket_object" "resizer" {
  name   = "resizer-${data.archive_file.resizer.output_md5}.zip"
  bucket = google_storage_bucket.function_source.name
  source = data.archive_file.resizer.output_path
}
