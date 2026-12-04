resource "aws_launch_template" "web_tier" {
  name_prefix            = "${var.name_prefix}-web-tier-"
  image_id               = data.aws_ami.al2023_x86_64.id
  instance_type          = "t3.small"
  vpc_security_group_ids = [aws_security_group.web_tier.id]

  iam_instance_profile {
    name = aws_iam_instance_profile.web_tier.name
  }

  metadata_options {
    http_tokens = "required"
  }

  block_device_mappings {
    device_name = "/dev/xvda"

    ebs {
      volume_size = 20
      volume_type = "gp3"
      encrypted   = true
    }
  }

  tag_specifications {
    resource_type = "instance"
    tags = {
      Name = "${var.name_prefix}-web-tier"
    }
  }
}

data "aws_ami" "al2023_x86_64" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-2023.*-x86_64"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

resource "aws_autoscaling_group" "web_tier" {
  name_prefix         = "${var.name_prefix}-web-tier-"
  min_size            = 2
  max_size            = 4
  desired_capacity    = 2
  vpc_zone_identifier = [aws_subnet.app_subnet_a.id, aws_subnet.app_subnet_b.id]
  health_check_type   = "ELB"

  launch_template {
    id      = aws_launch_template.web_tier.id
    version = "$Latest"
  }

  tag {
    key                 = "Name"
    value               = "${var.name_prefix}-web-tier"
    propagate_at_launch = true
  }

  target_group_arns = [aws_lb_target_group.web_alb_web_tier.arn]
}

resource "aws_cloudwatch_log_group" "order_worker" {
  name              = "/aws/lambda/${var.name_prefix}-order-worker"
  retention_in_days = 30
}

resource "aws_lambda_function" "order_worker" {
  function_name    = "${var.name_prefix}-order-worker"
  role             = aws_iam_role.order_worker.arn
  runtime          = "python3.12"
  handler          = "main.handler"
  filename         = data.archive_file.order_worker.output_path
  source_code_hash = data.archive_file.order_worker.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30

  environment {
    variables = {
      ORDERS_DB_HOST       = aws_db_instance.orders_db.address
      ORDERS_DB_SECRET_ARN = aws_db_instance.orders_db.master_user_secret[0].secret_arn
    }
  }

  vpc_config {
    subnet_ids         = [aws_subnet.app_subnet_b.id]
    security_group_ids = [aws_security_group.order_worker.id]
  }

  depends_on = [aws_cloudwatch_log_group.order_worker]
}

data "archive_file" "order_worker" {
  type        = "zip"
  source_dir  = "${path.module}/functions/order_worker"
  output_path = "${path.module}/.build/order_worker.zip"
}

resource "aws_cloudwatch_log_group" "thumbnail_generator" {
  name              = "/aws/lambda/${var.name_prefix}-thumbnail-generator"
  retention_in_days = 30
}

resource "aws_lambda_function" "thumbnail_generator" {
  function_name    = "${var.name_prefix}-thumbnail-generator"
  role             = aws_iam_role.thumbnail_generator.arn
  runtime          = "python3.12"
  handler          = "main.handler"
  filename         = data.archive_file.thumbnail_generator.output_path
  source_code_hash = data.archive_file.thumbnail_generator.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30

  environment {
    variables = {
      STATIC_ASSETS_BUCKET = aws_s3_bucket.static_assets.id
    }
  }

  depends_on = [aws_cloudwatch_log_group.thumbnail_generator]
}

data "archive_file" "thumbnail_generator" {
  type        = "zip"
  source_dir  = "${path.module}/functions/thumbnail_generator"
  output_path = "${path.module}/.build/thumbnail_generator.zip"
}
