resource "azurerm_servicebus_namespace" "main" {
  name                = "${var.name_prefix}-bus-${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  sku                 = "Standard"
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
  tags                = local.tags
}

resource "azurerm_servicebus_queue" "claims_queue" {
  name         = "claims-queue"
  namespace_id = azurerm_servicebus_namespace.main.id
}
