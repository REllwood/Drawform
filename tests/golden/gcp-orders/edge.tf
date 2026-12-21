resource "google_dns_managed_zone" "orders_example_com" {
  name     = "${var.name_prefix}-orders-example-com"
  dns_name = "orders.example.com."

  dnssec_config {
    state = "on"
  }

  depends_on = [google_project_service.dns]
}

resource "google_compute_backend_service" "public_lb_orders_api" {
  name                  = "${var.name_prefix}-public-lb-orders-api"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  protocol              = "HTTP"

  backend {
    group = google_compute_region_network_endpoint_group.orders_api.id
  }
}

resource "google_compute_region_network_endpoint_group" "orders_api" {
  name                  = "${var.name_prefix}-orders-api"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = google_cloud_run_v2_service.orders_api.name
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_global_address" "public_lb" {
  name       = "${var.name_prefix}-public-lb"
  depends_on = [google_project_service.compute]
}

resource "google_compute_url_map" "public_lb" {
  name            = "${var.name_prefix}-public-lb"
  default_service = google_compute_backend_service.public_lb_orders_api.id
}

resource "google_compute_target_http_proxy" "public_lb" {
  name    = "${var.name_prefix}-public-lb"
  url_map = google_compute_url_map.public_lb.id
}

resource "google_compute_global_forwarding_rule" "public_lb" {
  name                  = "${var.name_prefix}-public-lb"
  target                = google_compute_target_http_proxy.public_lb.id
  port_range            = "80"
  ip_address            = google_compute_global_address.public_lb.id
  load_balancing_scheme = "EXTERNAL_MANAGED"
  ip_protocol           = "TCP"
}

resource "google_compute_backend_bucket" "static_cdn_web_assets" {
  name        = "${var.name_prefix}-static-cdn-web-assets"
  bucket_name = google_storage_bucket.web_assets.name
  enable_cdn  = true
  depends_on  = [google_project_service.compute]
}

resource "google_compute_global_address" "static_cdn" {
  name       = "${var.name_prefix}-static-cdn"
  depends_on = [google_project_service.compute]
}

resource "google_compute_url_map" "static_cdn" {
  name            = "${var.name_prefix}-static-cdn"
  default_service = google_compute_backend_bucket.static_cdn_web_assets.id
}

resource "google_compute_target_http_proxy" "static_cdn" {
  name    = "${var.name_prefix}-static-cdn"
  url_map = google_compute_url_map.static_cdn.id
}

resource "google_compute_global_forwarding_rule" "static_cdn" {
  name                  = "${var.name_prefix}-static-cdn"
  target                = google_compute_target_http_proxy.static_cdn.id
  port_range            = "80"
  ip_address            = google_compute_global_address.static_cdn.id
  load_balancing_scheme = "EXTERNAL_MANAGED"
  ip_protocol           = "TCP"
}

resource "google_dns_record_set" "orders_example_com_public_lb" {
  name         = google_dns_managed_zone.orders_example_com.dns_name
  managed_zone = google_dns_managed_zone.orders_example_com.name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.public_lb.address]
}

resource "google_dns_record_set" "orders_example_com_static_cdn" {
  name         = "static.orders.example.com."
  managed_zone = google_dns_managed_zone.orders_example_com.name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.static_cdn.address]
}
