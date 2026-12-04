resource "azurerm_container_registry" "container_registry" {
  name                = "${substr(replace("${var.name_prefix}containerregistry", "-", ""), 0, 44)}${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

resource "azurerm_linux_virtual_machine_scale_set" "vm_scale_set" {
  name                            = "${var.name_prefix}-vm-scale-set"
  resource_group_name             = azurerm_resource_group.platform.name
  location                        = var.location
  sku                             = "Standard_B2s"
  instances                       = 1
  admin_username                  = "azureuser"
  disable_password_authentication = true
  secure_boot_enabled             = true
  vtpm_enabled                    = true
  upgrade_mode                    = "Manual"

  admin_ssh_key {
    username   = "azureuser"
    public_key = var.ssh_public_key
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
  }

  network_interface {
    name    = "primary"
    primary = true

    ip_configuration {
      name                                   = "internal"
      primary                                = true
      subnet_id                              = azurerm_subnet.web.id
      load_balancer_backend_address_pool_ids = [azurerm_lb_backend_address_pool.public_lb_vm_scale_set.id]
    }
  }

  identity {
    type = "SystemAssigned"
  }

  lifecycle {
    ignore_changes = [instances]
  }

  tags = local.tags
}

resource "azurerm_monitor_autoscale_setting" "vm_scale_set" {
  name                = "${var.name_prefix}-vm-scale-set"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  target_resource_id  = azurerm_linux_virtual_machine_scale_set.vm_scale_set.id

  profile {
    name = "cpu"

    capacity {
      default = 1
      minimum = 1
      maximum = 5
    }

    rule {
      metric_trigger {
        metric_name        = "Percentage CPU"
        metric_resource_id = azurerm_linux_virtual_machine_scale_set.vm_scale_set.id
        time_grain         = "PT1M"
        statistic          = "Average"
        time_window        = "PT5M"
        time_aggregation   = "Average"
        operator           = "GreaterThan"
        threshold          = 70
      }

      scale_action {
        direction = "Increase"
        type      = "ChangeCount"
        value     = "1"
        cooldown  = "PT5M"
      }
    }

    rule {
      metric_trigger {
        metric_name        = "Percentage CPU"
        metric_resource_id = azurerm_linux_virtual_machine_scale_set.vm_scale_set.id
        time_grain         = "PT1M"
        statistic          = "Average"
        time_window        = "PT5M"
        time_aggregation   = "Average"
        operator           = "LessThan"
        threshold          = 30
      }

      scale_action {
        direction = "Decrease"
        type      = "ChangeCount"
        value     = "1"
        cooldown  = "PT5M"
      }
    }
  }
}

resource "azurerm_kubernetes_cluster" "aks_2" {
  name                      = "${var.name_prefix}-aks"
  resource_group_name       = azurerm_resource_group.platform.name
  location                  = var.location
  dns_prefix                = "${var.name_prefix}-aks"
  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  default_node_pool {
    name           = "system"
    vm_size        = "Standard_D2s_v5"
    node_count     = 2
    vnet_subnet_id = azurerm_subnet.aks.id
  }

  identity {
    type = "SystemAssigned"
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
  }

  node_provisioning_profile {
    mode = "Manual"
  }

  tags = local.tags
}

resource "azurerm_container_app_environment" "main" {
  name                       = "${var.name_prefix}-main-env"
  resource_group_name        = azurerm_resource_group.platform.name
  location                   = var.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  tags = local.tags
}

resource "azurerm_log_analytics_workspace" "main" {
  name                = "${var.name_prefix}-logs"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

resource "azurerm_container_app" "orders" {
  name                         = trimsuffix(substr("${var.name_prefix}-orders", 0, 32), "-")
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.platform.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  identity {
    type = "SystemAssigned"
  }

  template {
    min_replicas = 0
    max_replicas = 10

    container {
      name   = "orders"
      image  = "mcr.microsoft.com/k8se/quickstart:latest"
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "PROFILES_ENDPOINT"
        value = azurerm_cosmosdb_account.profiles.endpoint
      }

      env {
        name  = "REDIS_CACHE_HOST"
        value = azurerm_managed_redis.redis_cache.hostname
      }

      env {
        name  = "ENCRYPTION_KEY_KEY_ID"
        value = azurerm_key_vault_key.encryption_key.id
      }

      env {
        name  = "SERVICEBUS_NAMESPACE"
        value = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
      }

      env {
        name  = "WORK_NAME"
        value = azurerm_servicebus_queue.work.name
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
}

resource "azurerm_storage_container" "hooks_deployments" {
  name                  = "deployments"
  storage_account_id    = azurerm_storage_account.hooks_fn.id
  container_access_type = "private"
}

resource "azurerm_service_plan" "hooks" {
  name                = "${var.name_prefix}-hooks-plan"
  resource_group_name = azurerm_resource_group.platform.name
  location            = var.location
  os_type             = "Linux"
  sku_name            = "FC1"
  tags                = local.tags
}

resource "azurerm_function_app_flex_consumption" "hooks" {
  name                        = "${trimsuffix(substr("${var.name_prefix}-hooks", 0, 53), "-")}-${random_string.suffix.result}"
  resource_group_name         = azurerm_resource_group.platform.name
  location                    = var.location
  service_plan_id             = azurerm_service_plan.hooks.id
  storage_container_type      = "blobContainer"
  storage_container_endpoint  = "${azurerm_storage_account.hooks_fn.primary_blob_endpoint}${azurerm_storage_container.hooks_deployments.name}"
  storage_authentication_type = "SystemAssignedIdentity"
  runtime_name                = "python"
  runtime_version             = "3.12"
  maximum_instance_count      = 40
  instance_memory_in_mb       = 2048
  app_settings = {
    ServiceBusConnection__fullyQualifiedNamespace = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
    SERVICE_BUS_TOPIC_TOPIC                       = azurerm_servicebus_topic.service_bus_topic.name
    SERVICE_BUS_TOPIC_SUBSCRIPTION                = azurerm_servicebus_subscription.service_bus_topic_hooks.name
    BlobTrigger__blobServiceUri                   = azurerm_storage_account.inbox.primary_blob_endpoint
    INBOX_CONTAINER                               = azurerm_storage_container.inbox.name
  }
  virtual_network_subnet_id = azurerm_subnet.functions.id

  site_config {}

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}
