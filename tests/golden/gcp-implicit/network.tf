resource "google_compute_network" "main" {
  name                    = "${var.name_prefix}-main"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
  depends_on              = [google_project_service.compute]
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
