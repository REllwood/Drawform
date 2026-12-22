resource "google_compute_network" "main" {
  name                    = "${var.name_prefix}-main"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
  depends_on              = [google_project_service.compute]
}

resource "google_compute_global_address" "main_private_services" {
  name          = "${var.name_prefix}-main-psa"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.main.id
}

resource "google_service_networking_connection" "main" {
  network                 = google_compute_network.main.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.main_private_services.name]
  depends_on              = [google_project_service.servicenetworking]
}

resource "google_compute_subnetwork" "main_default" {
  name                     = "${var.name_prefix}-main-default"
  ip_cidr_range            = "10.0.0.0/24"
  region                   = var.region
  network                  = google_compute_network.main.id
  private_ip_google_access = true
}

resource "google_compute_firewall" "allow_legacy_app_80_health_checks" {
  name        = "${var.name_prefix}-allow-legacy-app-80-health-checks"
  network     = google_compute_network.main.id
  description = "Google Cloud load balancer and health check ranges"
  direction   = "INGRESS"

  allow {
    protocol = "tcp"
    ports    = ["80"]
  }

  source_ranges = ["35.191.0.0/16", "130.211.0.0/22"]
  target_tags   = ["legacy-app"]
}
