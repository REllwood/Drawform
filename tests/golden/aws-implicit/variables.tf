variable "region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "aws-no-network-drawn"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", var.name_prefix)) && length(var.name_prefix) >= 2 && length(var.name_prefix) <= 21 && !startswith("${var.name_prefix}-", "internal-") && !startswith("${var.name_prefix}-", "sg-") && !startswith("${var.name_prefix}-", "goog") && !strcontains(var.name_prefix, "google")
    error_message = "Use 2 to 21 lowercase letters, digits or single hyphens, starting with a letter, not internal-, sg- or a Google name."
  }
}

variable "deletion_protection" {
  description = "Protect databases from accidental deletion."
  type        = bool
  default     = true
}

variable "tags" {
  description = "Tags added to every resource."
  type        = map(string)
  default     = {}
}
