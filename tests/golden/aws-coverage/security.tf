resource "aws_kms_key" "ledger_key" {
  description             = "Ledger key (aws-coverage)"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AccountAdministration"
        Effect = "Allow"
        Principal = {
          AWS = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"
        }
        Action   = "kms:*"
        Resource = "*"
      },
      {
        Sid    = "AllowSns"
        Effect = "Allow"
        Principal = {
          Service = "sns.amazonaws.com"
        }
        Action   = ["kms:GenerateDataKey*", "kms:Decrypt"]
        Resource = "*"
      },
    ]
  })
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
