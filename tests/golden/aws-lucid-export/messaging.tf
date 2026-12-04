resource "aws_sqs_queue" "amazon_simple_queue_service_amazon_sqs" {
  name                       = "${var.name_prefix}-amazon-simple-queue-service-amazon-sqs"
  message_retention_seconds  = 345600
  visibility_timeout_seconds = 180
  sqs_managed_sse_enabled    = true
}

resource "aws_lambda_event_source_mapping" "amazon_simple_queue_service_amazon_sqs_aws_lambda" {
  event_source_arn = aws_sqs_queue.amazon_simple_queue_service_amazon_sqs.arn
  function_name    = aws_lambda_function.aws_lambda.arn
  batch_size       = 10
}
