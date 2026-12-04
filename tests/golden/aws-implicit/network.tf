resource "aws_vpc" "main" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {
    Name = "${var.name_prefix}-main"
  }
}

resource "aws_subnet" "public_a" {
  vpc_id                  = aws_vpc.main.id
  cidr_block              = "10.0.0.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-a"
    Tier = "public"
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-main-igw"
  }
}

resource "aws_route_table" "main_public" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }

  tags = {
    Name = "${var.name_prefix}-main-public"
  }
}

resource "aws_route_table_association" "public_a" {
  subnet_id      = aws_subnet.public_a.id
  route_table_id = aws_route_table.main_public.id
}

resource "aws_subnet" "public_b" {
  vpc_id                  = aws_vpc.main.id
  cidr_block              = "10.0.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-b"
    Tier = "public"
  }
}

resource "aws_route_table_association" "public_b" {
  subnet_id      = aws_subnet.public_b.id
  route_table_id = aws_route_table.main_public.id
}

resource "aws_subnet" "private_a" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.0.2.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
  tags = {
    Name = "${var.name_prefix}-private-a"
    Tier = "private"
  }
}

resource "aws_subnet" "private_b" {
  vpc_id            = aws_vpc.main.id
  cidr_block        = "10.0.3.0/24"
  availability_zone = data.aws_availability_zones.available.names[1]
  tags = {
    Name = "${var.name_prefix}-private-b"
    Tier = "private"
  }
}

resource "aws_security_group" "app_db" {
  name        = "${var.name_prefix}-app-db"
  description = "Traffic rules for App DB"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-app-db"
  }
}

resource "aws_vpc_security_group_egress_rule" "app_db_all" {
  security_group_id = aws_security_group.app_db.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "legacy" {
  name        = "${var.name_prefix}-legacy"
  description = "Traffic rules for Legacy"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-legacy"
  }
}

resource "aws_vpc_security_group_egress_rule" "legacy_all" {
  security_group_id = aws_security_group.legacy.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "cache" {
  name        = "${var.name_prefix}-cache"
  description = "Traffic rules for Cache"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-cache"
  }
}

resource "aws_vpc_security_group_egress_rule" "cache_all" {
  security_group_id = aws_security_group.cache.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "web_server" {
  name        = "${var.name_prefix}-web-server"
  description = "Traffic rules for Web server"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-web-server"
  }
}

resource "aws_vpc_security_group_egress_rule" "web_server_all" {
  security_group_id = aws_security_group.web_server.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "worker_service" {
  name        = "${var.name_prefix}-worker-service"
  description = "Traffic rules for Worker service"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-worker-service"
  }
}

resource "aws_vpc_security_group_egress_rule" "worker_service_all" {
  security_group_id = aws_security_group.worker_service.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "web_alb" {
  name        = "${var.name_prefix}-web-alb"
  description = "Traffic rules for Web ALB"
  vpc_id      = aws_vpc.main.id
  tags = {
    Name = "${var.name_prefix}-web-alb"
  }
}

resource "aws_vpc_security_group_egress_rule" "web_alb_all" {
  security_group_id = aws_security_group.web_alb.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "web_server_from_web_alb_80" {
  security_group_id            = aws_security_group.web_server.id
  description                  = "Web ALB to Web server"
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.web_alb.id
}

resource "aws_vpc_security_group_ingress_rule" "app_db_from_web_server_1433" {
  security_group_id            = aws_security_group.app_db.id
  description                  = "Web server to App DB"
  ip_protocol                  = "tcp"
  from_port                    = 1433
  to_port                      = 1433
  referenced_security_group_id = aws_security_group.web_server.id
}

resource "aws_vpc_security_group_ingress_rule" "legacy_from_worker_service_3306" {
  security_group_id            = aws_security_group.legacy.id
  description                  = "Worker service to Legacy"
  ip_protocol                  = "tcp"
  from_port                    = 3306
  to_port                      = 3306
  referenced_security_group_id = aws_security_group.worker_service.id
}

resource "aws_vpc_security_group_ingress_rule" "cache_from_worker_service_6379" {
  security_group_id            = aws_security_group.cache.id
  description                  = "Worker service to Cache"
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  referenced_security_group_id = aws_security_group.worker_service.id
}

resource "aws_vpc_security_group_ingress_rule" "web_alb_from_internet_80" {
  security_group_id = aws_security_group.web_alb.id
  description       = "Public traffic"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}
