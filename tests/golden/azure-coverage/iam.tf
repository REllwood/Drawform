resource "azurerm_role_assignment" "aks_2_network" {
  scope                = azurerm_subnet.aks.id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_kubernetes_cluster.aks_2.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "aks_2_container_registry_acr_pull" {
  scope                = azurerm_container_registry.container_registry.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.aks_2.kubelet_identity[0].object_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "aks_2_key_vault" {
  scope                = azurerm_key_vault.key_vault.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_kubernetes_cluster.aks_2.kubelet_identity[0].object_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "hooks_service_bus_topic_receive" {
  scope                = azurerm_servicebus_subscription.service_bus_topic_hooks.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = azurerm_function_app_flex_consumption.hooks.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_cosmosdb_sql_role_assignment" "orders_profiles" {
  resource_group_name = azurerm_cosmosdb_account.profiles.resource_group_name
  account_name        = azurerm_cosmosdb_account.profiles.name
  role_definition_id  = "${azurerm_cosmosdb_account.profiles.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000001"
  principal_id        = azurerm_container_app.orders.identity[0].principal_id
  scope               = azurerm_cosmosdb_account.profiles.id
}

resource "azurerm_managed_redis_access_policy_assignment" "orders_redis_cache" {
  managed_redis_id = azurerm_managed_redis.redis_cache.id
  object_id        = azurerm_container_app.orders.identity[0].principal_id
}

resource "azurerm_role_assignment" "orders_encryption_key" {
  scope                = azurerm_key_vault.encryption_key.id
  role_definition_name = "Key Vault Crypto User"
  principal_id         = azurerm_container_app.orders.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "orders_work_send" {
  scope                = azurerm_servicebus_queue.work.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_container_app.orders.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}
