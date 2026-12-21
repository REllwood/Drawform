resource "google_dns_managed_zone" "shop_example_io" {
  name     = "${var.name_prefix}-shop-example-io"
  dns_name = "shop.example.io."

  dnssec_config {
    state = "on"
  }

  depends_on = [google_project_service.dns]
}

resource "google_compute_backend_service" "front_lb_legacy_app" {
  name                  = "${var.name_prefix}-front-lb-legacy-app"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  protocol              = "HTTP"
  port_name             = "port-80"
  health_checks         = [google_compute_health_check.front_lb_legacy_app.id]

  backend {
    group           = google_compute_instance_group.legacy_app.self_link
    balancing_mode  = "UTILIZATION"
    capacity_scaler = 1.0
  }

  enable_cdn = true

  cdn_policy {
    cache_mode                   = "CACHE_ALL_STATIC"
    signed_url_cache_max_age_sec = 3600
  }
}

resource "google_compute_health_check" "front_lb_legacy_app" {
  name = "${var.name_prefix}-front-lb-legacy-app"

  http_health_check {
    port         = 80
    request_path = "/"
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_backend_service" "front_lb_accounts_api" {
  name                  = "${var.name_prefix}-front-lb-accounts-api"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  protocol              = "HTTP"

  backend {
    group = google_compute_region_network_endpoint_group.accounts_api.id
  }

  enable_cdn = true

  cdn_policy {
    cache_mode                   = "CACHE_ALL_STATIC"
    signed_url_cache_max_age_sec = 3600
  }
}

resource "google_compute_region_network_endpoint_group" "accounts_api" {
  name                  = "${var.name_prefix}-accounts-api"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = google_cloud_run_v2_service.accounts_api.name
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_global_address" "front_lb" {
  name       = "${var.name_prefix}-front-lb"
  depends_on = [google_project_service.compute]
}

resource "google_compute_url_map" "front_lb" {
  name            = "${var.name_prefix}-front-lb"
  default_service = google_compute_backend_service.front_lb_legacy_app.id

  host_rule {
    hosts        = ["*"]
    path_matcher = "paths"
  }

  path_matcher {
    name            = "paths"
    default_service = google_compute_backend_service.front_lb_legacy_app.id

    path_rule {
      paths   = ["/accounts/*"]
      service = google_compute_backend_service.front_lb_accounts_api.id
    }
  }
}

resource "google_compute_target_http_proxy" "front_lb" {
  name    = "${var.name_prefix}-front-lb"
  url_map = google_compute_url_map.front_lb.id
}

resource "google_compute_global_forwarding_rule" "front_lb" {
  name                  = "${var.name_prefix}-front-lb"
  target                = google_compute_target_http_proxy.front_lb.id
  port_range            = "80"
  ip_address            = google_compute_global_address.front_lb.id
  load_balancing_scheme = "EXTERNAL_MANAGED"
  ip_protocol           = "TCP"
}

resource "google_dns_record_set" "shop_example_io_cloud_cdn" {
  name         = google_dns_managed_zone.shop_example_io.dns_name
  managed_zone = google_dns_managed_zone.shop_example_io.name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.front_lb.address]
}
