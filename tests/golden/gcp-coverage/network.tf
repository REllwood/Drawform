resource "google_compute_network" "core_vpc_network" {
  name                    = "${var.name_prefix}-core-vpc-network"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
  depends_on              = [google_project_service.compute]
}

resource "google_compute_subnetwork" "apps" {
  name                     = "${var.name_prefix}-apps"
  ip_cidr_range            = "10.0.0.0/24"
  region                   = var.region
  network                  = google_compute_network.core_vpc_network.id
  private_ip_google_access = true
}

resource "google_compute_firewall" "allow_bastion_22_internet" {
  name        = "${var.name_prefix}-allow-bastion-22-internet"
  network     = google_compute_network.core_vpc_network.id
  description = "Users to Bastion"
  direction   = "INGRESS"

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  source_ranges = ["0.0.0.0/0"]
  target_tags   = ["bastion"]
}

resource "google_compute_firewall" "allow_web_mig_80_health_checks" {
  name        = "${var.name_prefix}-allow-web-mig-80-health-checks"
  network     = google_compute_network.core_vpc_network.id
  description = "Google Cloud load balancer and health check ranges"
  direction   = "INGRESS"

  allow {
    protocol = "tcp"
    ports    = ["80"]
  }

  source_ranges = ["35.191.0.0/16", "130.211.0.0/22"]
  target_tags   = ["web-firewall"]
}
