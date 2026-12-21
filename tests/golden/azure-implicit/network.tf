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

resource "azurerm_subnet" "main_gateway" {
  name                 = "main-gateway"
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.0.1.0/24"]
}

resource "azurerm_subnet_nat_gateway_association" "main_default" {
  subnet_id      = azurerm_subnet.main_default.id
  nat_gateway_id = azurerm_nat_gateway.azure_nat_gateway.id
}

resource "azurerm_network_security_group" "main_default" {
  name                = "${var.name_prefix}-main-default-nsg"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_network_security_group" "main_gateway" {
  name                = "${var.name_prefix}-main-gateway-nsg"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  tags                = local.tags
}

resource "azurerm_network_security_rule" "main_default_internet_22" {
  name                        = "allow-internet-22-main-default"
  priority                    = 100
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

resource "azurerm_network_security_rule" "main_gateway_internet_80" {
  name                        = "allow-internet-80-main-gateway"
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "80"
  source_address_prefix       = "Internet"
  destination_address_prefix  = "10.0.1.0/24"
  description                 = "Public traffic to Gateway"
  resource_group_name         = azurerm_network_security_group.main_gateway.resource_group_name
  network_security_group_name = azurerm_network_security_group.main_gateway.name
}

resource "azurerm_network_security_rule" "main_gateway_gatewaymanager_65200" {
  name                        = "allow-gatewaymanager-65200-65535-main-gateway"
  priority                    = 110
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "65200-65535"
  source_address_prefix       = "GatewayManager"
  destination_address_prefix  = "*"
  description                 = "Azure manages the Application Gateway through these ports"
  resource_group_name         = azurerm_network_security_group.main_gateway.resource_group_name
  network_security_group_name = azurerm_network_security_group.main_gateway.name
}

resource "azurerm_subnet_network_security_group_association" "main_default" {
  subnet_id                 = azurerm_subnet.main_default.id
  network_security_group_id = azurerm_network_security_group.main_default.id
}

resource "azurerm_subnet_network_security_group_association" "main_gateway" {
  subnet_id                 = azurerm_subnet.main_gateway.id
  network_security_group_id = azurerm_network_security_group.main_gateway.id
  depends_on = [
    azurerm_network_security_rule.main_gateway_internet_80,
    azurerm_network_security_rule.main_gateway_gatewaymanager_65200,
  ]
}
