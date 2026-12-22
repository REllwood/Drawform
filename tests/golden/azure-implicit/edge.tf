resource "azurerm_public_ip" "gateway" {
  name                = "${var.name_prefix}-gateway-ip"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  allocation_method   = "Static"
  sku                 = "Standard"
  domain_name_label   = "${var.name_prefix}-gateway-${random_string.suffix.result}"
  tags                = local.tags
}

resource "azurerm_cdn_frontdoor_profile" "cdn" {
  name                = "${var.name_prefix}-cdn"
  resource_group_name = azurerm_resource_group.main.name
  sku_name            = "Standard_AzureFrontDoor"
  tags                = local.tags
}

resource "azurerm_cdn_frontdoor_endpoint" "cdn" {
  name                     = "${var.name_prefix}-cdn-${random_string.suffix.result}"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.cdn.id
  tags                     = local.tags
}

resource "azurerm_cdn_frontdoor_origin_group" "cdn_website" {
  name                     = "cdn-website"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.cdn.id

  load_balancing {
    sample_size                 = 4
    successful_samples_required = 3
  }
}

resource "azurerm_cdn_frontdoor_origin" "cdn_website" {
  name                           = "cdn-website"
  cdn_frontdoor_origin_group_id  = azurerm_cdn_frontdoor_origin_group.cdn_website.id
  enabled                        = true
  host_name                      = azurerm_storage_account.website.primary_blob_host
  origin_host_header             = azurerm_storage_account.website.primary_blob_host
  certificate_name_check_enabled = true
  http_port                      = 80
  https_port                     = 443
  priority                       = 1
  weight                         = 1000
}

resource "azurerm_cdn_frontdoor_route" "cdn_website" {
  name                          = "cdn-website"
  cdn_frontdoor_endpoint_id     = azurerm_cdn_frontdoor_endpoint.cdn.id
  cdn_frontdoor_origin_group_id = azurerm_cdn_frontdoor_origin_group.cdn_website.id
  cdn_frontdoor_origin_ids      = [azurerm_cdn_frontdoor_origin.cdn_website.id]
  cdn_frontdoor_origin_path     = "/${azurerm_storage_container.website.name}/"
  patterns_to_match             = ["/*"]
  supported_protocols           = ["Http", "Https"]
  forwarding_protocol           = "HttpsOnly"
  https_redirect_enabled        = true
  link_to_default_domain        = true
}

resource "azurerm_application_gateway" "gateway" {
  name                = "${var.name_prefix}-gateway"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location

  sku {
    name = "Standard_v2"
    tier = "Standard_v2"
  }

  autoscale_configuration {
    min_capacity = 1
    max_capacity = 2
  }

  gateway_ip_configuration {
    name      = "gateway"
    subnet_id = azurerm_subnet.main_gateway.id
  }

  frontend_port {
    name = "http"
    port = 80
  }

  frontend_ip_configuration {
    name                 = "public"
    public_ip_address_id = azurerm_public_ip.gateway.id
  }

  ssl_policy {
    policy_type = "Predefined"
    policy_name = "AppGwSslPolicy20220101"
  }

  backend_address_pool {
    name = "vm-scale-set"
  }

  backend_http_settings {
    name                  = "vm-scale-set"
    cookie_based_affinity = "Disabled"
    port                  = 80
    protocol              = "Http"
    request_timeout       = 30
    probe_name            = "vm-scale-set"
  }

  probe {
    name                = "vm-scale-set"
    protocol            = "Http"
    path                = "/"
    interval            = 30
    timeout             = 30
    unhealthy_threshold = 3
    host                = "127.0.0.1"
  }

  backend_address_pool {
    name  = "orders"
    fqdns = [azurerm_container_app.orders.ingress[0].fqdn]
  }

  backend_http_settings {
    name                                = "orders"
    cookie_based_affinity               = "Disabled"
    port                                = 443
    protocol                            = "Https"
    request_timeout                     = 30
    pick_host_name_from_backend_address = true
    probe_name                          = "orders"
  }

  probe {
    name                                      = "orders"
    protocol                                  = "Https"
    path                                      = "/"
    interval                                  = 30
    timeout                                   = 30
    unhealthy_threshold                       = 3
    pick_host_name_from_backend_http_settings = true
  }

  http_listener {
    name                           = "http"
    frontend_ip_configuration_name = "public"
    frontend_port_name             = "http"
    protocol                       = "Http"
  }

  request_routing_rule {
    name               = "default"
    priority           = 100
    http_listener_name = "http"
    rule_type          = "PathBasedRouting"
    url_path_map_name  = "paths"
  }

  url_path_map {
    name                               = "paths"
    default_backend_address_pool_name  = "vm-scale-set"
    default_backend_http_settings_name = "vm-scale-set"

    path_rule {
      name                       = "orders-1"
      paths                      = ["/orders/*"]
      backend_address_pool_name  = "orders"
      backend_http_settings_name = "orders"
    }
  }

  tags       = local.tags
  depends_on = [azurerm_subnet_network_security_group_association.main_gateway]
}
