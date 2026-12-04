output "key_vault_vault_uri" {
  description = "URI of the Key Vault Key Vault."
  value       = azurerm_key_vault.key_vault.vault_uri
}

output "inbox_storage_account" {
  description = "Storage account of Inbox."
  value       = azurerm_storage_account.inbox.name
}

output "profiles_endpoint" {
  description = "Endpoint of Profiles."
  value       = azurerm_cosmosdb_account.profiles.endpoint
}

output "servicebus_namespace" {
  description = "Service Bus namespace."
  value       = azurerm_servicebus_namespace.main.name
}

output "container_registry_login_server" {
  description = "Login server of Container registry."
  value       = azurerm_container_registry.container_registry.login_server
}

output "mysql_flexible_server_fqdn" {
  description = "Hostname of MySQL flexible server."
  value       = azurerm_mysql_flexible_server.mysql_flexible_server.fqdn
}

output "reporting_fqdn" {
  description = "Hostname of Reporting."
  value       = azurerm_mssql_server.reporting.fully_qualified_domain_name
}

output "redis_cache_hostname" {
  description = "Hostname of Redis cache."
  value       = azurerm_managed_redis.redis_cache.hostname
}

output "aks_2_cluster_name" {
  description = "Name of the AKS cluster."
  value       = azurerm_kubernetes_cluster.aks_2.name
}

output "orders_fqdn" {
  description = "Hostname of Orders."
  value       = azurerm_container_app.orders.ingress[0].fqdn
}

output "hooks_hostname" {
  description = "Hostname of Hooks."
  value       = azurerm_function_app_flex_consumption.hooks.default_hostname
}

output "public_lb_ip" {
  description = "Public IP of Public LB."
  value       = azurerm_public_ip.public_lb.ip_address
}

output "api_management_gateway_url" {
  description = "Gateway URL of API Management."
  value       = azurerm_api_management.api_management.gateway_url
}

output "edge_hostname" {
  description = "Hostname of Edge."
  value       = azurerm_cdn_frontdoor_endpoint.edge.host_name
}

output "example_com_name_servers" {
  description = "Name servers for example.com."
  value       = azurerm_dns_zone.example_com.name_servers
}
