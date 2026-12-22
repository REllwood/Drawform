resource "aws_sns_topic" "alerts" {
  name              = "${var.name_prefix}-alerts"
  kms_master_key_id = aws_kms_key.ledger_key.id
}

resource "aws_sqs_queue" "jobs" {
  name                       = "${var.name_prefix}-jobs.fifo"
  fifo_queue                 = true
  message_retention_seconds  = 345600
  visibility_timeout_seconds = 180
  kms_master_key_id          = aws_kms_key.ledger_key.id
}

resource "aws_sqs_queue" "audit_trail" {
  name                       = "${var.name_prefix}-audit-trail"
  message_retention_seconds  = 345600
  visibility_timeout_seconds = 30
  kms_master_key_id          = aws_kms_key.ledger_key.id
}

resource "aws_lambda_event_source_mapping" "jobs_exporter" {
  event_source_arn = aws_sqs_queue.jobs.arn
  function_name    = aws_lambda_function.exporter.arn
  batch_size       = 10
}

resource "aws_sns_topic_subscription" "alerts_audit_trail" {
  topic_arn            = aws_sns_topic.alerts.arn
  protocol             = "sqs"
  endpoint             = aws_sqs_queue.audit_trail.arn
  raw_message_delivery = true
}

resource "aws_sqs_queue_policy" "audit_trail" {
  queue_url = aws_sqs_queue.audit_trail.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AlertsSend"
        Effect = "Allow"
        Principal = {
          Service = "sns.amazonaws.com"
        }
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.audit_trail.arn
        Condition = {
          ArnEquals = {
            "aws:SourceArn" = aws_sns_topic.alerts.arn
          }
        }
      },
    ]
  })
}
