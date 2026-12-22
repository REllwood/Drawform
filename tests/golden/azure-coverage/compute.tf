resource "azurerm_container_registry" "container_registry" {
  name                = "${substr(replace(var.name_prefix, "-", ""), 0, 21)}containerregistry${random_string.suffix.result}"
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
  upgrade_mode                    = "Manual"
  admin_username                  = "azureuser"
  disable_password_authentication = true

  admin_ssh_key {
    username   = "azureuser"
    public_key = var.ssh_public_key
  }

  secure_boot_enabled = true
  vtpm_enabled        = true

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

  tags = local.tags
}

resource "azurerm_kubernetes_cluster" "aks_2" {
  name                      = "${var.name_prefix}-aks-2"
  resource_group_name       = azurerm_resource_group.platform.name
  location                  = var.location
  dns_prefix                = "${var.name_prefix}-aks-2"
  node_resource_group       = "${var.name_prefix}-aks-2-nodes"
  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  default_node_pool {
    name           = "system"
    vm_size        = "Standard_D2s_v5"
    node_count     = 2
    vnet_subnet_id = azurerm_subnet.aks.id

    upgrade_settings {
      max_surge = "10%"
    }
  }

  identity {
    type = "SystemAssigned"
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    pod_cidr            = "10.244.0.0/16"
    service_cidr        = "172.16.0.0/16"
    dns_service_ip      = "172.16.0.10"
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
  logs_destination           = "log-analytics"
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
  name                         = "${var.name_prefix}-orders"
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
        name  = "REDIS_CACHE_PORT"
        value = "10000"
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

resource "azurerm_storage_account" "hooks_host" {
  name                            = "${substr(replace(var.name_prefix, "-", ""), 0, 8)}hooksfn${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.platform.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = true
  default_to_oauth_authentication = true
  tags                            = local.tags
}

resource "azurerm_storage_container" "hooks_deployments" {
  name                  = "deployments"
  storage_account_id    = azurerm_storage_account.hooks_host.id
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
  name                        = "${var.name_prefix}-hooks-${random_string.suffix.result}"
  resource_group_name         = azurerm_resource_group.platform.name
  location                    = var.location
  service_plan_id             = azurerm_service_plan.hooks.id
  storage_container_type      = "blobContainer"
  storage_container_endpoint  = "${azurerm_storage_account.hooks_host.primary_blob_endpoint}${azurerm_storage_container.hooks_deployments.name}"
  storage_authentication_type = "StorageAccountConnectionString"
  storage_access_key          = azurerm_storage_account.hooks_host.primary_access_key
  runtime_name                = "python"
  runtime_version             = "3.12"
  maximum_instance_count      = 40
  instance_memory_in_mb       = 2048
  https_only                  = true
  virtual_network_subnet_id   = azurerm_subnet.functions.id

  site_config {}

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
  app_settings = {
    ServiceBusConnection__fullyQualifiedNamespace = "${azurerm_servicebus_namespace.main.name}.servicebus.windows.net"
    SERVICE_BUS_TOPIC_TOPIC                       = azurerm_servicebus_topic.service_bus_topic.name
    SERVICE_BUS_TOPIC_SUBSCRIPTION                = azurerm_servicebus_subscription.service_bus_topic_hooks.name
  }
}
