output "amazon_simple_storage_service_amazon_s3_bucket" {
  description = "Name of the Amazon Simple Storage Service (Amazon S3) bucket."
  value       = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id
}

output "amazon_simple_queue_service_amazon_sqs_queue_url" {
  description = "URL of the Amazon Simple Queue Service (Amazon SQS) queue."
  value       = aws_sqs_queue.amazon_simple_queue_service_amazon_sqs.url
}

output "amazon_rds_endpoint" {
  description = "Hostname of Amazon RDS."
  value       = aws_db_instance.amazon_rds.address
}

output "amazon_ec2_private_ip" {
  description = "Private IP of Amazon EC2."
  value       = aws_instance.amazon_ec2.private_ip
}

output "aws_lambda_function_name" {
  description = "Name of the AWS Lambda function."
  value       = aws_lambda_function.aws_lambda.function_name
}

output "application_load_balancer_dns_name" {
  description = "DNS name of Application Load Balancer."
  value       = aws_lb.application_load_balancer.dns_name
}
