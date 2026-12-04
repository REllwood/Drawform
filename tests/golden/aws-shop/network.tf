resource "aws_vpc" "main_vpc" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {
    Name = "${var.name_prefix}-main-vpc"
  }
}

resource "aws_subnet" "public_subnet_a" {
  vpc_id                  = aws_vpc.main_vpc.id
  cidr_block              = "10.0.0.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-subnet-a"
    Tier = "public"
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_internet_gateway" "internet_gateway" {
  vpc_id = aws_vpc.main_vpc.id
  tags = {
    Name = "${var.name_prefix}-main-vpc-igw"
  }
}

resource "aws_route_table" "main_vpc_public" {
  vpc_id = aws_vpc.main_vpc.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.internet_gateway.id
  }

  tags = {
    Name = "${var.name_prefix}-main-vpc-public"
  }
}

resource "aws_route_table_association" "public_subnet_a" {
  subnet_id      = aws_subnet.public_subnet_a.id
  route_table_id = aws_route_table.main_vpc_public.id
}

resource "aws_subnet" "public_subnet_b" {
  vpc_id                  = aws_vpc.main_vpc.id
  cidr_block              = "10.0.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-subnet-b"
    Tier = "public"
  }
}

resource "aws_route_table_association" "public_subnet_b" {
  subnet_id      = aws_subnet.public_subnet_b.id
  route_table_id = aws_route_table.main_vpc_public.id
}

resource "aws_subnet" "app_subnet_a" {
  vpc_id            = aws_vpc.main_vpc.id
  cidr_block        = "10.0.2.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
  tags = {
    Name = "${var.name_prefix}-app-subnet-a"
    Tier = "private"
  }
}

resource "aws_subnet" "app_subnet_b" {
  vpc_id            = aws_vpc.main_vpc.id
  cidr_block        = "10.0.3.0/24"
  availability_zone = data.aws_availability_zones.available.names[1]
  tags = {
    Name = "${var.name_prefix}-app-subnet-b"
    Tier = "private"
  }
}

resource "aws_subnet" "data_subnet_a" {
  vpc_id            = aws_vpc.main_vpc.id
  cidr_block        = "10.0.4.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
  tags = {
    Name = "${var.name_prefix}-data-subnet-a"
    Tier = "private"
  }
}

resource "aws_subnet" "data_subnet_b" {
  vpc_id            = aws_vpc.main_vpc.id
  cidr_block        = "10.0.5.0/24"
  availability_zone = data.aws_availability_zones.available.names[1]
  tags = {
    Name = "${var.name_prefix}-data-subnet-b"
    Tier = "private"
  }
}

resource "aws_eip" "nat_gateway" {
  domain = "vpc"
  tags = {
    Name = "${var.name_prefix}-nat-gateway"
  }
}

resource "aws_nat_gateway" "nat_gateway" {
  allocation_id = aws_eip.nat_gateway.id
  subnet_id     = aws_subnet.public_subnet_a.id
  tags = {
    Name = "${var.name_prefix}-nat-gateway"
  }
  depends_on = [aws_internet_gateway.internet_gateway]
}

resource "aws_security_group" "orders_db" {
  name        = "${var.name_prefix}-orders-db"
  description = "Traffic rules for Orders DB"
  vpc_id      = aws_vpc.main_vpc.id
  tags = {
    Name = "${var.name_prefix}-orders-db"
  }
}

resource "aws_vpc_security_group_egress_rule" "orders_db_all" {
  security_group_id = aws_security_group.orders_db.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "session_cache" {
  name        = "${var.name_prefix}-session-cache"
  description = "Traffic rules for Session cache"
  vpc_id      = aws_vpc.main_vpc.id
  tags = {
    Name = "${var.name_prefix}-session-cache"
  }
}

resource "aws_vpc_security_group_egress_rule" "session_cache_all" {
  security_group_id = aws_security_group.session_cache.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "web_tier" {
  name        = "${var.name_prefix}-web-tier"
  description = "Traffic rules for Web tier"
  vpc_id      = aws_vpc.main_vpc.id
  tags = {
    Name = "${var.name_prefix}-web-tier"
  }
}

resource "aws_vpc_security_group_egress_rule" "web_tier_all" {
  security_group_id = aws_security_group.web_tier.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "order_worker" {
  name        = "${var.name_prefix}-order-worker"
  description = "Traffic rules for Order worker"
  vpc_id      = aws_vpc.main_vpc.id
  tags = {
    Name = "${var.name_prefix}-order-worker"
  }
}

resource "aws_vpc_security_group_egress_rule" "order_worker_all" {
  security_group_id = aws_security_group.order_worker.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "web_alb" {
  name        = "${var.name_prefix}-web-alb"
  description = "Traffic rules for Web ALB"
  vpc_id      = aws_vpc.main_vpc.id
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

resource "aws_vpc_security_group_ingress_rule" "web_tier_from_web_alb_8080" {
  security_group_id            = aws_security_group.web_tier.id
  description                  = "Web ALB to Web tier"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.web_alb.id
}

resource "aws_vpc_security_group_ingress_rule" "orders_db_from_web_tier_5432" {
  security_group_id            = aws_security_group.orders_db.id
  description                  = "Web tier to Orders DB"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.web_tier.id
}

resource "aws_vpc_security_group_ingress_rule" "session_cache_from_web_tier_6379" {
  security_group_id            = aws_security_group.session_cache.id
  description                  = "Web tier to Session cache"
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  referenced_security_group_id = aws_security_group.web_tier.id
}

resource "aws_vpc_security_group_ingress_rule" "orders_db_from_order_worker_5432" {
  security_group_id            = aws_security_group.orders_db.id
  description                  = "Order worker to Orders DB"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.order_worker.id
}

resource "aws_route_table" "nat_gateway_private" {
  vpc_id = aws_vpc.main_vpc.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.nat_gateway.id
  }

  tags = {
    Name = "${var.name_prefix}-nat-gateway-private"
  }
}

resource "aws_route_table_association" "app_subnet_a" {
  subnet_id      = aws_subnet.app_subnet_a.id
  route_table_id = aws_route_table.nat_gateway_private.id
}

resource "aws_route_table_association" "app_subnet_b" {
  subnet_id      = aws_subnet.app_subnet_b.id
  route_table_id = aws_route_table.nat_gateway_private.id
}

resource "aws_route_table_association" "data_subnet_a" {
  subnet_id      = aws_subnet.data_subnet_a.id
  route_table_id = aws_route_table.nat_gateway_private.id
}

resource "aws_route_table_association" "data_subnet_b" {
  subnet_id      = aws_subnet.data_subnet_b.id
  route_table_id = aws_route_table.nat_gateway_private.id
}

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_vpc_security_group_ingress_rule" "web_alb_from_cloudfront_80" {
  security_group_id = aws_security_group.web_alb.id
  description       = "CloudFront origin-facing servers only"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id
}
