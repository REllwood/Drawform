resource "azurerm_servicebus_namespace" "main" {
  name                = "${trimsuffix(substr("${var.name_prefix}-bus", 0, 43), "-")}-${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  sku                 = "Standard"
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
  tags                = local.tags
}

resource "azurerm_servicebus_topic" "service_bus_topic" {
  name         = "service-bus-topic"
  namespace_id = azurerm_servicebus_namespace.main.id
}

resource "azurerm_servicebus_queue" "work" {
  name         = "work"
  namespace_id = azurerm_servicebus_namespace.main.id
}

resource "azurerm_servicebus_subscription" "service_bus_topic_hooks" {
  name               = "hooks"
  topic_id           = azurerm_servicebus_topic.service_bus_topic.id
  max_delivery_count = 10
}

resource "azurerm_servicebus_subscription" "service_bus_topic_work" {
  name               = "work"
  topic_id           = azurerm_servicebus_topic.service_bus_topic.id
  max_delivery_count = 10
  forward_to         = azurerm_servicebus_queue.work.name
}
