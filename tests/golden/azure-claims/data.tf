resource "azurerm_storage_account" "documents" {
  name                            = "${substr(replace("${var.name_prefix}documents", "-", ""), 0, 18)}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.claims_prod.name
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

resource "azurerm_storage_container" "documents" {
  name                  = "documents"
  storage_account_id    = azurerm_storage_account.documents.id
  container_access_type = "private"
}

resource "azurerm_cosmosdb_account" "audit_log" {
  name                         = "${trimsuffix(substr("${var.name_prefix}-audit-log", 0, 37), "-")}-${random_string.suffix.result}"
  resource_group_name          = azurerm_resource_group.claims_prod.name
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

resource "azurerm_cosmosdb_sql_database" "audit_log" {
  name                = "audit-log"
  resource_group_name = azurerm_cosmosdb_account.audit_log.resource_group_name
  account_name        = azurerm_cosmosdb_account.audit_log.name
}

resource "azurerm_cosmosdb_sql_container" "audit_log" {
  name                = "items"
  resource_group_name = azurerm_cosmosdb_account.audit_log.resource_group_name
  account_name        = azurerm_cosmosdb_account.audit_log.name
  database_name       = azurerm_cosmosdb_sql_database.audit_log.name
  partition_key_paths = ["/id"]
}

resource "azurerm_postgresql_flexible_server" "claims_db" {
  name                  = "${trimsuffix(substr("${var.name_prefix}-claims-db", 0, 56), "-")}-${random_string.suffix.result}"
  resource_group_name   = azurerm_resource_group.claims_prod.name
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

  public_network_access_enabled = false
  delegated_subnet_id           = azurerm_subnet.data_subnet.id
  private_dns_zone_id           = azurerm_private_dns_zone.claims_db_private_postgres_database_azure_com.id
  depends_on = [
    azurerm_private_dns_zone_virtual_network_link.claims_db_private_postgres_database_azure_com,
  ]

  lifecycle {
    ignore_changes = [zone, high_availability[0].standby_availability_zone]
  }

  tags = local.tags
}

resource "azurerm_postgresql_flexible_server_active_directory_administrator" "claims_db" {
  server_name         = azurerm_postgresql_flexible_server.claims_db.name
  resource_group_name = azurerm_postgresql_flexible_server.claims_db.resource_group_name
  tenant_id           = data.azurerm_client_config.current.tenant_id
  object_id           = var.db_admin_object_id
  principal_name      = var.db_admin_name
  principal_type      = var.db_admin_type
}

resource "azurerm_postgresql_flexible_server_database" "claims_db" {
  name      = "claims_db"
  server_id = azurerm_postgresql_flexible_server.claims_db.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

resource "azurerm_storage_account" "claim_processor_fn" {
  name                            = "${substr(replace("${var.name_prefix}claimprocessorfn", "-", ""), 0, 18)}${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.claims_prod.name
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
