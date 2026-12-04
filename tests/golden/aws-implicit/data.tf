resource "aws_db_subnet_group" "app_db" {
  name       = "${var.name_prefix}-app-db"
  subnet_ids = [aws_subnet.private_a.id, aws_subnet.private_b.id]
}

resource "aws_db_instance" "app_db" {
  identifier                  = "${var.name_prefix}-app-db"
  engine                      = "sqlserver-ex"
  instance_class              = "db.t3.small"
  allocated_storage           = 20
  storage_type                = "gp3"
  storage_encrypted           = true
  license_model               = "license-included"
  username                    = "dbadmin"
  manage_master_user_password = true
  db_subnet_group_name        = aws_db_subnet_group.app_db.name
  vpc_security_group_ids      = [aws_security_group.app_db.id]
  publicly_accessible         = false
  multi_az                    = false
  backup_retention_period     = 7
  deletion_protection         = var.deletion_protection
  skip_final_snapshot         = false
  final_snapshot_identifier   = "${var.name_prefix}-app-db-final"
}

resource "aws_db_subnet_group" "legacy" {
  name       = "${var.name_prefix}-legacy"
  subnet_ids = [aws_subnet.private_a.id, aws_subnet.private_b.id]
}

resource "aws_db_instance" "legacy" {
  identifier                  = "${var.name_prefix}-legacy"
  engine                      = "mariadb"
  instance_class              = "db.t4g.micro"
  allocated_storage           = 20
  storage_type                = "gp3"
  storage_encrypted           = true
  db_name                     = "legacy"
  username                    = "dbadmin"
  manage_master_user_password = true
  db_subnet_group_name        = aws_db_subnet_group.legacy.name
  vpc_security_group_ids      = [aws_security_group.legacy.id]
  publicly_accessible         = false
  multi_az                    = false
  backup_retention_period     = 7
  deletion_protection         = var.deletion_protection
  skip_final_snapshot         = false
  final_snapshot_identifier   = "${var.name_prefix}-legacy-final"
}

resource "aws_elasticache_subnet_group" "cache" {
  name       = "${var.name_prefix}-cache"
  subnet_ids = [aws_subnet.private_a.id, aws_subnet.private_b.id]
}

resource "aws_elasticache_replication_group" "cache" {
  replication_group_id       = "${var.name_prefix}-cache"
  description                = "Cache"
  engine                     = "redis"
  node_type                  = "cache.t4g.micro"
  num_cache_clusters         = 1
  automatic_failover_enabled = false
  multi_az_enabled           = false
  port                       = 6379
  subnet_group_name          = aws_elasticache_subnet_group.cache.name
  security_group_ids         = [aws_security_group.cache.id]
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
}
