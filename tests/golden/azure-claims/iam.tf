resource "azurerm_role_assignment" "claim_processor_deployment_storage" {
  scope                = azurerm_storage_account.claim_processor_fn.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_function_app_flex_consumption.claim_processor.identity[0].principal_id
}

resource "azurerm_role_assignment" "claims_api_claims_queue_send" {
  scope                = azurerm_servicebus_queue.claims_queue.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_container_app.claims_api.identity[0].principal_id
}

resource "azurerm_role_assignment" "claim_processor_claims_queue_trigger" {
  scope                = azurerm_servicebus_queue.claims_queue.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = azurerm_function_app_flex_consumption.claim_processor.identity[0].principal_id
}

resource "azurerm_role_assignment" "claim_processor_documents" {
  scope                = azurerm_storage_container.documents.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_function_app_flex_consumption.claim_processor.identity[0].principal_id
}

resource "azurerm_cosmosdb_sql_role_assignment" "claim_processor_audit_log" {
  resource_group_name = azurerm_cosmosdb_account.audit_log.resource_group_name
  account_name        = azurerm_cosmosdb_account.audit_log.name
  role_definition_id  = "${azurerm_cosmosdb_account.audit_log.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
  principal_id        = azurerm_function_app_flex_consumption.claim_processor.identity[0].principal_id
  scope               = azurerm_cosmosdb_account.audit_log.id
}

resource "azurerm_role_assignment" "claims_api_key_vault" {
  scope                = azurerm_key_vault.key_vault.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_container_app.claims_api.identity[0].principal_id
}

resource "azurerm_user_assigned_identity" "claims_api_pull" {
  name                = "${var.name_prefix}-claims-api-pull"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_role_assignment" "claims_api_registry_acr_pull" {
  scope                = azurerm_container_registry.registry.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.claims_api_pull.principal_id
}

resource "azurerm_role_assignment" "document_converter_documents" {
  scope                = azurerm_storage_container.documents.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azurerm_linux_virtual_machine.document_converter.identity[0].principal_id
}
