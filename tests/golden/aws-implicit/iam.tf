resource "aws_iam_role" "web_server" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-web-server-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ec2.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "web_server_amazon_ssmmanaged_instance_core" {
  role       = aws_iam_role.web_server.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_partition" "current" {}

resource "aws_iam_instance_profile" "web_server" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-web-server-"
  role        = aws_iam_role.web_server.name
}

resource "aws_iam_role" "worker_service_execution" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-worker-service-execution-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ecs-tasks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "worker_service_execution_amazon_ecstask_execution_role_policy" {
  role       = aws_iam_role.worker_service_execution.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "worker_service_task" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-worker-service-task-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "ecs-tasks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_role" "cron_job" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-cron-job-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "lambda.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "cron_job_awslambda_basic_execution_role" {
  role       = aws_iam_role.cron_job.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "web_server_access" {
  name = "access"
  role = aws_iam_role.web_server.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "AppDbCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_db_instance.app_db.master_user_secret[0].secret_arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "worker_service_access" {
  name = "access"
  role = aws_iam_role.worker_service_task.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "LegacyCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_db_instance.legacy.master_user_secret[0].secret_arn]
      },
    ]
  })
}
