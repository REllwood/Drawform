resource "azurerm_resource_group" "platform" {
  name     = "${var.name_prefix}-platform"
  location = var.location
  tags     = local.tags
}

resource "azurerm_virtual_network" "hub" {
  name                = "${var.name_prefix}-hub"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  address_space       = ["10.0.0.0/16"]
  tags                = local.tags
}

resource "azurerm_subnet" "web" {
  name                 = "web"
  resource_group_name  = azurerm_resource_group.platform.name
  virtual_network_name = azurerm_virtual_network.hub.name
  address_prefixes     = ["10.0.0.0/24"]
}

resource "azurerm_network_security_group" "web" {
  name                = "${var.name_prefix}-web-nsg"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "web" {
  subnet_id                 = azurerm_subnet.web.id
  network_security_group_id = azurerm_network_security_group.web.id
}

resource "azurerm_subnet" "data" {
  name                 = "data"
  resource_group_name  = azurerm_resource_group.platform.name
  virtual_network_name = azurerm_virtual_network.hub.name
  address_prefixes     = ["10.0.1.0/24"]

  delegation {
    name = "flexibleServers"

    service_delegation {
      name    = "Microsoft.DBforMySQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "sql" {
  name                 = "sql"
  resource_group_name  = azurerm_resource_group.platform.name
  virtual_network_name = azurerm_virtual_network.hub.name
  address_prefixes     = ["10.0.2.0/24"]
}

resource "azurerm_subnet" "aks" {
  name                 = "aks"
  resource_group_name  = azurerm_resource_group.platform.name
  virtual_network_name = azurerm_virtual_network.hub.name
  address_prefixes     = ["10.0.3.0/24"]
}

resource "azurerm_subnet" "functions" {
  name                 = "functions"
  resource_group_name  = azurerm_resource_group.platform.name
  virtual_network_name = azurerm_virtual_network.hub.name
  address_prefixes     = ["10.0.4.0/24"]

  delegation {
    name = "environments"

    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_public_ip" "azure_nat_gateway" {
  name                = "${var.name_prefix}-azure-nat-gateway-ip"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway" "azure_nat_gateway" {
  name                = "${var.name_prefix}-azure-nat-gateway"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  sku_name            = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway_public_ip_association" "azure_nat_gateway" {
  nat_gateway_id       = azurerm_nat_gateway.azure_nat_gateway.id
  public_ip_address_id = azurerm_public_ip.azure_nat_gateway.id
}

resource "random_string" "suffix" {
  length  = 6
  special = false
  upper   = false
}

resource "azurerm_private_dns_zone" "mysql_flexible_server_private_mysql_database_azu" {
  name                = "mysql-flexible-server.private.mysql.database.azure.com"
  resource_group_name = azurerm_resource_group.platform.name
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "mysql_flexible_server_private_mysql_database_azu" {
  name                 = "${var.name_prefix}-mysql-flexible-server-private-mysql-database-azure-com"
  private_dns_zone_id  = azurerm_private_dns_zone.mysql_flexible_server_private_mysql_database_azu.id
  virtual_network_id   = azurerm_virtual_network.hub.id
  registration_enabled = false
}

resource "azurerm_private_dns_zone" "privatelink_database_windows_net" {
  name                = "privatelink.database.windows.net"
  resource_group_name = azurerm_resource_group.platform.name
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "privatelink_database_windows_net" {
  name                 = "${var.name_prefix}-privatelink-database-windows-net"
  private_dns_zone_id  = azurerm_private_dns_zone.privatelink_database_windows_net.id
  virtual_network_id   = azurerm_virtual_network.hub.id
  registration_enabled = false
}

resource "azurerm_private_endpoint" "reporting" {
  name                = "${var.name_prefix}-reporting-pe"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  subnet_id           = azurerm_subnet.sql.id

  private_service_connection {
    name                           = "reporting-connection"
    private_connection_resource_id = azurerm_mssql_server.reporting.id
    subresource_names              = ["sqlServer"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.privatelink_database_windows_net.id]
  }

  tags = local.tags
}

resource "azurerm_network_security_rule" "web_internet_8080" {
  name                        = "allow-internet-8080"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "8080"
  source_address_prefix       = "Internet"
  destination_address_prefix  = "10.0.0.0/24"
  description                 = "Public LB to VM scale set"
  resource_group_name         = azurerm_network_security_group.web.resource_group_name
  network_security_group_name = azurerm_network_security_group.web.name
}

resource "azurerm_network_security_rule" "web_azureloadbalancer_8080" {
  name                        = "allow-azureloadbalancer-8080"
  priority                    = 110
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "8080"
  source_address_prefix       = "AzureLoadBalancer"
  destination_address_prefix  = "10.0.0.0/24"
  description                 = "Load balancer health probe"
  resource_group_name         = azurerm_network_security_group.web.resource_group_name
  network_security_group_name = azurerm_network_security_group.web.name
}

resource "azurerm_subnet_nat_gateway_association" "web" {
  subnet_id      = azurerm_subnet.web.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}

resource "azurerm_subnet_nat_gateway_association" "sql" {
  subnet_id      = azurerm_subnet.sql.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}

resource "azurerm_subnet_nat_gateway_association" "aks" {
  subnet_id      = azurerm_subnet.aks.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}

resource "azurerm_subnet_nat_gateway_association" "functions" {
  subnet_id      = azurerm_subnet.functions.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}
