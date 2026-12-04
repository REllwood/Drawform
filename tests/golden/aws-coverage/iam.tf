resource "aws_iam_role" "bastion" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-bastion-"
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

resource "aws_iam_role_policy_attachment" "bastion_amazon_ssmmanaged_instance_core" {
  role       = aws_iam_role.bastion.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_partition" "current" {}

resource "aws_iam_instance_profile" "bastion" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-bastion-"
  role        = aws_iam_role.bastion.name
}

resource "aws_iam_role" "platform_cluster" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-platform-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "eks.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "platform_cluster_amazon_ekscluster_policy" {
  role       = aws_iam_role.platform_cluster.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEKSClusterPolicy"
}

resource "aws_iam_role" "platform_nodes" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-platform-"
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

resource "aws_iam_role_policy_attachment" "platform_nodes_amazon_eksworker_node_policy" {
  role       = aws_iam_role.platform_nodes.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEKSWorkerNodePolicy"
}

resource "aws_iam_role_policy_attachment" "platform_nodes_amazon_eks_cni_policy" {
  role       = aws_iam_role.platform_nodes.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEKS_CNI_Policy"
}

resource "aws_iam_role_policy_attachment" "platform_nodes_amazon_ec2_container_registry_read_only" {
  role       = aws_iam_role.platform_nodes.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly"
}

resource "aws_iam_role" "checkout_execution" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-checkout-"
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

resource "aws_iam_role_policy_attachment" "checkout_execution_amazon_ecstask_execution_role_policy" {
  role       = aws_iam_role.checkout_execution.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "checkout_task" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-checkout-"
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

resource "aws_iam_role" "internal_handler" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-internal-handler-"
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

resource "aws_iam_role_policy_attachment" "internal_handler_awslambda_basic_execution_role" {
  role       = aws_iam_role.internal_handler.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "internal_handler_awslambda_vpcaccess_execution_role" {
  role       = aws_iam_role.internal_handler.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_role" "exporter" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-exporter-"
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

resource "aws_iam_role_policy_attachment" "exporter_awslambda_basic_execution_role" {
  role       = aws_iam_role.exporter.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role" "webhook" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-webhook-"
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

resource "aws_iam_role_policy_attachment" "webhook_awslambda_basic_execution_role" {
  role       = aws_iam_role.webhook.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_caller_identity" "current" {}

resource "aws_iam_role_policy" "platform_access" {
  name = "access"
  role = aws_iam_role.platform_nodes.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "LedgerCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_rds_cluster.ledger.master_user_secret[0].secret_arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "checkout_access" {
  name = "access"
  role = aws_iam_role.checkout_task.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "LedgerCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_rds_cluster.ledger.master_user_secret[0].secret_arn]
      },
      {
        Sid    = "IdempotencyReadwrite"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:BatchGetItem",
          "dynamodb:Query",
          "dynamodb:Scan",
          "dynamodb:ConditionCheckItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:BatchWriteItem",
        ]
        Resource = [
          aws_dynamodb_table.idempotency.arn,
          "${aws_dynamodb_table.idempotency.arn}/index/*",
        ]
      },
      {
        Sid      = "StripeRead"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = [aws_secretsmanager_secret.stripe.arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "exporter_access" {
  name = "access"
  role = aws_iam_role.exporter.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ExportsWriteObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.exports.arn}/*"]
      },
      {
        Sid      = "ExportsWriteList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.exports.arn]
      },
      {
        Sid      = "ExportsWriteKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey*"]
        Resource = [aws_kms_key.ledger_key.arn]
      },
      {
        Sid    = "JobsConsume"
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          "sqs:ChangeMessageVisibility",
        ]
        Resource = [aws_sqs_queue.jobs.arn]
      },
      {
        Sid      = "JobsKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = [aws_kms_key.ledger_key.arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "internal_handler_access" {
  name = "access"
  role = aws_iam_role.internal_handler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "JobsWrite"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"]
        Resource = [aws_sqs_queue.jobs.arn]
      },
      {
        Sid      = "JobsWriteKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey*"]
        Resource = [aws_kms_key.ledger_key.arn]
      },
      {
        Sid      = "AlertsWrite"
        Effect   = "Allow"
        Action   = ["sns:Publish"]
        Resource = [aws_sns_topic.alerts.arn]
      },
      {
        Sid      = "AlertsWriteKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey*"]
        Resource = [aws_kms_key.ledger_key.arn]
      },
    ]
  })
}
