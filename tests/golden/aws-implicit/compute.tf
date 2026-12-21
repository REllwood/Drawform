resource "aws_instance" "web_server" {
  ami                    = data.aws_ami.al2023_x86_64.id
  instance_type          = "t3.micro"
  subnet_id              = aws_subnet.private_a.id
  vpc_security_group_ids = [aws_security_group.web_server.id]
  iam_instance_profile   = aws_iam_instance_profile.web_server.name

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_type = "gp3"
    encrypted   = true
  }

  tags = {
    Name = "${var.name_prefix}-web-server"
  }

  lifecycle {
    ignore_changes = [ami]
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

resource "aws_ecs_cluster" "main" {
  name = "${var.name_prefix}-cluster"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "worker_service" {
  name              = "/ecs/${var.name_prefix}-worker-service"
  retention_in_days = 30
}

resource "aws_ecs_task_definition" "worker_service" {
  family = "${var.name_prefix}-worker-service"
  container_definitions = jsonencode([
    {
      name      = "worker-service"
      image     = "public.ecr.aws/nginx/nginx:stable"
      essential = true
      portMappings = [
        {
          containerPort = 80
          protocol      = "tcp"
        },
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.worker_service.name
          awslogs-region        = var.region
          awslogs-stream-prefix = "ecs"
        }
      }
      environment = [
        {
          name  = "LEGACY_HOST"
          value = aws_db_instance.legacy.address
        },
        {
          name  = "LEGACY_SECRET_ARN"
          value = aws_db_instance.legacy.master_user_secret[0].secret_arn
        },
        {
          name  = "CACHE_HOST"
          value = aws_elasticache_replication_group.cache.primary_endpoint_address
        },
      ]
    },
  ])
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.worker_service_execution.arn
  task_role_arn            = aws_iam_role.worker_service_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
}

resource "aws_ecs_service" "worker_service" {
  name            = "${var.name_prefix}-worker-service"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker_service.arn
  desired_count   = 2
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = [aws_subnet.private_a.id]
    security_groups  = [aws_security_group.worker_service.id]
    assign_public_ip = false
  }
}

resource "aws_cloudwatch_log_group" "cron_job" {
  name              = "/aws/lambda/${var.name_prefix}-cron-job"
  retention_in_days = 30
}

resource "aws_lambda_function" "cron_job" {
  function_name    = "${var.name_prefix}-cron-job"
  role             = aws_iam_role.cron_job.arn
  runtime          = "python3.12"
  handler          = "main.handler"
  filename         = data.archive_file.cron_job.output_path
  source_code_hash = data.archive_file.cron_job.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30
  depends_on       = [aws_cloudwatch_log_group.cron_job]
}

data "archive_file" "cron_job" {
  type        = "zip"
  source_dir  = "${path.module}/functions/cron_job"
  output_path = "${path.module}/.build/cron_job.zip"
}
