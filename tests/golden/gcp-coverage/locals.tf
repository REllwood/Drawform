locals {
  short_prefix = length(var.name_prefix) <= 11 ? var.name_prefix : "${trimsuffix(substr(var.name_prefix, 0, 6), "-")}-${substr(sha1(var.name_prefix), 0, 4)}"
  partner_api_gateway_routes = {
    "/hooks" = {
      id      = "hooks"
      backend = google_cloudfunctions2_function.hooks.service_config[0].uri
      params  = []
    }
    "/hooks/{rest=**}" = {
      id      = "hooks_rest"
      backend = google_cloudfunctions2_function.hooks.service_config[0].uri
      params  = ["rest"]
    }
    "/v1" = {
      id      = "v1"
      backend = google_cloud_run_v2_service.partner_svc.uri
      params  = []
    }
    "/v1/{rest=**}" = {
      id      = "v1_rest"
      backend = google_cloud_run_v2_service.partner_svc.uri
      params  = ["rest"]
    }
  }
  partner_api_gateway_openapi = {
    swagger = "2.0"
    info = {
      title   = "Partner API Gateway"
      version = "1.0.0"
    }
    schemes  = ["https"]
    produces = ["application/json"]
    paths = { for path, route in local.partner_api_gateway_routes : path => {
      for method in ["get", "post", "put", "patch", "delete"] : method => {
        operationId      = "${method}_${route.id}"
        parameters       = [for name in route.params : { name = name, in = "path", required = true, type = "string" }]
        x-google-backend = { address = route.backend, path_translation = "APPEND_PATH_TO_ADDRESS" }
        responses        = { "200" = { description = "OK" } }
      }
    } }
  }
}
