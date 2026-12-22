resource "azurerm_public_ip" "app_gateway" {
  name                = "${var.name_prefix}-app-gateway-ip"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  allocation_method   = "Static"
  sku                 = "Standard"
  domain_name_label   = "${var.name_prefix}-app-gateway-${random_string.suffix.result}"
  tags                = local.tags
}

resource "azurerm_cdn_frontdoor_profile" "front_door" {
  name                = "${var.name_prefix}-front-door"
  resource_group_name = azurerm_resource_group.claims_prod.name
  sku_name            = "Standard_AzureFrontDoor"
  tags                = local.tags
}

resource "azurerm_cdn_frontdoor_endpoint" "front_door" {
  name                     = "${var.name_prefix}-front-door-${random_string.suffix.result}"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.front_door.id
  tags                     = local.tags
}

resource "azurerm_dns_zone" "claims_example_org" {
  name                = "claims.example.org"
  resource_group_name = azurerm_resource_group.claims_prod.name
  tags                = local.tags
}

resource "azurerm_dns_cname_record" "claims_example_org_front_door" {
  name                = "www"
  zone_name           = azurerm_dns_zone.claims_example_org.name
  resource_group_name = azurerm_dns_zone.claims_example_org.resource_group_name
  ttl                 = 300
  record              = azurerm_cdn_frontdoor_endpoint.front_door.host_name
  depends_on          = [azurerm_cdn_frontdoor_route.front_door_app_gateway]
}

resource "azurerm_cdn_frontdoor_custom_domain" "claims_example_org_front_door" {
  name                     = "claims-example-org-front-door"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.front_door.id
  dns_zone_id              = azurerm_dns_zone.claims_example_org.id
  host_name                = "www.claims.example.org"

  tls {
    certificate_type = "ManagedCertificate"
  }
}

resource "azurerm_dns_txt_record" "claims_example_org_front_door" {
  name                = "_dnsauth.www"
  zone_name           = azurerm_dns_zone.claims_example_org.name
  resource_group_name = azurerm_dns_zone.claims_example_org.resource_group_name
  ttl                 = 3600

  record {
    value = azurerm_cdn_frontdoor_custom_domain.claims_example_org_front_door.validation_token
  }
}

resource "azurerm_cdn_frontdoor_origin_group" "front_door_app_gateway" {
  name                     = "front-door-app-gateway"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.front_door.id

  load_balancing {
    sample_size                 = 4
    successful_samples_required = 3
  }
}

resource "azurerm_cdn_frontdoor_origin" "front_door_app_gateway" {
  name                           = "front-door-app-gateway"
  cdn_frontdoor_origin_group_id  = azurerm_cdn_frontdoor_origin_group.front_door_app_gateway.id
  enabled                        = true
  host_name                      = azurerm_public_ip.app_gateway.fqdn
  origin_host_header             = azurerm_public_ip.app_gateway.fqdn
  certificate_name_check_enabled = true
  http_port                      = 80
  https_port                     = 443
  priority                       = 1
  weight                         = 1000
}

resource "azurerm_cdn_frontdoor_route" "front_door_app_gateway" {
  name                            = "front-door-app-gateway"
  cdn_frontdoor_endpoint_id       = azurerm_cdn_frontdoor_endpoint.front_door.id
  cdn_frontdoor_origin_group_id   = azurerm_cdn_frontdoor_origin_group.front_door_app_gateway.id
  cdn_frontdoor_origin_ids        = [azurerm_cdn_frontdoor_origin.front_door_app_gateway.id]
  patterns_to_match               = ["/*"]
  supported_protocols             = ["Http", "Https"]
  forwarding_protocol             = "HttpOnly"
  https_redirect_enabled          = true
  link_to_default_domain          = true
  cdn_frontdoor_custom_domain_ids = [azurerm_cdn_frontdoor_custom_domain.claims_example_org_front_door.id]
}

resource "azurerm_application_gateway" "app_gateway" {
  name                = "${var.name_prefix}-app-gateway"
  resource_group_name = azurerm_resource_group.claims_prod.name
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
    subnet_id = azurerm_subnet.claims_vnet_10_20_0_0_16_gateway.id
  }

  frontend_port {
    name = "http"
    port = 80
  }

  frontend_ip_configuration {
    name                 = "public"
    public_ip_address_id = azurerm_public_ip.app_gateway.id
  }

  ssl_policy {
    policy_type = "Predefined"
    policy_name = "AppGwSslPolicy20220101"
  }

  backend_address_pool {
    name  = "claims-api"
    fqdns = [azurerm_container_app.claims_api.ingress[0].fqdn]
  }

  backend_http_settings {
    name                                = "claims-api"
    cookie_based_affinity               = "Disabled"
    port                                = 443
    protocol                            = "Https"
    request_timeout                     = 30
    pick_host_name_from_backend_address = true
    probe_name                          = "claims-api"
  }

  probe {
    name                                      = "claims-api"
    protocol                                  = "Https"
    path                                      = "/"
    interval                                  = 30
    timeout                                   = 30
    unhealthy_threshold                       = 3
    pick_host_name_from_backend_http_settings = true
  }

  backend_address_pool {
    name         = "document-converter"
    ip_addresses = [azurerm_linux_virtual_machine.document_converter.private_ip_address]
  }

  backend_http_settings {
    name                  = "document-converter"
    cookie_based_affinity = "Disabled"
    port                  = 80
    protocol              = "Http"
    request_timeout       = 30
    probe_name            = "document-converter"
  }

  probe {
    name                = "document-converter"
    protocol            = "Http"
    path                = "/"
    interval            = 30
    timeout             = 30
    unhealthy_threshold = 3
    host                = "127.0.0.1"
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
    default_backend_address_pool_name  = "document-converter"
    default_backend_http_settings_name = "document-converter"

    path_rule {
      name                       = "claims-api-1"
      paths                      = ["/api/*"]
      backend_address_pool_name  = "claims-api"
      backend_http_settings_name = "claims-api"
    }
  }

  tags = local.tags
  depends_on = [
    azurerm_subnet_network_security_group_association.claims_vnet_10_20_0_0_16_gateway,
  ]
}
