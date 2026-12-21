resource "aws_ecr_repository" "images" {
  name                 = "${var.name_prefix}-images"
  image_tag_mutability = "MUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_instance" "bastion" {
  ami                         = data.aws_ami.al2023_arm64.id
  instance_type               = "t4g.nano"
  subnet_id                   = aws_subnet.public_a.id
  vpc_security_group_ids      = [aws_security_group.bastion.id]
  iam_instance_profile        = aws_iam_instance_profile.bastion.name
  associate_public_ip_address = true

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_type = "gp3"
    encrypted   = true
  }

  tags = {
    Name = "${var.name_prefix}-bastion"
  }

  lifecycle {
    ignore_changes = [ami]
  }
}

data "aws_ami" "al2023_arm64" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-2023.*-arm64"]
  }

  filter {
    name   = "architecture"
    values = ["arm64"]
  }
}

resource "aws_eks_cluster" "platform" {
  name     = "${var.name_prefix}-platform"
  role_arn = aws_iam_role.platform_cluster.arn

  vpc_config {
    subnet_ids              = [aws_subnet.private_a.id, aws_subnet.private_b.id]
    endpoint_private_access = true
    endpoint_public_access  = true
  }

  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = true
  }

  depends_on = [
    aws_iam_role_policy_attachment.platform_cluster_amazon_ekscluster_policy,
  ]
}

resource "aws_eks_node_group" "platform" {
  cluster_name    = aws_eks_cluster.platform.name
  node_group_name = "default"
  node_role_arn   = aws_iam_role.platform_nodes.arn
  subnet_ids      = [aws_subnet.private_a.id, aws_subnet.private_b.id]
  instance_types  = ["t3.medium"]

  scaling_config {
    desired_size = 2
    min_size     = 1
    max_size     = 4
  }

  update_config {
    max_unavailable = 1
  }

  depends_on = [
    aws_iam_role_policy_attachment.platform_nodes_amazon_eksworker_node_policy,
    aws_iam_role_policy_attachment.platform_nodes_amazon_eks_cni_policy,
    aws_iam_role_policy_attachment.platform_nodes_amazon_ec2_container_registry_read_only,
  ]
}

resource "aws_ecs_cluster" "main" {
  name = "${var.name_prefix}-cluster"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "checkout" {
  name              = "/ecs/${var.name_prefix}-checkout"
  retention_in_days = 30
}

resource "aws_ecs_task_definition" "checkout" {
  family = "${var.name_prefix}-checkout"
  container_definitions = jsonencode([
    {
      name      = "checkout"
      image     = "nginx:1.27"
      essential = true
      portMappings = [
        {
          containerPort = 8080
          protocol      = "tcp"
        },
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.checkout.name
          awslogs-region        = var.region
          awslogs-stream-prefix = "ecs"
        }
      }
      environment = [
        {
          name  = "LEDGER_HOST"
          value = aws_rds_cluster.ledger.endpoint
        },
        {
          name  = "LEDGER_SECRET_ARN"
          value = aws_rds_cluster.ledger.master_user_secret[0].secret_arn
        },
        {
          name  = "IDEMPOTENCY_TABLE"
          value = aws_dynamodb_table.idempotency.name
        },
        {
          name  = "STRIPE_SECRET_ARN"
          value = aws_secretsmanager_secret.stripe.arn
        },
      ]
    },
  ])
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.checkout_execution.arn
  task_role_arn            = aws_iam_role.checkout_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
}

resource "aws_ecs_service" "checkout" {
  name            = "${var.name_prefix}-checkout"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.checkout.arn
  desired_count   = 2
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = [aws_subnet.private_a.id]
    security_groups  = [aws_security_group.checkout.id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.public_alb_checkout.arn
    container_name   = "checkout"
    container_port   = 8080
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.internal_nlb_checkout.arn
    container_name   = "checkout"
    container_port   = 8080
  }

  health_check_grace_period_seconds = 60
  depends_on                        = [aws_lb_listener.internal_nlb_tcp, aws_lb_listener.public_alb_https]
}

resource "aws_cloudwatch_log_group" "internal_handler" {
  name              = "/aws/lambda/${var.name_prefix}-internal-handler"
  retention_in_days = 30
}

resource "aws_lambda_function" "internal_handler" {
  function_name    = "${var.name_prefix}-internal-handler"
  role             = aws_iam_role.internal_handler.arn
  runtime          = "nodejs22.x"
  handler          = "index.handler"
  filename         = data.archive_file.internal_handler.output_path
  source_code_hash = data.archive_file.internal_handler.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30

  environment {
    variables = {
      JOBS_QUEUE_URL   = aws_sqs_queue.jobs.url
      ALERTS_TOPIC_ARN = aws_sns_topic.alerts.arn
    }
  }

  vpc_config {
    subnet_ids         = [aws_subnet.private_b.id]
    security_group_ids = [aws_security_group.internal_handler.id]
  }

  depends_on = [aws_cloudwatch_log_group.internal_handler]
}

data "archive_file" "internal_handler" {
  type        = "zip"
  source_dir  = "${path.module}/functions/internal_handler"
  output_path = "${path.module}/.build/internal_handler.zip"
}

resource "aws_cloudwatch_log_group" "exporter" {
  name              = "/aws/lambda/${var.name_prefix}-exporter"
  retention_in_days = 30
}

resource "aws_lambda_function" "exporter" {
  function_name    = "${var.name_prefix}-exporter"
  role             = aws_iam_role.exporter.arn
  runtime          = "python3.12"
  handler          = "main.handler"
  filename         = data.archive_file.exporter.output_path
  source_code_hash = data.archive_file.exporter.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30

  environment {
    variables = {
      EXPORTS_BUCKET = aws_s3_bucket.exports.id
    }
  }

  depends_on = [aws_cloudwatch_log_group.exporter]
}

data "archive_file" "exporter" {
  type        = "zip"
  source_dir  = "${path.module}/functions/exporter"
  output_path = "${path.module}/.build/exporter.zip"
}

resource "aws_cloudwatch_log_group" "webhook" {
  name              = "/aws/lambda/${var.name_prefix}-webhook"
  retention_in_days = 30
}

resource "aws_lambda_function" "webhook" {
  function_name    = "${var.name_prefix}-webhook"
  role             = aws_iam_role.webhook.arn
  runtime          = "provided.al2023"
  handler          = "bootstrap"
  filename         = var.webhook_package
  source_code_hash = filebase64sha256(var.webhook_package)
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30
  depends_on       = [aws_cloudwatch_log_group.webhook]
}

resource "aws_lambda_function_url" "webhook" {
  function_name      = aws_lambda_function.webhook.function_name
  authorization_type = "AWS_IAM"
}
