output "app_db_endpoint" {
  description = "Hostname of App DB."
  value       = aws_db_instance.app_db.address
}

output "legacy_endpoint" {
  description = "Hostname of Legacy."
  value       = aws_db_instance.legacy.address
}

output "cache_endpoint" {
  description = "Primary endpoint of Cache."
  value       = aws_elasticache_replication_group.cache.primary_endpoint_address
}

output "web_server_private_ip" {
  description = "Private IP of Web server."
  value       = aws_instance.web_server.private_ip
}

output "cron_job_function_name" {
  description = "Name of the Cron job function."
  value       = aws_lambda_function.cron_job.function_name
}

output "web_alb_dns_name" {
  description = "DNS name of Web ALB."
  value       = aws_lb.web_alb.dns_name
}
