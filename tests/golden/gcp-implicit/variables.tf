variable "project_id" {
  description = "Google Cloud project to deploy into."
  type        = string
}

variable "region" {
  description = "Google Cloud region to deploy into."
  type        = string
  default     = "us-central1"
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "gcp-no-network-drawn"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", var.name_prefix)) && length(var.name_prefix) >= 2 && length(var.name_prefix) <= 21 && !startswith("${var.name_prefix}-", "internal-") && !startswith("${var.name_prefix}-", "sg-") && !startswith("${var.name_prefix}-", "goog") && !strcontains(var.name_prefix, "google")
    error_message = "Use 2 to 21 lowercase letters, digits or single hyphens, starting with a letter, not internal-, sg- or a Google name."
  }
}

variable "deletion_protection" {
  description = "Protect databases and clusters from accidental deletion."
  type        = bool
  default     = true
}

variable "labels" {
  description = "Labels added to every resource that supports them."
  type        = map(string)
  default     = {}
}
