resource "azurerm_container_registry" "registry" {
  name                = "${substr(replace("${var.name_prefix}registry", "-", ""), 0, 44)}${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

resource "azurerm_network_interface" "document_converter" {
  name                = "${var.name_prefix}-document-converter-nic"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location

  ip_configuration {
    name                          = "internal"
    subnet_id                     = azurerm_subnet.vm_subnet.id
    private_ip_address_allocation = "Dynamic"
  }

  tags = local.tags
}

resource "azurerm_linux_virtual_machine" "document_converter" {
  name                            = "${var.name_prefix}-document-converter"
  resource_group_name             = azurerm_resource_group.claims_prod.name
  location                        = var.location
  size                            = "Standard_D2s_v5"
  admin_username                  = "azureuser"
  network_interface_ids           = [azurerm_network_interface.document_converter.id]
  disable_password_authentication = true
  secure_boot_enabled             = true
  vtpm_enabled                    = true

  admin_ssh_key {
    username   = "azureuser"
    public_key = var.ssh_public_key
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

resource "azurerm_container_app_environment" "app_subnet" {
  name                       = "${var.name_prefix}-app-subnet-env"
  resource_group_name        = azurerm_resource_group.claims_prod.name
  location                   = var.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id   = azurerm_subnet.app_subnet.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  tags = local.tags
}

resource "azurerm_log_analytics_workspace" "main" {
  name                = "${var.name_prefix}-logs"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

resource "azurerm_container_app" "claims_api" {
  name                         = trimsuffix(substr("${var.name_prefix}-claims-api", 0, 32), "-")
  container_app_environment_id = azurerm_container_app_environment.app_subnet.id
  resource_group_name          = azurerm_resource_group.claims_prod.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  identity {
    type         = "SystemAssigned, UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.claims_api_pull.id]
  }

  template {
    min_replicas = 0
    max_replicas = 10

    container {
      name   = "claims-api"
      image  = "mcr.microsoft.com/k8se/quickstart:latest"
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "CLAIMS_DB_HOST"
        value = azurerm_postgresql_flexible_server.claims_db.fqdn
      }

      env {
        name  = "SERVICEBUS_NAMESPACE"
        value = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
      }

      env {
        name  = "CLAIMS_QUEUE_NAME"
        value = azurerm_servicebus_queue.claims_queue.name
      }

      env {
        name  = "KEY_VAULT_VAULT_URI"
        value = azurerm_key_vault.key_vault.vault_uri
      }
    }
  }

  ingress {
    external_enabled = true
    target_port      = 80

    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  tags = local.tags

  registry {
    server   = azurerm_container_registry.registry.login_server
    identity = azurerm_user_assigned_identity.claims_api_pull.id
  }

  depends_on = [azurerm_role_assignment.claims_api_registry_acr_pull]
}

resource "azurerm_storage_container" "claim_processor_deployments" {
  name                  = "deployments"
  storage_account_id    = azurerm_storage_account.claim_processor_fn.id
  container_access_type = "private"
}

resource "azurerm_service_plan" "claim_processor" {
  name                = "${var.name_prefix}-claim-processor-plan"
  resource_group_name = azurerm_resource_group.claims_prod.name
  location            = var.location
  os_type             = "Linux"
  sku_name            = "FC1"
  tags                = local.tags
}

resource "azurerm_function_app_flex_consumption" "claim_processor" {
  name                        = "${trimsuffix(substr("${var.name_prefix}-claim-processor", 0, 53), "-")}-${random_string.suffix.result}"
  resource_group_name         = azurerm_resource_group.claims_prod.name
  location                    = var.location
  service_plan_id             = azurerm_service_plan.claim_processor.id
  storage_container_type      = "blobContainer"
  storage_container_endpoint  = "${azurerm_storage_account.claim_processor_fn.primary_blob_endpoint}${azurerm_storage_container.claim_processor_deployments.name}"
  storage_authentication_type = "SystemAssignedIdentity"
  runtime_name                = "python"
  runtime_version             = "3.12"
  maximum_instance_count      = 40
  instance_memory_in_mb       = 2048
  app_settings = {
    ServiceBusConnection__fullyQualifiedNamespace = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
    CLAIMS_QUEUE_QUEUE                            = azurerm_servicebus_queue.claims_queue.name
    DOCUMENTS_BLOB_URL                            = "${azurerm_storage_account.documents.primary_blob_endpoint}${azurerm_storage_container.documents.name}"
    AUDIT_LOG_ENDPOINT                            = azurerm_cosmosdb_account.audit_log.endpoint
  }

  site_config {}

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}
