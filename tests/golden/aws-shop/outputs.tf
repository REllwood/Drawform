output "payment_api_key_secret_arn" {
  description = "ARN of the Payment API key secret."
  value       = aws_secretsmanager_secret.payment_api_key.arn
}

output "static_assets_bucket" {
  description = "Name of the Static assets bucket."
  value       = aws_s3_bucket.static_assets.id
}

output "uploads_bucket" {
  description = "Name of the Uploads bucket."
  value       = aws_s3_bucket.uploads.id
}

output "carts_table_table" {
  description = "Name of the Carts table table."
  value       = aws_dynamodb_table.carts_table.name
}

output "order_events_topic_arn" {
  description = "ARN of the Order events topic."
  value       = aws_sns_topic.order_events.arn
}

output "orders_queue_queue_url" {
  description = "URL of the Orders queue queue."
  value       = aws_sqs_queue.orders_queue.url
}

output "orders_db_endpoint" {
  description = "Hostname of Orders DB."
  value       = aws_db_instance.orders_db.address
}

output "session_cache_endpoint" {
  description = "Primary endpoint of Session cache."
  value       = aws_elasticache_replication_group.session_cache.primary_endpoint_address
}

output "order_worker_function_name" {
  description = "Name of the Order worker function."
  value       = aws_lambda_function.order_worker.function_name
}

output "thumbnail_generator_function_name" {
  description = "Name of the Thumbnail generator function."
  value       = aws_lambda_function.thumbnail_generator.function_name
}

output "web_alb_dns_name" {
  description = "DNS name of Web ALB."
  value       = aws_lb.web_alb.dns_name
}

output "cdn_domain_name" {
  description = "Domain name of CDN."
  value       = aws_cloudfront_distribution.cdn.domain_name
}

output "shop_example_com_name_servers" {
  description = "Name servers for shop.example.com."
  value       = aws_route53_zone.shop_example_com.name_servers
}
