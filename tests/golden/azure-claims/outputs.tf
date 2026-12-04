output "key_vault_vault_uri" {
  description = "URI of the Key Vault Key Vault."
  value       = azurerm_key_vault.key_vault.vault_uri
}

output "documents_storage_account" {
  description = "Storage account of Documents."
  value       = azurerm_storage_account.documents.name
}

output "audit_log_endpoint" {
  description = "Endpoint of Audit log."
  value       = azurerm_cosmosdb_account.audit_log.endpoint
}

output "servicebus_namespace" {
  description = "Service Bus namespace."
  value       = azurerm_servicebus_namespace.main.name
}

output "registry_login_server" {
  description = "Login server of Registry."
  value       = azurerm_container_registry.registry.login_server
}

output "claims_db_fqdn" {
  description = "Hostname of Claims DB."
  value       = azurerm_postgresql_flexible_server.claims_db.fqdn
}

output "document_converter_private_ip" {
  description = "Private IP of Document converter."
  value       = azurerm_linux_virtual_machine.document_converter.private_ip_address
}

output "claims_api_fqdn" {
  description = "Hostname of Claims API."
  value       = azurerm_container_app.claims_api.ingress[0].fqdn
}

output "claim_processor_hostname" {
  description = "Hostname of Claim processor."
  value       = azurerm_function_app_flex_consumption.claim_processor.default_hostname
}

output "app_gateway_ip" {
  description = "Public IP of App gateway."
  value       = azurerm_public_ip.app_gateway.ip_address
}

output "front_door_hostname" {
  description = "Hostname of Front Door."
  value       = azurerm_cdn_frontdoor_endpoint.front_door.host_name
}

output "claims_example_org_name_servers" {
  description = "Name servers for claims.example.org."
  value       = azurerm_dns_zone.claims_example_org.name_servers
}
