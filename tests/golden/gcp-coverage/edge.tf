resource "google_api_gateway_api" "partner_api_gateway" {
  provider = google-beta
  api_id   = "${var.name_prefix}-partner-api-gateway"
  depends_on = [
    google_project_service.apigateway,
    google_project_service.servicemanagement,
    google_project_service.servicecontrol,
  ]
}

resource "google_dns_managed_zone" "example_dev" {
  name     = "${var.name_prefix}-example-dev"
  dns_name = "example.dev."

  dnssec_config {
    state = "on"
  }

  depends_on = [google_project_service.dns]
}

resource "google_compute_backend_service" "web_lb_web_mig" {
  name                  = "${var.name_prefix}-web-lb-web-mig"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  protocol              = "HTTP"
  port_name             = "port-80"
  health_checks         = [google_compute_health_check.web_lb_web_mig.id]

  backend {
    group           = google_compute_region_instance_group_manager.web_mig.instance_group
    balancing_mode  = "UTILIZATION"
    capacity_scaler = 1.0
  }
}

resource "google_compute_health_check" "web_lb_web_mig" {
  name = "${var.name_prefix}-web-lb-web-mig"

  http_health_check {
    port         = 80
    request_path = "/"
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_backend_service" "web_lb_hooks" {
  name                  = "${var.name_prefix}-web-lb-hooks"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  protocol              = "HTTP"

  backend {
    group = google_compute_region_network_endpoint_group.hooks.id
  }
}

resource "google_compute_region_network_endpoint_group" "hooks" {
  name                  = "${var.name_prefix}-hooks"
  network_endpoint_type = "SERVERLESS"
  region                = var.region

  cloud_run {
    service = google_cloudfunctions2_function.hooks.name
  }

  depends_on = [google_project_service.compute]
}

resource "google_compute_backend_bucket" "web_lb_static" {
  name        = "${var.name_prefix}-web-lb-static"
  bucket_name = google_storage_bucket.static.name
  depends_on  = [google_project_service.compute]
}

resource "google_compute_global_address" "web_lb" {
  name       = "${var.name_prefix}-web-lb"
  depends_on = [google_project_service.compute]
}

resource "google_compute_url_map" "web_lb" {
  name            = "${var.name_prefix}-web-lb"
  default_service = google_compute_backend_service.web_lb_web_mig.id

  host_rule {
    hosts        = ["*"]
    path_matcher = "paths"
  }

  path_matcher {
    name            = "paths"
    default_service = google_compute_backend_service.web_lb_web_mig.id

    path_rule {
      paths   = ["/hooks/*"]
      service = google_compute_backend_service.web_lb_hooks.id
    }

    path_rule {
      paths   = ["/static/*"]
      service = google_compute_backend_bucket.web_lb_static.id
    }
  }
}

resource "google_compute_target_http_proxy" "web_lb" {
  name    = "${var.name_prefix}-web-lb"
  url_map = google_compute_url_map.web_lb.id
}

resource "google_compute_global_forwarding_rule" "web_lb" {
  name                  = "${var.name_prefix}-web-lb"
  target                = google_compute_target_http_proxy.web_lb.id
  port_range            = "80"
  ip_address            = google_compute_global_address.web_lb.id
  load_balancing_scheme = "EXTERNAL_MANAGED"
  ip_protocol           = "TCP"
}

resource "google_dns_record_set" "example_dev_web_lb" {
  name         = google_dns_managed_zone.example_dev.dns_name
  managed_zone = google_dns_managed_zone.example_dev.name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.web_lb.address]
}

resource "google_dns_record_set" "example_dev_bastion" {
  name         = "ssh.example.dev."
  managed_zone = google_dns_managed_zone.example_dev.name
  type         = "A"
  ttl          = 300
  rrdatas = [
    google_compute_instance.bastion.network_interface[0].access_config[0].nat_ip,
  ]
}

resource "google_api_gateway_api_config" "partner_api_gateway" {
  provider             = google-beta
  api                  = google_api_gateway_api.partner_api_gateway.api_id
  api_config_id_prefix = "${var.name_prefix}-"

  openapi_documents {
    document {
      path     = "openapi.json"
      contents = base64encode(jsonencode(local.partner_api_gateway_openapi))
    }
  }

  gateway_config {
    backend_config {
      google_service_account = google_service_account.partner_api_gateway.email
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "google_api_gateway_gateway" "partner_api_gateway" {
  provider   = google-beta
  api_config = google_api_gateway_api_config.partner_api_gateway.id
  gateway_id = "${var.name_prefix}-partner-api-gateway"
  region     = var.region
}
