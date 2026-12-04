resource "azurerm_key_vault" "key_vault" {
  name                       = "${trimsuffix(substr("${var.name_prefix}-key-vault", 0, 17), "-")}-${random_string.suffix.result}"
  resource_group_name        = azurerm_resource_group.claims_prod.name
  location                   = var.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = true
  soft_delete_retention_days = 7
  tags                       = local.tags
}

data "azurerm_client_config" "current" {}
