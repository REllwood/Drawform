output "stripe_secret_arn" {
  description = "ARN of the Stripe secret."
  value       = aws_secretsmanager_secret.stripe.arn
}

output "exports_bucket" {
  description = "Name of the Exports bucket."
  value       = aws_s3_bucket.exports.id
}

output "idempotency_table" {
  description = "Name of the Idempotency table."
  value       = aws_dynamodb_table.idempotency.name
}

output "alerts_topic_arn" {
  description = "ARN of the Alerts topic."
  value       = aws_sns_topic.alerts.arn
}

output "jobs_queue_url" {
  description = "URL of the Jobs queue."
  value       = aws_sqs_queue.jobs.url
}

output "audit_trail_queue_url" {
  description = "URL of the Audit trail queue."
  value       = aws_sqs_queue.audit_trail.url
}

output "images_repository_url" {
  description = "URL of the Images repository."
  value       = aws_ecr_repository.images.repository_url
}

output "ledger_endpoint" {
  description = "Writer endpoint of Ledger."
  value       = aws_rds_cluster.ledger.endpoint
}

output "bastion_private_ip" {
  description = "Private IP of Bastion."
  value       = aws_instance.bastion.private_ip
}

output "platform_cluster_name" {
  description = "Name of the Platform cluster."
  value       = aws_eks_cluster.platform.name
}

output "internal_handler_function_name" {
  description = "Name of the Internal handler function."
  value       = aws_lambda_function.internal_handler.function_name
}

output "exporter_function_name" {
  description = "Name of the Exporter function."
  value       = aws_lambda_function.exporter.function_name
}

output "webhook_function_name" {
  description = "Name of the Webhook function."
  value       = aws_lambda_function.webhook.function_name
}

output "internal_nlb_dns_name" {
  description = "DNS name of Internal NLB."
  value       = aws_lb.internal_nlb.dns_name
}

output "public_alb_dns_name" {
  description = "DNS name of Public ALB."
  value       = aws_lb.public_alb.dns_name
}

output "public_api_url" {
  description = "Invoke URL of Public API."
  value       = aws_apigatewayv2_api.public_api.api_endpoint
}

output "zone_name_servers" {
  description = "Name servers for Zone."
  value       = aws_route53_zone.zone.name_servers
}

output "webhook_url" {
  description = "Function URL of Webhook."
  value       = aws_lambda_function_url.webhook.function_url
}
