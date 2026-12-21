output "stripe_key_secret_id" {
  description = "Secret ID of Stripe key."
  value       = google_secret_manager_secret.stripe_key.secret_id
}

output "receipts_bucket" {
  description = "Name of the Receipts bucket."
  value       = google_storage_bucket.receipts.name
}

output "web_assets_bucket" {
  description = "Name of the Web assets bucket."
  value       = google_storage_bucket.web_assets.name
}

output "sessions_database" {
  description = "Firestore database name of Sessions."
  value       = google_firestore_database.sessions.name
}

output "order_events_topic" {
  description = "ID of the Order events topic."
  value       = google_pubsub_topic.order_events.id
}

output "images_repository" {
  description = "Docker repository path of Images."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "orders_db_connection_name" {
  description = "Connection name of Orders DB."
  value       = google_sql_database_instance.orders_db.connection_name
}

output "cache_host" {
  description = "Host of Cache."
  value       = google_redis_instance.cache.host
}

output "cache_ca_certificate" {
  description = "CA certificate that clients of Cache must trust."
  value       = join("\n", google_redis_instance.cache.server_ca_certs[*].cert)
}

output "batch_worker_internal_ip" {
  description = "Internal IP of Batch worker."
  value       = google_compute_instance.batch_worker.network_interface[0].network_ip
}

output "orders_api_url" {
  description = "URL of Orders API."
  value       = google_cloud_run_v2_service.orders_api.uri
}

output "receipt_mailer_url" {
  description = "URL of Receipt mailer."
  value       = google_cloudfunctions2_function.receipt_mailer.url
}

output "orders_example_com_name_servers" {
  description = "Name servers for orders.example.com."
  value       = google_dns_managed_zone.orders_example_com.name_servers
}

output "public_lb_ip" {
  description = "Public IP of Public LB."
  value       = google_compute_global_address.public_lb.address
}

output "static_cdn_ip" {
  description = "Public IP of Static CDN."
  value       = google_compute_global_address.static_cdn.address
}
