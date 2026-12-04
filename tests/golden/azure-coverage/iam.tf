resource "azurerm_role_assignment" "hooks_deployment_storage" {
  scope                = azurerm_storage_account.hooks_fn.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_function_app_flex_consumption.hooks.identity[0].principal_id
}

resource "azurerm_role_assignment" "aks_2_container_registry_acr_pull" {
  scope                = azurerm_container_registry.container_registry.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.aks_2.kubelet_identity[0].object_id
}

resource "azurerm_role_assignment" "aks_2_key_vault" {
  scope                = azurerm_key_vault.key_vault.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_kubernetes_cluster.aks_2.kubelet_identity[0].object_id
}

resource "azurerm_role_assignment" "hooks_service_bus_topic_trigger" {
  scope                = azurerm_servicebus_topic.service_bus_topic.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = azurerm_function_app_flex_consumption.hooks.identity[0].principal_id
}

resource "azurerm_role_assignment" "hooks_inbox_trigger" {
  scope                = azurerm_storage_account.inbox.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_function_app_flex_consumption.hooks.identity[0].principal_id
}

resource "azurerm_cosmosdb_sql_role_assignment" "orders_profiles" {
  resource_group_name = azurerm_cosmosdb_account.profiles.resource_group_name
  account_name        = azurerm_cosmosdb_account.profiles.name
  role_definition_id  = "${azurerm_cosmosdb_account.profiles.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000001"
  principal_id        = azurerm_container_app.orders.identity[0].principal_id
  scope               = azurerm_cosmosdb_account.profiles.id
}

resource "azurerm_role_assignment" "orders_encryption_key" {
  scope                = azurerm_key_vault.encryption_key.id
  role_definition_name = "Key Vault Crypto User"
  principal_id         = azurerm_container_app.orders.identity[0].principal_id
}

resource "azurerm_role_assignment" "orders_work_send" {
  scope                = azurerm_servicebus_queue.work.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_container_app.orders.identity[0].principal_id
}
