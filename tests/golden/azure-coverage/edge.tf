resource "azurerm_public_ip" "public_lb" {
  name                = "${var.name_prefix}-public-lb-ip"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  allocation_method   = "Static"
  sku                 = "Standard"
  domain_name_label   = "${var.name_prefix}-public-lb"
  tags                = local.tags
}

resource "azurerm_api_management" "api_management" {
  name                = "${trimsuffix(substr("${var.name_prefix}-api-management", 0, 43), "-")}-${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  publisher_name      = var.apim_publisher_name
  publisher_email     = var.apim_publisher_email
  sku_name            = "Consumption_0"

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

resource "azurerm_cdn_frontdoor_profile" "edge" {
  name                = "${var.name_prefix}-edge"
  resource_group_name = azurerm_resource_group.platform.name
  sku_name            = "Standard_AzureFrontDoor"
  tags                = local.tags
}

resource "azurerm_cdn_frontdoor_endpoint" "edge" {
  name                     = "${trimsuffix(substr("${var.name_prefix}-edge", 0, 39), "-")}-${random_string.suffix.result}"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.edge.id
  tags                     = local.tags
}

resource "azurerm_dns_zone" "example_com" {
  name                = "example.com"
  resource_group_name = azurerm_resource_group.platform.name
  tags                = local.tags
}

resource "azurerm_api_management_api" "api_management_orders" {
  name                  = "orders"
  resource_group_name   = azurerm_api_management.api_management.resource_group_name
  api_management_name   = azurerm_api_management.api_management.name
  revision              = "1"
  display_name          = "Orders"
  path                  = "orders"
  protocols             = ["https"]
  service_url           = "https://${azurerm_container_app.orders.ingress[0].fqdn}"
  subscription_required = false
}

resource "azurerm_api_management_api_operation" "api_management_orders_get" {
  operation_id        = "get-all"
  api_name            = azurerm_api_management_api.api_management_orders.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "GET any path"
  method              = "GET"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_orders_post" {
  operation_id        = "post-all"
  api_name            = azurerm_api_management_api.api_management_orders.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "POST any path"
  method              = "POST"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_orders_put" {
  operation_id        = "put-all"
  api_name            = azurerm_api_management_api.api_management_orders.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "PUT any path"
  method              = "PUT"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_orders_delete" {
  operation_id        = "delete-all"
  api_name            = azurerm_api_management_api.api_management_orders.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "DELETE any path"
  method              = "DELETE"
  url_template        = "/*"
}

resource "azurerm_api_management_api" "api_management_hooks" {
  name                  = "hooks"
  resource_group_name   = azurerm_api_management.api_management.resource_group_name
  api_management_name   = azurerm_api_management.api_management.name
  revision              = "1"
  display_name          = "Hooks"
  path                  = "hooks"
  protocols             = ["https"]
  service_url           = "https://${azurerm_function_app_flex_consumption.hooks.default_hostname}/api"
  subscription_required = false
}

resource "azurerm_api_management_api_operation" "api_management_hooks_get" {
  operation_id        = "get-all"
  api_name            = azurerm_api_management_api.api_management_hooks.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "GET any path"
  method              = "GET"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_hooks_post" {
  operation_id        = "post-all"
  api_name            = azurerm_api_management_api.api_management_hooks.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "POST any path"
  method              = "POST"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_hooks_put" {
  operation_id        = "put-all"
  api_name            = azurerm_api_management_api.api_management_hooks.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "PUT any path"
  method              = "PUT"
  url_template        = "/*"
}

resource "azurerm_api_management_api_operation" "api_management_hooks_delete" {
  operation_id        = "delete-all"
  api_name            = azurerm_api_management_api.api_management_hooks.name
  api_management_name = azurerm_api_management.api_management.name
  resource_group_name = azurerm_api_management.api_management.resource_group_name
  display_name        = "DELETE any path"
  method              = "DELETE"
  url_template        = "/*"
}

resource "azurerm_dns_a_record" "example_com_public_lb" {
  name                = "@"
  zone_name           = azurerm_dns_zone.example_com.name
  resource_group_name = azurerm_dns_zone.example_com.resource_group_name
  ttl                 = 300
  target_resource_id  = azurerm_public_ip.public_lb.id
}

resource "azurerm_dns_cname_record" "example_com_edge" {
  name                = "www"
  zone_name           = azurerm_dns_zone.example_com.name
  resource_group_name = azurerm_dns_zone.example_com.resource_group_name
  ttl                 = 300
  record              = azurerm_cdn_frontdoor_endpoint.edge.host_name
}

resource "azurerm_cdn_frontdoor_origin_group" "edge_orders" {
  name                     = "orders"
  cdn_frontdoor_profile_id = azurerm_cdn_frontdoor_profile.edge.id

  load_balancing {
    sample_size                 = 4
    successful_samples_required = 3
  }

  health_probe {
    interval_in_seconds = 100
    path                = "/"
    protocol            = "Https"
    request_type        = "HEAD"
  }
}

resource "azurerm_cdn_frontdoor_origin" "edge_orders" {
  name                           = "orders"
  cdn_frontdoor_origin_group_id  = azurerm_cdn_frontdoor_origin_group.edge_orders.id
  enabled                        = true
  host_name                      = azurerm_container_app.orders.ingress[0].fqdn
  origin_host_header             = azurerm_container_app.orders.ingress[0].fqdn
  certificate_name_check_enabled = true
  http_port                      = 80
  https_port                     = 443
  priority                       = 1
  weight                         = 1000
}

resource "azurerm_cdn_frontdoor_route" "edge_orders" {
  name                          = "orders"
  cdn_frontdoor_endpoint_id     = azurerm_cdn_frontdoor_endpoint.edge.id
  cdn_frontdoor_origin_group_id = azurerm_cdn_frontdoor_origin_group.edge_orders.id
  cdn_frontdoor_origin_ids      = [azurerm_cdn_frontdoor_origin.edge_orders.id]
  patterns_to_match             = ["/*"]
  supported_protocols           = ["Http", "Https"]
  forwarding_protocol           = "HttpsOnly"
  https_redirect_enabled        = true
  link_to_default_domain        = true
}

resource "azurerm_lb" "public_lb" {
  name                = "${var.name_prefix}-public-lb"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  sku                 = "Standard"

  frontend_ip_configuration {
    name                 = "frontend"
    public_ip_address_id = azurerm_public_ip.public_lb.id
  }

  tags = local.tags
}

resource "azurerm_lb_backend_address_pool" "public_lb_vm_scale_set" {
  name            = "vm-scale-set"
  loadbalancer_id = azurerm_lb.public_lb.id
}

resource "azurerm_lb_probe" "public_lb_vm_scale_set" {
  name            = "vm-scale-set-probe"
  loadbalancer_id = azurerm_lb.public_lb.id
  protocol        = "Tcp"
  port            = 8080
}

resource "azurerm_lb_rule" "public_lb_vm_scale_set" {
  name                           = "vm-scale-set-rule"
  loadbalancer_id                = azurerm_lb.public_lb.id
  protocol                       = "Tcp"
  frontend_port                  = 80
  backend_port                   = 8080
  frontend_ip_configuration_name = "frontend"
  backend_address_pool_ids       = [azurerm_lb_backend_address_pool.public_lb_vm_scale_set.id]
  probe_id                       = azurerm_lb_probe.public_lb_vm_scale_set.id
  disable_outbound_snat          = true
}
