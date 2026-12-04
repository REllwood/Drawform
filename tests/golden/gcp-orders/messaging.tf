resource "google_pubsub_topic" "order_events" {
  name       = "${var.name_prefix}-order-events"
  depends_on = [google_project_service.pubsub]
}
