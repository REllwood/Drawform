resource "azurerm_storage_account" "website" {
  name                            = "${substr(replace("${var.name_prefix}website", "-", ""), 0, 18)}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = true
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  tags                            = local.tags
}

resource "azurerm_storage_container" "website" {
  name                  = "website"
  storage_account_id    = azurerm_storage_account.website.id
  container_access_type = "blob"
}

resource "azurerm_postgresql_flexible_server" "orders_db" {
  name                  = "${trimsuffix(substr("${var.name_prefix}-orders-db", 0, 56), "-")}-${random_string.suffix.result}"
  resource_group_name   = azurerm_resource_group.main.name
  location              = var.location
  version               = "16"
  sku_name              = "B_Standard_B1ms"
  storage_mb            = 32768
  backup_retention_days = 7

  authentication {
    active_directory_auth_enabled = true
    password_auth_enabled         = false
    tenant_id                     = data.azurerm_client_config.current.tenant_id
  }

  public_network_access_enabled = true

  lifecycle {
    ignore_changes = [zone, high_availability[0].standby_availability_zone]
  }

  tags = local.tags
}

resource "azurerm_postgresql_flexible_server_active_directory_administrator" "orders_db" {
  server_name         = azurerm_postgresql_flexible_server.orders_db.name
  resource_group_name = azurerm_postgresql_flexible_server.orders_db.resource_group_name
  tenant_id           = data.azurerm_client_config.current.tenant_id
  object_id           = var.db_admin_object_id
  principal_name      = var.db_admin_name
  principal_type      = var.db_admin_type
}

resource "azurerm_postgresql_flexible_server_database" "orders_db" {
  name      = "orders_db"
  server_id = azurerm_postgresql_flexible_server.orders_db.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

resource "azurerm_postgresql_flexible_server_firewall_rule" "orders_db_azure_services" {
  name             = "allow-azure-services"
  server_id        = azurerm_postgresql_flexible_server.orders_db.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}
