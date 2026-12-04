resource "azurerm_virtual_network" "main" {
  name                = "${var.name_prefix}-main"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  address_space       = ["10.0.0.0/16"]
  tags                = local.tags
}

resource "azurerm_resource_group" "main" {
  name     = "${var.name_prefix}-rg"
  location = var.location
  tags     = local.tags
}

resource "azurerm_public_ip" "azure_nat_gateway" {
  name                = "${var.name_prefix}-azure-nat-gateway-ip"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway" "azure_nat_gateway" {
  name                = "${var.name_prefix}-azure-nat-gateway"
  resource_group_name = azurerm_resource_group.main.name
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

resource "azurerm_subnet" "main_default" {
  name                 = "main-default"
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.0.0.0/24"]
}

resource "azurerm_network_security_group" "main_default" {
  name                = "${var.name_prefix}-main-default-nsg"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "main_default" {
  subnet_id                 = azurerm_subnet.main_default.id
  network_security_group_id = azurerm_network_security_group.main_default.id
}

resource "azurerm_network_security_rule" "main_default_virtualnetwork_80" {
  name                        = "allow-virtualnetwork-80"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "80"
  source_address_prefix       = "VirtualNetwork"
  destination_address_prefix  = "10.0.0.0/24"
  description                 = "Gateway to VM scale set"
  resource_group_name         = azurerm_network_security_group.main_default.resource_group_name
  network_security_group_name = azurerm_network_security_group.main_default.name
}

resource "azurerm_network_security_rule" "main_default_internet_22" {
  name                        = "allow-internet-22"
  priority                    = 110
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "22"
  source_address_prefix       = "Internet"
  destination_address_prefix  = "10.0.0.0/24"
  description                 = "Users to Admin VM"
  resource_group_name         = azurerm_network_security_group.main_default.resource_group_name
  network_security_group_name = azurerm_network_security_group.main_default.name
}

resource "azurerm_subnet" "gateway_subnet" {
  name                 = "gateway-subnet"
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.0.1.0/24"]
}

resource "azurerm_network_security_group" "gateway_subnet" {
  name                = "${var.name_prefix}-gateway-subnet-nsg"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "gateway_subnet" {
  subnet_id                 = azurerm_subnet.gateway_subnet.id
  network_security_group_id = azurerm_network_security_group.gateway_subnet.id
}

resource "azurerm_network_security_rule" "gateway_subnet_internet_80" {
  name                        = "allow-internet-80"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "80"
  source_address_prefix       = "Internet"
  destination_address_prefix  = "10.0.1.0/24"
  description                 = "Public traffic to the Application Gateway"
  resource_group_name         = azurerm_network_security_group.gateway_subnet.resource_group_name
  network_security_group_name = azurerm_network_security_group.gateway_subnet.name
}

resource "azurerm_network_security_rule" "gateway_subnet_gatewaymanager_65200" {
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
  resource_group_name         = azurerm_network_security_group.gateway_subnet.resource_group_name
  network_security_group_name = azurerm_network_security_group.gateway_subnet.name
}

resource "azurerm_subnet_nat_gateway_association" "main_default" {
  subnet_id      = azurerm_subnet.main_default.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}
