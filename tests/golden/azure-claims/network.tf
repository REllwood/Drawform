resource "azurerm_resource_group" "claims_prod" {
  name     = "${var.name_prefix}-claims-prod"
  location = var.location
  tags     = local.tags
}

resource "azurerm_virtual_network" "claims_vnet_10_20_0_0_16" {
  name                = "${var.name_prefix}-claims-vnet-10-20-0-0-16"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  address_space       = ["10.20.0.0/16"]
  tags                = local.tags
}

resource "azurerm_subnet" "app_subnet" {
  name                 = "app-subnet"
  resource_group_name  = azurerm_resource_group.claims_prod.name
  virtual_network_name = azurerm_virtual_network.claims_vnet_10_20_0_0_16.name
  address_prefixes     = ["10.20.0.0/24"]

  delegation {
    name = "environments"

    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "data_subnet" {
  name                 = "data-subnet"
  resource_group_name  = azurerm_resource_group.claims_prod.name
  virtual_network_name = azurerm_virtual_network.claims_vnet_10_20_0_0_16.name
  address_prefixes     = ["10.20.1.0/24"]

  delegation {
    name = "flexibleServers"

    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "vm_subnet" {
  name                 = "vm-subnet"
  resource_group_name  = azurerm_resource_group.claims_prod.name
  virtual_network_name = azurerm_virtual_network.claims_vnet_10_20_0_0_16.name
  address_prefixes     = ["10.20.2.0/24"]
}

resource "azurerm_network_security_group" "vm_subnet" {
  name                = "${var.name_prefix}-vm-subnet-nsg"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "vm_subnet" {
  subnet_id                 = azurerm_subnet.vm_subnet.id
  network_security_group_id = azurerm_network_security_group.vm_subnet.id
}

resource "random_string" "suffix" {
  length  = 6
  special = false
  upper   = false
}

resource "azurerm_private_dns_zone" "claims_db_private_postgres_database_azure_com" {
  name                = "claims-db.private.postgres.database.azure.com"
  resource_group_name = azurerm_resource_group.claims_prod.name
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "claims_db_private_postgres_database_azure_com" {
  name                 = "${var.name_prefix}-claims-db-private-postgres-database-azure-com"
  private_dns_zone_id  = azurerm_private_dns_zone.claims_db_private_postgres_database_azure_com.id
  virtual_network_id   = azurerm_virtual_network.claims_vnet_10_20_0_0_16.id
  registration_enabled = false
}

resource "azurerm_network_security_rule" "vm_subnet_virtualnetwork_80" {
  name                        = "allow-virtualnetwork-80"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "80"
  source_address_prefix       = "VirtualNetwork"
  destination_address_prefix  = "10.20.2.0/24"
  description                 = "App gateway to Document converter"
  resource_group_name         = azurerm_network_security_group.vm_subnet.resource_group_name
  network_security_group_name = azurerm_network_security_group.vm_subnet.name
}

resource "azurerm_subnet" "app_gateway_subnet" {
  name                 = "app-gateway-subnet"
  resource_group_name  = azurerm_resource_group.claims_prod.name
  virtual_network_name = azurerm_virtual_network.claims_vnet_10_20_0_0_16.name
  address_prefixes     = ["10.20.3.0/24"]
}

resource "azurerm_network_security_group" "app_gateway_subnet" {
  name                = "${var.name_prefix}-app-gateway-subnet-nsg"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "app_gateway_subnet" {
  subnet_id                 = azurerm_subnet.app_gateway_subnet.id
  network_security_group_id = azurerm_network_security_group.app_gateway_subnet.id
}

resource "azurerm_network_security_rule" "app_gateway_subnet_internet_80" {
  name                        = "allow-internet-80"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "80"
  source_address_prefix       = "Internet"
  destination_address_prefix  = "10.20.3.0/24"
  description                 = "Public traffic to the Application Gateway"
  resource_group_name         = azurerm_network_security_group.app_gateway_subnet.resource_group_name
  network_security_group_name = azurerm_network_security_group.app_gateway_subnet.name
}

resource "azurerm_network_security_rule" "app_gateway_subnet_gatewaymanager_65200" {
  name                        = "allow-gatewaymanager-65200"
  priority                    = 110
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "65200-65535"
  source_address_prefix       = "GatewayManager"
  destination_address_prefix  = "*"
  description                 = "Application Gateway v2 infrastructure"
  resource_group_name         = azurerm_network_security_group.app_gateway_subnet.resource_group_name
  network_security_group_name = azurerm_network_security_group.app_gateway_subnet.name
}
