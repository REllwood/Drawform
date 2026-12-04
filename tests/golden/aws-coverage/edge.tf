resource "aws_lb" "internal_nlb" {
  name               = trimsuffix(substr("${var.name_prefix}-internal-nlb", 0, 32), "-")
  load_balancer_type = "network"
  internal           = true
  security_groups    = [aws_security_group.internal_nlb.id]
  subnets            = [aws_subnet.private_a.id, aws_subnet.private_b.id]
}

resource "aws_lb" "public_alb" {
  name                       = trimsuffix(substr("${var.name_prefix}-public-alb", 0, 32), "-")
  load_balancer_type         = "application"
  internal                   = false
  security_groups            = [aws_security_group.public_alb.id]
  subnets                    = [aws_subnet.public_a.id, aws_subnet.public_b.id]
  drop_invalid_header_fields = true
}

resource "aws_apigatewayv2_api" "public_api" {
  name          = "${var.name_prefix}-public-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_stage" "public_api" {
  api_id      = aws_apigatewayv2_api.public_api.id
  name        = "$default"
  auto_deploy = true
}

resource "aws_route53_zone" "zone" {
  name = "example.net"
}

resource "aws_lb_target_group" "public_alb_internal_handler" {
  name        = trimsuffix(substr("${var.name_prefix}-public-alb-internal-handler", 0, 32), "-")
  target_type = "lambda"
}

resource "aws_lambda_permission" "public_alb_internal_handler" {
  statement_id  = "AllowExecutionFromALB"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.internal_handler.function_name
  principal     = "elasticloadbalancing.amazonaws.com"
  source_arn    = aws_lb_target_group.public_alb_internal_handler.arn
}

resource "aws_lb_target_group_attachment" "public_alb_internal_handler" {
  target_group_arn = aws_lb_target_group.public_alb_internal_handler.arn
  target_id        = aws_lambda_function.internal_handler.arn
  depends_on       = [aws_lambda_permission.public_alb_internal_handler]
}

resource "aws_lb_target_group" "public_alb_checkout" {
  name        = trimsuffix(substr("${var.name_prefix}-public-alb-checkout", 0, 32), "-")
  target_type = "ip"
  port        = 8080
  protocol    = "HTTP"
  vpc_id      = aws_vpc.core.id

  health_check {
    path    = "/"
    matcher = "200-399"
  }
}

resource "aws_lb_target_group" "internal_nlb_checkout" {
  name        = trimsuffix(substr("${var.name_prefix}-internal-nlb-checkout", 0, 32), "-")
  target_type = "ip"
  port        = 8080
  protocol    = "TCP"
  vpc_id      = aws_vpc.core.id

  health_check {
    protocol = "TCP"
  }
}

resource "aws_apigatewayv2_integration" "public_api_internal_handler" {
  api_id                 = aws_apigatewayv2_api.public_api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.internal_handler.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_lambda_permission" "public_api_internal_handler" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.internal_handler.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.public_api.execution_arn}/*/*"
}

resource "aws_apigatewayv2_route" "public_api_internal_handler" {
  api_id    = aws_apigatewayv2_api.public_api.id
  route_key = "ANY /orders/{proxy+}"
  target    = "integrations/${aws_apigatewayv2_integration.public_api_internal_handler.id}"
}

resource "aws_apigatewayv2_integration" "public_api_internal_nlb" {
  api_id             = aws_apigatewayv2_api.public_api.id
  integration_type   = "HTTP_PROXY"
  integration_method = "ANY"
  connection_type    = "VPC_LINK"
  connection_id      = aws_apigatewayv2_vpc_link.public_api.id
  integration_uri    = aws_lb_listener.internal_nlb_tcp.arn
}

resource "aws_apigatewayv2_vpc_link" "public_api" {
  name               = "${var.name_prefix}-public-api"
  subnet_ids         = [aws_subnet.private_a.id, aws_subnet.private_b.id]
  security_group_ids = [aws_security_group.public_api_vpc_link.id]
}

resource "aws_apigatewayv2_route" "public_api_internal_nlb" {
  api_id    = aws_apigatewayv2_api.public_api.id
  route_key = "ANY /legacy/{proxy+}"
  target    = "integrations/${aws_apigatewayv2_integration.public_api_internal_nlb.id}"
}

resource "aws_route53_record" "zone_public_alb" {
  zone_id = aws_route53_zone.zone.zone_id
  name    = aws_route53_zone.zone.name
  type    = "A"

  alias {
    name                   = aws_lb.public_alb.dns_name
    zone_id                = aws_lb.public_alb.zone_id
    evaluate_target_health = true
  }
}

resource "aws_route53_record" "zone_bastion" {
  zone_id = aws_route53_zone.zone.zone_id
  name    = "ssh.example.net"
  type    = "A"
  ttl     = 300
  records = [aws_instance.bastion.public_ip]
}

resource "aws_lb_listener" "internal_nlb_tcp" {
  load_balancer_arn = aws_lb.internal_nlb.arn
  port              = 8080
  protocol          = "TCP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.internal_nlb_checkout.arn
  }
}

resource "aws_lb_listener" "public_alb_https" {
  load_balancer_arn = aws_lb.public_alb.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.public_alb_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.public_alb_checkout.arn
  }
}

resource "aws_lb_listener_rule" "public_alb_https_internal_handler" {
  listener_arn = aws_lb_listener.public_alb_https.arn
  priority     = 100

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.public_alb_internal_handler.arn
  }

  condition {
    path_pattern {
      values = ["/internal/*"]
    }
  }
}

resource "aws_lb_listener" "public_alb_http" {
  load_balancer_arn = aws_lb.public_alb.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"

    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}
