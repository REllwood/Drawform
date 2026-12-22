resource "aws_iam_role" "amazon_ec2" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-amazon-ec2-"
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

resource "aws_iam_role_policy_attachment" "amazon_ec2_amazon_ssmmanaged_instance_core" {
  role       = aws_iam_role.amazon_ec2.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_partition" "current" {}

resource "aws_iam_instance_profile" "amazon_ec2" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-amazon-ec2-"
  role        = aws_iam_role.amazon_ec2.name
}

resource "aws_iam_role" "aws_lambda" {
  name_prefix = "${substr(var.name_prefix, 0, 12)}-aws-lambda-"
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

resource "aws_iam_role_policy_attachment" "aws_lambda_awslambda_basic_execution_role" {
  role       = aws_iam_role.aws_lambda.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "amazon_ec2_access" {
  name = "access"
  role = aws_iam_role.amazon_ec2.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AmazonSimpleQueueServiceAmazonSqsReadwrite"
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:ChangeMessageVisibility",
          "sqs:SendMessage",
          "sqs:GetQueueAttributes",
          "sqs:GetQueueUrl",
        ]
        Resource = [aws_sqs_queue.amazon_simple_queue_service_amazon_sqs.arn]
      },
      {
        Sid      = "AmazonRdsCredentials"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = [aws_db_instance.amazon_rds.master_user_secret[0].secret_arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "aws_lambda_access" {
  name = "access"
  role = aws_iam_role.aws_lambda.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AmazonSimpleQueueServiceAmazonSqsConsume"
        Effect = "Allow"
        Action = [
          "sqs:ReceiveMessage",
          "sqs:DeleteMessage",
          "sqs:GetQueueAttributes",
          "sqs:ChangeMessageVisibility",
        ]
        Resource = [aws_sqs_queue.amazon_simple_queue_service_amazon_sqs.arn]
      },
      {
        Sid      = "AmazonSimpleStorageServiceAmazonS3ReadwriteObjects"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = ["${aws_s3_bucket.amazon_simple_storage_service_amazon_s3.arn}/*"]
      },
      {
        Sid      = "AmazonSimpleStorageServiceAmazonS3ReadwriteList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.amazon_simple_storage_service_amazon_s3.arn]
      },
    ]
  })
}
