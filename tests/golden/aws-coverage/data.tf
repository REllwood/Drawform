resource "aws_s3_bucket" "exports" {
  bucket_prefix = "${var.name_prefix}-exports-"
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "exports" {
  bucket                  = aws_s3_bucket.exports.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "exports" {
  bucket = aws_s3_bucket.exports.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "exports" {
  bucket = aws_s3_bucket.exports.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "exports" {
  bucket = aws_s3_bucket.exports.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.ledger_key.arn
    }

    bucket_key_enabled = true
  }
}

resource "aws_dynamodb_table" "idempotency" {
  name                        = "${var.name_prefix}-idempotency"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  deletion_protection_enabled = var.deletion_protection

  attribute {
    name = "pk"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_db_subnet_group" "ledger" {
  name       = "${var.name_prefix}-ledger"
  subnet_ids = [aws_subnet.private_b.id, aws_subnet.private_a.id]
}

resource "aws_rds_cluster" "ledger" {
  cluster_identifier          = "${var.name_prefix}-ledger"
  engine                      = "aurora-mysql"
  database_name               = "ledger"
  master_username             = "dbadmin"
  manage_master_user_password = true
  db_subnet_group_name        = aws_db_subnet_group.ledger.name
  vpc_security_group_ids      = [aws_security_group.ledger.id]
  storage_encrypted           = true
  backup_retention_period     = 7
  deletion_protection         = var.deletion_protection
  skip_final_snapshot         = false
  final_snapshot_identifier   = "${var.name_prefix}-ledger-final"
  kms_key_id                  = aws_kms_key.ledger_key.arn
}

resource "aws_rds_cluster_instance" "ledger" {
  count              = 2
  identifier         = "${aws_rds_cluster.ledger.cluster_identifier}-${count.index}"
  cluster_identifier = aws_rds_cluster.ledger.id
  instance_class     = "db.t4g.medium"
  engine             = aws_rds_cluster.ledger.engine
  engine_version     = aws_rds_cluster.ledger.engine_version
}
