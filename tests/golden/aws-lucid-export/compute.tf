resource "aws_instance" "amazon_ec2" {
  ami                    = data.aws_ami.al2023_x86_64.id
  instance_type          = "t3.micro"
  subnet_id              = aws_subnet.private_subnet.id
  vpc_security_group_ids = [aws_security_group.amazon_ec2.id]
  iam_instance_profile   = aws_iam_instance_profile.amazon_ec2.name

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_type = "gp3"
    encrypted   = true
  }

  tags = {
    Name = "${var.name_prefix}-amazon-ec2"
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

resource "aws_cloudwatch_log_group" "aws_lambda" {
  name              = "/aws/lambda/${var.name_prefix}-aws-lambda"
  retention_in_days = 30
}

resource "aws_lambda_function" "aws_lambda" {
  function_name    = "${var.name_prefix}-aws-lambda"
  role             = aws_iam_role.aws_lambda.arn
  runtime          = "python3.12"
  handler          = "main.handler"
  filename         = data.archive_file.aws_lambda.output_path
  source_code_hash = data.archive_file.aws_lambda.output_base64sha256
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30

  environment {
    variables = {
      AMAZON_SIMPLE_STORAGE_SERVICE_AMAZON_S3_BUCKET = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id
    }
  }

  depends_on = [aws_cloudwatch_log_group.aws_lambda]
}

data "archive_file" "aws_lambda" {
  type        = "zip"
  source_dir  = "${path.module}/functions/aws_lambda"
  output_path = "${path.module}/.build/aws_lambda.zip"
}
