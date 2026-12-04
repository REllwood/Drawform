resource "aws_kms_key" "data_key" {
  description             = "Data key (shop-platform)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "data_key" {
  name          = "alias/${var.name_prefix}-data-key"
  target_key_id = aws_kms_key.data_key.key_id
}

resource "aws_secretsmanager_secret" "payment_api_key" {
  name                    = "${var.name_prefix}/payment-api-key"
  description             = "Payment API key. Set the value outside Terraform."
  recovery_window_in_days = 7
}
