locals {
  partner_api_gateway_openapi = {
    swagger = "2.0"
    info = {
      title   = "Partner API Gateway"
      version = "1.0.0"
    }
    schemes  = ["https"]
    produces = ["application/json"]
    paths = {
      "/hooks" = {
        get = {
          operationId = "get_hooks"
          x-google-backend = {
            address          = google_cloudfunctions2_function.hooks.url
            path_translation = "APPEND_PATH_TO_ADDRESS"
          }
          responses = {
            "200" = {
              description = "OK"
            }
          }
        }
        post = {
          operationId = "post_hooks"
          x-google-backend = {
            address          = google_cloudfunctions2_function.hooks.url
            path_translation = "APPEND_PATH_TO_ADDRESS"
          }
          responses = {
            "200" = {
              description = "OK"
            }
          }
        }
      }
      "/v1" = {
        get = {
          operationId = "get_v1"
          x-google-backend = {
            address          = google_cloud_run_v2_service.partner_svc.uri
            path_translation = "APPEND_PATH_TO_ADDRESS"
          }
          responses = {
            "200" = {
              description = "OK"
            }
          }
        }
        post = {
          operationId = "post_v1"
          x-google-backend = {
            address          = google_cloud_run_v2_service.partner_svc.uri
            path_translation = "APPEND_PATH_TO_ADDRESS"
          }
          responses = {
            "200" = {
              description = "OK"
            }
          }
        }
      }
    }
  }
}
