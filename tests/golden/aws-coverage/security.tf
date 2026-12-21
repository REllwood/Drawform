resource "aws_kms_key" "ledger_key" {
  description             = "Ledger key"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_kms_alias" "ledger_key" {
  name          = "alias/${var.name_prefix}-ledger-key"
  target_key_id = aws_kms_key.ledger_key.key_id
}

resource "aws_secretsmanager_secret" "stripe" {
  name                    = "${var.name_prefix}/stripe"
  description             = "Stripe. Set the value outside Terraform."
  recovery_window_in_days = 7
}
