output "secret_manager_secret_id" {
  description = "Secret ID of Secret Manager."
  value       = google_secret_manager_secret.secret_manager.secret_id
}

output "static_bucket" {
  description = "Name of the Static bucket."
  value       = google_storage_bucket.static.name
}

output "uploads_bucket" {
  description = "Name of the Uploads bucket."
  value       = google_storage_bucket.uploads.name
}

output "profiles_database" {
  description = "Firestore database name of Profiles."
  value       = google_firestore_database.profiles.name
}

output "events_topic" {
  description = "ID of the Events topic."
  value       = google_pubsub_topic.events.id
}

output "artifact_registry_repository" {
  description = "Docker repository path of Artifact Registry."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.artifact_registry.repository_id}"
}

output "bastion_internal_ip" {
  description = "Internal IP of Bastion."
  value       = google_compute_instance.bastion.network_interface[0].network_ip
}

output "platform_cluster_name" {
  description = "Name of the Platform cluster."
  value       = google_container_cluster.platform.name
}

output "partner_svc_url" {
  description = "URL of Partner svc."
  value       = google_cloud_run_v2_service.partner_svc.uri
}

output "hooks_url" {
  description = "URL of Hooks."
  value       = google_cloudfunctions2_function.hooks.url
}

output "resizer_url" {
  description = "URL of Resizer."
  value       = google_cloudfunctions2_function.resizer.url
}

output "example_dev_name_servers" {
  description = "Name servers for example.dev."
  value       = google_dns_managed_zone.example_dev.name_servers
}

output "web_lb_ip" {
  description = "Public IP of Web LB."
  value       = google_compute_global_address.web_lb.address
}

output "partner_api_gateway_hostname" {
  description = "Hostname of Partner API Gateway."
  value       = google_api_gateway_gateway.partner_api_gateway.default_hostname
}
