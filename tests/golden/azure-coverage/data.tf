resource "azurerm_storage_account" "inbox" {
  name                            = "${substr(replace("${var.name_prefix}inbox", "-", ""), 0, 18)}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.platform.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  tags                            = local.tags
}

resource "azurerm_storage_container" "inbox" {
  name                  = "inbox"
  storage_account_id    = azurerm_storage_account.inbox.id
  container_access_type = "private"
}

resource "azurerm_cosmosdb_account" "profiles" {
  name                         = "${trimsuffix(substr("${var.name_prefix}-profiles", 0, 37), "-")}-${random_string.suffix.result}"
  resource_group_name          = azurerm_resource_group.platform.name
  location                     = var.location
  offer_type                   = "Standard"
  kind                         = "GlobalDocumentDB"
  local_authentication_enabled = false
  minimal_tls_version          = "Tls12"

  consistency_policy {
    consistency_level = "Session"
  }

  geo_location {
    location          = var.location
    failover_priority = 0
    zone_redundant    = false
  }

  capabilities {
    name = "EnableServerless"
  }

  tags = local.tags
}

resource "azurerm_cosmosdb_sql_database" "profiles" {
  name                = "profiles"
  resource_group_name = azurerm_cosmosdb_account.profiles.resource_group_name
  account_name        = azurerm_cosmosdb_account.profiles.name
}

resource "azurerm_cosmosdb_sql_container" "profiles" {
  name                = "items"
  resource_group_name = azurerm_cosmosdb_account.profiles.resource_group_name
  account_name        = azurerm_cosmosdb_account.profiles.name
  database_name       = azurerm_cosmosdb_sql_database.profiles.name
  partition_key_paths = ["/id"]
}

resource "random_password" "mysql_flexible_server" {
  length  = 32
  special = true
}

resource "azurerm_mysql_flexible_server" "mysql_flexible_server" {
  name                   = "${trimsuffix(substr("${var.name_prefix}-mysql-flexible-server", 0, 56), "-")}-${random_string.suffix.result}"
  resource_group_name    = azurerm_resource_group.platform.name
  location               = var.location
  version                = "8.0.21"
  sku_name               = "B_Standard_B1ms"
  administrator_login    = "dbadmin"
  administrator_password = random_password.mysql_flexible_server.result
  backup_retention_days  = 7
  delegated_subnet_id    = azurerm_subnet.data.id
  private_dns_zone_id    = azurerm_private_dns_zone.mysql_flexible_server_private_mysql_database_azu.id
  depends_on = [
    azurerm_private_dns_zone_virtual_network_link.mysql_flexible_server_private_mysql_database_azu,
  ]

  lifecycle {
    ignore_changes = [zone]
  }

  tags = local.tags
}

resource "azurerm_mysql_flexible_database" "mysql_flexible_server" {
  name                = "mysql_flexible_server"
  resource_group_name = azurerm_mysql_flexible_server.mysql_flexible_server.resource_group_name
  server_name         = azurerm_mysql_flexible_server.mysql_flexible_server.name
  charset             = "utf8mb4"
  collation           = "utf8mb4_unicode_ci"
}

resource "azurerm_mssql_server" "reporting" {
  name                          = "${trimsuffix(substr("${var.name_prefix}-reporting", 0, 56), "-")}-${random_string.suffix.result}"
  resource_group_name           = azurerm_resource_group.platform.name
  location                      = var.location
  version                       = "12.0"
  minimum_tls_version           = "1.2"
  public_network_access_enabled = false

  azuread_administrator {
    login_username              = var.db_admin_name
    object_id                   = var.db_admin_object_id
    azuread_authentication_only = true
  }

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

resource "azurerm_mssql_database" "reporting" {
  name           = "reporting"
  server_id      = azurerm_mssql_server.reporting.id
  sku_name       = "S0"
  zone_redundant = false
  tags           = local.tags
}

resource "azurerm_managed_redis" "redis_cache" {
  name                      = "${trimsuffix(substr("${var.name_prefix}-redis-cache", 0, 53), "-")}-${random_string.suffix.result}"
  resource_group_name       = azurerm_resource_group.platform.name
  location                  = var.location
  sku_name                  = "Balanced_B0"
  high_availability_enabled = false
  public_network_access     = "Enabled"

  default_database {
    access_keys_authentication_enabled = false
    client_protocol                    = "Encrypted"
  }

  tags = local.tags
}

resource "azurerm_storage_account" "hooks_fn" {
  name                            = "${substr(replace("${var.name_prefix}hooksfn", "-", ""), 0, 18)}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.platform.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  tags                            = local.tags
}
