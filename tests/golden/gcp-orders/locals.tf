locals {
  short_prefix = length(var.name_prefix) <= 11 ? var.name_prefix : "${trimsuffix(substr(var.name_prefix, 0, 6), "-")}-${substr(sha1(var.name_prefix), 0, 4)}"
}
