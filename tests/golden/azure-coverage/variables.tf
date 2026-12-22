variable "subscription_id" {
  description = "Azure subscription ID. Leave null to use ARM_SUBSCRIPTION_ID or the Azure CLI default."
  type        = string
  default     = null
}

variable "location" {
  description = "Azure region to deploy into."
  type        = string
  default     = "eastus"
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "azure-coverage"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", var.name_prefix)) && length(var.name_prefix) >= 2 && length(var.name_prefix) <= 21 && !startswith("${var.name_prefix}-", "internal-") && !startswith("${var.name_prefix}-", "sg-") && !startswith("${var.name_prefix}-", "goog") && !strcontains(var.name_prefix, "google")
    error_message = "Use 2 to 21 lowercase letters, digits or single hyphens, starting with a letter, not internal-, sg- or a Google name."
  }
}

variable "tags" {
  description = "Tags added to every resource."
  type        = map(string)
  default     = {}
}

variable "db_admin_object_id" {
  description = "Object ID of the Entra ID user, group or service principal that administers the databases."
  type        = string
}

variable "db_admin_name" {
  description = "Display name (or UPN) of that database administrator."
  type        = string
}

variable "db_admin_type" {
  description = "Type of the database administrator: User, Group or ServicePrincipal."
  type        = string
  default     = "User"
}

variable "ssh_public_key" {
  description = "SSH public key for the admin user on Linux virtual machines."
  type        = string
}

variable "apim_publisher_name" {
  description = "Publisher name shown in API Management."
  type        = string
  default     = "azure-coverage"
}

variable "apim_publisher_email" {
  description = "Publisher email for API Management notifications."
  type        = string
}
