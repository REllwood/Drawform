resource "google_compute_instance" "legacy_app" {
  name         = "${var.name_prefix}-legacy-app"
  machine_type = "e2-small"
  zone         = "${var.region}-b"
  tags         = ["legacy-app"]

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 20
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.main_default.id
  }

  service_account {
    email  = google_service_account.legacy_app.email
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

resource "google_container_cluster" "apps_cluster" {
  name                = "${var.name_prefix}-apps-cluster"
  location            = var.region
  network             = google_compute_network.main.id
  subnetwork          = google_compute_subnetwork.main_default.id
  deletion_protection = var.deletion_protection
  enable_autopilot    = true

  cluster_autoscaling {
    auto_provisioning_defaults {
      service_account = google_service_account.apps_cluster_nodes.email
      oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    }
  }

  ip_allocation_policy {}

  release_channel {
    channel = "REGULAR"
  }

  depends_on = [
    google_project_service.container,
    google_project_iam_member.apps_cluster_nodes_logging_logwriter,
    google_project_iam_member.apps_cluster_nodes_monitoring_metricwriter,
    google_project_iam_member.apps_cluster_nodes_artifactregistry_reader,
  ]
}

resource "google_cloud_run_v2_service" "accounts_api" {
  name                = "${var.name_prefix}-accounts-api"
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"

  template {
    service_account = google_service_account.accounts_api.email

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
        name  = "ACCOUNTS_CONNECTION_NAME"
        value = google_sql_database_instance.accounts.connection_name
      }

      env {
        name  = "ACCOUNTS_HOST"
        value = google_sql_database_instance.accounts.private_ip_address
      }
    }

    vpc_access {
      network_interfaces {
        network    = google_compute_network.main.id
        subnetwork = google_compute_subnetwork.main_default.id
      }

      egress = "PRIVATE_RANGES_ONLY"
    }
  }

  depends_on = [google_project_service.run]
}

resource "google_compute_instance_group" "legacy_app" {
  name      = "${var.name_prefix}-legacy-app"
  zone      = google_compute_instance.legacy_app.zone
  instances = [google_compute_instance.legacy_app.self_link]

  named_port {
    name = "port-80"
    port = 80
  }
}
