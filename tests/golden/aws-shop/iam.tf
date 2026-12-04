resource "aws_iam_role" "web_tier" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-web-tier-"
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

resource "aws_iam_role_policy_attachment" "web_tier_amazon_ssmmanaged_instance_core" {
  role       = aws_iam_role.web_tier.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_partition" "current" {}

resource "aws_iam_instance_profile" "web_tier" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-web-tier-"
  role        = aws_iam_role.web_tier.name
}

resource "aws_iam_role" "order_worker" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-order-worker-"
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

resource "aws_iam_role_policy_attachment" "order_worker_awslambda_basic_execution_role" {
  role       = aws_iam_role.order_worker.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "order_worker_awslambda_vpcaccess_execution_role" {
  role       = aws_iam_role.order_worker.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_role" "thumbnail_generator" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-thumbnail-genera-"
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

resource "aws_iam_role_policy_attachment" "thumbnail_generator_awslambda_basic_execution_role" {
  role       = aws_iam_role.thumbnail_generator.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "web_tier_access" {
  name = "access"
  role = aws_iam_role.web_tier.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "OrdersDbCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_db_instance.orders_db.master_user_secret[0].secret_arn]
      },
      {
        Sid    = "CartsTableReadwrite"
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
          aws_dynamodb_table.carts_table.arn,
          "${aws_dynamodb_table.carts_table.arn}/index/*",
        ]
      },
      {
        Sid      = "OrderEventsWrite"
        Effect   = "Allow"
        Action   = ["sns:Publish"]
        Resource = [aws_sns_topic.order_events.arn]
      },
      {
        Sid      = "PaymentApiKeyRead"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
        Resource = [aws_secretsmanager_secret.payment_api_key.arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "order_worker_access" {
  name = "access"
  role = aws_iam_role.order_worker.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "OrdersQueueConsume"
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          "sqs:ChangeMessageVisibility",
        ]
        Resource = [aws_sqs_queue.orders_queue.arn]
      },
      {
        Sid      = "OrdersDbCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_db_instance.orders_db.master_user_secret[0].secret_arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "thumbnail_generator_access" {
  name = "access"
  role = aws_iam_role.thumbnail_generator.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "UploadsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.uploads.arn}/*"]
      },
      {
        Sid      = "StaticAssetsWriteObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.static_assets.arn}/*"]
      },
      {
        Sid      = "StaticAssetsWriteList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.static_assets.arn]
      },
    ]
  })
}
