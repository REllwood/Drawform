locals {
  tags = merge({ project = var.name_prefix, managed-by = "terraform" }, var.tags)
}
