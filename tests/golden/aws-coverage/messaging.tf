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

resource "aws_lambda_event_source_mapping" "jobs_exporter" {
  event_source_arn = aws_sqs_queue.jobs.arn
  function_name    = aws_lambda_function.exporter.arn
  batch_size       = 10
}
