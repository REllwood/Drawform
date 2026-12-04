output "website_storage_account" {
  description = "Storage account of Website."
  value       = azurerm_storage_account.website.name
}

output "orders_db_fqdn" {
  description = "Hostname of Orders DB."
  value       = azurerm_postgresql_flexible_server.orders_db.fqdn
}

output "admin_vm_private_ip" {
  description = "Private IP of Admin VM."
  value       = azurerm_linux_virtual_machine.admin_vm.private_ip_address
}

output "orders_fqdn" {
  description = "Hostname of Orders."
  value       = azurerm_container_app.orders.ingress[0].fqdn
}

output "gateway_ip" {
  description = "Public IP of Gateway."
  value       = azurerm_public_ip.gateway.ip_address
}

output "cdn_hostname" {
  description = "Hostname of CDN."
  value       = azurerm_cdn_frontdoor_endpoint.cdn.host_name
}
