resource "aws_s3_bucket" "amazon_simple_storage_service_amazon_s3" {
  bucket_prefix = "${var.name_prefix}-amazon-simple-storage-service-"
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "amazon_simple_storage_service_amazon_s3" {
  bucket                  = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "amazon_simple_storage_service_amazon_s3" {
  bucket = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "amazon_simple_storage_service_amazon_s3" {
  bucket = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "amazon_simple_storage_service_amazon_s3" {
  bucket = aws_s3_bucket.amazon_simple_storage_service_amazon_s3.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_db_subnet_group" "amazon_rds" {
  name = "${var.name_prefix}-amazon-rds"
  subnet_ids = [
    aws_subnet.private_subnet.id,
    aws_subnet.amazon_rds_private_secondary.id,
  ]
}

resource "aws_db_instance" "amazon_rds" {
  identifier                  = "${var.name_prefix}-amazon-rds"
  engine                      = "postgres"
  instance_class              = "db.t4g.micro"
  allocated_storage           = 20
  storage_type                = "gp3"
  storage_encrypted           = true
  db_name                     = "amazon_rds"
  username                    = "dbadmin"
  manage_master_user_password = true
  db_subnet_group_name        = aws_db_subnet_group.amazon_rds.name
  vpc_security_group_ids      = [aws_security_group.amazon_rds.id]
  publicly_accessible         = false
  multi_az                    = false
  backup_retention_period     = 7
  deletion_protection         = var.deletion_protection
  skip_final_snapshot         = false
  final_snapshot_identifier   = "${var.name_prefix}-amazon-rds-final"
}
