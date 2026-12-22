output "accounts_connection_name" {
  description = "Connection name of Accounts."
  value       = google_sql_database_instance.accounts.connection_name
}

output "sessions_host" {
  description = "Host of Sessions."
  value       = google_redis_instance.sessions.host
}

output "sessions_ca_certificate" {
  description = "CA certificate that clients of Sessions must trust."
  value       = join("\n", google_redis_instance.sessions.server_ca_certs[*].cert)
}

output "legacy_app_internal_ip" {
  description = "Internal IP of Legacy app."
  value       = google_compute_instance.legacy_app.network_interface[0].network_ip
}

output "apps_cluster_cluster_name" {
  description = "Name of the Apps cluster cluster."
  value       = google_container_cluster.apps_cluster.name
}

output "accounts_api_url" {
  description = "URL of Accounts API."
  value       = google_cloud_run_v2_service.accounts_api.uri
}

output "shop_example_io_name_servers" {
  description = "Name servers for shop.example.io."
  value       = google_dns_managed_zone.shop_example_io.name_servers
}

output "front_lb_ip" {
  description = "Public IP of Front LB."
  value       = google_compute_global_address.front_lb.address
}
