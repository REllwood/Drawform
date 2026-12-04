resource "aws_lb" "application_load_balancer" {
  name               = trimsuffix(substr("${var.name_prefix}-application-load-balance", 0, 32), "-")
  load_balancer_type = "application"
  internal           = false
  security_groups    = [aws_security_group.application_load_balancer.id]
  subnets = [
    aws_subnet.public_subnet.id,
    aws_subnet.application_load_balancer_public_secondary.id,
  ]
  drop_invalid_header_fields = true
}

resource "aws_lb_target_group" "application_load_balancer_amazon_ec2" {
  name        = trimsuffix(substr("${var.name_prefix}-application-amazon-ec2", 0, 32), "-")
  target_type = "instance"
  port        = 80
  protocol    = "HTTP"
  vpc_id      = aws_vpc.virtual_private_cloud_vpc.id

  health_check {
    path    = "/"
    matcher = "200-399"
  }
}

resource "aws_lb_target_group_attachment" "application_load_balancer_amazon_ec2" {
  target_group_arn = aws_lb_target_group.application_load_balancer_amazon_ec2.arn
  target_id        = aws_instance.amazon_ec2.id
  port             = 80
}

resource "aws_lb_listener" "application_load_balancer_http" {
  load_balancer_arn = aws_lb.application_load_balancer.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.application_load_balancer_amazon_ec2.arn
  }
}
