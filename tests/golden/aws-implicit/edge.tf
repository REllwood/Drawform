resource "aws_lb" "web_alb" {
  name                       = trimsuffix(substr("${var.name_prefix}-web-alb", 0, 32), "-")
  load_balancer_type         = "application"
  internal                   = false
  security_groups            = [aws_security_group.web_alb.id]
  subnets                    = [aws_subnet.public_a.id, aws_subnet.public_b.id]
  drop_invalid_header_fields = true
}

resource "aws_lb_target_group" "web_alb_web_server" {
  name        = trimsuffix(substr("${var.name_prefix}-web-alb-web-server", 0, 32), "-")
  target_type = "instance"
  port        = 80
  protocol    = "HTTP"
  vpc_id      = aws_vpc.main.id

  health_check {
    path    = "/"
    matcher = "200-399"
  }
}

resource "aws_lb_target_group_attachment" "web_alb_web_server" {
  target_group_arn = aws_lb_target_group.web_alb_web_server.arn
  target_id        = aws_instance.web_server.id
  port             = 80
}

resource "aws_lb_listener" "web_alb_http" {
  load_balancer_arn = aws_lb.web_alb.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.web_alb_web_server.arn
  }
}
